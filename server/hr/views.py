"""Чтение для экранов рабочего места (AD-1: запись — в других модулях пакета).

Карточка человека: имя — из кандидата или из ответа hh, если hh его отдал (уточнение AD-3,
решение человека 2026-10-29), иначе ярлык «должность, город». Контактов в карточке нет.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import psycopg

from .db import one, rows, setting

# Граница «сегодня и завтра» — по московскому времени: рабочее место в одной таймзоне
TZ = "Europe/Moscow"

_CARD = """
    SELECT p.id AS person_id, p.label, p.city, p.watch::text AS watch, p.candidate_id,
           coalesce(c.fio, (SELECT nullif(btrim(concat_ws(' ', o.raw->>'last_name', o.raw->>'first_name')), '')
                            FROM observation o WHERE o.person_id = p.id
                            ORDER BY o.last_seen DESC LIMIT 1)) AS name,
           EXISTS (SELECT 1 FROM ops.person_photo ph JOIN observation o ON o.id = ph.observation_id
                   WHERE o.person_id = p.id AND ph.state = 'ok') AS photo,
           lo.exp_years, lo.salary_expect, lo.employer_current, lo.relocation_ready, lo.open_for_search,
           lo.updated_at_src, lo.skills AS top_skills,
           (SELECT max(m.score) FROM match m WHERE m.person_id = p.id AND m.role_profile_id IN (
                SELECT DISTINCT ON (x.code) x.id FROM role_profile x
                WHERE x.is_active AND x.approved_at IS NOT NULL ORDER BY x.code, x.approved_at DESC, x.id DESC))
               AS best_score
    FROM person p LEFT JOIN candidate c ON c.id = p.candidate_id
    LEFT JOIN LATERAL (   -- свежее резюме человека: короткая сводка для карточки
        SELECT o.exp_years, o.salary_expect, o.employer_current, o.relocation_ready, o.open_for_search,
               o.updated_at_src, o.skills[1:5] AS skills
        FROM observation o WHERE o.person_id = p.id
        ORDER BY o.is_gone, coalesce(o.updated_at_src, o.last_seen) DESC LIMIT 1) lo ON true
    WHERE p.id = ANY(%s)"""


def cards(conn: psycopg.Connection, person_ids: list[int]) -> dict[int, dict]:
    ids = sorted({i for i in person_ids if i})
    return {r["person_id"]: r for r in rows(conn, _CARD, (ids,))} if ids else {}


SUMMARY = ("exp_years", "salary_expect", "employer_current", "relocation_ready", "open_for_search", "updated_at_src")


def _card(c: dict | None) -> dict:
    """Карточка человека для списков: имя или ярлык, фото и короткая сводка резюме — без контактов."""
    c = c or {}
    summary = {k: c.get(k) for k in SUMMARY}
    summary["exp_years"] = float(summary["exp_years"]) if summary["exp_years"] is not None else None
    summary["skills"] = list(c.get("top_skills") or [])
    return {"name": c.get("name"), "label": c.get("label"), "photo": bool(c.get("photo")), "city": c.get("city"),
            "summary": summary}


def _paused(conn: psycopg.Connection) -> dict[str, dict]:
    from .profiles import paused  # profiles → pipeline → alerts: импорт здесь, без цикла
    return paused(conn)


def _paused_codes(conn: psycopg.Connection) -> set[str]:
    return set(_paused(conn))


def _signal_focus(signals: list[dict]) -> None:
    """hh-integration S10: досье из сигнала открывается по должности сигнала, у человека с сигналами по
    нескольким должностям — по той, где match.score больше (список уже отсортирован по баллу)."""
    best: dict[int, int | None] = {}
    for r in signals:
        if r["role_profile_id"] is not None and best.get(r["person_id"]) is None:
            best[r["person_id"]] = r["role_profile_id"]
    for r in signals:
        r["focus_role_profile_id"] = best.get(r["person_id"])


def today(conn: psycopg.Connection, now: datetime) -> dict:
    """S4, S5, S36, S37: сигналы, подтверждения, зависшие, встречи на сегодня и завтра."""
    limit = int(setting(conn, "daily_cards_limit", 12))
    signals = rows(conn, """
        SELECT a.id AS alert_id, a.person_id, a.reason::text AS reason, a.headline, a.created_at,
               rp.id AS role_profile_id, rp.title AS role_title, m.score
        FROM alert a
        LEFT JOIN role_profile rp ON rp.id = a.role_profile_id
        LEFT JOIN match m ON m.person_id = a.person_id AND m.role_profile_id = a.role_profile_id
        WHERE a.state = 'new' AND (rp.code IS NULL OR rp.code <> ALL(%s))     -- hh-integration S9: не на паузе
        ORDER BY m.score DESC NULLS LAST, a.created_at DESC
        LIMIT %s""", (sorted(_paused_codes(conn)), limit))
    actions = rows(conn, """
        SELECT q.id AS action_id, q.kind::text AS kind, q.person_id, q.candidate_id, q.vacancy_id, q.proposed_at,
               v.title AS vacancy_title
        FROM action_queue q LEFT JOIN vacancy v ON v.id = q.vacancy_id
        WHERE q.state = 'proposed' ORDER BY q.proposed_at""")
    # как v_stalled, но статус один на человека и следует за последним действием: отказ в одной вакансии не прячет
    # того, кто стоит на этапе после «Отобранных резюме» в другой — зависший считается и по открытому этапу пары
    stalled = rows(conn, """
        SELECT c.id AS candidate_id, c.person_id, c.status::text AS status,
               (current_date - c.last_contact_at::date) AS days_silent, c.last_contact_at
        FROM candidate c
        WHERE c.last_contact_at IS NOT NULL
          AND c.last_contact_at < now() - ((SELECT value::text::int FROM settings WHERE key = 'stalled_after_days')
                                           || ' days')::interval
          AND (c.status IN ('first_message_sent', 'replied', 'phone_interview', 'manager_interview', 'test_task',
                            'security_check', 'offer')
               OR EXISTS (SELECT 1 FROM ops.candidate_stage cs WHERE cs.candidate_id = c.id AND cs.outcome IS NULL
                            AND cs.cancelled_at IS NULL AND cs.report_row <> 'selected'))
        ORDER BY days_silent DESC""")
    open_stages = rows(conn, """
        SELECT cs.candidate_id, cs.vacancy_id, v.title AS vacancy_title, cs.slot, cs.report_row,
               coalesce(i.label, s.title) AS stage
        FROM ops.candidate_stage cs JOIN vacancy v ON v.id = cs.vacancy_id JOIN ops.stage s ON s.id = cs.stage_id
        LEFT JOIN LATERAL (SELECT si.label FROM ops.stage_set_item si JOIN ops.stage_set ss ON ss.id = si.set_id
                           WHERE ss.vacancy_id = cs.vacancy_id AND ss.state = 'approved' AND si.slot = cs.slot
                           ORDER BY ss.version DESC LIMIT 1) i ON true
        WHERE cs.candidate_id = ANY(%s) AND cs.outcome IS NULL AND cs.cancelled_at IS NULL
        ORDER BY cs.entered_at, cs.id""", ([r["candidate_id"] for r in stalled],))
    for r in stalled:   # «Закрыть» на «Сегодня» отмечает отказ на открытом этапе: нужны вакансия и slot
        r["stages"] = [{k: o[k] for k in ("vacancy_id", "vacancy_title", "slot", "report_row", "stage")}
                       for o in open_stages if o["candidate_id"] == r["candidate_id"]]
    day0 = rows(conn, "SELECT date_trunc('day', %s AT TIME ZONE %s) AS d", (now, TZ))[0]["d"]
    meetings = rows(conn, """
        SELECT i.id AS interview_id, i.candidate_id, c.person_id, i.kind, i.scheduled_at, v.title AS vacancy_title
        FROM interview i JOIN candidate c ON c.id = i.candidate_id LEFT JOIN vacancy v ON v.id = i.vacancy_id
        WHERE i.scheduled_at >= (%s::timestamp AT TIME ZONE %s) AND i.scheduled_at < (%s::timestamp AT TIME ZONE %s)
          AND i.result IS NULL
        ORDER BY i.scheduled_at""", (day0, TZ, day0 + timedelta(days=2), TZ))
    _signal_focus(signals)
    people = cards(conn, [r["person_id"] for r in signals + actions + stalled + meetings])
    for r in signals + actions + stalled + meetings:
        r.update(_card(people.get(r["person_id"])))
    return {"signals": signals, "actions": actions, "stalled": stalled, "meetings": meetings}


_MANAGER_VACANCIES = """
    SELECT v.id, v.title, v.headcount, v.target_date, rp.code AS role_code, u.full_name AS recruiter,
           (SELECT count(*) FROM match m JOIN role_profile x ON x.id = m.role_profile_id
            WHERE x.code = rp.code AND x.id IN (CURRENT) AND m.score >= %s) AS matching
    FROM vacancy v JOIN role_profile rp ON rp.id = v.role_profile_id
    LEFT JOIN app_user u ON u.id = v.recruiter_id
    WHERE v.state = 'open' AND v.id = ANY(%s) ORDER BY v.opened_at DESC"""


def manager_today(conn: psycopg.Connection, sc, now: datetime) -> dict:
    """manager-cabinet S6: новые и изменившиеся люди по должностям поддерева, открытые вакансии поддерева
    со счётом подходящих, его передачи. Без действий, зависших и встреч отдела персонала."""
    limit = int(setting(conn, "daily_cards_limit", 12))
    signals = rows(conn, """
        SELECT a.id AS alert_id, a.person_id, a.reason::text AS reason, a.headline, a.created_at,
               rp.id AS role_profile_id, rp.title AS role_title, m.score
        FROM alert a
        JOIN role_profile rp ON rp.id = a.role_profile_id
        LEFT JOIN match m ON m.person_id = a.person_id AND m.role_profile_id = a.role_profile_id
        WHERE a.state = 'new' AND rp.code = ANY(%s) AND rp.code <> ALL(%s)   -- hh-integration S9
        ORDER BY m.score DESC NULLS LAST, a.created_at DESC
        LIMIT %s""", (list(sc.codes), sorted(_paused_codes(conn)), limit))
    floor = int(setting(conn, "watch_threshold", 60))
    vacancies = rows(conn, _MANAGER_VACANCIES.replace("(CURRENT)", f"({CURRENT})"), (floor, list(sc.vacancies)))
    _signal_focus(signals)
    people = cards(conn, [r["person_id"] for r in signals])
    for r in signals:
        r.update(_card(people.get(r["person_id"])))
    return {"signals": signals, "vacancies": vacancies, "handoffs": []}


def for_manager(d: dict, sc) -> dict:
    """Досье руководителю (M2): только баллы его должностей, без ссылок на резюме площадки, следов в сети,
    решений отдела персонала и версий резюме; в свободном тексте («О себе», описания мест работы) телефоны,
    почта и ссылки скрыты — через них выходят на человека в обход отдела персонала."""
    from .learning import strip_contacts
    d["matches"] = [m for m in d["matches"] if sc.code_ok(m["role_code"])]
    if d.get("focus") and not sc.code_ok(d["focus"]["role_code"]):
        d["focus"] = None
    for o in d["observations"]:
        o.pop("url", None)
        if o.get("about"):
            o["about"] = strip_contacts(o["about"])
        for e in o.get("experience") or []:
            if e.get("description"):
                e["description"] = strip_contacts(e["description"])
    for k in ("social", "decisions", "versions"):
        d.pop(k, None)
    return d


# ------------------------------------------------------------------ досье

def _experience(raw: dict) -> list[dict]:
    """Места работы из ответа площадки — только поля резюме, без контактов (белый список)."""
    out = []
    for e in raw.get("experience") or []:
        if isinstance(e, dict):
            out.append({"company": e.get("company") or (e.get("employer") or {}).get("name"),
                        "position": e.get("position"), "start": e.get("start"), "end": e.get("end"),
                        "description": e.get("description")})
    return out


_MATCHES = """
    SELECT m.role_profile_id, rp.title AS role_title, rp.code AS role_code, m.profile_version, m.score,
           m.features, m.explanation, m.model, m.scored_at
    FROM match m JOIN role_profile rp ON rp.id = m.role_profile_id
    WHERE m.person_id = %s AND rp.id IN (CURRENT)"""


def _focus(conn: psycopg.Connection, person_id: int, role_profile_id: int) -> dict | None:
    """hh-integration S10: должность из адреса — по действующей версии её кода, даже не засчитанная."""
    rp = one(conn, """SELECT x.id, x.title, x.code FROM role_profile r
                      JOIN role_profile x ON x.code = r.code AND x.id IN (CURRENT) WHERE r.id = %s""".replace(
        "(CURRENT)", f"({CURRENT})"), (role_profile_id,))
    if not rp:
        return None
    m = one(conn, _MATCHES.replace("(CURRENT)", f"({CURRENT})") + " AND rp.id = %s", (person_id, rp["id"]))
    m = m or {"role_profile_id": rp["id"], "role_title": rp["title"], "role_code": rp["code"], "profile_version": None,
              "score": None, "features": {}, "explanation": None, "model": None, "scored_at": None}
    m["counted"] = m["score"] is not None and "_no_core" not in m["features"]
    return m


def dossier(conn: psycopg.Connection, person_id: int, full: bool = True,
            role_profile_id: int | None = None) -> dict | None:
    """S6: карточка, баллы с разбором, резюме по источникам; full — ещё версии, следы в сети, решения.
    hh-integration S10: баллы — только действующих версий профилей и засчитанные; role_profile_id — должность,
    откуда открыли (focus, counted=false у не засчитанной)."""
    card = cards(conn, [person_id]).get(person_id)
    if not card:
        return None
    matches = rows(conn, _MATCHES.replace("(CURRENT)", f"({CURRENT})")
                   + " AND NOT m.features ? '_no_core' ORDER BY m.score DESC", (person_id,))
    obs = rows(conn, """
        SELECT o.id, s.code AS source, s.title AS source_title, o.url, o.title, o.city, o.employer_current,
               o.employers, o.skills, o.exp_years, o.avg_tenure_months, o.salary_expect, o.relocation_ready,
               o.open_for_search, o.updated_at_src, o.first_seen, o.last_seen, o.is_gone,
               o.raw->'education' AS education_raw, o.raw->>'skills' AS about, o.raw
        FROM observation o JOIN source s ON s.id = o.source_id
        WHERE o.person_id = %s ORDER BY o.last_seen DESC""", (person_id,))
    for o in obs:
        raw = o.pop("raw") or {}
        o["experience"] = _experience(raw)
        edu = o.pop("education_raw")
        o["education"] = ((edu.get("level") or {}).get("name") if isinstance(edu, dict) else None)
    events = rows(conn, """SELECT kind::text AS kind, detail, happened_at FROM obs_event
                           WHERE person_id = %s ORDER BY happened_at DESC LIMIT 100""", (person_id,))
    cand = None
    if card["candidate_id"]:
        cand = rows(conn, """
            SELECT c.id, c.status::text AS status, c.created_at, c.last_contact_at,
                   EXISTS (SELECT 1 FROM contact k WHERE k.candidate_id = c.id) AS contact_opened
            FROM candidate c WHERE c.id = %s""", (card["candidate_id"],))[0]
    out = {"person": card, "matches": matches, "observations": obs, "events": events, "candidate": cand,
           "focus": _focus(conn, person_id, role_profile_id) if role_profile_id else None}
    if full:
        out["versions"] = rows(conn, """
            SELECT v.observation_id, v.captured_at, v.diff FROM obs_version v
            JOIN observation o ON o.id = v.observation_id
            WHERE o.person_id = %s ORDER BY v.captured_at DESC LIMIT 50""", (person_id,))
        out["social"] = rows(conn, """
            SELECT id, kind::text AS kind, url, handle, confidence::text AS confidence, matched_by, summary,
                   topics, last_activity, confirmed_at
            FROM social_profile WHERE person_id = %s ORDER BY confidence, id""", (person_id,))
        out["decisions"] = rows(conn, """
            SELECT d.kind, d.comment, d.created_at, u.full_name AS author, d.role_profile_id
            FROM decision_log d JOIN app_user u ON u.id = d.author_id
            WHERE d.person_id = %s ORDER BY d.created_at DESC""", (person_id,))
    return out


# ------------------------------------------------------------------ база

# действующие версии профилей — как pipeline.current_profiles: оценки прежних версий остаются историей
CURRENT = """SELECT DISTINCT ON (x.code) x.id FROM role_profile x
             WHERE x.is_active AND x.approved_by IS NOT NULL AND x.approved_at IS NOT NULL
             ORDER BY x.code, x.approved_at DESC, x.id DESC"""

SORTS = {"name": "name", "city": "city", "role": "role_title", "dept": "dept", "score": "score", "where": "where_",
         "source": "sources", "socn": "socn", "upd": "updated",
         "my": "my_score"}

_BASE = """
WITH best AS (
    SELECT DISTINCT ON (m.person_id) m.person_id, m.score, rp.id AS role_profile_id, rp.code AS role_code,
           rp.title AS role_title,
           d.code AS dept_code, d.title AS dept
    FROM match m JOIN role_profile rp ON rp.id = m.role_profile_id JOIN department d ON d.id = rp.department_id
    WHERE (%(code)s::text IS NULL OR rp.code = %(code)s) AND rp.id IN (CURRENT)
      AND (%(codes)s::text[] IS NULL OR rp.code = ANY(%(codes)s))
      AND (%(code)s::text IS NOT NULL OR rp.code <> ALL(%(paused)s))      -- S9: без fit — не на паузе
    ORDER BY m.person_id, m.score DESC
), people AS (
    SELECT p.id AS person_id, p.label, p.city, p.last_event_at AS updated, p.candidate_id,
           coalesce(c.fio, (SELECT nullif(btrim(concat_ws(' ', o.raw->>'last_name', o.raw->>'first_name')), '')
                            FROM observation o WHERE o.person_id = p.id ORDER BY o.last_seen DESC LIMIT 1)) AS name,
           CASE WHEN p.candidate_id IS NOT NULL THEN 'candidate' ELSE p.watch::text END AS where_,
           (SELECT coalesce(array_agg(DISTINCT s.code ORDER BY s.code), '{{}}') FROM observation o
            JOIN source s ON s.id = o.source_id WHERE o.person_id = p.id) AS sources,
           (SELECT count(*) FROM social_profile sp WHERE sp.person_id = p.id AND sp.confidence <> 'rejected') AS socn,
           EXISTS (SELECT 1 FROM ops.person_photo ph JOIN observation o ON o.id = ph.observation_id
                   WHERE o.person_id = p.id AND ph.state = 'ok') AS photo,
           b.score, b.role_profile_id, b.role_code, b.role_title, b.dept_code, b.dept,
           (SELECT um.score FROM ops.user_match um WHERE um.user_id = %(me)s AND um.person_id = p.id
              AND um.role_profile_id = b.role_profile_id) AS my_score
    FROM person p LEFT JOIN candidate c ON c.id = p.candidate_id
    {join} best b ON b.person_id = p.id
    WHERE (%(code)s::text IS NULL OR (p.watch <> 'dropped' AND NOT EXISTS (
            SELECT 1 FROM decision_log dl JOIN role_profile x ON x.id = dl.role_profile_id
            WHERE dl.person_id = p.id AND dl.kind = 'reject' AND x.code = %(code)s)))
      -- hh-integration S9: без fit не показываем людей по должностям на паузе — прошедших порог только по ним;
      -- кандидаты остаются
      AND (%(code)s::text IS NOT NULL OR p.candidate_id IS NOT NULL OR cardinality(%(paused)s::text[]) = 0
           OR NOT EXISTS (SELECT 1 FROM match m JOIN role_profile x ON x.id = m.role_profile_id
                          WHERE m.person_id = p.id AND x.id IN (CURRENT) AND x.code = ANY(%(paused)s)
                            AND m.score >= %(floor)s)
           OR EXISTS (SELECT 1 FROM match m JOIN role_profile x ON x.id = m.role_profile_id
                      WHERE m.person_id = p.id AND x.id IN (CURRENT) AND x.code <> ALL(%(paused)s)
                        AND m.score >= %(floor)s))
)
SELECT *, count(*) OVER () AS total FROM people
WHERE (%(dept)s::text IS NULL OR dept_code = %(dept)s OR dept = %(dept)s)
  AND (%(city)s::text IS NULL OR city ILIKE %(city)s)
  AND (%(role)s::text IS NULL OR role_code = %(role)s OR role_title = %(role)s)
  AND (%(score_min)s::int IS NULL OR score >= %(score_min)s)
  AND (%(where)s::text IS NULL OR where_ = %(where)s)
  AND (%(source)s::text IS NULL OR %(source)s = ANY(sources))
ORDER BY {order} {dir} NULLS LAST, person_id
LIMIT %(limit)s OFFSET %(offset)s"""


class BadQuery(ValueError):
    """Запрос поиска по фамилии не годится: текст — для экрана."""


QUERY_MAX = 300   # знаков в запросе поиска по фамилии, как у поиска по смыслу

# hh-integration S11: ФИО — только уже хранимое: кандидат (без обезличенных) и имя в ответе площадки.
# Предфильтр — самое длинное слово через те же функции, что индексы 014 (иначе индекс не подойдёт), все слова —
# ILIKE в одной строке ФИО, порядок слов любой.
BY_NAME_SQL = """
WITH hit AS (
    SELECT c.person_id FROM candidate c
    WHERE c.anonymized_at IS NULL
      AND ops.fio_norm(c.fio) ILIKE %(key)s AND ops.fio_norm(c.fio) ILIKE ALL(%(words)s)
    UNION
    SELECT o.person_id FROM observation o
    WHERE o.raw ? 'last_name'
      AND ops.hh_raw_fio(o.raw) ILIKE %(key)s AND ops.hh_raw_fio(o.raw) ILIKE ALL(%(words)s)
)
SELECT p.id AS person_id, p.candidate_id,
       CASE WHEN p.candidate_id IS NOT NULL THEN 'candidate' ELSE p.watch::text END AS where_,
       coalesce(c.fio, (SELECT nullif(btrim(concat_ws(' ', o.raw->>'last_name', o.raw->>'first_name')), '')
                        FROM observation o WHERE o.person_id = p.id ORDER BY o.last_seen DESC LIMIT 1)) AS name,
       (SELECT o.title FROM observation o WHERE o.person_id = p.id ORDER BY o.last_seen DESC LIMIT 1) AS title,
       count(*) OVER () AS total
FROM hit JOIN person p ON p.id = hit.person_id LEFT JOIN candidate c ON c.id = p.candidate_id
WHERE c.anonymized_at IS NULL           -- обезличенного не находим и по имени в резюме
ORDER BY p.candidate_id IS NULL, name, p.id
LIMIT %(limit)s"""

_STAGES = """
SELECT DISTINCT ON (cs.candidate_id, cs.vacancy_id) cs.candidate_id, cs.vacancy_id, v.title,
       coalesce(i.label, s.title) AS stage, cs.outcome::text AS outcome, cv.origin
FROM ops.candidate_stage cs JOIN vacancy v ON v.id = cs.vacancy_id JOIN ops.stage s ON s.id = cs.stage_id
LEFT JOIN ops.candidate_vacancy cv ON cv.candidate_id = cs.candidate_id AND cv.vacancy_id = cs.vacancy_id
LEFT JOIN LATERAL (SELECT si.label FROM ops.stage_set_item si JOIN ops.stage_set ss ON ss.id = si.set_id
                   WHERE ss.vacancy_id = cs.vacancy_id AND ss.state = 'approved' AND si.slot = cs.slot
                   ORDER BY ss.version DESC LIMIT 1) i ON true
WHERE cs.candidate_id = ANY(%s) AND cs.cancelled_at IS NULL
ORDER BY cs.candidate_id, cs.vacancy_id, cs.entered_at DESC, cs.id DESC"""


def _like(word: str) -> str:
    return "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def by_name_params(conn: psycopg.Connection, q: str | None) -> dict:
    """Слова запроса с ё = е; короче fio_search_min_len или длиннее QUERY_MAX — BadQuery."""
    q = q or ""
    words = q.translate(str.maketrans("Ёё", "Ее")).split()
    least = int(setting(conn, "fio_search_min_len", 2))
    if len(" ".join(words)) < least:
        raise BadQuery(f"Введите не меньше {least} букв фамилии")
    if len(q) > QUERY_MAX:
        raise BadQuery(f"Запрос длиннее {QUERY_MAX} знаков — сократите его")
    return {"key": _like(max(words, key=len)), "words": [_like(w) for w in words],
            "limit": int(setting(conn, "base_page_size", 50))}


def by_name(conn: psycopg.Connection, q: str | None) -> dict:
    """hh-integration S11: «База» по фамилии (и имени). Где сейчас — where и этапы кандидата по вакансиям
    (origin hh_response — «отклик hh»). Без контактов, как карточка."""
    found = rows(conn, BY_NAME_SQL, by_name_params(conn, q))
    total = found[0]["total"] if found else 0
    info = cards(conn, [r["person_id"] for r in found])
    funnel: dict[int, list] = {}
    cids = [r["candidate_id"] for r in found if r["candidate_id"]]
    for s in rows(conn, _STAGES, (cids,)) if cids else []:
        funnel.setdefault(s.pop("candidate_id"), []).append(s)
    items = []
    for r in found:
        card = _card(info.get(r["person_id"]))
        items.append({"person_id": r["person_id"], **card, "title": r["title"],
                      "where": r["where_"], "stages": funnel.get(r["candidate_id"], [])})
    return {"items": items, "total": total}


def base(conn: psycopg.Connection, *, dept=None, city=None, role=None, score_min=None, where=None, source=None,
         sort="score", direction="desc", page=0, role_code=None, codes=None, me=None, q=None, by=None) -> dict:
    """S19, S22: таблица людей. Сортировка — только по колонкам из SORTS (имя колонки в SQL не из запроса).
    role_code — подходящие к вакансии: только оценки по этому профилю, без «не наш» по нему и без dropped.
    by='name' — поиск по фамилии (hh-integration S11), остальные фильтры не участвуют."""
    if by == "name":
        return by_name(conn, q)
    if sort not in SORTS or direction not in ("asc", "desc"):
        raise ValueError("сортировка")
    size = int(setting(conn, "base_page_size", 50))
    # codes — должности руководителя (manager-cabinet): только люди с баллом по ним
    sql = _BASE.replace("(CURRENT)", f"({CURRENT})").format(join="JOIN" if role_code or codes is not None
                                                             else "LEFT JOIN",
                                                             order=SORTS[sort], dir=direction)
    stopped = _paused(conn)
    items = rows(conn, sql, {"code": role_code, "codes": list(codes) if codes is not None else None,
                             "me": me, "dept": dept, "city": city, "role": role, "score_min": score_min,
                             "where": where, "source": source, "limit": size, "offset": max(page, 0) * size,
                             "paused": sorted(stopped), "floor": int(setting(conn, "watch_threshold", 60))})
    total = items[0]["total"] if items else 0
    for r in items:
        r.pop("total")
        r["where"] = r.pop("where_")
        r["sources"] = list(r["sources"] or [])
    out = {"items": items, "total": total, "page": page, "page_size": size}
    if role_code and role_code in stopped:
        out["paused"] = stopped[role_code]      # S9: «Поиск по должности остановлен при закрытии «…» ДД.ММ»
    return out


def schema(conn: psycopg.Connection) -> dict:
    """S34: последний прогон каждой фоновой задачи и объём базы — живые цифры для экрана «Схема»."""
    jobs = rows(conn, """SELECT DISTINCT ON (job) job, started_at, finished_at, ok, stats, error
                         FROM ops.job_run ORDER BY job, started_at DESC, id DESC""")
    counts = rows(conn, """SELECT (SELECT count(*) FROM observation) AS observations,
                                  (SELECT count(*) FROM person) AS persons,
                                  (SELECT count(*) FROM candidate) AS candidates,
                                  (SELECT count(*) FROM role_profile WHERE is_active AND approved_at IS NOT NULL)
                                      AS profiles,
                                  (SELECT count(*) FROM alert WHERE state = 'new') AS signals""")[0]
    return {"jobs": jobs, "counts": counts}
