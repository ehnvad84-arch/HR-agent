"""T6 hh-integration: закладка «В портал» (S6, S7) — превью резюме hh без запроса к hh и без списания, «Добавить»:
«уже в воронке» до списания → единица общего предела полных резюме → /resumes/{id} → человек → кандидат →
«Отобранные резюме» с пометкой «добавлен с hh». Сеть не используется: всё на заглушке hh."""
from __future__ import annotations

import httpx
import psycopg
import pytest
from factories import hh_item, profile, source, user
from test_hh_client import FakeHH, hh_env, hh_error  # noqa: F401  (hh_env — autouse: ключи и токен hh на заглушке)

from hr import auth, db, pipeline, quota, vacancies
from hr.deps import get_hh_http
from hr.main import app
from hr.normalize import normalize

RID = "0123456789abcdef0123456789abcdef0123"
OTHER = "fedcba9876543210fedcba98"


def resume(rid=RID, owner="own-77", **kw) -> dict:
    """Полное резюме hh, как его отдаёт /resumes/{id}: с ФИО и контактом."""
    return hh_item(id=rid, owner={"id": owner}, first_name="Пётр", last_name="Иванов", middle_name="Сергеевич",
                   **kw)


class ResumeFake(FakeHH):
    """Заглушка hh с полными резюме по /resumes/{id}; неизвестное — 404 (удалено или скрыто)."""

    def __init__(self, resumes=None, **kw):
        super().__init__(**kw)
        self.resumes = resumes if resumes is not None else {RID: resume()}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if self.reply is None and p.startswith("/resumes/") and p.count("/") == 2:
            self.calls.append((req.method, p, dict(req.url.params)))
            rid = p.rsplit("/", 1)[1]
            return httpx.Response(200, json=self.resumes[rid]) if rid in self.resumes else httpx.Response(404)
        return super().__call__(req)

    def hh_requests(self) -> list:
        return [c for c in self.calls if c[1] != "/token"]


@pytest.fixture
def fake():
    f = ResumeFake()
    app.dependency_overrides[get_hh_http] = lambda: f.client()
    return f


@pytest.fixture
def s6(conn, clock):
    """Открытая вакансия должности и вторая открытая вакансия: ответственный — рекрутер rec."""
    prof = profile(conn)
    rec = user(conn, "rec", "recruiter")
    boss = user(conn, "boss", "hiring_manager")
    vid = vacancies.create(conn, prof["id"], "Схемотехник, отдел 1", rec, hiring_manager_id=boss)
    vid2 = vacancies.create(conn, prof["id"], "Схемотехник, отдел 2", rec, hiring_manager_id=boss)
    return {"prof": prof, "rec": rec, "boss": boss, "vid": vid, "vid2": vid2}


def known(conn, clock, rid=RID, **kw) -> int:
    """Резюме уже в базе: наблюдение и человек (как после сбора)."""
    raw = resume(rid, **kw)
    return pipeline.process(conn, source(conn), normalize("hh", raw), raw, clock.now(), force=True).person_id


def used(conn, clock) -> int:
    return quota.used(conn, quota.HH_FULL, now=clock.now())


def add(c, h, vid, rid=RID):
    return c.post(f"/api/hh/resume/{rid}/add", json={"vacancy_id": vid}, headers=h)


def audits(conn) -> list[dict]:
    return db.rows(conn, "SELECT user_id, object_type, object_id, detail FROM audit_log WHERE action = 'hh_add' "
                         "ORDER BY id")


# ------------------------------------------------------------------ превью (S6): без запроса к hh и без списания

def test_s06_preview_known_resume_without_hh_request(conn, api, clock, s6, fake):
    pid = known(conn, clock)
    c, _, _ = api("recruiter")
    r = c.get(f"/api/hh/resume/{RID}")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["known"] is True and d["in_funnel"] == [] and d["views_left"] == 300
    p = d["person"]
    assert p["person_id"] == pid and p["name"] == "Иванов Пётр" and p["title"] and "summary" in p
    assert "contact" not in p and "contacts" not in p and "url" not in p
    assert {v["id"]: v["title"] for v in d["open_vacancies"]} == {s6["vid"]: "Схемотехник, отдел 1",
                                                                  s6["vid2"]: "Схемотехник, отдел 2"}
    assert fake.hh_requests() == [] and used(conn, clock) == 0


def test_s06_preview_unknown_resume_shows_views_left(conn, conn_factory, api, clock, s6, fake):
    for _ in range(5):
        assert quota.take(conn_factory, quota.HH_FULL, 300, now=clock.now())
    c, _, _ = api("recruiter")
    d = c.get(f"/api/hh/resume/{RID}").json()
    assert d["known"] is False and d.get("person") is None and d["in_funnel"] == []
    assert d["views_left"] == 295
    assert fake.hh_requests() == [] and used(conn, clock) == 5


def test_s06_preview_shows_stage_where_person_is(conn, api, clock, s6, fake):
    c, h, _ = api("recruiter")
    assert add(c, h, s6["vid"]).status_code == 200
    d = c.get(f"/api/hh/resume/{RID}").json()
    assert d["known"] is True
    assert d["in_funnel"] == [{"vacancy_id": s6["vid"], "title": "Схемотехник, отдел 1",
                               "stage": "Отобранные резюме", "outcome": None}]
    assert d["views_left"] == 299


# ------------------------------------------------------------------ «Добавить» (S6)

def test_s06_add_downloads_once_and_puts_on_selected(conn, api, clock, s6, fake):
    c, h, uid = api("recruiter")
    r = add(c, h, s6["vid"])
    assert r.status_code == 200, r.text
    out = r.json()
    assert set(out) == {"person_id", "candidate_id", "slot"} and out["slot"] == 1
    assert fake.hh_requests() == [("GET", f"/resumes/{RID}", {})]
    assert used(conn, clock) == 1
    cand = db.one(conn, "SELECT person_id, fio, owner_id, status::text AS status FROM candidate WHERE id = %s",
                  (out["candidate_id"],))
    assert cand == {"person_id": out["person_id"], "fio": "Иванов Пётр", "owner_id": uid,
                    "status": "picked_by_agent"}
    assert db.one(conn, """SELECT added_by, origin FROM ops.candidate_vacancy
                           WHERE candidate_id = %s AND vacancy_id = %s""", (out["candidate_id"], s6["vid"])) == \
        {"added_by": uid, "origin": "hh_bookmark"}
    assert db.val(conn, """SELECT report_row FROM ops.candidate_stage WHERE candidate_id = %s AND vacancy_id = %s
                           AND cancelled_at IS NULL""", (out["candidate_id"], s6["vid"])) == "selected"
    assert db.val(conn, "SELECT basis::text FROM consent WHERE candidate_id = %s", (out["candidate_id"],)) == \
        "candidate_initiated"
    assert db.val(conn, "SELECT count(*) FROM contact") == 0           # контакт — только кнопкой «Открыть контакт»
    assert db.val(conn, "SELECT raw->>'last_name' FROM observation WHERE external_id = %s", (RID,)) == "Иванов"
    assert audits(conn) == [{"user_id": uid, "object_type": "person", "object_id": out["person_id"],
                             "detail": {"resume_id": RID, "vacancy_id": s6["vid"], "charged": True,
                                        "result": "added"}}]


def test_s06_add_known_candidate_to_second_vacancy_keeps_status(conn, api, clock, s6, fake):
    c, h, _ = api("recruiter")
    first = add(c, h, s6["vid"]).json()
    db.run(conn, "UPDATE candidate SET status = 'phone_interview' WHERE id = %s", (first["candidate_id"],))
    r = add(c, h, s6["vid2"])
    assert r.status_code == 200, r.text
    assert r.json() == {"person_id": first["person_id"], "candidate_id": first["candidate_id"], "slot": 1}
    assert db.val(conn, "SELECT count(*) FROM candidate") == 1
    assert db.val(conn, "SELECT status::text FROM candidate WHERE id = %s", (first["candidate_id"],)) == \
        "phone_interview"
    assert used(conn, clock) == 2


def test_s06_already_in_funnel_409_without_charge(conn, api, clock, s6, fake):
    c, h, uid = api("recruiter")
    assert add(c, h, s6["vid"]).status_code == 200
    r = add(c, h, s6["vid"])
    assert r.status_code == 409 and r.json()["error"] == "already_in_funnel"
    assert r.json()["message"]
    assert len(fake.hh_requests()) == 1 and used(conn, clock) == 1
    assert audits(conn)[-1]["detail"] == {"resume_id": RID, "vacancy_id": s6["vid"], "charged": False,
                                          "result": "already_in_funnel"}


def test_s06_closed_vacancy_409_without_charge(conn, api, clock, s6, fake):
    c, h, _ = api("recruiter")
    assert c.post(f"/api/vacancy/{s6['vid']}/close", json={"comment": "закрыта", "keep_sourcing": True},
                  headers=h).status_code == 200
    r = add(c, h, s6["vid"])
    assert r.status_code == 409 and r.json()["error"] == "vacancy_not_open"
    assert fake.hh_requests() == [] and used(conn, clock) == 0
    assert {v["id"] for v in c.get(f"/api/hh/resume/{RID}").json()["open_vacancies"]} == {s6["vid2"]}


def test_s06_unknown_vacancy_404(conn, api, clock, s6, fake):
    c, h, _ = api("recruiter")
    assert add(c, h, 999999).status_code == 404
    assert fake.hh_requests() == [] and used(conn, clock) == 0


# ------------------------------------------------------------------ отказы (S7)

def test_s07_portal_view_limit_429_without_hh_request(conn, api, clock, s6, fake):
    db.run(conn, "INSERT INTO ops.daily_quota (day, key, used) VALUES (%s, %s, 300)",
           (quota.day_of(clock.now()), quota.HH_FULL))
    c, h, uid = api("recruiter")
    assert c.get(f"/api/hh/resume/{RID}").json()["views_left"] == 0
    r = add(c, h, s6["vid"])
    assert r.status_code == 429 and r.json()["error"] == "view_limit"
    assert "исчерпан" in r.json()["message"] and "300 из 300" in r.json()["message"]
    assert fake.hh_requests() == [] and db.val(conn, "SELECT count(*) FROM candidate") == 0
    assert audits(conn)[-1]["detail"]["charged"] is False


def test_s07_hh_view_limit_429(conn, api, clock, s6):
    f = ResumeFake(reply=hh_error(403, "view_limit_exceeded"))
    app.dependency_overrides[get_hh_http] = lambda: f.client()
    c, h, _ = api("recruiter")
    r = add(c, h, s6["vid"])
    assert r.status_code == 429 and r.json()["error"] == "view_limit"
    assert db.val(conn, "SELECT count(*) FROM candidate") == 0
    assert audits(conn)[-1]["detail"] == {"resume_id": RID, "vacancy_id": s6["vid"], "charged": True,
                                          "result": "view_limit"}


def test_s07_hidden_resume_404_resume_gone(conn, api, clock, s6, fake):
    c, h, _ = api("recruiter")
    r = add(c, h, s6["vid"], OTHER)
    assert r.status_code == 404 and r.json()["error"] == "resume_gone"
    assert r.json()["message"]
    assert fake.hh_requests() == [("GET", f"/resumes/{OTHER}", {})]
    assert db.val(conn, "SELECT count(*) FROM candidate") == 0 and used(conn, clock) == 1


@pytest.mark.parametrize("reply,code", [
    (httpx.Response(401), "hh_auth"),
    (httpx.Response(502), "hh_unavailable"),
    (httpx.Response(429), "hh_unavailable"),
])
def test_s07_hh_refusal_503(conn, api, clock, s6, reply, code):
    f = ResumeFake(reply=reply)
    app.dependency_overrides[get_hh_http] = lambda: f.client()
    c, h, _ = api("recruiter")
    r = add(c, h, s6["vid"])
    assert r.status_code == 503 and r.json()["error"] == code
    assert db.val(conn, "SELECT count(*) FROM candidate") == 0


@pytest.mark.parametrize("rid", ["123", "z" * 24, "0123456789ABCDEF0123", "a" * 19, "a" * 65,
                                 "0123456789abcdef0123%2F..%2Fme", "0123456789abcdef0123.json"])
def test_s07_bad_rid_422_and_not_in_path(conn, api, clock, s6, fake, rid):
    c, h, _ = api("recruiter")
    r = c.get(f"/api/hh/resume/{rid}")
    assert r.status_code == 422 and r.json()["error"] == "bad_resume_id"
    r = add(c, h, s6["vid"], rid)
    assert r.status_code == 422 and r.json()["error"] == "bad_resume_id"
    assert fake.hh_requests() == [] and used(conn, clock) == 0


# ------------------------------------------------------------------ права, CSRF, скоуп

def test_s06_without_person_take_403(conn, api, clock, s6, fake):
    m, mh, _ = api("hiring_manager", login="rnd_head")
    assert m.get(f"/api/hh/resume/{RID}").status_code == 403
    assert add(m, mh, s6["vid"]).status_code == 403
    assert fake.hh_requests() == [] and used(conn, clock) == 0


def test_s06_without_csrf_refused(conn, api, clock, s6, fake):
    c, _, _ = api("recruiter")
    r = c.post(f"/api/hh/resume/{RID}/add", json={"vacancy_id": s6["vid"]})
    assert r.status_code == 403 and r.json()["error"] == "csrf"
    assert fake.hh_requests() == [] and used(conn, clock) == 0


def test_s06_out_of_scope_vacancy_404(conn, api, clock, s6, fake):
    """person.take без всей базы (сейчас такой роли нет): чужая вакансия — 404 и не в списке открытых."""
    db.run(conn, "INSERT INTO role_permission (role, permission) VALUES ('hiring_manager', 'person.take')")
    m, mh, _ = api("hiring_manager", login="rnd_head")
    assert m.get(f"/api/hh/resume/{RID}").json()["open_vacancies"] == []
    assert add(m, mh, s6["vid"]).status_code == 404
    assert fake.hh_requests() == [] and used(conn, clock) == 0


def test_s06_routes_have_permission_and_scope():
    want = {"GET /api/hh/resume/{rid:path}", "POST /api/hh/resume/{rid:path}/add"}
    found = {f"{m} {p}" for p, ms, calls in auth.api_routes(app) for m in ms
             if any(getattr(c, "permission", None) == "person.take" and getattr(c, "scoped", False) for c in calls)}
    assert want <= found
    assert auth.routes_unscoped(app) == [] and auth.routes_without_permission(app) == []


# ------------------------------------------------------------------ Этап 3, review.md п. 10: два «Добавить» сразу

@pytest.fixture
def own_db():
    """Отдельная временная база (имя тоже на _test): здесь нужны настоящие зафиксированные транзакции двух
    соединений, а общая база теста живёт на откате."""
    from urllib.parse import urlparse

    from conftest import DSN
    u = urlparse(DSN)
    name = u.path.lstrip("/")
    assert name.endswith("_test")
    mine = f"{name[:-len('_test')]}_hhadd_test"
    dsn = u._replace(path=f"/{mine}").geturl()
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{mine}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{mine}"')
    try:
        db.migrate(dsn)
        yield dsn
    finally:
        with psycopg.connect(DSN, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{mine}" WITH (FORCE)')


def test_s06_two_simultaneous_adds_one_mark_second_409(own_db):
    """Два рекрутера одновременно жмут «Добавить» одно резюме в одну вакансию: оба прошли проверку «уже в воронке»
    и скачали резюме (каждый — единица предела), дальше настоящие транзакции. Итог — одна отметка на
    «Отобранных», один кандидат; второй — 409 «уже в воронке», списание обоих — в журнале hh_add."""
    import threading
    from contextlib import contextmanager

    from psycopg.rows import dict_row

    from hr import hh, hh_add, jobs
    from hr.clock import Clock
    from hr.hh_responses import Refused
    from hr.http import PageBudget, RateLimiter

    @contextmanager
    def factory():
        with psycopg.connect(own_db, row_factory=dict_row) as c, c.transaction():
            yield c

    now = Clock().now()
    with factory() as c:
        prof = profile(c)
        rec1, rec2 = user(c, "rec1", "recruiter"), user(c, "rec2", "recruiter")
        boss = user(c, "boss", "hiring_manager")
        vid = vacancies.create(c, prof["id"], "Схемотехник", rec1, hiring_manager_id=boss)
        hh.store_tokens(c, {"access_token": "AT", "refresh_token": "RT", "expires_in": 30 * 86400}, "777", now)

    both = threading.Barrier(2, timeout=20)

    class Together(ResumeFake):
        def __call__(self, req):
            out = super().__call__(req)
            if req.url.path.startswith("/resumes/"):
                both.wait()            # оба скачали резюме, ни один ещё не записал
            return out

    fake = Together()
    out: dict = {}

    def press(uid):
        api = hh.Api(factory, fake.client(), Clock(), RateLimiter(Clock()), PageBudget(100, jobs.JobStats()))
        try:
            out[uid] = hh_add.add(factory, api, RID, vid, uid, now, lambda _v: True)
        except Refused as e:
            out[uid] = (e.status, e.code)
        except Exception as e:  # noqa: BLE001 — любое другое — провал теста, не зависание
            out[uid] = type(e).__name__

    threads = [threading.Thread(target=press, args=(uid,)) for uid in (rec1, rec2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(fake.hh_requests()) == 2, "оба нажатия должны дойти до скачивания резюме"
    refused = [v for v in out.values() if isinstance(v, tuple)]
    added = [v for v in out.values() if isinstance(v, dict)]
    assert refused == [(409, "already_in_funnel")] and len(added) == 1, out
    with factory() as c:
        assert db.val(c, """SELECT count(*) FROM ops.candidate_stage WHERE vacancy_id = %s
                            AND cancelled_at IS NULL""", (vid,)) == 1
        assert db.val(c, "SELECT count(*) FROM candidate") == 1
        assert db.val(c, "SELECT count(*) FROM person") == 1
        log = db.rows(c, "SELECT detail FROM audit_log WHERE action = 'hh_add' ORDER BY id")
        assert sorted((e["detail"]["result"], e["detail"]["charged"]) for e in log) == [
            ("added", True), ("already_in_funnel", True)]
        assert quota.used(c, quota.HH_FULL, now=now) == 2
