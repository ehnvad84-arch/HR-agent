"""T3 hh-integration: связь вакансии портала с вакансией hh (S1) — список активных вакансий компании на hh, связь,
смена, отвязка, права и отказы hh (S4). T4: приём одного отклика или приглашения (S2). Сеть не используется: всё на
заглушке hh. T5: задача collect_hh_responses — опрос откликов связанных вакансий (S2, S4)."""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from factories import hh_item, profile, source, user, weak_item
from test_embed import bge  # noqa: F401  (заглушка службы векторов)
from test_explain import llm_env  # noqa: F401  (модель на заглушке)
from test_hh_client import FakeHH, hh_env, hh_error  # noqa: F401  (hh_env — autouse: ключи и токен hh на заглушке)

from hr import auth, db, hh, hh_responses, jobs, tasks
from hr.clock import FakeClock
from hr.deps import get_hh_http
from hr.http import RateLimiter
from hr.main import app

ACTIVE = [
    {"id": "9101", "name": "Инженер-схемотехник (Altium)", "area": {"id": "1", "name": "Москва"},
     "published_at": "2026-12-01T10:00:00+0300", "counters": {"responses": 200, "invitations_and_responses": 205}},
    {"id": "9102", "name": "Инженер-конструктор", "area": {"id": "2019", "name": "Зеленоград"},
     "published_at": "2026-11-20T10:00:00+0300", "counters": {"responses": 37, "invitations_and_responses": 37}},
]


class VacFake(FakeHH):
    """Заглушка hh с заданным списком активных вакансий компании."""

    def __init__(self, items=ACTIVE, **kw):
        super().__init__(**kw)
        self.items = items

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == "/employers/777/vacancies/active" and self.reply is None:
            self.calls.append((req.method, req.url.path, dict(req.url.params)))
            return httpx.Response(200, json={"items": self.items, "pages": 1, "page": 0, "found": len(self.items)})
        return super().__call__(req)

    def hh_requests(self) -> list:
        return [c for c in self.calls if c[1] != "/token"]


@pytest.fixture
def fake():
    f = VacFake()
    app.dependency_overrides[get_hh_http] = lambda: f.client()
    return f


@pytest.fixture
def prof(conn):
    return profile(conn)


@pytest.fixture
def boss(conn):
    return user(conn, "boss", "hiring_manager")


def new_vacancy(c, h, prof, boss, title=None):
    r = c.post("/api/vacancy", json={"role_profile_id": prof["id"], "title": title or prof["title"],
                                     "hiring_manager_id": boss}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def link(c, h, vid, hh_id="9101"):
    return c.put(f"/api/vacancy/{vid}/hh-link", json={"hh_vacancy_id": hh_id}, headers=h)


def active_links(conn, vid):
    return db.rows(conn, """SELECT hh_vacancy_id, hh_name, hh_area FROM ops.hh_vacancy_link
                            WHERE vacancy_id = %s AND unlinked_at IS NULL""", (vid,))


# ------------------------------------------------------------------ список вакансий hh

def test_s01_hh_vacancies_list_with_linked_vacancy(conn, api, prof, boss, fake):
    c, h, _ = api("recruiter")
    r = c.get("/api/hh/vacancies")
    assert r.status_code == 200, r.text
    assert r.json() == [
        {"hh_id": "9101", "name": "Инженер-схемотехник (Altium)", "area": "Москва", "responses": 200,
         "published_at": "2026-12-01T10:00:00+0300", "linked_vacancy": None},
        {"hh_id": "9102", "name": "Инженер-конструктор", "area": "Зеленоград", "responses": 37,
         "published_at": "2026-11-20T10:00:00+0300", "linked_vacancy": None}]
    assert ("GET", "/employers/777/vacancies/active", {"all_accessible": "true", "per_page": "50", "page": "0"}) \
        in fake.calls
    vid = new_vacancy(c, h, prof, boss, "Схемотехник, отдел 2")
    assert link(c, h, vid).status_code == 200
    linked = {i["hh_id"]: i["linked_vacancy"] for i in c.get("/api/hh/vacancies").json()}
    assert linked == {"9101": {"vacancy_id": vid, "title": "Схемотехник, отдел 2"}, "9102": None}


def test_s01_hh_vacancies_empty(conn, api, fake):
    fake.items = []
    c, _, _ = api("recruiter")
    assert c.get("/api/hh/vacancies").json() == []


# ------------------------------------------------------------------ связь

def test_s01_link_saved_audited_and_shown_in_vacancies(conn, api, prof, boss, fake):
    c, h, uid = api("recruiter")
    vid = new_vacancy(c, h, prof, boss)
    r = link(c, h, vid)
    assert r.status_code == 200, r.text
    assert r.json() == {"hh_vacancy_id": "9101", "name": "Инженер-схемотехник (Altium)"}
    assert active_links(conn, vid) == [{"hh_vacancy_id": "9101", "hh_name": "Инженер-схемотехник (Altium)",
                                        "hh_area": "Москва"}]
    assert db.val(conn, "SELECT linked_by FROM ops.hh_vacancy_link WHERE vacancy_id = %s", (vid,)) == uid
    a = db.one(conn, """SELECT user_id, action, detail FROM audit_log WHERE object_type = 'vacancy'
                        AND object_id = %s AND detail ? 'hh_link'""", (vid,))
    assert a == {"user_id": uid, "action": "edit", "detail": {"hh_link": "9101"}}
    hl = c.get("/api/vacancies").json()["open"][0]["hh_link"]
    assert {k: hl[k] for k in ("hh_vacancy_id", "name", "area", "responses", "polled_at", "error")} == \
        {"hh_vacancy_id": "9101", "name": "Инженер-схемотехник (Altium)", "area": "Москва", "responses": 0,
         "polled_at": None, "error": None}
    assert hl["linked_at"]


def test_s01_vacancy_without_link_has_null_hh_link(conn, api, prof, boss):
    c, h, _ = api("recruiter")
    new_vacancy(c, h, prof, boss)
    assert c.get("/api/vacancies").json()["open"][0]["hh_link"] is None


def test_s01_second_link_of_same_hh_vacancy_409(conn, api, prof, boss, fake):
    c, h, _ = api("recruiter")
    first = new_vacancy(c, h, prof, boss, "Схемотехник, отдел 1")
    second = new_vacancy(c, h, prof, boss, "Схемотехник, отдел 2")
    assert link(c, h, first).status_code == 200
    r = link(c, h, second)
    assert r.status_code == 409
    assert r.json()["error"] == "hh_linked_elsewhere"
    assert r.json()["vacancy_id"] == first and r.json()["title"] == "Схемотехник, отдел 1"
    assert active_links(conn, second) == []



def test_s01_new_vacancy_links_hh_vacancy_of_closed_one(conn, api, prof, boss, fake):
    """Ревью M2: новая вакансия портала связывается с вакансией hh, которая была у закрытой (или отменённой):
    связь переходит, у закрытой снимается с записью в audit_log; в списке hh такая вакансия не занята."""
    c, h, uid = api("recruiter")
    old = new_vacancy(c, h, prof, boss, "Схемотехник, 2025")
    assert link(c, h, old).status_code == 200
    assert c.post(f"/api/vacancy/{old}/close", json={"comment": "закрыта", "keep_sourcing": True},
                  headers=h).status_code == 200
    assert active_links(conn, old)[0]["hh_vacancy_id"] == "9101"   # закрытая держит связь: «Открыть заново» добирает
    owner = {i["hh_id"]: i["linked_vacancy"] for i in c.get("/api/hh/vacancies").json()}["9101"]
    assert owner == {"vacancy_id": old, "title": "Схемотехник, 2025", "closed": True}
    new = new_vacancy(c, h, prof, boss, "Схемотехник, 2026")
    r = link(c, h, new)
    assert r.status_code == 200, r.text
    assert active_links(conn, old) == [] and active_links(conn, new)[0]["hh_vacancy_id"] == "9101"
    a = db.one(conn, """SELECT user_id, detail FROM audit_log WHERE object_type = 'vacancy' AND object_id = %s
                        AND detail ? 'hh_unlink'""", (old,))
    assert a == {"user_id": uid, "detail": {"hh_unlink": "9101", "to_vacancy_id": new}}
    # отменённая тоже не держит
    db.run(conn, "UPDATE vacancy SET state = 'cancelled' WHERE id = %s", (new,))
    third = new_vacancy(c, h, prof, boss, "Схемотехник, 2027")
    assert link(c, h, third).status_code == 200 and active_links(conn, new) == []
    # открытая держит по-прежнему
    fourth = new_vacancy(c, h, prof, boss, "Схемотехник, 2028")
    assert link(c, h, fourth).json()["error"] == "hh_linked_elsewhere"

def test_s01_relink_same_vacancy_replaces_link(conn, api, prof, boss, fake):
    c, h, _ = api("recruiter")
    vid = new_vacancy(c, h, prof, boss)
    assert link(c, h, vid, "9101").status_code == 200
    assert link(c, h, vid, "9101").status_code == 200            # то же самое — без ошибки и без второй строки
    assert db.val(conn, "SELECT count(*) FROM ops.hh_vacancy_link WHERE vacancy_id = %s", (vid,)) == 1
    assert link(c, h, vid, "9102").json() == {"hh_vacancy_id": "9102", "name": "Инженер-конструктор"}
    assert [x["hh_vacancy_id"] for x in active_links(conn, vid)] == ["9102"]
    old = db.one(conn, "SELECT unlinked_at FROM ops.hh_vacancy_link WHERE vacancy_id = %s AND hh_vacancy_id = '9101'",
                 (vid,))
    assert old["unlinked_at"] is not None
    other = new_vacancy(c, h, prof, boss, "Другая")
    assert link(c, h, other, "9101").status_code == 200          # старая связь снята — вакансия hh свободна


def test_s01_closed_vacancy_409_without_hh_request(conn, api, prof, boss, fake):
    c, h, _ = api("recruiter")
    vid = new_vacancy(c, h, prof, boss)
    assert c.post(f"/api/vacancy/{vid}/close", json={"comment": "закрыта", "keep_sourcing": True},
                  headers=h).status_code == 200
    r = link(c, h, vid)
    assert r.status_code == 409 and r.json()["error"] == "vacancy_closed"
    assert fake.hh_requests() == []
    assert active_links(conn, vid) == []


def test_s01_not_active_on_hh_422(conn, api, prof, boss, fake):
    c, h, _ = api("recruiter")
    vid = new_vacancy(c, h, prof, boss)
    r = link(c, h, vid, "5555")
    assert r.status_code == 422 and r.json()["error"] == "not_active"
    assert active_links(conn, vid) == []


@pytest.mark.parametrize("hh_id", ["", "9101/../me", "abc", "1" * 40])
def test_s01_bad_hh_id_422_without_request(conn, api, prof, boss, fake, hh_id):
    c, h, _ = api("recruiter")
    vid = new_vacancy(c, h, prof, boss)
    assert link(c, h, vid, hh_id).status_code == 422
    assert fake.hh_requests() == []


# ------------------------------------------------------------------ отвязка

def test_s01_unlink_204_responses_stay(conn, api, prof, boss, fake):
    c, h, uid = api("recruiter")
    vid = new_vacancy(c, h, prof, boss)
    assert link(c, h, vid).status_code == 200
    lid = db.val(conn, "SELECT id FROM ops.hh_vacancy_link WHERE vacancy_id = %s", (vid,))
    db.run(conn, """INSERT INTO ops.hh_response (negotiation_id, link_id, kind, hh_created_at)
                    VALUES ('n1', %s, 'response', now())""", (lid,))
    r = c.delete(f"/api/vacancy/{vid}/hh-link", headers=h)
    assert r.status_code == 204
    assert active_links(conn, vid) == []
    assert db.val(conn, "SELECT count(*) FROM ops.hh_response WHERE link_id = %s", (lid,)) == 1
    assert db.one(conn, """SELECT user_id, action, detail FROM audit_log WHERE object_type = 'vacancy'
                           AND object_id = %s AND detail ? 'hh_unlink'""", (vid,)) == \
        {"user_id": uid, "action": "edit", "detail": {"hh_unlink": "9101"}}
    assert c.get("/api/vacancies").json()["open"][0]["hh_link"] is None
    assert c.delete(f"/api/vacancy/{vid}/hh-link", headers=h).status_code == 404      # связи уже нет
    assert fake.hh_requests() == [("GET", "/employers/777/vacancies/active",
                                   {"all_accessible": "true", "per_page": "50", "page": "0"})]   # отвязка — без hh


def test_s01_unknown_vacancy_404(conn, api, fake):
    c, h, _ = api("recruiter")
    assert link(c, h, 999999).status_code == 404
    assert c.delete("/api/vacancy/999999/hh-link", headers=h).status_code == 404


# ------------------------------------------------------------------ права, CSRF, скоуп (AD-7)

def test_s01_without_vacancy_edit_403(conn, api, prof, boss, fake):
    r, rh, _ = api("recruiter")
    vid = new_vacancy(r, rh, prof, boss)
    m, mh, _ = api("hiring_manager", login="rnd_head")
    assert m.get("/api/hh/vacancies").status_code == 403
    assert link(m, mh, vid).status_code == 403
    assert m.delete(f"/api/vacancy/{vid}/hh-link", headers=mh).status_code == 403
    assert fake.hh_requests() == []


def test_s01_without_csrf_refused(conn, api, prof, boss, fake):
    c, h, _ = api("recruiter")
    vid = new_vacancy(c, h, prof, boss)
    r = c.put(f"/api/vacancy/{vid}/hh-link", json={"hh_vacancy_id": "9101"})
    assert r.status_code == 403 and r.json()["error"] == "csrf"
    assert link(c, h, vid).status_code == 200
    r = c.delete(f"/api/vacancy/{vid}/hh-link")
    assert r.status_code == 403 and r.json()["error"] == "csrf"
    assert len(active_links(conn, vid)) == 1


def test_s01_out_of_scope_404(conn, api, prof, boss, fake):
    """Право vacancy.edit без всей базы (сейчас такой роли нет): чужая вакансия — 404, как будто её нет."""
    r, rh, _ = api("recruiter")
    alien = new_vacancy(r, rh, prof, boss, "Чужая")
    assert link(r, rh, alien).status_code == 200
    db.run(conn, "INSERT INTO role_permission (role, permission) VALUES ('hiring_manager', 'vacancy.edit')")
    m, mh, _ = api("hiring_manager", login="rnd_head")
    assert link(m, mh, alien, "9102").status_code == 404
    assert m.delete(f"/api/vacancy/{alien}/hh-link", headers=mh).status_code == 404
    assert [x["hh_vacancy_id"] for x in active_links(conn, alien)] == ["9101"]
    linked = {i["hh_id"]: i["linked_vacancy"] for i in m.get("/api/hh/vacancies").json()}
    assert linked["9101"] == {"vacancy_id": None, "title": None}            # занята, но чья — не видно


def test_s01_routes_have_permission_and_scope():
    want = {"GET /api/hh/vacancies", "PUT /api/vacancy/{vacancy_id}/hh-link",
            "DELETE /api/vacancy/{vacancy_id}/hh-link"}
    found = {f"{m} {p}" for p, ms, calls in auth.api_routes(app) for m in ms
             if any(getattr(c, "permission", None) == "vacancy.edit" and getattr(c, "scoped", False) for c in calls)}
    assert want <= found
    assert auth.routes_unscoped(app) == [] and auth.routes_without_permission(app) == []


# ------------------------------------------------------------------ hh недоступен (S4)

@pytest.mark.parametrize("reply,code", [
    (httpx.Response(401), "hh_auth"),
    (httpx.Response(403, json={"errors": [{"type": "forbidden", "value": "api_access_payment"}]}), "hh_no_access"),
    (httpx.Response(429), "hh_unavailable"),
    (httpx.Response(502), "hh_unavailable"),
])
def test_s04_hh_refusal_503_with_code(conn, api, prof, boss, reply, code):
    f = VacFake(reply=reply)
    app.dependency_overrides[get_hh_http] = lambda: f.client()
    c, h, _ = api("recruiter")
    vid = new_vacancy(c, h, prof, boss)
    r = c.get("/api/hh/vacancies")
    assert r.status_code == 503 and r.json()["error"] == code
    assert r.json()["message"]
    r = link(c, h, vid)
    assert r.status_code == 503 and r.json()["error"] == code
    assert active_links(conn, vid) == []


def test_s04_no_token_503_hh_auth(conn, api, prof, boss, fake):
    db.run(conn, "DELETE FROM ops.oauth_token WHERE provider = 'hh'")
    c, _, _ = api("recruiter")
    r = c.get("/api/hh/vacancies")
    assert r.status_code == 503 and r.json()["error"] == "hh_auth"


# ------------------------------------------------------------------ T4: приём одного отклика (S2)

NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


@pytest.fixture
def s2(conn, prof, boss):
    """Связанная вакансия: ответственный — рекрутер rec, связь с вакансией hh 9101."""
    from hr import vacancies
    rec = user(conn, "rec", "recruiter")
    vid = vacancies.create(conn, prof["id"], prof["title"], rec, hiring_manager_id=boss)
    lid = db.val(conn, """INSERT INTO ops.hh_vacancy_link (vacancy_id, hh_vacancy_id, hh_name, linked_by, linked_at)
                          VALUES (%s, '9101', 'Инженер-схемотехник', %s, %s) RETURNING id""", (vid, rec, NOW))
    agent = db.val(conn, "SELECT id FROM app_user WHERE login = 'ruware-agent'")
    return {"rec": rec, "vid": vid, "link": db.one(conn, "SELECT * FROM ops.hh_vacancy_link WHERE id = %s", (lid,)),
            "agent": agent, "prof": prof}


def negotiation(nid="n1", rid="r-1", owner="own-1", state="response", **resume):
    """Элемент коллекции откликов hh: короткое резюме с ФИО и контактом (как присылает hh у откликнувшегося)."""
    res = weak_item()
    res.update(id=rid, owner={"id": owner}, url=f"https://api.hh.ru/resumes/{rid}?topic_id={nid}",
               alternate_url=f"https://hh.ru/resume/{rid}", **resume)
    return {"id": nid, "created_at": "2026-12-08T11:30:00+0300", "state": {"id": state}, "resume": res}


def accept(conn, s2, item, kind="response", full=None, link=None):
    return hh_responses.accept(conn, link or s2["link"], item, kind, NOW, full=full)


def stages_of(conn, cid):
    return db.rows(conn, """SELECT vacancy_id, slot, report_row, entered_by, outcome FROM ops.candidate_stage
                            WHERE candidate_id = %s AND cancelled_at IS NULL ORDER BY vacancy_id, slot""", (cid,))


def counts(conn):
    return db.one(conn, """SELECT (SELECT count(*) FROM person) AS person, (SELECT count(*) FROM candidate) AS cand,
                                  (SELECT count(*) FROM observation) AS obs,
                                  (SELECT count(*) FROM ops.hh_response) AS resp,
                                  (SELECT count(*) FROM ops.candidate_stage) AS st""")


def test_s02_response_goes_to_selected_as_candidate(conn, s2):
    """Отклик ниже порога наблюдения всё равно в воронке: кандидат с ФИО, основание — сам прислал, этап —
    «Отобранные резюме» от служебного агента, пометка hh_response; контакт не открыт."""
    item = negotiation()
    assert accept(conn, s2, item) == "new"
    r = db.one(conn, "SELECT * FROM ops.hh_response WHERE negotiation_id = 'n1'")
    assert {k: r[k] for k in ("link_id", "resume_id", "owner_id", "kind", "employer_state", "repeated", "full_at")} \
        == {"link_id": s2["link"]["id"], "resume_id": "r-1", "owner_id": "own-1", "kind": "response",
            "employer_state": "response", "repeated": False, "full_at": None}
    assert r["hh_created_at"] == datetime(2026, 12, 8, 8, 30, tzinfo=UTC) and r["received_at"] == NOW
    c = db.one(conn, "SELECT * FROM candidate WHERE id = %s", (r["candidate_id"],))
    assert c["fio"] == "Тестовый Андрей Сергеевич"
    assert c["owner_id"] == s2["rec"] and c["status"] == "picked_by_agent"
    assert c["resume_url"] == "https://hh.ru/resume/r-1"
    assert db.one(conn, "SELECT basis::text AS basis, channel FROM consent WHERE candidate_id = %s", (c["id"],)) == \
        {"basis": "candidate_initiated", "channel": "hh: отклик"}
    assert stages_of(conn, c["id"]) == [{"vacancy_id": s2["vid"], "slot": 1, "report_row": "selected",
                                         "entered_by": s2["agent"], "outcome": None}]
    assert db.one(conn, "SELECT origin, added_by FROM ops.candidate_vacancy WHERE candidate_id = %s",
                  (c["id"],)) == {"origin": "hh_response", "added_by": s2["agent"]}
    p = db.one(conn, "SELECT * FROM person WHERE candidate_id = %s", (c["id"],))
    assert "Тестовый" not in p["label"]
    assert db.val(conn, "SELECT raw FROM observation WHERE person_id = %s", (p["id"],)) == item["resume"]
    assert db.val(conn, "SELECT count(*) FROM contact WHERE candidate_id = %s", (c["id"],)) == 0


def test_s02_same_response_again_no_write(conn, s2):
    assert accept(conn, s2, negotiation()) == "new"
    before = counts(conn)
    assert accept(conn, s2, negotiation()) == "known"
    assert counts(conn) == before


def test_s02_same_person_other_resume_by_owner_id_repeated(conn, s2):
    """Тот же соискатель (owner.id) другим резюме — тот же человек и кандидат, этап не дублируется, отклик repeated."""
    accept(conn, s2, negotiation())
    other = negotiation("n2", rid="r-2", title="Инженер по продажам", experience=[], skill_set=[])
    assert accept(conn, s2, other) == "repeated"
    rs = db.rows(conn, "SELECT negotiation_id, candidate_id, repeated FROM ops.hh_response ORDER BY negotiation_id")
    assert [r["repeated"] for r in rs] == [False, True] and rs[0]["candidate_id"] == rs[1]["candidate_id"]
    assert db.val(conn, "SELECT count(DISTINCT person_id) FROM observation") == 1
    assert len(stages_of(conn, rs[0]["candidate_id"])) == 1


def test_s02_invitation_goes_to_funnel_too(conn, s2):
    assert accept(conn, s2, negotiation(state="invitation"), kind="invitation") == "new"
    r = db.one(conn, "SELECT kind, employer_state, candidate_id FROM ops.hh_response")
    assert (r["kind"], r["employer_state"]) == ("invitation", "invitation")
    assert stages_of(conn, r["candidate_id"])[0]["report_row"] == "selected"


def test_s02_known_person_from_search_taken_and_signal_closed(conn, s2):
    """Человек уже в базе из поиска с новым сигналом: тот же человек по id резюме, сигнал new → taken."""
    from hr import pipeline
    from hr.normalize import normalize
    raw = hh_item(id="r-9", first_name=None, last_name=None, middle_name=None)
    res = pipeline.process(conn, source(conn), normalize("hh", raw), raw, NOW)
    assert res.person_id and db.val(conn, "SELECT count(*) FROM alert WHERE person_id = %s AND state = 'new'",
                                    (res.person_id,))
    item = negotiation("n9", rid="r-9")
    item["resume"] = hh_item(id="r-9", url="https://api.hh.ru/resumes/r-9?topic_id=n9")
    assert accept(conn, s2, item) == "new"
    assert db.val(conn, "SELECT candidate_id FROM person WHERE id = %s", (res.person_id,)) == \
        db.val(conn, "SELECT candidate_id FROM ops.hh_response")
    assert db.rows(conn, "SELECT state::text AS state, decided_by FROM alert WHERE person_id = %s",
                   (res.person_id,)) == [{"state": "taken", "decided_by": s2["agent"]}]
    assert db.val(conn, "SELECT count(*) FROM person") == 1


def test_s02_candidate_of_other_vacancy_enters_second_status_unchanged(conn, s2, prof, boss):
    """Кандидат на этапе другой вакансии встаёт во вторую на «Отобранные резюме», его статус не меняется."""
    from hr import stages, vacancies
    accept(conn, s2, negotiation())
    cid = db.val(conn, "SELECT candidate_id FROM ops.hh_response")
    stages.mark(conn, cid, s2["vid"], 1, "passed", s2["rec"], NOW)
    status = db.val(conn, "SELECT status::text FROM candidate WHERE id = %s", (cid,))
    assert status != "picked_by_agent"
    vid2 = vacancies.create(conn, prof["id"], "Второй схемотехник", s2["rec"], hiring_manager_id=boss)
    lid2 = db.val(conn, """INSERT INTO ops.hh_vacancy_link (vacancy_id, hh_vacancy_id, linked_at)
                           VALUES (%s, '9102', %s) RETURNING id""", (vid2, NOW))
    link2 = db.one(conn, "SELECT * FROM ops.hh_vacancy_link WHERE id = %s", (lid2,))
    assert accept(conn, s2, negotiation("n2", rid="r-1"), link=link2) == "new"
    assert [(s["vacancy_id"], s["report_row"]) for s in stages_of(conn, cid) if s["outcome"] is None] == \
        [(s2["vid"], "contact"), (vid2, "selected")]
    assert db.val(conn, "SELECT status::text FROM candidate WHERE id = %s", (cid,)) == status
    assert db.val(conn, "SELECT count(*) FROM candidate") == 1


def test_s02_hidden_name_gives_label(conn, s2):
    item = negotiation(first_name=None, last_name=None, middle_name=None)
    accept(conn, s2, item)
    c = db.one(conn, """SELECT c.fio, p.label FROM candidate c JOIN person p ON p.candidate_id = c.id""")
    assert c["fio"] == c["label"]


def test_s02_full_resume_later_updates_observation(conn, s2):
    """Полное резюме, скачанное позже (предел полных резюме), обновляет наблюдение и отмечает full_at."""
    item = negotiation()
    accept(conn, s2, item)
    full = dict(item["resume"], skill_set=["Altium Designer", "схемотехника"], about="полное резюме")
    assert accept(conn, s2, item, full=full) == "full"
    assert db.val(conn, "SELECT full_at FROM ops.hh_response") == NOW
    assert db.val(conn, "SELECT raw FROM observation WHERE external_id = 'r-1'") == full
    assert accept(conn, s2, item, full=full) == "known"
    assert db.val(conn, "SELECT count(*) FROM ops.candidate_stage") == 1


def test_s02_full_resume_with_first_response(conn, s2):
    item = negotiation()
    full = dict(item["resume"], about="полное резюме")
    assert accept(conn, s2, item, full=full) == "new"
    assert db.val(conn, "SELECT full_at FROM ops.hh_response") == NOW
    assert db.val(conn, "SELECT raw FROM observation") == full


def test_s02_one_transaction_nothing_written_when_vacancy_not_open(conn, s2):
    """Вакансию закрыли между опросом и приёмом: отклик не принят целиком — ни человека, ни строки отклика."""
    from hr import stages
    db.run(conn, "UPDATE vacancy SET state = 'on_hold' WHERE id = %s", (s2["vid"],))
    before = counts(conn)
    with pytest.raises(stages.Conflict):
        accept(conn, s2, negotiation())
    assert counts(conn) == before


def test_s02_fio_and_contacts_not_in_logs(conn, s2, caplog):
    caplog.set_level("DEBUG")
    accept(conn, s2, negotiation())
    assert "Тестовый" not in caplog.text and "900 000" not in caplog.text


# ------------------------------------------------------------------ T5: задача collect_hh_responses (S2, S4)

class RespFake(FakeHH):
    """Заглушка hh для опроса откликов: активные вакансии со счётчиком, коллекции откликов по вакансии hh
    (cols[(hh_id, коллекция)] — страницы элементов, новые первыми), полные резюме, отказы по вакансии hh."""

    def __init__(self, counters=None, cols=None, neg_errors=None, resume_reply=None, resume_replies=None, **kw):
        super().__init__(**kw)
        self.counters = counters if counters is not None else {"9101": 1}
        self.cols = cols or {}
        self.neg_errors = neg_errors or {}
        self.resume_reply = resume_reply
        self.resume_replies = resume_replies or {}   # {id резюме: ответ} — отказ по одному резюме

    def __call__(self, req: httpx.Request) -> httpx.Response:
        p, q = req.url.path, dict(req.url.params)
        if p == "/token" or self.reply is not None:
            return super().__call__(req)
        self.calls.append((req.method, p, q))
        if p == "/employers/777/vacancies/active":
            items = [{"id": v, "name": f"Вакансия {v}", "counters": {"invitations_and_responses": n}}
                     for v, n in self.counters.items()]
            return httpx.Response(200, json={"items": items, "pages": 1, "page": 0, "found": len(items)})
        if p == "/negotiations":
            v = q["vacancy_id"]
            if v in self.neg_errors:
                return self.neg_errors[v]
            return httpx.Response(200, json={"collections": [
                {"id": c, "url": f"https://api.hh.ru/negotiations/{c}?vacancy_id={v}"}
                for (vv, c) in self.cols if vv == v]})
        if p.startswith("/negotiations/"):
            pages = self.cols[(q["vacancy_id"], p.split("/")[2])]
            page = int(q.get("page", 0))
            return httpx.Response(200, json={"items": pages[page] if page < len(pages) else [],
                                             "pages": len(pages), "page": page, "per_page": int(q["per_page"])})
        if p.startswith("/resumes/"):
            if self.resume_reply is not None:
                return self.resume_reply
            rid = p.split("/")[2]
            if rid in self.resume_replies:
                return self.resume_replies[rid]
            short = next(it["resume"] for pages in self.cols.values() for pg in pages for it in pg
                         if it["resume"]["id"] == rid)
            return httpx.Response(200, json=dict(short, about="полное резюме",
                                                 skill_set=[*short["skill_set"], "учёт на складе"]))
        return httpx.Response(404)

    def paths(self, since=0) -> list[str]:
        return [c[1] for c in self.calls[since:] if c[1] != "/token"]


T0 = NOW   # вторник 08.12.2026, 12:00 по Москве
LINKED = T0 - timedelta(days=2)


def resp(n, created, state="response", owner=None):
    """Отклик hh: у каждого номера — свой человек (своё резюме, owner.id и место работы)."""
    it = negotiation(f"n{n}", rid=f"r-{n}", owner=owner or f"own-{n}", state=state, title=f"Кладовщик {n}",
                     experience=[{"company": f"Склад №{n}", "position": "Кладовщик", "start": "2024-01-01",
                                  "end": None}])
    it["created_at"] = created.isoformat()
    return it


@pytest.fixture
def rclock():
    return FakeClock(T0)


@pytest.fixture
def s5(conn, s2):
    db.run(conn, "UPDATE ops.hh_vacancy_link SET linked_at = %s WHERE id = %s", (LINKED, s2["link"]["id"]))
    return s2


def collect(conn_factory, fake, clock):
    return tasks.run("collect_hh_responses", conn_factory, http=fake.client(), clock=clock,
                     limiter=RateLimiter(clock))


def link_row(conn, lid):
    return db.one(conn, "SELECT cursor_at, seen_count, polled_at, poll_error FROM ops.hh_vacancy_link WHERE id = %s",
                  (lid,))


def job_runs(conn):
    return db.rows(conn, "SELECT ok, error, stats FROM ops.job_run WHERE job = 'collect_hh_responses' ORDER BY id")


def test_s02_collect_responses_and_invitations_into_selected(conn, conn_factory, s5, rclock):
    """Новые отклики и приглашения связанной вакансии — на «Отобранные резюме»; курсор — самый новый отклик,
    счётчик hh запомнен; к hh только GET; итог — в журнале задачи (только числа)."""
    h1, h2, h3 = T0 - timedelta(hours=3), T0 - timedelta(hours=2), T0 - timedelta(hours=1)
    f = RespFake(counters={"9101": 3}, cols={("9101", "response"): [[resp(2, h2), resp(1, h1)]],
                                             ("9101", "invitation"): [[resp(3, h3, state="invitation")]]})
    res = collect(conn_factory, f, rclock)
    assert res.ok, res.error
    assert res.stats.new == 3 and res.stats.extra["new"] == 3 and res.stats.extra["vacancies"] == 1
    kinds = {r["negotiation_id"]: r["kind"] for r in db.rows(conn, "SELECT negotiation_id, kind FROM ops.hh_response")}
    assert kinds == {"n1": "response", "n2": "response", "n3": "invitation"}
    assert db.val(conn, """SELECT count(*) FROM ops.candidate_stage WHERE vacancy_id = %s AND report_row = 'selected'
                           AND cancelled_at IS NULL""", (s5["vid"],)) == 3
    assert link_row(conn, s5["link"]["id"]) == {"cursor_at": h3, "seen_count": 3, "polled_at": T0, "poll_error": None}
    runs = job_runs(conn)
    assert len(runs) == 1 and runs[0]["ok"] and runs[0]["stats"]["extra"]["new"] == 3
    assert {c[0] for c in f.calls if c[1] != "/token"} == {"GET"}


def test_s02_responses_before_link_not_taken_and_paging_stops(conn, conn_factory, s5, rclock):
    """Отклики до связи не берутся; страница старше курсора — последняя, дальше не идём."""
    f = RespFake(cols={("9101", "response"): [[resp(1, T0 - timedelta(hours=1)), resp(2, LINKED - timedelta(hours=1))],
                                              [resp(3, LINKED - timedelta(days=1))]]})
    assert collect(conn_factory, f, rclock).ok
    assert [r["negotiation_id"] for r in db.rows(conn, "SELECT negotiation_id FROM ops.hh_response")] == ["n1"]
    pages = [c[2].get("page") for c in f.calls if c[1] == "/negotiations/response"]
    assert pages == ["0"]


def test_s02_counter_unchanged_no_deeper_changed_goes_to_cursor(conn, conn_factory, s5, rclock):
    """Счётчик hh не изменился — один запрос списка вакансий. Изменился — до страницы старше курсора: новый
    отклик принят, тот же человек другим резюме — повтор без новой отметки, уже принятый — без записи.
    Граница — сам курсор (перекрытие выключено; с перекрытием — test_s02_late_visible_response_not_lost)."""
    db.run(conn, "UPDATE settings SET value = '0' WHERE key = 'hh_responses_cursor_overlap_minutes'")
    h1 = T0 - timedelta(hours=1)
    f = RespFake(counters={"9101": 1}, cols={("9101", "response"): [[resp(1, h1)]]})
    assert collect(conn_factory, f, rclock).ok
    rclock.advance(31 * 60)
    n, t2 = len(f.calls), rclock.now()
    res = collect(conn_factory, f, rclock)
    assert res.ok and f.paths(n) == ["/employers/777/vacancies/active"]
    assert link_row(conn, s5["link"]["id"])["polled_at"] == t2
    rclock.advance(31 * 60)
    h4, h5 = rclock.now() - timedelta(minutes=5), rclock.now() - timedelta(minutes=10)
    f.counters["9101"] = 3
    f.cols[("9101", "response")] = [[resp(4, h4), resp(5, h5, owner="own-1"), resp(1, h1)],
                                    [resp(6, h1 - timedelta(minutes=1))], [resp(7, LINKED)]]
    n = len(f.calls)
    res = collect(conn_factory, f, rclock)
    assert res.ok and (res.stats.extra["new"], res.stats.extra["repeated"], res.stats.extra["known"]) == (1, 1, 1)
    assert [c[2]["page"] for c in f.calls[n:] if c[1] == "/negotiations/response"] == ["0", "1"]
    assert db.val(conn, "SELECT count(*) FROM ops.hh_response WHERE negotiation_id = 'n6'") == 0
    row = link_row(conn, s5["link"]["id"])
    assert row["cursor_at"] == h4 and row["seen_count"] == 3
    cid = db.val(conn, "SELECT candidate_id FROM ops.hh_response WHERE negotiation_id = 'n1'")
    assert db.val(conn, "SELECT repeated FROM ops.hh_response WHERE negotiation_id = 'n5'") is True
    assert len(stages_of(conn, cid)) == 1



def test_s02_late_visible_response_not_lost(conn, conn_factory, s5, rclock):
    """Ревью m1: отклик, появившийся в выдаче hh позже более нового (created_at раньше курсора), не теряется —
    курсор опроса берётся с перекрытием hh_responses_cursor_overlap_minutes (умолчание 120); уже принятые в
    перекрытии гасит ключ отклика (known), старше перекрытия — не берутся."""
    assert db.val(conn, "SELECT value FROM settings WHERE key = 'hh_responses_cursor_overlap_minutes'") == 120
    h2 = T0 - timedelta(minutes=30)
    f = RespFake(counters={"9101": 1}, cols={("9101", "response"): [[resp(2, h2)]]})
    assert collect(conn_factory, f, rclock).ok
    assert link_row(conn, s5["link"]["id"])["cursor_at"] == h2
    rclock.advance(31 * 60)
    late, stale = h2 - timedelta(minutes=90), h2 - timedelta(minutes=150)
    f.counters["9101"] = 3
    f.cols[("9101", "response")] = [[resp(2, h2), resp(1, late), resp(3, stale)]]
    res = collect(conn_factory, f, rclock)
    assert res.ok and (res.stats.extra["new"], res.stats.extra["known"]) == (1, 1)
    got = {r["negotiation_id"] for r in db.rows(conn, "SELECT negotiation_id FROM ops.hh_response")}
    assert got == {"n1", "n2"}
    assert link_row(conn, s5["link"]["id"])["cursor_at"] == h2

@pytest.mark.parametrize("when, why", [
    (datetime(2026, 12, 8, 18, 0, tzinfo=UTC), "вне часов"),     # 21:00 по Москве
    (datetime(2026, 12, 8, 4, 59, tzinfo=UTC), "вне часов"),     # 07:59
    (datetime(2026, 12, 12, 9, 0, tzinfo=UTC), "не опрашиваются"),  # суббота
])
def test_s02_outside_hours_and_days_no_requests_no_journal(conn, conn_factory, s5, when, why):
    f = RespFake(cols={("9101", "response"): [[resp(1, LINKED + timedelta(hours=1))]]})
    res = collect(conn_factory, f, FakeClock(when))
    assert res.ok and why in res.stats.note
    assert f.paths() == [] and job_runs(conn) == []


def test_s02_not_more_often_than_every_min(conn, conn_factory, s5, rclock):
    f = RespFake(cols={("9101", "response"): [[resp(1, T0 - timedelta(hours=1))]]})
    assert collect(conn_factory, f, rclock).ok
    rclock.advance(15 * 60)
    n = len(f.calls)
    res = collect(conn_factory, f, rclock)
    assert res.ok and "не чаще" in res.stats.note
    assert f.paths(n) == [] and len(job_runs(conn)) == 1
    db.run(conn, "UPDATE settings SET value = '10' WHERE key = 'hh_responses_every_min'")
    assert collect(conn_factory, f, rclock).ok and len(job_runs(conn)) == 2


def test_s02_page_limit_interrupts_cursor_stays_next_run_continues(conn, conn_factory, s5, rclock):
    """Предел страниц вакансии за опрос: принятое остаётся, курсор и счётчик не сдвигаются — следующий опрос
    добирает."""
    db.run(conn, "UPDATE settings SET value = '1' WHERE key = 'hh_responses_max_pages'")
    h1, h2 = T0 - timedelta(hours=1), T0 - timedelta(hours=2)
    f = RespFake(counters={"9101": 2}, cols={("9101", "response"): [[resp(1, h1)], [resp(2, h2)]]})
    res = collect(conn_factory, f, rclock)
    assert res.ok and res.stats.extra["new"] == 1 and "страниц" in res.stats.note
    row = link_row(conn, s5["link"]["id"])
    assert (row["cursor_at"], row["seen_count"]) == (None, None)
    db.run(conn, "UPDATE settings SET value = '100' WHERE key = 'hh_responses_max_pages'")
    rclock.advance(31 * 60)
    res = collect(conn_factory, f, rclock)
    assert res.ok and (res.stats.extra["new"], res.stats.extra["known"]) == (1, 1)
    row = link_row(conn, s5["link"]["id"])
    assert (row["cursor_at"], row["seen_count"]) == (h1, 2)


def test_s02_full_resumes_up_to_daily_cap_rest_next_day(conn, conn_factory, s5, rclock):
    """Полные резюме — по resume.url отклика (с topic_id), свежие отклики первыми (ревью M3), до
    hh_response_resume_per_day в сутки; исчерпан — отклик в воронке с коротким, полное — следующим прогоном после
    смены суток."""
    db.run(conn, "UPDATE settings SET value = '1' WHERE key = 'hh_response_resume_per_day'")
    f = RespFake(counters={"9101": 2}, cols={("9101", "response"): [[resp(2, T0 - timedelta(hours=1)),
                                                                      resp(1, T0 - timedelta(hours=2))]]})
    res = collect(conn_factory, f, rclock)
    assert res.ok and res.stats.extra["full"] == 1 and "Предел полных резюме" in res.stats.note
    got = [c for c in f.calls if c[1].startswith("/resumes/")]
    assert got == [("GET", "/resumes/r-2", {"topic_id": "n2"})]
    full = {r["negotiation_id"]: r["full_at"] for r in db.rows(conn, "SELECT negotiation_id, full_at FROM "
                                                                    "ops.hh_response")}
    assert full["n2"] is not None and full["n1"] is None
    assert db.val(conn, "SELECT raw->>'about' FROM observation WHERE external_id = 'r-2'") == "полное резюме"
    assert db.val(conn, "SELECT count(*) FROM ops.candidate_stage") == 2
    rclock.advance(31 * 60)
    n = len(f.calls)
    assert collect(conn_factory, f, rclock).ok and not [p for p in f.paths(n) if p.startswith("/resumes/")]
    rclock.advance(days=1)
    n = len(f.calls)
    res = collect(conn_factory, f, rclock)
    assert res.ok and res.stats.extra["full"] == 1
    assert [p for p in f.paths(n) if p.startswith("/resumes/")] == ["/resumes/r-1"]
    assert db.val(conn, "SELECT count(*) FROM ops.hh_response WHERE full_at IS NULL") == 0



@pytest.mark.parametrize("reply", [httpx.Response(404), httpx.Response(410), hh_error(403, "forbidden")],
                         ids=["404", "410", "403"])
def test_s02_resume_unavailable_marked_not_retried(conn, conn_factory, s5, rclock, reply):
    """Ревью M3: резюме отклика скрыто или удалено (404, 410, 403 на resume.url) — отклик помечается «резюме
    недоступно», прогон идёт дальше и не считается «нет доступа к откликам»; следующие прогоны это резюме не
    запрашивают и предел на него не тратят."""
    db.run(conn, "UPDATE settings SET value = '2' WHERE key = 'hh_response_resume_per_day'")
    f = RespFake(counters={"9101": 3}, resume_replies={"r-3": reply},
                 cols={("9101", "response"): [[resp(3, T0 - timedelta(hours=1)), resp(2, T0 - timedelta(hours=2)),
                                               resp(1, T0 - timedelta(hours=3))]]})
    res = collect(conn_factory, f, rclock)
    assert res.ok, res.error
    assert [p for p in f.paths() if p.startswith("/resumes/")] == ["/resumes/r-3", "/resumes/r-2"]
    assert res.stats.extra["full"] == 1 and res.stats.extra["unavailable"] == 1
    assert link_row(conn, s5["link"]["id"])["poll_error"] is None
    assert db.val(conn, "SELECT count(*) FROM notification WHERE kind = 'load_alarm'") == 0
    marks = {r["negotiation_id"]: r["full_unavailable_at"] for r in db.rows(
        conn, "SELECT negotiation_id, full_unavailable_at FROM ops.hh_response")}
    assert marks == {"n3": T0, "n2": None, "n1": None}
    for _ in range(2):                       # другой прогон и другие сутки: r-3 не запрашивается
        rclock.advance(days=1)
        n = len(f.calls)
        res = collect(conn_factory, f, rclock)
        assert res.ok and "/resumes/r-3" not in f.paths(n)
    assert db.val(conn, "SELECT count(*) FROM ops.hh_response WHERE full_at IS NULL") == 1
    assert db.val(conn, "SELECT used FROM ops.daily_quota WHERE key = 'hh_response_resume' AND day = %s",
                  (rclock.now().astimezone(hh_responses.MSK).date(),)) in (None, 0)

def test_s02_view_limit_keeps_responses_without_full(conn, conn_factory, s5, rclock):
    f = RespFake(cols={("9101", "response"): [[resp(1, T0 - timedelta(hours=1))]]},
                 resume_reply=hh_error(403, "view_limit_exceeded"))
    res = collect(conn_factory, f, rclock)
    assert res.ok and res.stats.extra["new"] == 1 and "просмотров" in res.stats.note
    assert db.val(conn, "SELECT full_at FROM ops.hh_response") is None
    assert db.val(conn, "SELECT count(*) FROM ops.candidate_stage") == 1


def test_s02_closed_and_on_hold_not_polled_reopened_catches_up(conn, conn_factory, s5, rclock):
    """Вакансия на паузе и закрытая не опрашиваются; после «Снять с паузы» опрос добирает отклики паузы."""
    f = RespFake(cols={("9101", "response"): [[resp(1, T0 - timedelta(hours=1))]]})
    for state in ("on_hold", "closed"):
        db.run(conn, "UPDATE vacancy SET state = %s, close_comment = 'закрыта' WHERE id = %s", (state, s5["vid"]))
        res = collect(conn_factory, f, rclock)
        assert res.ok and res.stats.extra["vacancies"] == 0
    assert f.paths() == [] and db.val(conn, "SELECT count(*) FROM ops.hh_response") == 0
    db.run(conn, "UPDATE vacancy SET state = 'open', close_comment = NULL WHERE id = %s", (s5["vid"],))
    res = collect(conn_factory, f, rclock)
    assert res.ok and res.stats.extra["new"] == 1


def second_link(conn, s2, prof, boss, hh_id="9102"):
    from hr import vacancies
    vid = vacancies.create(conn, prof["id"], "Второй схемотехник", s2["rec"], hiring_manager_id=boss)
    return db.val(conn, """INSERT INTO ops.hh_vacancy_link (vacancy_id, hh_vacancy_id, linked_at)
                           VALUES (%s, %s, %s) RETURNING id""", (vid, hh_id, LINKED))


@pytest.mark.parametrize("problem, error", [
    ("not_active", "на hh в архиве"),
    ("404", "на hh в архиве"),
    ("502", "hh не отвечает"),
])
def test_s04_vacancy_problem_skips_only_that_vacancy(conn, conn_factory, s5, prof, boss, rclock, problem, error):
    lid2 = second_link(conn, s5, prof, boss)
    f = RespFake(counters={"9101": 1, "9102": 1},
                 cols={("9101", "response"): [[resp(1, T0 - timedelta(hours=1))]],
                       ("9102", "response"): [[resp(2, T0 - timedelta(hours=1))]]})
    if problem == "not_active":
        del f.counters["9102"]
    else:
        f.neg_errors["9102"] = httpx.Response(int(problem))
    res = collect(conn_factory, f, rclock)
    assert res.ok and res.stats.extra["new"] == 1 and res.stats.skipped == 1
    assert link_row(conn, lid2)["poll_error"] == error and link_row(conn, lid2)["polled_at"] == T0
    assert link_row(conn, s5["link"]["id"])["poll_error"] is None
    assert db.val(conn, "SELECT count(*) FROM notification WHERE body->>'job' = 'collect_hh_responses'") == 0


@pytest.mark.parametrize("reply, code", [
    (hh_error(403, "x"), "hh_no_access"),
    (hh_error(401, "bad_authorization", "oauth"), "hh_auth"),
    (hh_error(429, "x"), "hh_unavailable"),
    (hh_error(403, "captcha_required"), "hh_unavailable"),
    (httpx.Response(502), "hh_unavailable"),
])
def test_s04_hh_refuses_run_skipped_reason_in_schema_alarm_not_repeated(conn, conn_factory, s5, rclock, reply,
                                                                         code):
    """hh недоступен или нет доступа к откликам: опрос пропущен, причина — в журнале задачи («Схема») и у связи
    вакансии; тревога отделу персонала — не чаще load_alarm_repeat_hours; остальное работает."""
    text = hh.REFUSALS[code]
    f = RespFake(reply=reply)
    res = collect(conn_factory, f, rclock)
    assert not res.ok and res.error == text
    assert [(r["ok"], r["error"]) for r in job_runs(conn)] == [(False, text)]
    assert link_row(conn, s5["link"]["id"])["poll_error"] == text
    alarms = "SELECT count(*) FROM notification WHERE kind = 'load_alarm' AND body->>'job' = 'collect_hh_responses'"
    assert db.val(conn, alarms) == 1
    assert db.val(conn, "SELECT body->>'title' FROM notification WHERE body->>'job' = 'collect_hh_responses'") \
        .startswith("Отклики hh")
    rclock.advance(31 * 60)
    assert not collect(conn_factory, f, rclock).ok
    assert len(job_runs(conn)) == 2 and db.val(conn, alarms) == 1
    assert db.val(conn, "SELECT count(*) FROM ops.hh_response") == 0


def test_s02_daily_collection_lock_does_not_block_responses(conn, conn_factory, s5, rclock):
    """Своя блокировка задачи: сбор hh в 18:00 (source:hh) опрос откликов не держит."""
    assert "source:hh" not in tasks.TASKS["collect_hh_responses"].locks
    f = RespFake(cols={("9101", "response"): [[resp(1, T0 - timedelta(hours=1))]]})
    with jobs.try_lock("source:hh") as got:
        assert got
        res = collect(conn_factory, f, rclock)
    assert res.ok and res.stats.extra["new"] == 1


def test_s02_fio_and_contacts_not_in_job_log(conn, conn_factory, s5, rclock, caplog):
    caplog.set_level("DEBUG")
    f = RespFake(cols={("9101", "response"): [[resp(1, T0 - timedelta(hours=1))]]})
    assert collect(conn_factory, f, rclock).ok
    logged = caplog.text + json.dumps(job_runs(conn), default=str, ensure_ascii=False)
    assert "Тестовый" not in logged and "900 000" not in logged


SERVER = Path(__file__).resolve().parents[1]


def test_s02_task_registered_with_timer_schedule_and_title():
    """Задача в реестре и в hr.cli run; таймер раз в 15 минут в install_autostart.sh и в TIMERS; название и
    расписание — для проверки загрузок, но не в LOADS (иначе письмо после каждого опроса)."""
    from hr import load_check
    assert "collect_hh_responses" in tasks.TASKS
    text = (SERVER / "scripts" / "install_autostart.sh").read_text()
    assert "hr.cli run collect_hh_responses" in text
    timer = re.search(r'ruware-hh-responses\.timer" <<EOF(.*?)\nEOF', text, re.S).group(1)
    assert "OnCalendar=*:0/15" in timer
    enable = re.search(r"enable --now (.*?)\n(?!\s)", text, re.S).group(1)
    assert "ruware-hh-responses.timer" in enable
    conf = (SERVER / "update.conf.example").read_text()
    assert "ruware-hh-responses.timer" in re.search(r'^TIMERS="(.*)"$', conf, re.M).group(1)
    assert load_check.TITLES["collect_hh_responses"] == "Отклики hh"
    assert load_check.SCHEDULE["collect_hh_responses"] == ({0, 1, 2, 3, 4}, 8, 0)
    assert "collect_hh_responses" not in load_check.LOADS


def test_s04_one_bad_response_skipped_run_continues(conn, conn_factory, s5, prof, boss, rclock, monkeypatch, caplog):
    """Ревью m2: неожиданная ошибка при приёме одного отклика — отклик пропущен, причина в журнале сервера (id
    отклика и тип ошибки, без ФИО), остальные отклики и вакансии приняты; курсор этой связи не сдвигается —
    следующий опрос попробует отклик снова."""
    caplog.set_level("WARNING")
    lid2 = second_link(conn, s5, prof, boss)
    f = RespFake(counters={"9101": 2, "9102": 1},
                 cols={("9101", "response"): [[resp(1, T0 - timedelta(hours=1)), resp(3, T0 - timedelta(hours=2))]],
                       ("9102", "response"): [[resp(2, T0 - timedelta(hours=1))]]})
    real = hh_responses.accept

    def accept(conn, link, item, kind, now, full=None):
        if item["id"] == "n1":
            raise KeyError("Тестовый")      # форма резюме, которой нормализация не ждёт
        return real(conn, link, item, kind, now, full)

    monkeypatch.setattr(hh_responses, "accept", accept)
    res = collect(conn_factory, f, rclock)
    assert res.ok, res.error
    assert res.stats.extra["new"] == 2 and res.stats.errors == 1 and "не принят" in res.stats.note
    assert {r["negotiation_id"] for r in db.rows(conn, "SELECT negotiation_id FROM ops.hh_response")} == {"n2", "n3"}
    assert link_row(conn, s5["link"]["id"])["cursor_at"] is None and link_row(conn, lid2)["cursor_at"] is not None
    assert "n1" in caplog.text and "KeyError" in caplog.text and "Тестовый" not in caplog.text
    monkeypatch.setattr(hh_responses, "accept", real)
    rclock.advance(31 * 60)
    res = collect(conn_factory, f, rclock)
    assert res.ok and res.stats.extra["new"] == 1
    assert link_row(conn, s5["link"]["id"])["cursor_at"] == T0 - timedelta(hours=1)


# ------------------------------------------------------------------ Этап 3, недостающие тесты из review.md (п. 3, 8, 9)

def test_s02_200_responses_200_in_first_report_row(conn, conn_factory, s5, rclock):
    """Пример спеки S2: 200 откликов на hh — 200 в первой строке отчёта вакансии («Отобранные резюме»). Полные
    резюме не скачиваются (предел 0) — они не влияют на отчёт, а тест быстрее."""
    from hr import funnel_report
    db.run(conn, "UPDATE settings SET value = '0' WHERE key = 'hh_response_resume_per_day'")
    items = [resp(n, T0 - timedelta(minutes=n)) for n in range(1, 201)]
    f = RespFake(counters={"9101": 200}, cols={("9101", "response"): [items[i:i + 50] for i in range(0, 200, 50)]})
    res = collect(conn_factory, f, rclock)
    assert res.ok, res.error
    assert res.stats.extra["new"] == 200
    rep = funnel_report.vacancy_report(conn, s5["vid"], today=T0.date())
    assert rep["rows"][0]["code"] == "selected" and rep["rows"][0]["entered"] == 200
    assert rep["conversion"]["selected"] == 200


class Page429(RespFake):
    """hh отвечает 429 на 2-й странице коллекции откликов, пока fail_page задан."""

    fail_page: str | None = "1"

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == "/negotiations/response" and req.url.params.get("page") == self.fail_page:
            self.calls.append((req.method, req.url.path, dict(req.url.params)))
            return hh_error(429, "too_many_requests")
        return super().__call__(req)


def test_s02_429_on_second_page_next_run_catches_up(conn, conn_factory, s5, rclock):
    """Ревью п. 3: 429 посреди обхода коллекции — прогон пропущен («hh не отвечает»), принятое с 1-й страницы
    остаётся, курсор и счётчик не сдвигаются; следующий прогон добирает 2-ю–4-ю страницы."""
    hs = [T0 - timedelta(hours=n) for n in range(1, 5)]
    f = Page429(counters={"9101": 4}, cols={("9101", "response"): [[resp(n, hs[n - 1])] for n in range(1, 5)]})
    res = collect(conn_factory, f, rclock)
    assert not res.ok and res.error == hh.REFUSALS["hh_unavailable"]
    assert [r["negotiation_id"] for r in db.rows(conn, "SELECT negotiation_id FROM ops.hh_response")] == ["n1"]
    row = link_row(conn, s5["link"]["id"])
    assert (row["cursor_at"], row["seen_count"]) == (None, None)
    assert row["poll_error"] == hh.REFUSALS["hh_unavailable"]
    f.fail_page = None
    rclock.advance(31 * 60)
    res = collect(conn_factory, f, rclock)
    assert res.ok, res.error
    assert (res.stats.extra["new"], res.stats.extra["known"]) == (3, 1)
    got = {r["negotiation_id"] for r in db.rows(conn, "SELECT negotiation_id FROM ops.hh_response")}
    assert got == {"n1", "n2", "n3", "n4"}
    row = link_row(conn, s5["link"]["id"])
    assert (row["cursor_at"], row["seen_count"], row["poll_error"]) == (hs[0], 4, None)


SECRETS = ("Тестовый", "Андрей", "Сергеевич", "900 000-00-00", "otklik@example.ru", "otklik_tg")


def test_s02_response_fio_and_contacts_not_sent_to_model_or_embed(conn, conn_factory, s2, llm_env, bge):  # noqa: F811
    """AML.T0057 на пути отклика: полное резюме откликнувшегося с ФИО, телефоном, почтой и ником (в полях и в
    тексте «о себе») → в запросе объяснения балла к модели и в тексте для вектора их нет; профессиональное есть."""
    from test_explain import FakeLLM

    from hr import explain, search
    full = hh_item(id="r-77", owner={"id": "own-77"}, about="Связь: +7 900 000-00-00, otklik@example.ru, @otklik_tg",
                   contact=[{"type": {"id": "cell"}, "value": {"formatted": "+7 900 000-00-00"}},
                            {"type": {"id": "email"}, "value": "otklik@example.ru"}])
    item = negotiation("n77", rid="r-77", owner="own-77")
    item["resume"] = {k: v for k, v in full.items() if k not in ("about", "contact")}
    assert accept(conn, s2, item, full=full) == "new"
    raw = json.dumps(db.val(conn, "SELECT raw FROM observation WHERE external_id = 'r-77'"), ensure_ascii=False)
    assert "Тестовый" in raw and "otklik@example.ru" in raw        # AD-3: сырой ответ хранится как пришёл

    llm = FakeLLM()
    explain.explain_pending(conn_factory, http=llm.client())
    assert llm.bodies, "объяснение моделью не запрошено — проверка ничего не проверяет"
    sent = json.dumps(llm.bodies, ensure_ascii=False)
    assert "Altium" in sent
    for secret in SECRETS:
        assert secret not in sent, secret

    search.reembed(conn_factory, only_stale=True)
    texts = [t for b in bge.bodies for t in (b["input"] if isinstance(b["input"], list) else [b["input"]])]
    assert texts, "вектор не считался — проверка ничего не проверяет"
    sent = json.dumps(texts, ensure_ascii=False)
    assert "Altium" in sent
    for secret in SECRETS:
        assert secret not in sent, secret
