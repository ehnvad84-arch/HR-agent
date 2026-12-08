"""Отклики hh (hh-integration S1–S2): связь вакансии портала с вакансией компании на hh и приём откликов.

Одна вакансия hh — не больше одной вакансии портала, у вакансии портала — одна действующая связь (EXCLUDE в
014_hh_integration.sql). Отвязка не удаляет строку: отклики остаются. Связь и отвязка — в audit_log (`edit`).
К hh здесь не ходим: список активных вакансий и отклики передаёт вызывающий (hh.Api).

Откликнувшийся сразу кандидат (основание — сам прислал резюме) на «Отобранных резюме» связанной вакансии; контакт
открывает рекрутер кнопкой (contact_hh). ФИО и контакты остаются в observation.raw и candidate.fio, в журнал не пишутся.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

import psycopg

from . import funnel, pipeline, stages
from .db import j, one, rows, run, setting, val
from .normalize import _dt, normalize

HH_ID = re.compile(r"^[0-9]{1,20}$")


class Refused(Exception):
    """Отказ со своим кодом спеки: status — HTTP-код, data — поля ответа."""

    def __init__(self, status: int, code: str, message: str, **data):
        super().__init__(message)
        self.status, self.code, self.data = status, code, data


class NotFound(LookupError):
    pass


def valid_id(hh_vacancy_id: str) -> bool:
    return bool(HH_ID.match(hh_vacancy_id or ""))


def _item(v: dict) -> dict:
    counters = v.get("counters") or {}
    responses = counters.get("responses")
    return {"hh_id": str(v.get("id")), "name": v.get("name"), "area": (v.get("area") or {}).get("name"),
            "responses": responses if responses is not None else counters.get("invitations_and_responses"),
            "published_at": v.get("published_at")}


def hh_vacancies(conn: psycopg.Connection, active: list[dict], visible) -> list[dict]:
    """Активные вакансии компании на hh с вакансией портала, с которой каждая уже связана. visible(vacancy_id) —
    граница видимости: связанная с невидимой вакансией показывается занятой, без названия (AD-7)."""
    items = [_item(v) for v in active]
    linked = {r["hh_vacancy_id"]: r for r in rows(conn, """
        SELECT l.hh_vacancy_id, v.id AS vacancy_id, v.title
        FROM ops.hh_vacancy_link l JOIN vacancy v ON v.id = l.vacancy_id
        WHERE l.unlinked_at IS NULL AND l.hh_vacancy_id = ANY(%s)""", ([i["hh_id"] for i in items],))}
    for i in items:
        r = linked.get(i["hh_id"])
        i["linked_vacancy"] = None if not r else (
            {"vacancy_id": r["vacancy_id"], "title": r["title"]} if visible(r["vacancy_id"])
            else {"vacancy_id": None, "title": None})
    return items


def _audit(conn, user_id: int, vacancy_id: int, detail: dict, now: datetime) -> None:
    run(conn, """INSERT INTO audit_log (user_id, action, object_type, object_id, detail, at)
                 VALUES (%s, 'edit', 'vacancy', %s, %s, %s)""", (user_id, vacancy_id, j(detail), now))


def check_link(conn: psycopg.Connection, vacancy_id: int, hh_vacancy_id: str, visible) -> None:
    """Проверки связи без запроса к hh: вакансия есть и видна, не закрыта, вакансия hh не занята другой."""
    v = one(conn, "SELECT id, state::text AS state FROM vacancy WHERE id = %s FOR UPDATE", (vacancy_id,))
    if not v or not visible(vacancy_id):
        raise NotFound
    if v["state"] in ("closed", "cancelled"):
        raise Refused(409, "vacancy_closed", "Вакансия закрыта — откройте её заново, чтобы связать с hh")
    other = one(conn, """SELECT v.id, v.title FROM ops.hh_vacancy_link l JOIN vacancy v ON v.id = l.vacancy_id
                         WHERE l.hh_vacancy_id = %s AND l.unlinked_at IS NULL AND l.vacancy_id <> %s""",
                (hh_vacancy_id, vacancy_id))
    if other:
        seen = visible(other["id"])
        raise Refused(409, "hh_linked_elsewhere",
                      f"Эта вакансия hh уже связана с «{other['title']}»" if seen
                      else "Эта вакансия hh уже связана с другой вакансией портала",
                      vacancy_id=other["id"] if seen else None, title=other["title"] if seen else None)


def link(conn: psycopg.Connection, vacancy_id: int, hh_vacancy_id: str, active: list[dict], user_id: int,
         now: datetime, visible) -> dict:
    """S1: связать вакансию портала с активной вакансией hh; прежняя связь этой вакансии снимается."""
    check_link(conn, vacancy_id, hh_vacancy_id, visible)
    found = next((_item(v) for v in active if str(v.get("id")) == hh_vacancy_id), None)
    if not found:
        raise Refused(422, "not_active", "Этой вакансии нет среди активных вакансий компании на hh")
    cur = one(conn, """SELECT id, hh_vacancy_id FROM ops.hh_vacancy_link
                       WHERE vacancy_id = %s AND unlinked_at IS NULL""", (vacancy_id,))
    if cur and cur["hh_vacancy_id"] == hh_vacancy_id:
        run(conn, "UPDATE ops.hh_vacancy_link SET hh_name = %s, hh_area = %s WHERE id = %s",
            (found["name"], found["area"], cur["id"]))
        return {"hh_vacancy_id": hh_vacancy_id, "name": found["name"]}
    if cur:
        run(conn, "UPDATE ops.hh_vacancy_link SET unlinked_at = %s WHERE id = %s", (now, cur["id"]))
    try:
        with conn.transaction():
            run(conn, """INSERT INTO ops.hh_vacancy_link (vacancy_id, hh_vacancy_id, hh_name, hh_area, linked_by,
                                                          linked_at)
                         VALUES (%s, %s, %s, %s, %s, %s)""",
                (vacancy_id, hh_vacancy_id, found["name"], found["area"], user_id, now))
    except psycopg.errors.ExclusionViolation:   # одновременная связь из другого окна
        raise Refused(409, "hh_linked_elsewhere", "Эта вакансия hh уже связана с другой вакансией портала",
                      vacancy_id=None, title=None) from None
    _audit(conn, user_id, vacancy_id, {"hh_link": hh_vacancy_id}, now)
    return {"hh_vacancy_id": hh_vacancy_id, "name": found["name"]}


def unlink(conn: psycopg.Connection, vacancy_id: int, user_id: int, now: datetime, visible) -> None:
    """S1: отвязать; отклики остаются за старой связью. Связи нет — NotFound."""
    if not visible(vacancy_id):
        raise NotFound
    cur = one(conn, """SELECT id, hh_vacancy_id FROM ops.hh_vacancy_link
                       WHERE vacancy_id = %s AND unlinked_at IS NULL FOR UPDATE""", (vacancy_id,))
    if not cur:
        raise NotFound
    run(conn, "UPDATE ops.hh_vacancy_link SET unlinked_at = %s WHERE id = %s", (now, cur["id"]))
    _audit(conn, user_id, vacancy_id, {"hh_unlink": cur["hh_vacancy_id"]}, now)


# ------------------------------------------------------------------ приём одного отклика (S2)

CHANNEL = "hh: отклик"
AGENT_LOGIN = "ruware-agent"
KIND_NOTE = {"response": "отклик hh", "invitation": "приглашение hh"}


def agent_id(conn: psycopg.Connection) -> int:
    """Служебный пользователь, от которого агент ставит откликнувшихся на этап (014_hh_integration.sql)."""
    return val(conn, "SELECT id FROM app_user WHERE login = %s", (AGENT_LOGIN,))


def _fio(resume: dict, label: str) -> str:
    """ФИО из ответа hh; скрыто — ярлык карточки (как decisions.take)."""
    parts = (resume.get(k) for k in ("last_name", "first_name", "middle_name"))
    return " ".join(x.strip() for x in parts if isinstance(x, str) and x.strip()) or label


def _owner(resume: dict) -> str | None:
    o = resume.get("owner")
    return str(o["id"]) if isinstance(o, dict) and o.get("id") else None


def _candidate(conn, p: dict, n, resume: dict, source_id: int, owner_id: int | None, agent: int, kind: str,
               now: datetime) -> int:
    years = int(setting(conn, "retention_candidate_years", 3))
    cid = val(conn, """
        INSERT INTO candidate (person_id, fio, city, current_position, current_employer, relocation_ready, status,
                               owner_id, source_id, resume_url, retention_until)
        VALUES (%s, %s, %s, %s, %s, %s, 'picked_by_agent', %s, %s, %s, %s) RETURNING id""",
        (p["id"], _fio(resume, p["label"]), n.city or p["city"], n.title, n.employer_current, n.relocation_ready,
         owner_id, source_id, n.url, (now + timedelta(days=365 * years)).date()))
    run(conn, """INSERT INTO consent (candidate_id, basis, obtained_at, channel)
                 VALUES (%s, 'candidate_initiated', %s, %s)""", (cid, now, CHANNEL))
    run(conn, """INSERT INTO status_history (candidate_id, from_status, to_status, changed_by, changed_at, comment)
                 VALUES (%s, NULL, 'picked_by_agent', %s, %s, %s)""", (cid, agent, now, KIND_NOTE.get(kind, kind)))
    run(conn, "UPDATE person SET candidate_id = %s WHERE id = %s", (cid, p["id"]))
    return cid


def accept(conn: psycopg.Connection, link: dict, item: dict, kind: str, now: datetime,
           full: dict | None = None) -> str:
    """S2: отклик или приглашение hh (элемент коллекции откликов) одной транзакцией. Наблюдение из резюме отклика
    (raw как пришёл; full — полное резюме по resume.url, если скачано) → человек без порога → кандидат →
    «Отобранные резюме» вакансии связи от ruware-agent; сигналы человека закрываются (взят в работу).
    Итог: new — принят; repeated — человек уже в воронке этой вакансии; known — этот отклик уже принят;
    full — к принятому отклику добавлено полное резюме; no_resume — отклик без резюме (удалено), только учтён.
    Вакансия не открыта — stages.Conflict, ничего не записано."""
    nid = str(item["id"])
    resume = full or item.get("resume") or None
    hh_created = _dt(item.get("created_at")) or now
    state = (item.get("state") or {}).get("id")
    with conn.transaction():
        fresh = val(conn, """INSERT INTO ops.hh_response (negotiation_id, link_id, kind, employer_state, hh_created_at,
                                                          received_at)
                             VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (negotiation_id) DO NOTHING
                             RETURNING negotiation_id""", (nid, link["id"], kind, state, hh_created, now))
        if not fresh:
            return _known(conn, nid, full, now)
        if not resume or not resume.get("id"):
            return "no_resume"
        src = one(conn, "SELECT * FROM source WHERE code = 'hh'")
        n = normalize("hh", resume)
        res = pipeline.process(conn, src, n, resume, now, force=True)
        p = one(conn, "SELECT id, label, city, candidate_id FROM person WHERE id = %s FOR UPDATE", (res.person_id,))
        agent = agent_id(conn)
        cid, repeated, keep = p["candidate_id"], False, False
        if cid is None:
            owner_id = val(conn, "SELECT recruiter_id FROM vacancy WHERE id = %s", (link["vacancy_id"],))
            cid = _candidate(conn, p, n, resume, src["id"], owner_id, agent, kind, now)
        else:
            repeated = bool(val(conn, """SELECT 1 FROM ops.candidate_stage WHERE candidate_id = %s
                                         AND vacancy_id = %s AND cancelled_at IS NULL LIMIT 1""",
                                (cid, link["vacancy_id"])))
            keep = funnel.has_open_stage(conn, cid)
        if not repeated:
            stages.enter(conn, cid, link["vacancy_id"], agent, now, origin="hh_response", keep_status=keep)
        run(conn, """UPDATE alert SET state = 'taken', decided_by = %s, decided_at = %s
                     WHERE person_id = %s AND state = 'new'""", (agent, now, p["id"]))
        run(conn, """UPDATE ops.hh_response SET resume_id = %s, owner_id = %s, candidate_id = %s, repeated = %s,
                         full_at = %s
                     WHERE negotiation_id = %s""",
            (str(resume["id"]), _owner(resume), cid, repeated, now if full else None, nid))
        return "repeated" if repeated else "new"


def _known(conn, nid: str, full: dict | None, now: datetime) -> str:
    """Отклик уже принят: без записи; полное резюме, скачанное позже, обновляет наблюдение."""
    r = one(conn, "SELECT full_at FROM ops.hh_response WHERE negotiation_id = %s FOR UPDATE", (nid,))
    if full is None or not full.get("id") or r["full_at"] is not None:
        return "known"
    src = one(conn, "SELECT * FROM source WHERE code = 'hh'")
    pipeline.process(conn, src, normalize("hh", full), full, now, force=True)
    run(conn, "UPDATE ops.hh_response SET full_at = %s WHERE negotiation_id = %s", (now, nid))
    return "full"
