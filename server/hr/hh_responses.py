"""Отклики hh (hh-integration S1–S2): связь вакансии портала с вакансией компании на hh.

Одна вакансия hh — не больше одной вакансии портала, у вакансии портала — одна действующая связь (EXCLUDE в
014_hh_integration.sql). Отвязка не удаляет строку: отклики остаются. Связь и отвязка — в audit_log (`edit`).
К hh здесь не ходим: список активных вакансий передаёт вызывающий (hh.Api.vacancies).
"""
from __future__ import annotations

import re
from datetime import datetime

import psycopg

from .db import j, one, rows, run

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
