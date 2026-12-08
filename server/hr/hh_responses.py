"""Отклики hh (hh-integration S1–S2): связь вакансии портала с вакансией компании на hh и приём откликов.

Одна вакансия hh — не больше одной вакансии портала, у вакансии портала — одна действующая связь (EXCLUDE в
014_hh_integration.sql). Отвязка не удаляет строку: отклики остаются. Связь и отвязка — в audit_log (`edit`).
Закрытая или отменённая вакансия портала связь держит («Открыть заново» добирает отклики), но не мешает: новая
вакансия, связанная с той же вакансией hh, забирает связь себе (ревью M2).
Связь и приём отклика к hh не ходят: список активных вакансий и отклики передаёт вызывающий (hh.Api). К hh ходит только
задача collect_hh_responses (ниже) — GET через hh.Api и общий шлюз ops.rate_gate.

Откликнувшийся сразу кандидат (основание — сам прислал резюме) на «Отобранных резюме» связанной вакансии; контакт
открывает рекрутер кнопкой (contact_hh). ФИО и контакты остаются в observation.raw и candidate.fio, в журнал не пишутся.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import psycopg

from . import funnel, hh, load_check, pipeline, quota, stages
from .clock import SYSTEM, Clock
from .config import get_config
from .db import ConnFactory, j, one, rows, run, setting, val
from .http import PageBudget, RateLimiter, client
from .jobs import JobError, JobStats
from .normalize import _dt, normalize

HH_ID = re.compile(r"^[0-9]{1,20}$")
log = logging.getLogger(__name__)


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
        SELECT l.hh_vacancy_id, v.id AS vacancy_id, v.title, v.state::text IN ('closed', 'cancelled') AS closed
        FROM ops.hh_vacancy_link l JOIN vacancy v ON v.id = l.vacancy_id
        WHERE l.unlinked_at IS NULL AND l.hh_vacancy_id = ANY(%s)""", ([i["hh_id"] for i in items],))}
    for i in items:
        r = linked.get(i["hh_id"])
        i["linked_vacancy"] = None if not r else (
            {"vacancy_id": r["vacancy_id"], "title": r["title"]} if visible(r["vacancy_id"])
            else {"vacancy_id": None, "title": None})
        if r and r["closed"]:
            i["linked_vacancy"]["closed"] = True     # связь закрытой перейдёт к той, что свяжут (M2)
    return items


def _audit(conn, user_id: int, vacancy_id: int, detail: dict, now: datetime) -> None:
    run(conn, """INSERT INTO audit_log (user_id, action, object_type, object_id, detail, at)
                 VALUES (%s, 'edit', 'vacancy', %s, %s, %s)""", (user_id, vacancy_id, j(detail), now))


def check_link(conn: psycopg.Connection, vacancy_id: int, hh_vacancy_id: str, visible) -> dict | None:
    """Проверки связи без запроса к hh: вакансия есть и видна, не закрыта, вакансия hh не занята другой открытой.
    Занята закрытой или отменённой — её связь {id, vacancy_id}, которую link() снимет."""
    v = one(conn, "SELECT id, state::text AS state FROM vacancy WHERE id = %s FOR UPDATE", (vacancy_id,))
    if not v or not visible(vacancy_id):
        raise NotFound
    if v["state"] in ("closed", "cancelled"):
        raise Refused(409, "vacancy_closed", "Вакансия закрыта — откройте её заново, чтобы связать с hh")
    other = one(conn, """SELECT v.id, v.title, v.state::text AS state, l.id AS link_id
                         FROM ops.hh_vacancy_link l JOIN vacancy v ON v.id = l.vacancy_id
                         WHERE l.hh_vacancy_id = %s AND l.unlinked_at IS NULL AND l.vacancy_id <> %s""",
                (hh_vacancy_id, vacancy_id))
    if other and other["state"] in ("closed", "cancelled"):
        return {"id": other["link_id"], "vacancy_id": other["id"]}
    if other:
        seen = visible(other["id"])
        raise Refused(409, "hh_linked_elsewhere",
                      f"Эта вакансия hh уже связана с «{other['title']}»" if seen
                      else "Эта вакансия hh уже связана с другой вакансией портала",
                      vacancy_id=other["id"] if seen else None, title=other["title"] if seen else None)


def link(conn: psycopg.Connection, vacancy_id: int, hh_vacancy_id: str, active: list[dict], user_id: int,
         now: datetime, visible) -> dict:
    """S1: связать вакансию портала с активной вакансией hh; прежняя связь этой вакансии снимается, как и связь
    закрытой или отменённой вакансии с той же вакансией hh (M2)."""
    taken = check_link(conn, vacancy_id, hh_vacancy_id, visible)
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
    if taken:
        run(conn, "UPDATE ops.hh_vacancy_link SET unlinked_at = %s WHERE id = %s AND unlinked_at IS NULL",
            (now, taken["id"]))
        _audit(conn, user_id, taken["vacancy_id"], {"hh_unlink": hh_vacancy_id, "to_vacancy_id": vacancy_id}, now)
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


def attach_full(conn: psycopg.Connection, negotiation_id: str, full: dict, now: datetime) -> str:
    """Полное резюме к уже принятому отклику (скачано позже, в пределах hh_response_resume_per_day): full | known."""
    with conn.transaction():
        return _known(conn, negotiation_id, full, now)


# ------------------------------------------------------------------ задача collect_hh_responses (S2, S4)

JOB = "collect_hh_responses"
FULL_KEY = "hh_response_resume"   # свой суточный счёт в ops.daily_quota, не общий с поиском (hh_full_resume)
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
SLACK = timedelta(minutes=1)      # таймер тикает раз в 15 минут с разбросом в секунды: 30 минут — это 29 с лишним
ARCHIVED = "на hh в архиве"
MSK = ZoneInfo("Europe/Moscow")
_limiter = RateLimiter()


def _open_links(conn: psycopg.Connection) -> list[dict]:
    """Действующие связи открытых вакансий: закрытая и на паузе не опрашиваются, курсор их ждёт."""
    return rows(conn, """SELECT l.* FROM ops.hh_vacancy_link l JOIN vacancy v ON v.id = l.vacancy_id
                         WHERE l.unlinked_at IS NULL AND v.state = 'open' ORDER BY l.id""")


def _link_due(link: dict, now: datetime, every_min: float) -> bool:
    return link["polled_at"] is None or link["polled_at"] <= now - timedelta(minutes=every_min) + SLACK


def due(conn_factory: ConnFactory, now: datetime) -> str | None:
    """None — пора опрашивать. Иначе причина, по которой такт таймера пропущен без запросов к hh и без записи в
    журнал задач: не тот день или час (Москва) или опрос всех связанных вакансий был меньше hh_responses_every_min
    назад. Без связанных вакансий прогон идёт (без запросов): журнал показывает, что таймер жив."""
    local = now.astimezone(MSK)
    with conn_factory() as conn:
        days = setting(conn, "hh_responses_days", list(DAYS[:5]))
        start, end = setting(conn, "hh_responses_hours", ["08:00", "20:00"])
        every = float(setting(conn, "hh_responses_every_min", 30))
        if DAYS[local.weekday()] not in days:
            return "сегодня отклики hh не опрашиваются (настройка hh_responses_days)"
        if not start <= f"{local:%H:%M}" < end:
            return f"вне часов опроса откликов hh: {start}–{end} по Москве"
        links = _open_links(conn)
    if links and not any(_link_due(lk, now, every) for lk in links):
        return f"отклики hh опрашиваются не чаще раза в {every:g} мин"
    return None


def _kind(collection: dict, item: dict) -> str:
    """Приглашение — коллекция или состояние invitation; всё остальное — отклик. Только пометка: в воронку идут оба."""
    return "invitation" if "invitation" in (collection.get("id"), (item.get("state") or {}).get("id")) else "response"


def _mark(conn_factory: ConnFactory, link: dict, now: datetime, error: str | None = None,
          cursor: datetime | None = None, seen: int | None = None, full: bool = False) -> None:
    with conn_factory() as conn:
        if full:
            run(conn, """UPDATE ops.hh_vacancy_link SET polled_at = %s, poll_error = NULL, cursor_at = %s,
                             seen_count = %s WHERE id = %s""", (now, cursor, seen, link["id"]))
        else:
            run(conn, "UPDATE ops.hh_vacancy_link SET polled_at = %s, poll_error = %s WHERE id = %s",
                (now, error, link["id"]))


def _walk(conn_factory: ConnFactory, api: hh.Api, link: dict, now: datetime, pages_left: int, counts: dict,
          stats: JobStats, overlap: timedelta = timedelta(0)) -> tuple[str, datetime]:
    """Все коллекции откликов вакансии, новые первыми, до страницы старше границы. Итог: done — пройдено целиком,
    limit — предел страниц, failed — не принят отклик; и самый новый принятый отклик. Граница — курсор минус
    перекрытие (отклик бывает виден в выдаче позже более нового; уже принятые гасит ключ отклика), но не раньше
    linked_at: отклики до связи не берутся. Ошибка приёма одного отклика — он пропущен (в журнал — id отклика и тип
    ошибки, без ФИО), обход идёт дальше, но проход не целый: курсор стоит, следующий опрос попробует снова."""
    cursor = link["cursor_at"] or link["linked_at"]
    floor = max(cursor - overlap, link["linked_at"])
    newest = cursor
    failed = False
    for col in api.negotiations(link["hh_vacancy_id"]).get("collections") or []:
        page = 0
        while col.get("url"):
            if pages_left <= 0:
                return "limit", newest
            d = api.collection(col["url"], page)
            pages_left -= 1
            older = False
            for it in d.get("items") or []:
                created = _dt(it.get("created_at"))
                if created is not None and created < floor:
                    older = True
                    continue
                try:
                    with conn_factory() as conn:
                        counts[accept(conn, link, it, _kind(col, it), now)] += 1
                except stages.Conflict:
                    raise
                except Exception as e:  # noqa: BLE001 — один отклик не останавливает опрос остальных
                    log.warning("отклик hh %s не принят: %s", it.get("id"), type(e).__name__)
                    stats.errors += 1
                    stats.note = "часть откликов hh не принята — причина в журнале сервера, повтор следующим опросом"
                    failed = True
                    continue
                stats.seen += 1
                newest = max(newest, created or newest)
            page += 1
            if older or page >= int(d.get("pages") or 1):
                break
    return ("failed" if failed else "done"), newest


def _poll(conn_factory: ConnFactory, api: hh.Api, link: dict, active: dict, max_pages: int, now: datetime,
          counts: dict, stats: JobStats, overlap: timedelta = timedelta(0)) -> None:
    """Одна связанная вакансия: глубже списка вакансий — только при смене counters.invitations_and_responses.
    Курсор и seen_count сдвигаются только после полного прохода; прерванный добирает следующий опрос."""
    hv = active.get(link["hh_vacancy_id"])
    if hv is None:
        stats.skipped += 1
        return _mark(conn_factory, link, now, ARCHIVED)
    counter = (hv.get("counters") or {}).get("invitations_and_responses")
    if counter is not None and counter == link["seen_count"]:
        return _mark(conn_factory, link, now)
    try:
        walked, newest = _walk(conn_factory, api, link, now, max_pages, counts, stats, overlap)
    except httpx.HTTPStatusError as e:   # 5xx — после повторов hh.Api; 404 — вакансию на hh убрали в архив
        stats.skipped += 1
        return _mark(conn_factory, link, now, ARCHIVED if e.response.status_code == 404
                     else hh.REFUSALS["hh_unavailable"])
    except (httpx.TransportError, hh.ForeignUrl):
        stats.skipped += 1
        return _mark(conn_factory, link, now, hh.REFUSALS["hh_unavailable"])
    except stages.Conflict:   # вакансию закрыли или поставили на паузу во время опроса
        return _mark(conn_factory, link, now)
    if walked == "limit":
        stats.note = f"предел {max_pages} страниц откликов вакансии за опрос — остальное следующим опросом"
    if walked != "done":
        return _mark(conn_factory, link, now)
    _mark(conn_factory, link, now, cursor=newest, seen=counter, full=True)


def _fill_full(conn_factory: ConnFactory, api: hh.Api, link_ids: list[int], cap: int, now: datetime, counts: dict,
               stats: JobStats) -> None:
    """Полные резюме принятых откликов по resume.url (topic_id — id отклика), свежие первыми, до
    hh_response_resume_per_day в сутки. Не скачанное — в воронке с коротким, полное — следующим прогоном.
    Резюме скрыто или удалено (404, 410, 403 без причины прогона) или ссылка не на hh — отклик помечается
    «резюме недоступно» (full_unavailable_at) и больше не запрашивается. Вход, капча, 429 — отказ прогона."""
    with conn_factory() as conn:
        todo = rows(conn, """
            SELECT r.negotiation_id, o.raw->>'url' AS url
            FROM ops.hh_response r
            JOIN observation o ON o.external_id = r.resume_id
                              AND o.source_id = (SELECT id FROM source WHERE code = 'hh')
            WHERE r.link_id = ANY(%s) AND r.full_at IS NULL AND r.full_unavailable_at IS NULL
              AND r.candidate_id IS NOT NULL
            ORDER BY r.hh_created_at DESC, r.negotiation_id""", (link_ids,))
    for t in todo:
        if not quota.take(conn_factory, FULL_KEY, cap, now=now):
            stats.note = (f"Предел полных резюме откликов hh на сегодня исчерпан: {cap} из {cap}. Отклики уже в "
                          "воронке, полные резюме — следующим прогоном.")
            return
        try:
            full = api.get_url(t["url"] or "", {"topic_id": t["negotiation_id"]})
        except hh.ViewLimitExceeded:
            stats.note = f"{hh.REFUSALS['view_limit']} — полные резюме откликов следующим прогоном"
            return
        except (hh.NoAccess, hh.ForeignUrl, httpx.HTTPStatusError) as e:
            if isinstance(e, httpx.HTTPStatusError) and e.response.status_code not in (404, 410):
                stats.errors += 1            # 5xx после повторов — следующим прогоном
                continue
            with conn_factory() as conn:     # резюме скрыто, удалено или ссылка чужая — больше не запрашиваем
                run(conn, "UPDATE ops.hh_response SET full_unavailable_at = %s WHERE negotiation_id = %s",
                    (now, t["negotiation_id"]))
            counts["unavailable"] += 1
            continue
        except httpx.TransportError:
            stats.errors += 1
            continue
        with conn_factory() as conn:
            counts[attach_full(conn, t["negotiation_id"], full, now)] += 1


def collect_hh_responses(conn_factory: ConnFactory, *, http: httpx.Client | None = None, clock: Clock | None = None,
                         limiter: RateLimiter | None = None, **_) -> JobStats:
    """Задача collect_hh_responses (таймер раз в 15 минут, когда пора — due): новые отклики и приглашения связанных
    открытых вакансий — на «Отобранные резюме» (accept), затем полные резюме в пределах суток. Отказ hh (вход,
    доступ к откликам, капча, 429, hh не отвечает) — прогон пропущен: причина — в журнале задачи и у связи вакансии,
    тревога отделу персонала не чаще load_alarm_repeat_hours. В журнал — только числа."""
    clock = clock or SYSTEM
    now = clock.now()
    stats = JobStats()
    counts = dict.fromkeys(("new", "repeated", "known", "no_resume", "full", "unavailable"), 0)
    with conn_factory() as conn:
        every = float(setting(conn, "hh_responses_every_min", 30))
        links = [lk for lk in _open_links(conn) if _link_due(lk, now, every)]
        max_pages = int(setting(conn, "hh_responses_max_pages", 100))
        cap = int(setting(conn, "hh_response_resume_per_day", 300))
        overlap = timedelta(minutes=float(setting(conn, "hh_responses_cursor_overlap_minutes", 120)))
        budget = PageBudget(int(setting(conn, "crawl_max_pages", 2000)), stats)
    stats.extra = {"vacancies": len(links), **counts}
    if not links:
        return stats
    api = hh.Api(conn_factory, http or client(get_config().hh_user_agent), clock, limiter or _limiter, budget)
    done: set[int] = set()
    try:
        active = {str(v.get("id")): v for v in api.vacancies()}
        for link in links:
            _poll(conn_factory, api, link, active, max_pages, now, counts, stats, overlap)
            done.add(link["id"])
        _fill_full(conn_factory, api, [lk["id"] for lk in links], cap, now, counts, stats)
    except hh.BudgetExhausted:
        pass   # PageBudget записал причину в stats.note; курсоры недошедших вакансий на месте
    except (JobError, httpx.HTTPError) as e:
        text = hh.REFUSALS[hh.refusal(e)]
        with conn_factory() as conn:
            run(conn, "UPDATE ops.hh_vacancy_link SET polled_at = %s, poll_error = %s WHERE id = ANY(%s)",
                (now, text, [lk["id"] for lk in links if lk["id"] not in done]))
            load_check.notify(conn, JOB, "alarm", text, now)
        raise (type(e) if isinstance(e, JobError) else JobError)(text) from e
    finally:
        stats.extra = {"vacancies": len(links), **counts}
        stats.new, stats.changed = counts["new"], counts["full"]
    return stats
