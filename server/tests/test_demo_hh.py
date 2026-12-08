"""T11 hh-integration: сквозной прогон scripts/demo_hh.py (ядро run_demo) на базе тестов и стенд экранов — заглушка
hh внутри процесса: связь вакансии, два опроса откликов (новые, повторные, предел полных резюме), отказ hh, общий
итог, закладка, закрытие с «нет», досье с должностью, поиск по фамилии (S1–S11). Сеть не используется."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from hr import auth, config, db

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "demo_hh.py"


def _demo():
    spec = importlib.util.spec_from_file_location("demo_hh", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def demo(monkeypatch):
    mod = _demo()
    for k, v in mod.offline_env().items():
        monkeypatch.setenv(k, v)
    config.get_config.cache_clear()
    yield mod
    config.get_config.cache_clear()


EXPECTED = (
    "S1 список вакансий hh", "S1 связь сохранена", "S1 одна вакансия hh — одна вакансия портала",
    "S1 hh_link в списке вакансий", "S1 отвязка",
    "S2 первый опрос — новые на «Отобранных»", "S2 отклики до связи не берутся", "S2 пометка «отклик hh»",
    "S2 кандидат с ФИО и ответственным", "S2 сигнал человека → взят", "S2 второй опрос — повтор без записи",
    "S2 предел полных резюме", "S2 к hh только GET", "S2 отчёт: отклики в первой строке",
    "S3 общий итог: сохранены и нет", "S3 на hh ничего не отправляется",
    "S4 hh не отвечает — прогон пропущен, причина в «Схеме»", "S4 остальное работает",
    "S4 после восстановления — снова собирает", "S4 архив hh — причина у связи",
    "S6 превью без запроса к hh", "S6 «Добавить» — 1 просмотр, «добавлен с hh»", "S6 уже в воронке — без списания",
    "S6 новое резюме — новый человек", "S7 не резюме — bad_resume_id", "S7 предел просмотров",
    "S7 резюме скрыто — resume_gone", "S7 без входа — 401",
    "S8 закрытие — 1 знак", "S8 «не наш» — 3 знака", "S8 «Другое» — 1 знак",
    "S9 последняя вакансия — без ответа 422", "S9 «нет» — поиск остановлен", "S9 «Сегодня» без должности на паузе",
    "S9 новая вакансия включает поиск",
    "S10 переоценка: не засчитанный сигнал снят", "S10 досье из вакансии — её должность",
    "S10 не засчитана — counted false", "S10 «Сегодня» — должность с наибольшим баллом",
    "S11 по фамилии — отклик hh", "S11 ё = е", "S11 руководителю — 403", "S11 короткий запрос — 422",
    "S11 журнал без запроса", "вход по паролю")


def test_s1_s11_demo_hh_matches_reference(conn, conn_factory, demo):
    lines: list[str] = []
    out = demo.run_demo(conn_factory, say=lines.append)
    text = "\n".join(lines)

    assert out["mismatch"] == [], text
    assert out["checks"] and all(out["checks"].values()), {k: v for k, v in out["checks"].items() if not v}
    for name in EXPECTED:
        assert name in out["checks"], name

    # заглушка: к hh только GET, ни одного запроса мимо неё (conftest запрещает сеть)
    stub = out["stub"]
    assert stub.calls and {m for m, _, _ in stub.calls} == {"GET"}
    # S2: отклики — кандидаты с пометкой «отклик hh», закладка — «добавлен с hh»
    origins = {r["origin"]: r["n"] for r in db.rows(
        conn, "SELECT origin, count(*) AS n FROM ops.candidate_vacancy GROUP BY origin")}
    assert origins["hh_response"] == demo.REFERENCE["report_v1"]["selected"][0]
    assert origins["hh_bookmark"] == 2
    # S9: должность продаж на паузе — стенд показывает «поиск остановлен»
    assert db.val(conn, "SELECT count(*) FROM vacancy WHERE state = 'closed' AND NOT keep_sourcing") == 2
    # S11: в журнале поиска нет текста запроса
    for d in db.rows(conn, "SELECT detail FROM audit_log WHERE action = 'search'"):
        assert set(d["detail"]) == {"by", "found"}
    for s in ("Опрос откликов", "Эталон: совпадает", "Проверки сценариев"):
        assert s in text, s
    assert out["logins"] and out["password"]


def test_stand_serves_stub_hh_without_network(conn, conn_factory, demo, monkeypatch):
    """Стенд: get_hh_http подменён заглушкой (вакансии hh, резюме по любому id, отказы по особым id); после прогона
    вход по паролю, список вакансий hh и закладка работают в браузере без сети и без настоящих ключей."""
    from fastapi.testclient import TestClient

    from hr.main import app, get_clock, get_conn_factory
    out = demo.run_demo(conn_factory, say=lambda s: None)
    stub = out["stub"]
    demo.stand(stub)
    app.dependency_overrides[get_conn_factory] = lambda: conn_factory
    try:
        assert get_clock not in app.dependency_overrides          # стенд живёт по настоящим часам
        c = TestClient(app, base_url="https://localhost:8000")
        r = c.post("/api/login", json={"login": "demo_rec1", "password": out["password"]},
                   headers={"Origin": "http://localhost:8000"})
        assert r.status_code == 200, r.text
        h = {"Origin": "http://localhost:8000", auth.CSRF_HEADER: r.json()["csrf"]}
        n = len(stub.calls)
        hv = c.get("/api/hh/vacancies")
        assert hv.status_code == 200 and len(hv.json()) >= 10                     # «Найти по названию» от 10
        assert len(stub.calls) > n
        rid = demo.stand_rid("new")
        p = c.get(f"/api/hh/resume/{rid}")
        assert p.status_code == 200 and p.json()["known"] is False
        vid = out["vacancies"]["v2"]
        ra = c.post(f"/api/hh/resume/{rid}/add", json={"vacancy_id": vid}, headers=h)
        assert ra.status_code == 200, ra.text
        assert c.post(f"/api/hh/resume/{demo.stand_rid('gone')}/add", json={"vacancy_id": vid},
                      headers=h).status_code == 404
        r = c.post(f"/api/hh/resume/{demo.stand_rid('limit')}/add", json={"vacancy_id": vid}, headers=h)
        assert r.status_code == 429 and r.json()["error"] == "view_limit"
        assert {m for m, _, _ in stub.calls} == {"GET"}
    finally:
        app.dependency_overrides.clear()


def test_stand_hh_down_schema_shows_skipped_poll(conn, conn_factory, demo):
    """--hh-down: после сценария заглушка «hh не отвечает» — в «Схеме» опрос откликов пропущен с причиной (S4)."""
    out = demo.run_demo(conn_factory, say=lambda s: None, hh_down=True)
    assert out["stub"].down and not out["mismatch"] and all(out["checks"].values())
    last = db.one(conn, "SELECT ok, error FROM ops.job_run WHERE job = 'collect_hh_responses' ORDER BY id DESC LIMIT 1")
    assert last == {"ok": False, "error": "hh не отвечает"}


def test_main_refuses_not_demo_database(demo, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u@127.0.0.1:1/ruware_hr")
    assert demo.main([]) == 2
    assert "_demo" in capsys.readouterr().out


def test_offline_env_has_no_real_keys(demo):
    env = demo.offline_env()
    assert env["HH_API"] == "https://api.hh.ru" and env["HH_REFRESH_TOKEN"] == "" and env["LLM_BASE_URL"] == ""
    assert env["SECRETS_KEY"] != demo.offline_env()["SECRETS_KEY"]                # ключи — свои на каждый запуск
    assert env["SESSION_KEY"] != demo.offline_env()["SESSION_KEY"]
