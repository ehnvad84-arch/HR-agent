"""Вакансии, которые заводит рекрутер (S21, S23, S38). Заявки из 1С — фича exchange-1c.

Закрытие — с комментарием не короче decision_comment_min (проверку дублирует СУБД, схема:527).
hh-integration S9: у последней вакансии должности закрытие спрашивает «Продолжать поиск людей по должности?»
(vacancy.keep_sourcing); «нет» ставит должность на паузу (profiles.paused), новая вакансия и «Открыть заново»
включают поиск сами. Пауза и включение пишутся в agent_change (kind «source»).
Пауза (funnel-report S14): дни паузы и время закрытия до «Открыть заново» — в ops.vacancy_pause, в срок ведения
не входят; день — по Москве.
"""
from __future__ import annotations

from datetime import datetime

import psycopg

from . import profiles, stages
from .db import j, one, rows, run, setting, val

MSK = stages.MSK


class Conflict(RuntimeError):
    pass


class NotFound(LookupError):
    pass


class Invalid(ValueError):
    pass


def listing(conn: psycopg.Connection, only: frozenset[int] | None = None) -> dict:
    """only — вакансии скоупа руководителя (manager-cabinet); None — все."""
    items = rows(conn, """
        SELECT v.id, v.title, v.headcount, v.opened_at, v.target_date, v.state, v.origin::text AS origin,
               v.closed_at, v.close_comment, v.norm_days, v.role_profile_id, rp.code AS role_code,
               (current_date - v.opened_at) AS open_days, v.recruiter_id, v.hiring_manager_id,
               (SELECT full_name FROM app_user WHERE id = v.recruiter_id) AS recruiter,
               (SELECT full_name FROM app_user WHERE id = v.hiring_manager_id) AS hiring_manager,
               (SELECT count(*) FROM ops.candidate_stage cs                -- статус один на человека, этап — на пару
                WHERE cs.vacancy_id = v.id AND cs.outcome IS NULL AND cs.cancelled_at IS NULL) AS in_work,
               coalesce(ss.state = 'proposed', false) AS stages_pending,
               coalesce(ss.state = 'declined', false) AS stages_declined, hl.hh_link, v.keep_sourcing
        FROM vacancy v JOIN role_profile rp ON rp.id = v.role_profile_id
        LEFT JOIN LATERAL (SELECT state FROM ops.stage_set WHERE vacancy_id = v.id
                           ORDER BY version DESC LIMIT 1) ss ON true
        LEFT JOIN LATERAL (                                   -- hh-integration S1: действующая связь с вакансией hh
            SELECT json_build_object('hh_vacancy_id', l.hh_vacancy_id, 'name', l.hh_name, 'area', l.hh_area,
                                     'linked_at', l.linked_at, 'polled_at', l.polled_at, 'error', l.poll_error,
                                     'responses', (SELECT count(*) FROM ops.hh_response r WHERE r.link_id = l.id))
                   AS hh_link
            FROM ops.hh_vacancy_link l WHERE l.vacancy_id = v.id AND l.unlinked_at IS NULL) hl ON true
        WHERE %s::bigint[] IS NULL OR v.id = ANY(%s)
        ORDER BY v.opened_at DESC, v.id DESC""", (list(only) if only is not None else None,) * 2)
    stopped = profiles.paused_codes(conn)
    for v in items:
        v["sourcing_paused"] = v["role_code"] in stopped    # S9: чип «поиск остановлен» на карточке
    return {"open": [v for v in items if v["state"] in ("open", "on_hold")],
            "closed": [v for v in items if v["state"] in ("closed", "cancelled")]}


HR_ROLES = ("recruiter", "head_recruiter")
MANAGER_ROLES = ("hiring_manager", "director")


def staff(conn: psycopg.Connection, kind: str) -> list[dict]:
    """Списки формы вакансии: отдел персонала (ответственный) или руководители (заказчик)."""
    roles = list(HR_ROLES if kind == "hr" else MANAGER_ROLES)
    return rows(conn, """SELECT u.id, u.full_name, ou.title AS org_unit FROM app_user u
                         LEFT JOIN org_unit ou ON ou.id = u.org_unit_id
                         WHERE u.is_active AND u.role::text = ANY(%s) ORDER BY u.full_name""", (roles,))


def default_manager(conn: psycopg.Connection, role_profile_id: int) -> dict | None:
    """S12: руководитель подразделения должности — ближайший вверх по оргструктуре; должность в нескольких
    подразделениях — их общий начальник. Не нашли — None, заказчика выбирают вручную."""
    units = [r["org_unit_id"] for r in rows(conn, """
        SELECT DISTINCT sp.org_unit_id FROM staff_position sp
        JOIN job_role_map m ON m.job_external_id = sp.job_external_id
        JOIN role_profile rp ON rp.code = m.role_code
        WHERE rp.id = %s AND sp.is_active""", (role_profile_id,))]
    if not units:
        return None
    chains = [[r["id"] for r in rows(conn, """
        WITH RECURSIVE up AS (SELECT id, parent_id, 0 AS d FROM org_unit WHERE id = %s
                              UNION SELECT o.id, o.parent_id, up.d + 1 FROM org_unit o JOIN up ON o.id = up.parent_id)
        SELECT id FROM up ORDER BY d""", (u,))] for u in units]
    common = [u for u in chains[0] if all(u in c for c in chains[1:])]
    for unit in common:
        m = one(conn, """SELECT id, full_name FROM app_user WHERE org_unit_id = %s AND is_active
                         AND role::text = ANY(%s) ORDER BY role, id LIMIT 1""", (unit, list(MANAGER_ROLES)))
        if m:
            return {"hiring_manager_id": m["id"], "hiring_manager": m["full_name"]}
    return None


def _role_of(conn, user_id: int | None) -> str | None:
    return val(conn, "SELECT role::text FROM app_user WHERE id = %s AND is_active", (user_id,)) if user_id else None


def create(conn: psycopg.Connection, role_profile_id: int, title: str, user_id: int, headcount: int = 1,
           target_date=None, recruiter_id: int | None = None, hiring_manager_id: int | None = None) -> int:
    """S12: ответственный HR (по умолчанию — заводящий) и руководитель-заказчик (по умолчанию — руководитель
    подразделения должности) обязательны. Набор этапов — стандартный (funnel-report S2)."""
    if not val(conn, "SELECT 1 FROM role_profile WHERE id = %s AND approved_at IS NOT NULL AND is_active",
               (role_profile_id,)):
        raise Invalid("профиль не утверждён")
    if not title.strip() or headcount < 1:
        raise Invalid("название и число ставок")
    recruiter_id = recruiter_id or user_id
    if _role_of(conn, recruiter_id) not in HR_ROLES:
        raise Invalid("ответственный — сотрудник отдела персонала")
    if hiring_manager_id is None:
        hiring_manager_id = (default_manager(conn, role_profile_id) or {}).get("hiring_manager_id")
    if _role_of(conn, hiring_manager_id) not in MANAGER_ROLES:
        raise Invalid("руководитель-заказчик: выберите руководителя подразделения")
    code = val(conn, "SELECT code FROM role_profile WHERE id = %s", (role_profile_id,))
    was_paused = code in profiles.paused_codes(conn)
    vid = val(conn, """INSERT INTO vacancy (role_profile_id, title, headcount, target_date, recruiter_id,
                                            hiring_manager_id, origin)
                       VALUES (%s, %s, %s, %s, %s, %s, 'recruiter') RETURNING id""",
              (role_profile_id, title.strip(), headcount, target_date, recruiter_id, hiring_manager_id))
    stages.ensure_set(conn, vid)                    # funnel-report S2: 8 стандартных этапов, работать можно сразу
    if was_paused:
        _sourcing_change(conn, code, True, vid, title.strip(), user_id, None)
    return vid


def sourcing_paused(conn: psycopg.Connection, role_profile_id: int) -> bool:
    """S9: поиск людей по должности этого профиля остановлен (любой версии профиля)."""
    return val(conn, "SELECT code FROM role_profile WHERE id = %s", (role_profile_id,)) in profiles.paused_codes(conn)


def _sourcing_change(conn, code: str, on: bool, vacancy_id: int, title: str, user_id: int,
                     now: datetime | None) -> None:
    role = val(conn, """SELECT title FROM role_profile WHERE code = %s
                        ORDER BY approved_at DESC NULLS LAST, id DESC LIMIT 1""", (code,))
    note = (f"поиск людей по должности «{role}» снова включён: вакансия «{title}»" if on else
            f"поиск людей по должности «{role}» остановлен при закрытии вакансии «{title}»")
    run(conn, """INSERT INTO agent_change (kind, before, after, applied_by, applied_at, note)
                 VALUES ('source', %s, %s, %s, coalesce(%s, now()), %s)""",
        (j({"role_code": code, "sourcing": not on}), j({"role_code": code, "sourcing": on, "vacancy_id": vacancy_id}),
         user_id, now, note))


def _vacancy(conn, vacancy_id: int) -> dict:
    v = one(conn, """SELECT v.id, v.state, v.title, rp.code FROM vacancy v
                     JOIN role_profile rp ON rp.id = v.role_profile_id WHERE v.id = %s FOR UPDATE OF v""",
            (vacancy_id,))
    if not v:
        raise NotFound
    return v


def is_last(conn: psycopg.Connection, vacancy_id: int) -> bool:
    """S9: других открытых или на паузе вакансий этой должности (любой версии профиля) нет."""
    return not val(conn, """SELECT 1 FROM vacancy o JOIN role_profile x ON x.id = o.role_profile_id
                            WHERE o.id <> %s AND o.state IN ('open', 'on_hold')
                              AND x.code = (SELECT rp.code FROM vacancy v JOIN role_profile rp
                                            ON rp.id = v.role_profile_id WHERE v.id = %s)""",
                   (vacancy_id, vacancy_id))


def close(conn: psycopg.Connection, vacancy_id: int, comment: str, user_id: int, now: datetime,
          keep_sourcing: bool | None = None) -> str:
    """keep_sourcing — ответ на «Продолжать поиск людей по должности?» (S9): обязателен у последней вакансии
    должности; при другой открытой вопрос не задаётся, без ответа — «да»."""
    minimum = int(setting(conn, "decision_comment_min", 1))
    if len(comment.strip()) < minimum:
        raise Invalid(f"комментарий не короче {minimum} знаков")
    v = _vacancy(conn, vacancy_id)
    if v["state"] == "closed":
        raise Conflict("вакансия уже закрыта")
    if keep_sourcing is None:
        if is_last(conn, vacancy_id):
            raise Invalid("ответьте, продолжать ли поиск людей по должности")
        keep_sourcing = True
    day = now.astimezone(MSK).date()                # день закрытия — по Москве, как у паузы и «Открыть заново»
    run(conn, """UPDATE vacancy SET state = 'closed', close_comment = %s, closed_by = %s, closed_at = %s,
                                    closed_ts = %s, keep_sourcing = %s
                 WHERE id = %s""", (comment.strip(), user_id, day, now, keep_sourcing, vacancy_id))
    run(conn, """UPDATE ops.vacancy_pause SET to_date = GREATEST(from_date, %s)
                 WHERE vacancy_id = %s AND to_date IS NULL""", (day, vacancy_id))   # S14: пауза — до закрытия
    if v["code"] in profiles.paused_codes(conn):
        _sourcing_change(conn, v["code"], False, vacancy_id, v["title"], user_id, now)
    return "closed"


def _audit(conn, user_id: int, vacancy_id: int, detail: dict, now: datetime) -> None:
    run(conn, """INSERT INTO audit_log (user_id, action, object_type, object_id, detail, at)
                 VALUES (%s, 'edit', 'vacancy', %s, %s, %s)""", (user_id, vacancy_id, j(detail), now))


def _settle_pause(conn, v: dict) -> None:
    """Открытая пауза бывает только у вакансии на паузе. Иначе это след отката на v1.2.0: она закрыла вакансию на
    паузе, про паузу не зная. Такая пауза кончается датой закрытия, а если v1.2.0 уже открыла вакансию заново —
    датой этого открытия (audit_log); не нашли — днём начала. Без этого дни считаются дважды (пауза и closed_gap
    до сегодня), а новая пауза падает на EXCLUDE."""
    if v["state"] == "on_hold":
        return
    run(conn, """UPDATE ops.vacancy_pause p
                 SET to_date = GREATEST(p.from_date, coalesce(
                     (SELECT closed_at FROM vacancy WHERE id = p.vacancy_id),
                     (SELECT max((a.at AT TIME ZONE 'Europe/Moscow')::date) FROM audit_log a
                      WHERE a.object_type = 'vacancy' AND a.object_id = p.vacancy_id AND a.detail ? 'reopen'
                        AND (a.at AT TIME ZONE 'Europe/Moscow')::date >= p.from_date),
                     p.from_date))
                 WHERE p.vacancy_id = %s AND p.to_date IS NULL""", (v["id"],))


def pause(conn: psycopg.Connection, vacancy_id: int, user_id: int, now: datetime, comment: str | None = None) -> str:
    """S14: «Поставить на паузу» — только открытую; новых людей вакансия не берёт, итоги этапов отмечать можно."""
    v = _vacancy(conn, vacancy_id)
    if v["state"] != "open":
        raise Conflict("на паузу ставится только открытая вакансия")
    _settle_pause(conn, v)
    run(conn, "UPDATE vacancy SET state = 'on_hold' WHERE id = %s", (vacancy_id,))
    run(conn, """INSERT INTO ops.vacancy_pause (vacancy_id, from_date, kind, by, comment)
                 VALUES (%s, %s, 'pause', %s, %s)""",
        (vacancy_id, now.astimezone(MSK).date(), user_id, (comment or "").strip() or None))
    _audit(conn, user_id, vacancy_id, {"pause": True}, now)
    return "on_hold"


def resume(conn: psycopg.Connection, vacancy_id: int, user_id: int, now: datetime) -> str:
    """S14: «Снять с паузы» — пауза закрывается сегодняшним днём по Москве."""
    if _vacancy(conn, vacancy_id)["state"] != "on_hold":
        raise Conflict("вакансия не на паузе")
    run(conn, "UPDATE vacancy SET state = 'open' WHERE id = %s", (vacancy_id,))
    run(conn, """UPDATE ops.vacancy_pause SET to_date = GREATEST(from_date, %s)
                 WHERE vacancy_id = %s AND to_date IS NULL""", (now.astimezone(MSK).date(), vacancy_id))
    _audit(conn, user_id, vacancy_id, {"resume": True}, now)
    return "open"


def reopen(conn: psycopg.Connection, vacancy_id: int, user_id: int, now: datetime) -> str:
    v = _vacancy(conn, vacancy_id)
    if v["state"] in ("open", "on_hold"):
        raise Conflict("вакансия уже открыта")
    was_paused = v["code"] in profiles.paused_codes(conn)
    _settle_pause(conn, v)
    # S14: время закрытия в срок ведения не входит — пауза closed_gap от даты закрытия до сегодня
    run(conn, """INSERT INTO ops.vacancy_pause (vacancy_id, from_date, to_date, kind, by)
                 SELECT id, closed_at, GREATEST(closed_at, %s), 'closed_gap', %s FROM vacancy
                 WHERE id = %s AND closed_at IS NOT NULL""", (now.astimezone(MSK).date(), user_id, vacancy_id))
    run(conn, """UPDATE vacancy SET state = 'open', closed_at = NULL, closed_ts = NULL, closed_by = NULL
                 WHERE id = %s""", (vacancy_id,))
    _audit(conn, user_id, vacancy_id, {"reopen": True}, now)
    if was_paused:                                  # S9: «Открыть заново» включает поиск по должности
        _sourcing_change(conn, v["code"], True, vacancy_id, v["title"], user_id, now)
    return "open"
