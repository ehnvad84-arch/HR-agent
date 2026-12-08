"""T14 workplace: вакансии — список, создание, закрытие с комментарием, «Открыть заново» (S21, S23, S38; 23, 24)."""
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest
from factories import closed_vacancy, org, profile, user

from hr import db, profiles, stages, vacancies

LONG = ("Позиция закрыта: кандидат из резерва вышел на работу 1 ноября, испытательный срок три месяца. "
        "Профиль подтвердился, по нему стоит продолжать наблюдение: "
        "в отделе ещё одна ставка откроется весной, к марту.")
assert len(LONG) >= 200


@pytest.fixture
def prof(conn):
    return profile(conn)


BOSS: dict = {}


@pytest.fixture(autouse=True)
def boss(conn):
    """manager-cabinet S12: заказчик обязателен — у каждой вакансии теста он есть."""
    BOSS["id"] = user(conn, "boss", "hiring_manager")
    return BOSS["id"]


def create(c, h, prof, **kw):
    kw.setdefault("hiring_manager_id", BOSS["id"])
    return c.post("/api/vacancy", json={"role_profile_id": prof["id"], "title": prof["title"], **kw}, headers=h)


def test_s21_create_and_list(conn, api, prof):
    c, h, uid = api()
    r = create(c, h, prof, headcount=2, target_date="2026-12-31")
    assert r.status_code == 200
    v = db.one(conn, "SELECT origin::text AS origin, headcount, recruiter_id, state FROM vacancy WHERE id = %s",
               (r.json()["id"],))
    assert v == {"origin": "recruiter", "headcount": 2, "recruiter_id": uid, "state": "open"}
    lst = c.get("/api/vacancies").json()
    assert lst["open"][0]["id"] == r.json()["id"] and lst["open"][0]["in_work"] == 0 and lst["closed"] == []


def test_unapproved_profile_rejected(conn, api):
    draft = profile(conn, code="draft_p", approved=False)
    c, h, _ = api()
    assert create(c, h, draft).status_code == 422


def test_recruiter_can_hiring_manager_cannot(conn, api, prof):
    c, h, _ = api("hiring_manager")
    assert create(c, h, prof).status_code == 403


def test_s23_close_requires_200_chars_and_keeps_sourcing(conn, api, prof):
    c, h, uid = api()
    vid = create(c, h, prof).json()["id"]
    # hh-integration S8: комментарий обязателен, но любой длины (decision_comment_min = 1, миграции 014 и 015)
    r = c.post(f"/api/vacancy/{vid}/close", json={"comment": "  "}, headers=h)
    assert r.status_code == 422 and "1" in r.json()["message"]
    with pytest.raises(psycopg.errors.CheckViolation):
        with conn.transaction():
            db.run(conn, "UPDATE vacancy SET state = 'closed', close_comment = ' ' WHERE id = %s", (vid,))
    r = c.post(f"/api/vacancy/{vid}/close", json={"comment": LONG, "keep_sourcing": True}, headers=h)
    assert r.json()["state"] == "closed"
    v = db.one(conn, "SELECT state, keep_sourcing, closed_by, closed_at FROM vacancy WHERE id = %s", (vid,))
    assert v["keep_sourcing"] is True and v["closed_by"] == uid and v["closed_at"]
    assert c.post(f"/api/vacancy/{vid}/close", json={"comment": LONG}, headers=h).status_code == 409
    assert c.get("/api/vacancies").json()["closed"][0]["id"] == vid


def test_s38_reopen(conn, api, prof):
    c, h, uid = api()
    vid = create(c, h, prof).json()["id"]
    c.post(f"/api/vacancy/{vid}/close", json={"comment": LONG, "keep_sourcing": True}, headers=h)
    r = c.post(f"/api/vacancy/{vid}/reopen", json={}, headers=h)
    assert r.json()["state"] == "open"
    assert db.val(conn, "SELECT state FROM vacancy WHERE id = %s", (vid,)) == "open"
    a = db.one(conn, "SELECT action, object_type FROM audit_log WHERE object_id = %s AND user_id = %s", (vid, uid))
    assert a == {"action": "edit", "object_type": "vacancy"}
    assert c.post(f"/api/vacancy/{vid}/reopen", json={}, headers=h).status_code == 409


def test_s12_responsible_and_customer(conn, api, clock):
    o = org(conn, clock.now())
    c, h, uid = api("recruiter")
    head = user(conn, "sales_head", "hiring_manager", o["units"]["u-sales"])
    assert c.get(f"/api/vacancy/defaults?role_profile_id={o['sales']['id']}").json()["hiring_manager_id"] == head
    r = c.post("/api/vacancy", json={"role_profile_id": o["sales"]["id"], "title": "МПП"}, headers=h)
    v = db.one(conn, "SELECT recruiter_id, hiring_manager_id FROM vacancy WHERE id = %s", (r.json()["id"],))
    assert v == {"recruiter_id": uid, "hiring_manager_id": head}
    nobody = c.post("/api/vacancy", json={"role_profile_id": o["eng"]["id"], "title": "Инж"}, headers=h)
    assert nobody.status_code == 422 and "заказчик" in nobody.json()["message"]
    bad = c.post("/api/vacancy", json={"role_profile_id": o["sales"]["id"], "title": "МПП", "recruiter_id": head},
                 headers=h)
    assert bad.status_code == 422
    assert {u["id"] for u in c.get("/api/staff?kind=managers").json()["items"]} >= {head}
    lst = c.get("/api/vacancies").json()["open"]
    assert any(x["hiring_manager"] == "Проверочный sales_head" for x in lst)


def test_s13_collect_rights(api):
    m, _, _ = api("hiring_manager")
    assert m.get("/api/hh/limits").status_code == 403
    r, _, _ = api("recruiter")
    assert r.get("/api/hh/limits").status_code != 403


# ------------------------------------------------------------------ funnel-report T7, S14: пауза вакансии

D0 = datetime(2026, 11, 3, 9, 0, tzinfo=UTC)


def at(days, hour=9):
    return D0 + timedelta(days=days, hours=hour - 9)


@pytest.fixture
def vac(conn, prof):
    rec = user(conn, "rec", "recruiter")
    return {"id": vacancies.create(conn, prof["id"], prof["title"], rec, hiring_manager_id=BOSS["id"]), "rec": rec}


def pauses(conn, vid):
    return db.rows(conn, """SELECT kind, from_date, to_date, by FROM ops.vacancy_pause
                            WHERE vacancy_id = %s ORDER BY id""", (vid,))


def state(conn, vid):
    return db.val(conn, "SELECT state FROM vacancy WHERE id = %s", (vid,))


def test_s14_pause_and_resume_write_pause_days(conn, vac):
    vid, rec = vac["id"], vac["rec"]
    assert vacancies.pause(conn, vid, rec, at(2)) == "on_hold"
    assert state(conn, vid) == "on_hold"
    assert pauses(conn, vid) == [{"kind": "pause", "from_date": date(2026, 11, 5), "to_date": None, "by": rec}]
    with pytest.raises(vacancies.Conflict):
        vacancies.pause(conn, vid, rec, at(3))
    assert vacancies.resume(conn, vid, rec, at(8)) == "open"
    assert state(conn, vid) == "open"
    assert pauses(conn, vid) == [{"kind": "pause", "from_date": date(2026, 11, 5), "to_date": date(2026, 11, 11),
                                  "by": rec}]
    with pytest.raises(vacancies.Conflict):
        vacancies.resume(conn, vid, rec, at(9))
    vacancies.pause(conn, vid, rec, at(10))                # вторая пауза — новая строка
    assert [p["from_date"] for p in pauses(conn, vid)] == [date(2026, 11, 5), date(2026, 11, 13)]
    log = db.rows(conn, """SELECT action, object_type, user_id, detail FROM audit_log
                           WHERE object_type = 'vacancy' AND object_id = %s ORDER BY id""", (vid,))
    assert [entry["detail"] for entry in log] == [{"pause": True}, {"resume": True}, {"pause": True}]
    assert {(entry["action"], entry["user_id"]) for entry in log} == {("edit", rec)}


def test_s14_on_pause_no_new_people_marks_allowed(conn, vac):
    vid, rec = vac["id"], vac["rec"]
    cid = db.val(conn, """INSERT INTO candidate (fio, retention_until) VALUES ('Вымышленный В. В.', current_date + 100)
                          RETURNING id""")
    slot = stages.enter(conn, cid, vid, rec, at(0))
    vacancies.pause(conn, vid, rec, at(1))
    other = db.val(conn, """INSERT INTO candidate (fio, retention_until)
                            VALUES ('Придуманный П. П.', current_date + 100)
                            RETURNING id""")
    with pytest.raises(stages.Conflict) as e:
        stages.enter(conn, other, vid, rec, at(2))
    assert e.value.code == "vacancy_not_open"
    assert stages.mark(conn, cid, vid, slot, "passed", rec, at(2))["next_slot"] is not None


def test_s14_pause_and_resume_moscow_day(conn, vac):
    vid, rec = vac["id"], vac["rec"]
    vacancies.pause(conn, vid, rec, datetime(2026, 11, 24, 21, 30, tzinfo=UTC))   # 00:30 25.11 по Москве
    vacancies.resume(conn, vid, rec, datetime(2026, 11, 26, 20, 59, tzinfo=UTC))  # 23:59 26.11 по Москве
    assert pauses(conn, vid)[0] | {"by": None} == {"kind": "pause", "from_date": date(2026, 11, 25),
                                                   "to_date": date(2026, 11, 26), "by": None}


def test_s14_close_moscow_day(conn, vac):
    """Закрытие в 01:30 по Москве — день закрытия и конец паузы по Москве, как у паузы и «Открыть заново»;
    иначе closed_at — вчерашний день по UTC, closed_gap и срок ведения сдвигаются на день."""
    vid, rec = vac["id"], vac["rec"]
    vacancies.pause(conn, vid, rec, datetime(2026, 12, 7, 9, 0, tzinfo=UTC))
    vacancies.close(conn, vid, LONG, rec, datetime(2026, 12, 8, 22, 30, tzinfo=UTC),   # 01:30 09.12 по Москве
                    keep_sourcing=True)
    assert db.val(conn, "SELECT closed_at FROM vacancy WHERE id = %s", (vid,)) == date(2026, 12, 9)
    assert pauses(conn, vid)[0]["to_date"] == date(2026, 12, 9)
    vacancies.reopen(conn, vid, rec, datetime(2026, 12, 9, 7, 0, tzinfo=UTC))           # 10:00 09.12 по Москве
    assert [(p["kind"], p["from_date"], p["to_date"]) for p in pauses(conn, vid)][1] == (
        "closed_gap", date(2026, 12, 9), date(2026, 12, 9))


def test_s14_pause_only_open_vacancy(conn, vac):
    vid, rec = vac["id"], vac["rec"]
    with pytest.raises(vacancies.NotFound):
        vacancies.pause(conn, vid + 999, rec, at(1))
    with pytest.raises(vacancies.Conflict):
        vacancies.resume(conn, vid, rec, at(1))              # не на паузе
    vacancies.close(conn, vid, LONG, rec, at(1), keep_sourcing=True)
    with pytest.raises(vacancies.Conflict):
        vacancies.pause(conn, vid, rec, at(2))
    with pytest.raises(vacancies.Conflict):
        vacancies.resume(conn, vid, rec, at(2))
    assert pauses(conn, vid) == []


def test_s14_close_ends_pause(conn, vac):
    vid, rec = vac["id"], vac["rec"]
    vacancies.pause(conn, vid, rec, at(2))
    assert vacancies.close(conn, vid, LONG, rec, at(6), keep_sourcing=True) == "closed"
    assert state(conn, vid) == "closed"
    assert pauses(conn, vid) == [{"kind": "pause", "from_date": date(2026, 11, 5), "to_date": date(2026, 11, 9),
                                  "by": rec}]


def test_s14_reopen_writes_closed_gap(conn, vac):
    vid, rec = vac["id"], vac["rec"]
    vacancies.close(conn, vid, LONG, rec, at(4), keep_sourcing=True)
    closed_at = db.val(conn, "SELECT closed_at FROM vacancy WHERE id = %s", (vid,))
    assert vacancies.reopen(conn, vid, rec, at(11)) == "open"
    assert pauses(conn, vid) == [{"kind": "closed_gap", "from_date": closed_at, "to_date": date(2026, 11, 14),
                                  "by": rec}]
    assert db.val(conn, "SELECT closed_at FROM vacancy WHERE id = %s", (vid,)) is None
    vacancies.pause(conn, vid, rec, at(12))                # после открытия — пауза как обычно
    assert [p["kind"] for p in pauses(conn, vid)] == ["closed_gap", "pause"]


def test_s14_reopen_cancelled_without_closed_at_no_gap(conn, vac):
    vid, rec = vac["id"], vac["rec"]
    db.run(conn, "UPDATE vacancy SET state = 'cancelled' WHERE id = %s", (vid,))
    vacancies.reopen(conn, vid, rec, at(5))
    assert pauses(conn, vid) == []


def _v120_close(conn, vid, when):
    """Как close v1.2.0 после отката: про паузы не знает — строка паузы остаётся открытой."""
    db.run(conn, """UPDATE vacancy SET state = 'closed', close_comment = %s, closed_at = %s WHERE id = %s""",
           (LONG, when.date(), vid))


def test_s14_rollback_hanging_pause_closed_on_reopen(conn, vac):
    """Откат: v1.2.0 закрыла вакансию на паузе. «Открыть заново» в v1.3.0 закрывает паузу датой закрытия —
    дни не считаются дважды (пауза и closed_gap), новая пауза не падает на EXCLUDE."""
    vid, rec = vac["id"], vac["rec"]
    vacancies.pause(conn, vid, rec, at(2))
    _v120_close(conn, vid, at(6))
    assert vacancies.reopen(conn, vid, rec, at(11)) == "open"
    assert [(p["kind"], p["from_date"], p["to_date"]) for p in pauses(conn, vid)] == [
        ("pause", date(2026, 11, 5), date(2026, 11, 9)), ("closed_gap", date(2026, 11, 9), date(2026, 11, 14))]
    assert vacancies.pause(conn, vid, rec, at(12)) == "on_hold"
    assert vacancies.resume(conn, vid, rec, at(13)) == "open"


def test_s14_rollback_hanging_pause_closed_on_new_pause(conn, vac):
    """Откат: v1.2.0 закрыла вакансию на паузе и открыла заново. Новая пауза в v1.3.0 закрывает висящую датой этого
    открытия и не падает 500."""
    vid, rec = vac["id"], vac["rec"]
    vacancies.pause(conn, vid, rec, at(2))
    _v120_close(conn, vid, at(6))
    db.run(conn, "UPDATE vacancy SET state = 'open', closed_at = NULL, closed_by = NULL WHERE id = %s", (vid,))
    db.run(conn, """INSERT INTO audit_log (user_id, action, object_type, object_id, detail, at)
                    VALUES (%s, 'edit', 'vacancy', %s, '{"reopen": true}', %s)""", (rec, vid, at(8)))
    assert vacancies.pause(conn, vid, rec, at(12)) == "on_hold"
    assert [(p["kind"], p["from_date"], p["to_date"]) for p in pauses(conn, vid)] == [
        ("pause", date(2026, 11, 5), date(2026, 11, 11)), ("pause", date(2026, 11, 15), None)]
    assert vacancies.resume(conn, vid, rec, at(13)) == "open"


def test_in_work_counts_open_stages_of_pair(conn, prof, boss):
    """«В работе» по вакансии — люди с открытым этапом в ней: отказ в другой вакансии счёт не обнуляет."""
    rec = user(conn, "rec", "recruiter")
    now = datetime(2026, 11, 24, 9, 0, tzinfo=UTC)
    a = vacancies.create(conn, prof["id"], "A", rec, hiring_manager_id=boss)
    b = vacancies.create(conn, prof["id"], "B", rec, hiring_manager_id=boss)
    cid = db.val(conn, "INSERT INTO candidate (fio, retention_until) VALUES ('Вымышленный', current_date + 100) "
                       "RETURNING id")
    stages.enter(conn, cid, a, rec, now)
    stages.enter(conn, cid, b, rec, now)
    stages.mark(conn, cid, a, 1, "refused", rec, now, reason="conditions")     # статус — отказ, но в B он на этапе
    got = {v["title"]: v["in_work"] for v in vacancies.listing(conn)["open"]}
    assert got == {"A": 0, "B": 1}


# ------------------------------------------------------------------ hh-integration S9: закрытие и наблюдение

def close(c, h, vid, **kw):
    return c.post(f"/api/vacancy/{vid}/close", json={"comment": "нашли", **kw}, headers=h)


def sourcing_changes(conn):
    return db.rows(conn, """SELECT before, after, applied_by, note FROM agent_change
                            WHERE kind = 'source' AND after ? 'role_code' ORDER BY id""")


def test_s9_last_vacancy_close_requires_keep_sourcing(conn, api, prof):
    c, h, uid = api()
    vid = create(c, h, prof).json()["id"]
    r = close(c, h, vid)
    assert r.status_code == 422 and "поиск" in r.json()["message"]
    assert db.val(conn, "SELECT state FROM vacancy WHERE id = %s", (vid,)) == "open"
    r = close(c, h, vid, keep_sourcing=False)
    assert r.status_code == 200 and r.json() == {"state": "closed", "sourcing": False}
    assert db.val(conn, "SELECT keep_sourcing FROM vacancy WHERE id = %s", (vid,)) is False
    assert profiles.paused_codes(conn) == {prof["code"]}
    ch = sourcing_changes(conn)
    assert len(ch) == 1 and ch[0]["applied_by"] == uid
    assert ch[0]["before"] == {"role_code": prof["code"], "sourcing": True}
    assert ch[0]["after"] == {"role_code": prof["code"], "sourcing": False, "vacancy_id": vid}
    assert "остановлен" in ch[0]["note"]


def test_s9_keep_sourcing_yes_keeps_role(conn, api, prof):
    c, h, _ = api()
    vid = create(c, h, prof).json()["id"]
    assert close(c, h, vid, keep_sourcing=True).json() == {"state": "closed", "sourcing": True}
    assert profiles.paused_codes(conn) == set() and sourcing_changes(conn) == []


def test_s9_other_open_vacancy_no_question(conn, api, prof):
    """Есть другая открытая или на паузе вакансия должности — вопрос не задаётся, поиск продолжается."""
    c, h, uid = api()
    first = create(c, h, prof).json()["id"]
    second = create(c, h, prof, title="Вторая").json()["id"]
    vacancies.pause(conn, second, uid, datetime.now(UTC))
    assert close(c, h, first).json() == {"state": "closed", "sourcing": True}
    assert db.val(conn, "SELECT keep_sourcing FROM vacancy WHERE id = %s", (first,)) is True
    r = close(c, h, second)                               # теперь последняя — без ответа нельзя
    assert r.status_code == 422
    assert close(c, h, second, keep_sourcing=False).json() == {"state": "closed", "sourcing": False}


def test_s9_new_vacancy_and_reopen_resume_sourcing(conn, api, prof):
    c, h, uid = api()
    vid = create(c, h, prof).json()["id"]
    close(c, h, vid, keep_sourcing=False)
    r = create(c, h, prof, title="Снова")
    assert r.json()["sourcing_resumed"] is True and profiles.paused_codes(conn) == set()
    ch = sourcing_changes(conn)
    assert len(ch) == 2 and ch[1]["after"] == {"role_code": prof["code"], "sourcing": True,
                                               "vacancy_id": r.json()["id"]}
    assert "включён" in ch[1]["note"] and ch[1]["applied_by"] == uid
    assert create(c, h, prof, title="Третья").json()["sourcing_resumed"] is False
    assert len(sourcing_changes(conn)) == 2
    # «Открыть заново» последней закрытой с «нет» тоже включает поиск
    close(c, h, r.json()["id"], keep_sourcing=True)
    third = db.val(conn, "SELECT max(id) FROM vacancy")
    close(c, h, third, keep_sourcing=False)
    assert profiles.paused_codes(conn) == {prof["code"]}
    re = c.post(f"/api/vacancy/{vid}/reopen", json={}, headers=h)
    assert re.json() == {"state": "open", "sourcing_resumed": True}
    assert profiles.paused_codes(conn) == set() and len(sourcing_changes(conn)) == 4


def test_s9_paused_codes_by_last_closed(conn, prof):
    """Пауза — по последней закрытой вакансии должности; открытая или на паузе любой версии профиля снимает её."""
    assert profiles.paused_codes(conn) == set()
    closed_vacancy(conn, prof, keep_sourcing=False, closed_at=date(2026, 11, 1))
    assert profiles.paused_codes(conn) == {prof["code"]}
    later = closed_vacancy(conn, prof, keep_sourcing=True, closed_at=date(2026, 11, 20))
    assert profiles.paused_codes(conn) == set()
    db.run(conn, "UPDATE vacancy SET keep_sourcing = false WHERE id = %s", (later,))
    info = profiles.paused(conn)[prof["code"]]
    assert info == {"vacancy_id": later, "title": "Закрытая вакансия", "closed_at": date(2026, 11, 20)}
    v2 = profile(conn, version="1.1")                    # новая версия того же кода
    db.run(conn, "INSERT INTO vacancy (role_profile_id, title, state) VALUES (%s, 'В работе', 'on_hold')",
           (v2["id"],))
    assert profiles.paused_codes(conn) == set()


def test_s9_listing_flags(conn, api, prof):
    """Чип «поиск остановлен» — на карточке закрытой вакансии и в «Базе должностей»."""
    c, h, _ = api()
    vid = create(c, h, prof).json()["id"]
    close(c, h, vid, keep_sourcing=False)
    closed = c.get("/api/vacancies").json()["closed"][0]
    assert closed["keep_sourcing"] is False and closed["sourcing_paused"] is True
    row = next(p for p in c.get("/api/profiles").json()["items"] if p["code"] == prof["code"])
    assert row["sourcing_paused"]["vacancy_id"] == vid and row["sourcing_paused"]["title"] == prof["title"]



@pytest.mark.parametrize("last_answer", [False, True])
def test_s9_two_closed_same_day_last_by_time(conn, prof, last_answer):
    """Ревью M1: две вакансии одной должности закрыты в один день — «последняя закрытая» по времени закрытия,
    а не по id: ответ последней («нет» или «да») действует при любом порядке id."""
    rec = user(conn, "rec", "recruiter")
    small = vacancies.create(conn, prof["id"], prof["title"], rec, hiring_manager_id=BOSS["id"])
    big = vacancies.create(conn, prof["id"], "Вторая", rec, hiring_manager_id=BOSS["id"])
    day = datetime(2026, 12, 8, 7, tzinfo=UTC)
    for i, (first, last) in enumerate([(big, small), (small, big)]):
        if i:
            vacancies.reopen(conn, first, rec, day + timedelta(hours=4))
            vacancies.reopen(conn, last, rec, day + timedelta(hours=4))
        # первая закрыта при открытой второй, но с явным противоположным ответом
        vacancies.close(conn, first, "нашли", rec, day + timedelta(hours=1 + 4 * i), keep_sourcing=not last_answer)
        vacancies.close(conn, last, "нашли", rec, day + timedelta(hours=3 + 4 * i), keep_sourcing=last_answer)
        assert (prof["code"] in profiles.paused_codes(conn)) is (not last_answer), (first, last)
        if not last_answer:
            assert profiles.paused(conn)[prof["code"]]["vacancy_id"] == last
