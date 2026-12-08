"""T4 workplace: «Сегодня» — сигналы, подтверждения, зависшие, встречи (S4, S5, S36, S37)."""
from datetime import timedelta

from factories import closed_vacancy, hh_item, profile, source

from hr import db, stages
from hr.normalize import normalize
from hr.pipeline import process


def person(conn, clock, rid="a1", **kw):
    it = hh_item(id=rid, **kw)
    r = process(conn, source(conn, "hh"), normalize("hh", it), it, clock.now())
    return r.person_id or db.val(conn, "INSERT INTO person (label) VALUES ('Инженер, Краснодар') RETURNING id")


def alert(conn, pid, prof, headline="Новый в поле зрения: 88"):
    return db.val(conn, """INSERT INTO alert (person_id, role_profile_id, reason, headline)
                           VALUES (%s, %s, 'new_high_score', %s) RETURNING id""", (pid, prof["id"], headline))


def candidate(conn, pid, status="first_message_sent", silent_days=6):
    cid = db.val(conn, """INSERT INTO candidate (person_id, fio, status, retention_until, last_contact_at)
                          VALUES (%s, 'Кандидат К. К.', %s, current_date + 1000, now() - %s * interval '1 day')
                          RETURNING id""", (pid, status, silent_days))
    db.run(conn, "UPDATE person SET candidate_id = %s WHERE id = %s", (cid, pid))
    return cid


def test_s05_empty_day(api):
    c, _, _ = api()
    r = c.get("/api/today")
    assert r.status_code == 200
    assert r.json() == {"signals": [], "actions": [], "stalled": [], "meetings": [], "handoffs": []}


def test_s04_signals_with_card_and_limit(conn, clock, api):
    prof = profile(conn)
    db.run(conn, "UPDATE settings SET value = '2' WHERE key = 'daily_cards_limit'")
    pids = [person(conn, clock, rid=f"r{i}") for i in range(3)]
    for p in pids:
        alert(conn, p, prof)
    c, _, _ = api()
    sig = c.get("/api/today").json()["signals"]
    assert len(sig) == 2, "не больше daily_cards_limit"
    card = sig[0]
    assert {"alert_id", "person_id", "name", "label", "photo", "score", "headline", "role_title"} <= set(card)
    assert card["label"] and card["photo"] is False and card["headline"].startswith("Новый")


def test_name_shown_when_hh_gave_it(conn, clock, api):
    prof = profile(conn)
    alert(conn, person(conn, clock, rid="named", last_name="Петров", first_name="Пётр"), prof)
    c, _, _ = api()
    assert c.get("/api/today").json()["signals"][0]["name"] == "Петров Пётр"


def test_name_hidden_when_hh_hid_it(conn, clock, api):
    prof = profile(conn)
    alert(conn, person(conn, clock, rid="anon", last_name=None, first_name=None), prof)
    c, _, _ = api()
    card = c.get("/api/today").json()["signals"][0]
    assert card["name"] is None and card["label"]


def test_s04_actions_waiting_for_approval(conn, clock, api):
    pid = person(conn, clock)
    db.run(conn, "INSERT INTO action_queue (kind, person_id, payload) VALUES ('first_message', %s, %s)",
           (pid, db.j({"text": "Здравствуйте"})))
    db.run(conn, "INSERT INTO action_queue (kind, person_id, state) VALUES ('follow_up', %s, 'executed')", (pid,))
    c, _, _ = api()
    acts = c.get("/api/today").json()["actions"]
    assert [a["kind"] for a in acts] == ["first_message"] and acts[0]["person_id"] == pid


def test_s37_stalled(conn, clock, api):
    cid = candidate(conn, person(conn, clock), silent_days=6)
    candidate(conn, person(conn, clock, rid="fresh"), silent_days=1)
    c, _, _ = api()
    st = c.get("/api/today").json()["stalled"]
    assert [s["candidate_id"] for s in st] == [cid] and st[0]["days_silent"] >= 5


def test_stalled_rows_carry_open_stages(conn, clock, api):
    """funnel-report T12: у зависшего — открытые этапы по вакансиям: «Закрыть» отмечает отказ через stages.mark."""
    prof = profile(conn)
    cid = candidate(conn, person(conn, clock), silent_days=6)
    vid = db.val(conn, """INSERT INTO vacancy (role_profile_id, title, headcount, state, opened_at)
                          VALUES (%s, 'Вымышленная вакансия', 1, 'open', current_date) RETURNING id""", (prof["id"],))
    c, _, uid = api()
    assert c.get("/api/today").json()["stalled"][0]["stages"] == []
    stages.enter(conn, cid, vid, uid, clock.now())
    db.run(conn, "UPDATE candidate SET status = 'replied' WHERE id = %s", (cid,))   # статус «зависшего»
    got = c.get("/api/today").json()["stalled"][0]["stages"]
    assert got == [{"vacancy_id": vid, "vacancy_title": "Вымышленная вакансия", "slot": 1,
                    "report_row": "selected", "stage": "Отобранные резюме"}]


def test_stalled_by_open_stage_when_refused_elsewhere(conn, clock, api):
    """«Зависли» — по открытому этапу пары: отказ в одной вакансии не прячет человека, стоящего на этапе в другой."""
    prof = profile(conn)
    cid = candidate(conn, person(conn, clock), status="new", silent_days=0)
    a, b = (db.val(conn, """INSERT INTO vacancy (role_profile_id, title, headcount, state, opened_at)
                            VALUES (%s, %s, 1, 'open', current_date) RETURNING id""", (prof["id"], t)) for t in "AB")
    c, _, uid = api()
    for vid in (a, b):
        stages.enter(conn, cid, vid, uid, clock.now())
    stages.mark(conn, cid, b, 1, "passed", uid, clock.now())                    # написали в B
    stages.mark(conn, cid, a, 1, "refused", uid, clock.now(), reason="conditions")
    db.run(conn, "UPDATE candidate SET last_contact_at = now() - interval '6 days' WHERE id = %s", (cid,))
    [row] = [r for r in c.get("/api/today").json()["stalled"] if r["candidate_id"] == cid]
    assert [(s["vacancy_id"], s["report_row"]) for s in row["stages"]] == [(b, "contact")]


def test_s36_meetings_today_and_tomorrow(conn, clock, api):
    cid = candidate(conn, person(conn, clock), silent_days=0)
    for delta in (timedelta(hours=2), timedelta(days=1, hours=1), timedelta(days=3)):
        db.run(conn, "INSERT INTO interview (candidate_id, kind, scheduled_at) VALUES (%s, 'phone', %s)",
               (cid, clock.now() + delta))
    c, _, _ = api()
    meet = c.get("/api/today").json()["meetings"]
    assert len(meet) == 2 and meet[0]["scheduled_at"] < meet[1]["scheduled_at"]
    assert meet[0]["kind"] == "phone" and meet[0]["person_id"]


def test_signal_card_has_resume_summary(conn, clock, api):
    prof = profile(conn)
    alert(conn, person(conn, clock, rid="sum", salary={"amount": 180000, "currency": "RUR"},
                       relocation={"type": {"id": "relocation_possible"}}), prof)
    c, _, _ = api()
    card = c.get("/api/today").json()["signals"][0]
    s = card["summary"]
    assert s["exp_years"] and s["salary_expect"] == 180000 and s["relocation_ready"] is True
    assert s["employer_current"] and s["skills"][:1] == ["Altium Designer"] and len(s["skills"]) <= 5
    assert "updated_at_src" in s


def test_s9_paused_role_signals_hidden(conn, clock, api):
    """hh-integration S9: сигналы по должности на паузе в «Сегодня» не показываются; новая вакансия — снова видны."""
    eng = profile(conn)
    otk = profile(conn, code="otk", title="Инженер ОТК", dept="qc", keywords=["AQL"])
    a, b = person(conn, clock, rid="p1"), person(conn, clock, rid="p2")
    db.run(conn, "DELETE FROM alert")
    alert(conn, a, eng)
    alert(conn, b, otk)
    closed_vacancy(conn, eng, keep_sourcing=False)
    c, _, _ = api()
    assert [s["person_id"] for s in c.get("/api/today").json()["signals"]] == [b]
    db.run(conn, "INSERT INTO vacancy (role_profile_id, title) VALUES (%s, 'Снова')", (eng["id"],))
    assert {s["person_id"] for s in c.get("/api/today").json()["signals"]} == {a, b}


def test_s10_signal_role_with_highest_score(conn, clock, api):
    """hh-integration S10: «Сегодня» отдаёт должность сигнала; у человека с сигналами по нескольким
    должностям — с наибольшим match.score."""
    eng = profile(conn)
    otk = profile(conn, code="otk", title="Инженер ОТК", dept="qc", keywords=["AQL"])
    a = person(conn, clock, rid="p1")
    b = db.val(conn, "INSERT INTO person (label) VALUES ('Инженер ОТК, Краснодар') RETURNING id")
    db.run(conn, "DELETE FROM alert")
    db.run(conn, "UPDATE match SET score = 50 WHERE role_profile_id = %s", (otk["id"],))
    db.run(conn, "UPDATE match SET score = 90 WHERE role_profile_id = %s", (eng["id"],))
    alert(conn, a, otk)
    alert(conn, a, eng)
    alert(conn, b, otk)
    c, _, _ = api()
    sig = c.get("/api/today").json()["signals"]
    by = {(s["person_id"], s["role_profile_id"]): s["focus_role_profile_id"] for s in sig}
    assert by == {(a, otk["id"]): eng["id"], (a, eng["id"]): eng["id"], (b, otk["id"]): otk["id"]}
