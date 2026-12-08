"""Закладка «В портал» (hh-integration S5–S7): рекрутер на странице резюме hh нажимает закладку — портал показывает
резюме и открытые вакансии, «Добавить» ставит человека на «Отобранные резюме» с пометкой «добавлен с hh».

Превью к hh не ходит и ничего не списывает: известное резюме — из базы, иначе только остаток общего предела полных
резюме (quota hh_full_resume, общий с ежедневным сбором). «Добавить»: «уже в воронке» проверяется до списания →
единица предела → GET /resumes/{id} (лимит просмотров hh) → человек при любом балле → кандидат как decisions.take →
этап с origin='hh_bookmark', added_by — нажавший. Каждая попытка «Добавить» — в audit_log (`hh_add`, списан ли
просмотр). id резюме проверяется до вставки в путь запроса; ФИО и контакты в журнал не пишутся.
"""
from __future__ import annotations

import re
from datetime import datetime

import httpx
import psycopg

from . import decisions, funnel, hh, pipeline, quota, stages
from .db import ConnFactory, j, one, rows, run, val
from .hh_responses import NotFound, Refused
from .jobs import JobError
from .normalize import normalize
from .views import _card, cards

RID = re.compile(r"^[0-9a-f]{20,64}$")
ORIGIN = "hh_bookmark"

GONE = "Резюме скрыто или удалено на hh"
BUSY = "Человек уже в воронке этой вакансии"
NOT_OPEN = "Вакансия не открыта: новых людей в воронку не берут"


def valid_rid(rid: str) -> bool:
    return bool(RID.match(rid or ""))


def limit_text(cap: int | None = None) -> str:
    """Текст S7 о пределе просмотров: свой предел портала — с числами, отказ hh — без них."""
    told = f" ({cap} из {cap})" if cap is not None else ""
    return f"Предел просмотров hh на сегодня исчерпан{told}. Добавить можно завтра"


def _person_of(conn: psycopg.Connection, rid: str) -> int | None:
    return val(conn, """SELECT o.person_id FROM observation o JOIN source s ON s.id = o.source_id
                        WHERE s.code = 'hh' AND o.external_id = %s AND o.person_id IS NOT NULL""", (rid,))


def _in_vacancy(conn: psycopg.Connection, candidate_id: int | None, vacancy_id: int) -> bool:
    """Пара уже в воронке — как проверка в stages.enter (в том числе с исходом)."""
    return bool(candidate_id) and bool(val(conn, """SELECT 1 FROM ops.candidate_stage WHERE candidate_id = %s
                                                    AND vacancy_id = %s AND cancelled_at IS NULL LIMIT 1""",
                                           (candidate_id, vacancy_id)))


def _in_funnel(conn: psycopg.Connection, candidate_id: int | None, visible) -> list[dict]:
    """Где человек уже стоит: вакансия и последний этап пары (открытый или с исходом)."""
    if not candidate_id:
        return []
    found = rows(conn, """
        SELECT DISTINCT ON (cs.vacancy_id) cs.vacancy_id, v.title, coalesce(i.label, s.title) AS stage,
               cs.outcome::text AS outcome
        FROM ops.candidate_stage cs JOIN vacancy v ON v.id = cs.vacancy_id JOIN ops.stage s ON s.id = cs.stage_id
        LEFT JOIN LATERAL (SELECT si.label FROM ops.stage_set_item si JOIN ops.stage_set ss ON ss.id = si.set_id
                           WHERE ss.vacancy_id = cs.vacancy_id AND ss.state = 'approved' AND si.slot = cs.slot
                           ORDER BY ss.version DESC LIMIT 1) i ON true
        WHERE cs.candidate_id = %s AND cs.cancelled_at IS NULL
        ORDER BY cs.vacancy_id, cs.entered_at DESC, cs.id DESC""", (candidate_id,))
    return [r for r in found if visible(r["vacancy_id"])]


def _open_vacancies(conn: psycopg.Connection, visible) -> list[dict]:
    return [r for r in rows(conn, """SELECT v.id, v.title, v.opened_at FROM vacancy v WHERE v.state = 'open'
                                     ORDER BY v.opened_at DESC, v.id DESC""") if visible(r["id"])]


def preview(conn: psycopg.Connection, rid: str, now: datetime, visible) -> dict:
    """S6: экран добавления без запроса к hh. person — карточка без контактов, текста и ссылок."""
    pid = _person_of(conn, rid)
    person, cid = None, None
    if pid:
        c = cards(conn, [pid])[pid]
        cid = c["candidate_id"]
        title = val(conn, """SELECT o.title FROM observation o WHERE o.person_id = %s
                             ORDER BY o.last_seen DESC LIMIT 1""", (pid,))
        person = {"person_id": pid, **_card(c), "title": title}
    return {"known": pid is not None, "person": person, "in_funnel": _in_funnel(conn, cid, visible),
            "open_vacancies": _open_vacancies(conn, visible),
            "views_left": quota.left(conn, quota.HH_FULL, quota.hh_full_cap(conn), now=now)}


def _audit(conn: psycopg.Connection, user_id: int, person_id: int | None, rid: str, vacancy_id: int,
           charged: bool, result: str, now: datetime) -> None:
    run(conn, """INSERT INTO audit_log (user_id, action, object_type, object_id, detail, at)
                 VALUES (%s, 'hh_add', 'person', %s, %s, %s)""",
        (user_id, person_id, j({"resume_id": rid, "vacancy_id": vacancy_id, "charged": charged, "result": result}),
         now))


def _refuse(conn_factory: ConnFactory, user_id: int, person_id: int | None, rid: str, vacancy_id: int,
            charged: bool, now: datetime, e: Refused) -> Refused:
    with conn_factory() as conn:
        _audit(conn, user_id, person_id, rid, vacancy_id, charged, e.code, now)
    return e


def _put(conn: psycopg.Connection, full: dict, vacancy_id: int, user_id: int, now: datetime) -> tuple[str, dict]:
    """Человек из скачанного резюме → кандидат → «Отобранные резюме» вакансии. (итог, данные)."""
    if val(conn, "SELECT state::text FROM vacancy WHERE id = %s FOR UPDATE", (vacancy_id,)) != "open":
        return "vacancy_not_open", {}
    src = one(conn, "SELECT * FROM source WHERE code = 'hh'")
    res = pipeline.process(conn, src, normalize("hh", full), full, now, force=True)
    p = one(conn, "SELECT id, candidate_id FROM person WHERE id = %s FOR UPDATE", (res.person_id,))
    cid = p["candidate_id"]
    if cid is None:
        cid = decisions.take(conn, p["id"], user_id, now, vacancy_id, origin=ORIGIN)
        slot = val(conn, """SELECT slot FROM ops.candidate_stage WHERE candidate_id = %s AND vacancy_id = %s
                            AND outcome IS NULL AND cancelled_at IS NULL""", (cid, vacancy_id))
    elif _in_vacancy(conn, cid, vacancy_id):   # тот же человек другим резюме (owner.id) уже в этой воронке
        return "already_in_funnel", {"person_id": p["id"]}
    else:
        slot = stages.enter(conn, cid, vacancy_id, user_id, now, origin=ORIGIN,
                            keep_status=funnel.has_open_stage(conn, cid))
    _audit(conn, user_id, p["id"], str(full.get("id")), vacancy_id, True, "added", now)
    return "added", {"person_id": p["id"], "candidate_id": cid, "slot": slot}


def add(conn_factory: ConnFactory, api: hh.Api, rid: str, vacancy_id: int, user_id: int, now: datetime,
        visible) -> dict:
    """S6–S7: «Добавить» резюме hh в воронку вакансии. Отказы — Refused с кодом спеки, NotFound — нет вакансии."""
    if not valid_rid(rid):
        raise Refused(422, "bad_resume_id", "Нет id резюме hh")
    with conn_factory() as conn:
        state = val(conn, "SELECT state::text FROM vacancy WHERE id = %s", (vacancy_id,))
        if state is None or not visible(vacancy_id):
            raise NotFound
        pid = _person_of(conn, rid)
        cid = val(conn, "SELECT candidate_id FROM person WHERE id = %s", (pid,)) if pid else None
        busy = _in_vacancy(conn, cid, vacancy_id)
        cap = quota.hh_full_cap(conn)

    def refuse(charged: bool, e: Refused, person_id: int | None = pid) -> Refused:
        return _refuse(conn_factory, user_id, person_id, rid, vacancy_id, charged, now, e)

    if state != "open":
        raise refuse(False, Refused(409, "vacancy_not_open", NOT_OPEN))
    if busy:
        raise refuse(False, Refused(409, "already_in_funnel", BUSY))
    if not quota.take(conn_factory, quota.HH_FULL, cap, now=now):
        raise refuse(False, Refused(429, "view_limit", limit_text(cap), cap=cap))
    try:
        full = api.get(f"/resumes/{rid}")
    except hh.ViewLimitExceeded:
        raise refuse(True, Refused(429, "view_limit", limit_text())) from None
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (404, 410):
            raise refuse(True, Refused(404, "resume_gone", GONE)) from None
        raise refuse(True, _unavailable(e)) from None
    except (JobError, httpx.HTTPError, hh.BudgetExhausted) as e:
        raise refuse(True, _unavailable(e)) from None
    if not isinstance(full, dict) or not full.get("id"):
        raise refuse(True, Refused(404, "resume_gone", GONE))
    with conn_factory() as conn:
        result, data = _put(conn, full, vacancy_id, user_id, now)
    if result == "vacancy_not_open":
        raise refuse(True, Refused(409, "vacancy_not_open", NOT_OPEN))
    if result == "already_in_funnel":
        raise refuse(True, Refused(409, "already_in_funnel", BUSY), data["person_id"])
    return data


def _unavailable(e: BaseException) -> Refused:
    code = hh.refusal(e)
    text = hh.REFUSALS[code]
    return Refused(503, code, text[:1].upper() + text[1:])
