"""T2 hh-integration: клиент hh — общий шлюз ops.rate_gate, ссылки из ответа, вакансии и отклики, коды отказов
(S1, S2, S4). Сеть не используется: всё на заглушках."""
from __future__ import annotations

import ast
import threading
import time
from datetime import timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from conftest import DSN
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from hr import config, db, hh, jobs, photos
from hr.clock import Clock
from hr.http import PageBudget, RateLimiter

HR = Path(__file__).resolve().parent.parent / "hr"


@pytest.fixture(autouse=True)
def hh_env(monkeypatch, conn, clock):
    monkeypatch.setenv("SECRETS_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("HH_CLIENT_ID", "cid")
    monkeypatch.setenv("HH_CLIENT_SECRET", "csecret")
    monkeypatch.setenv("HH_EMPLOYER_ID", "777")
    monkeypatch.setenv("HH_REDIRECT_URI", "https://hr.test/api/oauth/hh/callback")
    config.get_config.cache_clear()
    hh.store_tokens(conn, {"access_token": "AT", "refresh_token": "RT", "expires_in": 30 * 86400}, "777",
                    clock.now())
    yield
    config.get_config.cache_clear()


def hh_error(status: int, value: str, type_: str = "x") -> httpx.Response:
    return httpx.Response(status, json={"errors": [{"type": type_, "value": value}]})


GROUPS = {"1": "работа с откликами", "2": "вакансии", "3": "резюме с откликом", "4": "просмотр резюме"}


class FakeHH:
    """Заглушка api.hh.ru: вакансии компании, отклики, коллекции, резюме, проверка доступа; reply — ответ на всё
    остальное (кроме /token), чтобы проверить отказы."""

    def __init__(self, groups=("1", "3", "4"), reply: httpx.Response | None = None):
        self.groups, self.reply = set(groups), reply
        self.calls: list[tuple[str, str, dict]] = []
        self.n = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        p, q = req.url.path, dict(req.url.params)
        self.calls.append((req.method, p, q))
        if p == "/token":
            self.n += 1
            return httpx.Response(200, json={"access_token": f"AT{self.n}", "refresh_token": f"RT{self.n}",
                                             "expires_in": 1209600})
        if req.url.host == "img.hhcdn.ru":
            from test_photos import big_jpeg
            return httpx.Response(200, content=big_jpeg(80, 100), headers={"content-type": "image/jpeg"})
        if self.reply is not None:
            return self.reply
        if p == "/me":
            return httpx.Response(200, json={"is_employer": True, "employer": {"id": "777"}, "manager": {"id": "55"}})
        if p.endswith("/method_access"):
            return httpx.Response(200, json={"items": [
                {"id": g, "description": d, "access": {"has_access": g in self.groups}} for g, d in GROUPS.items()]})
        if p.endswith("/payable_api_actions/active"):
            return httpx.Response(200, json={"items": []})
        if p.endswith("/limits/resume"):
            return httpx.Response(200, json={"left": {"resume_view": 490}})
        if p == "/resumes":
            return httpx.Response(200, json={"items": [], "found": 0})
        if p == "/employers/777/vacancies/active":
            page = int(q.get("page", 0))
            return httpx.Response(200, json={"items": [{"id": str(9001 + page), "name": f"Вакансия {page}",
                                                        "counters": {"invitations_and_responses": 3}}],
                                             "pages": 2, "page": page, "found": 2})
        if p == "/negotiations":
            return httpx.Response(200, json={"collections": [
                {"id": "response", "url": f"https://api.hh.ru/negotiations/response?vacancy_id={q['vacancy_id']}",
                 "counters": {"total": 1}}]})
        if p == "/negotiations/response":
            return httpx.Response(200, json={"items": [{"id": "n1", "resume": {
                "id": "r1", "url": "https://api.hh.ru/resumes/r1?topic_id=n1&vacancy_id=9001"}}], "pages": 1})
        if p == "/resumes/r1":
            return httpx.Response(200, json={"id": "r1"})
        if p == "/suggests/areas":
            return httpx.Response(200, json={"items": [{"id": "237", "text": "Сочи"}]})
        return httpx.Response(404)

    def client(self, wrap=None):
        return httpx.Client(transport=httpx.MockTransport(wrap or self),
                            headers={"User-Agent": "RuwareHR/1.0 (t@t)"})


def api_of(conn_factory, fake, clock, limiter=None, transport=None):
    return hh.Api(conn_factory, fake.client(transport), clock, limiter or RateLimiter(clock),
                  PageBudget(100, jobs.JobStats()))


# ------------------------------------------------------------------ шлюз ops.rate_gate (AD-9)

def test_s04_two_connections_never_send_two_requests_in_one_second():
    """Два процесса — два соединения, у каждого свой ограничитель: между проходами шлюза не меньше секунды."""
    passed: list[float] = []

    def worker():
        with psycopg.connect(DSN, row_factory=dict_row) as c:
            hh.gate(c, RateLimiter(Clock()))
            c.commit()
            passed.append(time.monotonic())

    try:
        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert len(passed) == 2
        assert abs(passed[1] - passed[0]) >= 0.95, "второй процесс прошёл шлюз в ту же секунду"
    finally:
        with psycopg.connect(DSN, autocommit=True) as c:
            c.execute("UPDATE ops.rate_gate SET last_at = '-infinity' WHERE source = 'hh'")


def test_s04_separate_limiters_share_the_gate(conn_factory, clock):
    """Свой RateLimiter у каждого процесса раньше пропускал запрос сразу; общий шлюз держит секунду."""
    fake = FakeHH()
    at: list = []

    def stamp(req):
        at.append(clock.now())
        return fake(req)

    api_of(conn_factory, fake, clock, transport=stamp).get("/me")
    api_of(conn_factory, fake, clock, transport=stamp).get("/me")
    assert at[1] - at[0] >= timedelta(seconds=1)


class GateCheck:
    """Обёртка заглушки: каждый запрос должен пройти шлюз — ops.rate_gate.last_at сдвинулся с прошлого запроса."""

    def __init__(self, conn, inner):
        self.conn, self.inner, self.last = conn, inner, "-infinity"
        self.ungated: list[str] = []
        self.seen: list[tuple[str, str, str]] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        at = db.val(self.conn, "SELECT last_at::text FROM ops.rate_gate WHERE source = 'hh'")
        if at == self.last:
            self.ungated.append(f"{req.method} {req.url.host}{req.url.path}")
        self.last = at
        self.seen.append((req.method, req.url.host, req.url.path))
        return self.inner(req)


def test_s04_lock_every_hh_request_passes_the_gate(conn, conn_factory, clock, api):
    """Замок: все точки, откуда портал ходит к hh, проходят шлюз; к hh нет не-GET, кроме POST /token."""
    from test_photos import person_with_photo

    from hr.deps import get_hh_http
    from hr.main import app

    fake = FakeHH()
    check = GateCheck(conn, fake)
    # обновление токена + Api.get: вакансии, отклики, коллекция, резюме по ссылке
    db.run(conn, "UPDATE ops.oauth_token SET expires_at = %s", (clock.now() - timedelta(hours=1),))
    a = api_of(conn_factory, fake, clock, transport=check)
    a.vacancies()
    col = a.negotiations("9001")["collections"][0]
    item = a.collection(col["url"], 0)["items"][0]
    a.resume(item["resume"]["url"])
    hh.selftest(conn_factory, fake.client(check), clock.now(), limiter=RateLimiter(clock))
    hh.limits_today(conn_factory, fake.client(check), clock.now(), limiter=RateLimiter(clock))
    person_with_photo(conn, clock)
    photos.fetch_photos(conn_factory, http=fake.client(check), clock=clock, limiter=RateLimiter(clock))
    # маршруты: остаток лимита, подсказка регионов, возврат OAuth
    app.dependency_overrides[get_hh_http] = lambda: fake.client(check)
    c, _, _ = api()
    assert c.get("/api/hh/limits").status_code == 200
    assert c.get("/api/hh/areas", params={"q": "Соч"}).status_code == 200
    from test_hh_oauth import state_of
    st = state_of(hh.auth_link(conn, clock.now()))
    assert TestClient(app, base_url="https://localhost:8000").get(
        "/api/oauth/hh/callback", params={"code": "c1", "state": st}).status_code == 200

    hosts = {h for _, h, _ in check.seen}
    paths = {p for _, _, p in check.seen}
    assert {"api.hh.ru", "img.hhcdn.ru"} <= hosts
    assert {"/token", "/me", "/employers/777/vacancies/active", "/negotiations", "/negotiations/response",
            "/resumes/r1", "/suggests/areas"} <= paths
    assert check.ungated == [], f"запросы мимо шлюза: {check.ungated}"
    assert {(m, p) for m, h, p in check.seen if m != "GET"} == {("POST", "/token")}


HH_CALLS = {("hh.py", "_token_request", "post"), ("hh.py", "check_employer", "get"), ("hh.py", "Api.get", "get"),
            ("hh.py", "selftest.get", "get"), ("hh.py", "limits_today.get", "get"),
            ("api/hh_collect.py", "areas", "get")}


def _direct_hh_calls() -> set[tuple[str, str, str]]:
    """Вызовы http-клиента, адрес которых собран из hh_api: (файл, функция, метод)."""
    found = set()
    for path in HR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = str(path.relative_to(HR))

        def walk(node, scope, rel=rel):
            for ch in ast.iter_child_nodes(node):
                name = scope
                if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    name = f"{scope}.{ch.name}" if scope else ch.name
                if isinstance(ch, ast.Call) and isinstance(ch.func, ast.Attribute) and ch.args \
                        and "hh_api" in ast.unparse(ch.args[0]):
                    found.add((rel, scope, ch.func.attr))
                walk(ch, name, rel)

        walk(tree, "")
    return found


def test_s04_lock_direct_hh_calls_are_known():
    """Новая точка запроса к HH_API должна войти в замок выше (и пройти шлюз); не-GET — только POST /token."""
    assert _direct_hh_calls() == HH_CALLS
    assert {c for c in HH_CALLS if c[2] != "get"} == {("hh.py", "_token_request", "post")}
    assert 'hh_api}/token"' in (HR / "hh.py").read_text(encoding="utf-8")


# ------------------------------------------------------------------ ссылки из ответа hh

@pytest.mark.parametrize("url", ["http://api.hh.ru/negotiations/response?vacancy_id=1",
                                 "https://evil.example/negotiations/response",
                                 "https://api.hh.ru.evil.example/resumes/r1",
                                 "https://api.hh.ru@evil.example/resumes/r1",
                                 "//api.hh.ru/resumes/r1", "javascript:alert(1)", "",
                                 "https://api.hh.ru:8443/resumes/r1"])
def test_s02_foreign_link_refused_without_request(conn_factory, clock, url):
    fake = FakeHH()
    with pytest.raises(hh.ForeignUrl):
        api_of(conn_factory, fake, clock).get_url(url)
    assert fake.calls == []
    assert hh.refusal(hh.ForeignUrl("x")) == "hh_unavailable"



def test_s02_explicit_default_port_same_host_allowed():
    """Ревью m9: ссылка с явным портом https по умолчанию (:443) того же хоста — та же HH_API, не чужая."""
    assert hh.api_path("https://api.hh.ru:443/resumes/r1?topic_id=5") == ("/resumes/r1", {"topic_id": "5"})

def test_s02_link_followed_with_its_query(conn_factory, clock):
    fake = FakeHH()
    a = api_of(conn_factory, fake, clock)
    assert a.resume("https://api.hh.ru/resumes/r1?topic_id=n1&vacancy_id=9001") == {"id": "r1"}
    assert a.collection("https://api.hh.ru/negotiations/response?vacancy_id=9001", 2)["items"]
    assert fake.calls[0] == ("GET", "/resumes/r1", {"topic_id": "n1", "vacancy_id": "9001"})
    assert fake.calls[1] == ("GET", "/negotiations/response", {"vacancy_id": "9001", "page": "2", "per_page": "50"})


# ------------------------------------------------------------------ вакансии и отклики

def test_s01_active_vacancies_all_accessible_all_pages(conn_factory, clock):
    fake = FakeHH()
    got = api_of(conn_factory, fake, clock).vacancies()
    assert [v["id"] for v in got] == ["9001", "9002"]
    assert [c[2] for c in fake.calls] == [{"all_accessible": "true", "per_page": "50", "page": "0"},
                                         {"all_accessible": "true", "per_page": "50", "page": "1"}]


def test_s02_negotiations_by_vacancy(conn_factory, clock):
    fake = FakeHH()
    res = api_of(conn_factory, fake, clock).negotiations("9001")
    assert fake.calls == [("GET", "/negotiations", {"vacancy_id": "9001"})]
    assert res["collections"][0]["id"] == "response"


# ------------------------------------------------------------------ отказы hh → коды спеки

@pytest.mark.parametrize("reply, code", [
    (httpx.Response(401), "hh_auth"),
    (hh_error(403, "token-revoked", "oauth"), "hh_auth"),
    (hh_error(403, "action_must_be_payed"), "hh_no_access"),
    (hh_error(403, "forbidden", "forbidden"), "hh_no_access"),
    (hh_error(429, "view_limit_exceeded", "resumes"), "view_limit"),
    (hh_error(403, "captcha_required", "captcha_required"), "hh_unavailable"),
    (httpx.Response(429), "hh_unavailable"),
    (httpx.Response(503), "hh_unavailable"),
])
def test_s04_refusal_codes(conn_factory, clock, reply, code):
    fake = FakeHH(reply=reply)
    with pytest.raises(Exception) as e:
        api_of(conn_factory, fake, clock).negotiations("9001")
    assert hh.refusal(e.value) == code
    assert hh.REFUSALS[code]


def test_s04_no_token_and_network_error_codes(conn, conn_factory, clock):
    def down(req):
        raise httpx.ConnectError("нет связи")

    with pytest.raises(httpx.HTTPError) as e:
        api_of(conn_factory, FakeHH(), clock, transport=down).vacancies()
    assert hh.refusal(e.value) == "hh_unavailable"
    db.run(conn, "DELETE FROM ops.oauth_token")
    with pytest.raises(jobs.JobNotConfigured) as e:
        api_of(conn_factory, FakeHH(), clock).vacancies()
    assert hh.refusal(e.value) == "hh_auth"
    assert set(hh.REFUSALS) == {"hh_auth", "hh_no_access", "hh_unavailable", "view_limit"}


# ------------------------------------------------------------------ selftest: группы 1 и 3

def test_s04_selftest_names_missing_response_group(conn_factory, clock):
    res = hh.selftest(conn_factory, FakeHH(groups=("3", "4")).client(), clock.now(), limiter=RateLimiter(clock))
    assert res["search_access"] is True
    assert res["responses_access"] is False
    assert res["missing_groups"] == [{"id": "1", "name": "работа с откликами"}]


def test_s04_selftest_responses_ok(conn_factory, clock):
    res = hh.selftest(conn_factory, FakeHH().client(), clock.now(), limiter=RateLimiter(clock))
    assert res["responses_access"] is True and res["missing_groups"] == []


def test_s04_cli_selftest_prints_missing_group(monkeypatch, capsys):
    from hr import cli
    monkeypatch.setattr(hh, "selftest", lambda *a, **k: {
        "search_access": True, "responses_access": False, "services": [], "views_left": None,
        "views_left_site": 490, "found": None,
        "missing_groups": [{"id": "1", "name": "работа с откликами"}, {"id": "3", "name": "резюме с откликом"}]})
    assert cli.main(["hh-selftest"]) == 1
    out = capsys.readouterr().out
    assert "Отклики hh через API: ЗАКРЫТЫ" in out and "1 «работа с откликами»" in out and "3 «резюме с откликом»" in out
