"""T9: новая версия профиля переоценивает базу (S20)."""
import pytest
from factories import hh_item, profile, source

from hr import db
from hr.normalize import normalize
from hr.pipeline import ProfileNotApproved, process, rescore_profile


def ingest(conn, it, clock):
    return process(conn, source(conn, "hh"), normalize("hh", it), it, clock.now())


def test_s20_all_people_rescored_including_dropped(conn, conn_factory, clock):
    v1 = profile(conn, version="1.0")
    a = ingest(conn, hh_item(), clock)
    other = [{"company": "КБ Север", "position": "Инженер-электронщик", "start": "2019-01-01", "end": None}]
    b = ingest(conn, hh_item(id="b2", experience=other, area={"id": "2", "name": "Новороссийск"}), clock)
    assert b.person_id != a.person_id
    db.run(conn, "UPDATE person SET watch = 'dropped' WHERE id = %s", (b.person_id,))
    v2 = profile(conn, version="1.1", keywords=["Altium", "OrCAD", "KiCad", "Eagle", "P-CAD", "Proteus"])
    stats = rescore_profile(conn_factory, v2["id"], now=clock.now())
    assert stats.seen >= 2
    for pid in (a.person_id, b.person_id):
        m = db.one(conn, "SELECT * FROM match WHERE person_id = %s AND role_profile_id = %s", (pid, v2["id"]))
        assert m and m["profile_version"] == "1.1"
    old = db.one(conn, "SELECT score FROM match WHERE person_id = %s AND role_profile_id = %s", (a.person_id, v1["id"]))
    assert old, "оценка по прежней версии остаётся историей"


def test_s20_observation_below_threshold_gets_card_under_new_version(conn, conn_factory, clock):
    profile(conn, version="1.0", title="Инженер ОТК", keywords=["AQL", "8D", "ПСИ"], donor_companies=["ОТК-Пример"],
            salary_max=90000)
    r = ingest(conn, hh_item(), clock)
    assert r.person_id is None
    v2 = profile(conn, version="1.1", title="Ведущий инженер-электронщик")
    stats = rescore_profile(conn_factory, v2["id"], now=clock.now())
    pid = db.val(conn, "SELECT person_id FROM observation WHERE id = %s", (r.observation_id,))
    assert pid and stats.persons == 1
    assert [e["kind"] for e in db.rows(conn, "SELECT kind FROM obs_event WHERE person_id = %s", (pid,))] == ["new"]


def test_s20_unapproved_version_is_refused(conn, conn_factory, clock):
    draft = profile(conn, approved=False)
    with pytest.raises(ProfileNotApproved):
        rescore_profile(conn_factory, draft["id"], now=clock.now())


def test_s20_expired_observation_not_rechecked(conn, conn_factory, clock):
    profile(conn, version="1.0", title="Инженер ОТК", keywords=["AQL"], donor_companies=["ОТК-Пример"],
            salary_max=90000)
    r = ingest(conn, hh_item(), clock)
    db.run(conn, "UPDATE observation SET retention_until = %s::date - 1 WHERE id = %s",
           (clock.now(), r.observation_id))
    v2 = profile(conn, version="1.1")
    rescore_profile(conn_factory, v2["id"], now=clock.now())
    assert db.val(conn, "SELECT person_id FROM observation WHERE id = %s", (r.observation_id,)) is None


def test_score_on_entry_equals_rescore_with_positions_in_experience(conn, conn_factory, clock):
    """Балл воспроизводим (AD-2): должность профиля только в опыте работы, не в заголовке резюме —
    балл при входе (порог, событие «new») == match == после rescore_person и rescore_profile."""
    from hr import pipeline

    v1 = profile(conn, version="1.0")
    exp = [{"company": "Болид", "position": "Ведущий инженер-электронщик", "start": "2016-01-01", "end": None}]
    it = hh_item(id="pos-1", title="Схемотехник", experience=exp)
    r = ingest(conn, it, clock)
    entry = db.val(conn, "SELECT (detail->>'score')::int FROM obs_event WHERE person_id = %s AND kind = 'new'",
                   (r.person_id,))
    match = lambda pid: db.val(conn, "SELECT score FROM match WHERE person_id = %s AND role_profile_id = %s",  # noqa: E731
                               (r.person_id, pid))
    assert entry == match(v1["id"])
    pipeline.rescore_person(conn, r.person_id)
    assert match(v1["id"]) == entry
    events = db.val(conn, "SELECT count(*) FROM obs_event")
    alerts = db.val(conn, "SELECT count(*) FROM alert")
    v2 = profile(conn, version="1.1")
    rescore_profile(conn_factory, v2["id"], now=clock.now())
    assert match(v2["id"]) == entry
    assert db.val(conn, "SELECT count(*) FROM obs_event") == events, "пересчёт не порождает событий"
    assert db.val(conn, "SELECT count(*) FROM alert") == alerts, "пересчёт не порождает сигналов"


def accountant(conn, version="1.0"):
    return profile(conn, code="accountant", title="Главный бухгалтер", dept="fin", version=version,
                   keywords=["1С", "НДС", "МСФО"], donor_companies=[])


def test_s10_rescore_all_dismisses_signals_without_core(conn, conn_factory, clock):
    """hh-integration S10: после выпуска rescore_all ставит 0 и _no_core без совпадений, такие новые сигналы —
    dismissed, итог — в agent_change."""
    from hr import tasks
    eng = profile(conn)
    acc = accountant(conn)
    pid = ingest(conn, hh_item(), clock).person_id
    db.run(conn, "DELETE FROM alert")
    db.run(conn, "UPDATE match SET score = 70, features = '{}' WHERE person_id = %s AND role_profile_id = %s",
           (pid, acc["id"]))
    bad = db.val(conn, """INSERT INTO alert (person_id, role_profile_id, reason, headline)
                          VALUES (%s, %s, 'new_high_score', 'Новый: 70') RETURNING id""", (pid, acc["id"]))
    good = db.val(conn, """INSERT INTO alert (person_id, role_profile_id, reason, headline)
                           VALUES (%s, %s, 'new_high_score', 'Новый: 90') RETURNING id""", (pid, eng["id"]))
    taken = db.val(conn, """INSERT INTO alert (person_id, role_profile_id, reason, headline, state)
                            VALUES (%s, %s, 'new_high_score', 'Старый', 'taken') RETURNING id""", (pid, acc["id"]))
    res = tasks.run("rescore_all", conn_factory, clock=clock)
    assert res.ok, res
    m = db.one(conn, "SELECT score, features FROM match WHERE person_id = %s AND role_profile_id = %s",
               (pid, acc["id"]))
    assert m["score"] == 0 and "_no_core" in m["features"]
    st = {r["id"]: r["state"] for r in db.rows(conn, "SELECT id, state FROM alert")}
    assert st == {bad: "dismissed", good: "new", taken: "taken"}
    assert db.one(conn, "SELECT decided_at FROM alert WHERE id = %s", (bad,))["decided_at"] is not None
    ch = db.one(conn, "SELECT * FROM agent_change WHERE kind = 'rescore' ORDER BY id DESC LIMIT 1")
    assert ch and ch["after"]["dismissed"] == 1 and ch["after"]["persons"] >= 1 and ch["note"]
    assert res.stats.seen >= 1 and res.stats.extra["dismissed"] == 1


def test_s10_rescore_all_scores_current_versions_only(conn, conn_factory, clock):
    from hr import tasks
    v1 = profile(conn, version="1.0")
    pid = ingest(conn, hh_item(), clock).person_id
    v2 = profile(conn, version="1.1")
    assert tasks.run("rescore_all", conn_factory, clock=clock).ok
    ids = {r["role_profile_id"] for r in db.rows(conn, "SELECT role_profile_id FROM match WHERE person_id = %s",
                                                (pid,))}
    assert {v1["id"], v2["id"]} <= ids


@pytest.mark.parametrize("busy", ["source:hh", "source:trudvsem", "job:collect_hh_responses", "job:score",
                                  "job:alerts", "job:import_files"])
def test_s10_rescore_all_shares_locks_with_collection_and_scoring(conn, conn_factory, clock, busy):
    """Ревью m3: rescore_all не идёт одновременно со сборами, откликами hh, импортом и оценкой — те пишут ту же
    match (взаимоблокировка долгих пачек). Занято — «уже идёт», ничего не пересчитано; и наоборот: пока идёт
    rescore_all, эти задачи получают «уже идёт» (общие advisory-блокировки jobs.run)."""
    from hr import jobs, tasks
    profile(conn)
    with jobs.try_lock(busy) as got:
        assert got
        res = tasks.run("rescore_all", conn_factory, clock=clock)
    assert not res.ok and res.error == "уже идёт"
    assert db.val(conn, "SELECT count(*) FROM agent_change WHERE kind = 'rescore'") == 0
    assert tasks.run("rescore_all", conn_factory, clock=clock).ok


def test_s10_rescore_profile_dismisses_signals_without_core(conn, conn_factory, clock):
    """Ревью m4: обычная переоценка профиля (после правки или утверждения) тоже гасит новые сигналы, чья должность
    теперь не засчитана (_no_core), — не только разовая rescore_all; сигналы других должностей не трогает."""
    eng = profile(conn)
    acc = accountant(conn)
    pid = ingest(conn, hh_item(), clock).person_id
    db.run(conn, "DELETE FROM alert")
    db.run(conn, "UPDATE match SET score = 70, features = '{}' WHERE person_id = %s AND role_profile_id = %s",
           (pid, acc["id"]))
    bad = db.val(conn, """INSERT INTO alert (person_id, role_profile_id, reason, headline)
                          VALUES (%s, %s, 'new_high_score', 'Новый: 70') RETURNING id""", (pid, acc["id"]))
    good = db.val(conn, """INSERT INTO alert (person_id, role_profile_id, reason, headline)
                           VALUES (%s, %s, 'new_high_score', 'Новый: 90') RETURNING id""", (pid, eng["id"]))
    rescore_profile(conn_factory, eng["id"])                 # чужая должность — сигнал бухгалтера ещё не тронут
    assert db.val(conn, "SELECT state::text FROM alert WHERE id = %s", (bad,)) == "new"
    stats = rescore_profile(conn_factory, acc["id"])
    st = {r["id"]: r["state"] for r in db.rows(conn, "SELECT id, state::text AS state FROM alert")}
    assert st == {bad: "dismissed", good: "new"}
    assert db.val(conn, "SELECT decided_at FROM alert WHERE id = %s", (bad,)) is not None
    assert stats.extra["dismissed"] == 1



def test_current_profiles_paused_codes_once(conn, monkeypatch):
    """Ревью m8: должности на паузе считаются один раз на список профилей, а не на каждый профиль."""
    from hr import pipeline
    for code in ("a1", "a2", "a3"):
        profile(conn, code=code, title=f"Должность {code}", keywords=["x"])
    calls = []
    real = pipeline.paused_codes
    monkeypatch.setattr(pipeline, "paused_codes", lambda c: calls.append(1) or real(c))
    assert len(pipeline.current_profiles(conn, collecting=True)) >= 3
    assert len(calls) == 1
