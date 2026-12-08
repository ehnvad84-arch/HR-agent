"""T3 hh-integration: связь вакансии портала с вакансией hh (S1) — список активных вакансий компании на hh, связь,
смена, отвязка, права и отказы hh (S4). T4: приём одного отклика или приглашения (S2). Сеть не используется: всё на
заглушке hh."""
from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from factories import hh_item, profile, source, user, weak_item
from test_hh_client import FakeHH, hh_env  # noqa: F401  (hh_env — autouse: ключи и токен hh на заглушке)

from hr import auth, db, hh_responses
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
