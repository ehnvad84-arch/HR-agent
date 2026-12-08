"""T3 hh-integration: связь вакансии портала с вакансией hh (S1) — список активных вакансий компании на hh, связь,
смена, отвязка, права и отказы hh (S4). Сеть не используется: всё на заглушке hh."""
from __future__ import annotations

import httpx
import pytest
from factories import profile, user
from test_hh_client import FakeHH, hh_env  # noqa: F401  (hh_env — autouse: ключи и токен hh на заглушке)

from hr import auth, db
from hr.deps import get_hh_http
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
    assert c.post(f"/api/vacancy/{vid}/close", json={"comment": "закрыта"}, headers=h).status_code == 200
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
