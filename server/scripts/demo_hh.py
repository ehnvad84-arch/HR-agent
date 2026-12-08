"""Сквозной прогон hh-integration (S1–S11) на заглушке hh: вымышленные вакансии, отклики и резюме, без сети и ключей.

    DATABASE_URL=postgresql://…/ruware_hr_hh_demo python scripts/demo_hh.py [--keep] [--serve PORT [--hh-down]]

Пересоздаёт схемы базы *_demo и проживает вторник 08.12.2026 через API рабочего места и задачи (внутри процесса,
часы подменены): вакансии портала связываются с вакансиями hh, два опроса откликов (новые, повторные, предел полных
резюме), отказ hh и восстановление, общий итог нескольким, добавление закладкой, закрытие с «нет», переоценка,
досье с должностью, поиск по фамилии. Итог сверяется с эталоном REFERENCE.

hh — заглушка Stub внутри процесса (httpx.MockTransport на адресе https://api.hh.ru): запросы в сеть не уходят,
окружение процесса — offline_env(): свои случайные SECRETS_KEY и SESSION_KEY, вымышленный работодатель, пустые
HH_REFRESH_TOKEN, модель, почта и телеграм. Настоящие ключи hh из server/.env скрипт не читает и не использует.

Без --keep данные прогона удаляются; с --keep база остаётся для стенда. --serve PORT — база остаётся и поднимается
портал на 127.0.0.1:PORT (uvicorn в этом же процессе, get_hh_http — заглушка): закладка, связь вакансии и отклики
проверяются в браузере. --hh-down — заглушка «hh не отвечает», в «Схеме» — пропущенный опрос откликов.
Люди, вакансии и резюме вымышлены.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import socket
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx
import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hr import auth, db  # noqa: E402
from hr.clock import Clock  # noqa: E402
from hr.db import ConnFactory  # noqa: E402

MSK = ZoneInfo("Europe/Moscow")
DAY = (2026, 12, 8)                    # вторник: опрос откликов идёт пн–пт 08:00–20:00 по Москве
HH = "https://api.hh.ru"
EMPLOYER = "770001"                    # вымышленный работодатель
PASSWORD = secrets.token_urlsafe(9)   # пароль демо-пользователей — свой на каждый прогон
ORIGIN = {"Origin": "http://localhost:8000"}

USERS = [  # логин, имя, роль — у всех один пароль прогона
    ("demo_head", "Орлова Светлана (демо)", "head_recruiter"),
    ("demo_rec1", "Кравцова Анна (демо)", "recruiter"),
    ("demo_rec2", "Белов Игорь (демо)", "recruiter"),
    ("demo_boss", "Демидов Павел (демо)", "hiring_manager"),
]
WEIGHTS = {"exp_years": 20, "keywords": 25, "title_match": 15, "donor_company": 10, "tenure": 10, "geo": 10,
           "salary": 10}
PROFILES = {  # ключ: (подразделение, название подразделения, код, должность, ключевые слова)
    "store": ("warehouse", "Склад", "storekeeper", "Кладовщик",
              ["складской учёт", "1С: Склад", "приёмка товара", "инвентаризация"]),
    "eng": ("rnd_hw", "Инженерные разработки", "engineer_hw_lead", "Ведущий инженер-электронщик",
            ["Altium", "схемотехника", "трассировка", "ЭМС"]),
    "sales": ("sales", "Продажи", "sales_project", "Менеджер проектных продаж",
              ["B2B", "тендеры", "CRM", "видеонаблюдение"]),
}

# активные вакансии компании на hh (12: у окна связи «Найти по названию» — от 10)
HH_VACANCIES = [("9101", "Кладовщик"), ("9102", "Ведущий инженер-электронщик"),
                ("9103", "Менеджер проектных продаж"), ("9104", "Монтажник слаботочных систем"),
                ("9105", "Инженер ОТК"), ("9106", "Сборщик электроники"), ("9107", "Технолог SMT"),
                ("9108", "Водитель-экспедитор"), ("9109", "Специалист по закупкам"),
                ("9110", "Оператор станков ЧПУ"), ("9111", "Бухгалтер по расчётам"), ("9112", "Инженер-конструктор")]

# люди: ключ → (фамилия, имя, отчество, должность, навыки, owner.id)
STORE_SKILLS = ["складской учёт", "1С: Склад", "приёмка товара", "инвентаризация"]
PEOPLE = {
    # из поиска (в базе до прогона)
    "E1": ("Арбузов", "Глеб", "Олегович", "Ведущий инженер-электронщик", ["Altium", "схемотехника", "трассировка"]),
    "E2": ("Брусникина", "Дарья", "Ивановна", "Ведущий инженер-электронщик",
           ["Altium", "схемотехника", "ЭМС", "видеонаблюдение"]),
    "S1": ("Малинин", "Пётр", "Андреевич", "Менеджер проектных продаж", ["B2B", "тендеры", "CRM"]),
    "S2": ("Нектаринова", "Ольга", "Павловна", "Менеджер проектных продаж", ["B2B", "тендеры", "видеонаблюдение"]),
    "W1": ("Кизилов", "Роман", "Ильич", "Кладовщик", STORE_SKILLS[:3]),
    # откликнулись на «Кладовщика»
    "R0": ("Фейхоа", "Лев", "Маркович", "Кладовщик", STORE_SKILLS[:2]),         # до связи — не берётся
    "R1": ("Яблоков", "Степан", "Игоревич", "Кладовщик", STORE_SKILLS),
    "R2": ("Ёлкина", "Дарья", "Олеговна", "Кладовщик", STORE_SKILLS[:3]),
    "R3": ("Сливин", "Артур", "Петрович", "Кладовщик-комплектовщик", STORE_SKILLS[1:]),
    "R4": ("Айвазова", "Ника", "Сергеевна", "Кладовщик", STORE_SKILLS[:2]),
    "R5": ("Мандаринов", "Илья", "Ильич", "Старший кладовщик", STORE_SKILLS),
    "I1": ("Гранатова", "Алла", "Юрьевна", "Кладовщик", STORE_SKILLS[2:]),     # приглашение
    "R8": ("Лимонов", "Глеб", "Сергеевич", "Кладовщик", STORE_SKILLS[:2]),
    "R9": ("Абрикосова", "Ирина", "Петровна", "Кладовщик", STORE_SKILLS[1:3]),
    # закладка: резюме, которого в базе нет
    "U1": ("Вишнёв", "Олег", "Романович", "Инженер-электронщик", ["Altium", "трассировка", "ЭМС"]),
}

# Эталон — посчитан руками по сценарию (см. Run.collect_*): связь в 09:10, отклики 09:20–09:45 (R1–R5, W1),
# приглашение I1 09:50, R0 — 08:30 (до связи); предел полных резюме откликов 5 в сутки. Второй опрос 10:31: R8, R9
# новые, R10 — R1 другим резюме (повтор); курсор I1 09:50 с перекрытием 2 ч (не раньше связи 09:10) — первый опрос
# перечитывается целиком: R1–R5, W1, I1 уже приняты (known 7, без записи); R0 до связи не берётся.
# Общий итог: R1, R5 прошли; R2, R3 не прошли (навыки), R4 — «этап уже другой»; R9 — «Другое».
REFERENCE = {
    "run1": {"vacancies": 2, "new": 7, "repeated": 0, "known": 0, "no_resume": 0, "full": 5},
    "run2": {"vacancies": 2, "new": 2, "repeated": 1, "known": 7, "no_resume": 0, "full": 0},
    "run4": {"vacancies": 2, "new": 0, "repeated": 0, "known": 0, "no_resume": 0, "full": 0},
    "marks": {"saved": 2, "failed": 1},
    "report_v1": {"selected": (9, 2, 22), "contact": (2, 0, 0)},
    "bookmark": {"views_used": 2},
}


def offline_env() -> dict[str, str]:
    """Окружение прогона и стенда: свои ключи на каждый запуск, вымышленный работодатель hh, внешние службы
    выключены. Подменяет значения, если оболочка их уже знает: настоящие ключи не используются."""
    from cryptography.fernet import Fernet
    env = {k: "" for k in ("HH_CLIENT_ID", "HH_CLIENT_SECRET", "HH_REFRESH_TOKEN", "HH_REDIRECT_URI", "LLM_BASE_URL",
                           "LLM_API_KEY", "LLM_MODEL", "EMBED_BASE_URL", "EMBED_API_KEY", "EMBED_MODEL",
                           "GIGACHAT_AUTH_KEY", "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "MAIL_TO",
                           "FEEDBACK_TG_TOKEN", "FEEDBACK_TG_CHAT", "GITHUB_TOKEN")}
    env |= {"HH_API": HH, "HH_OAUTH": "https://hh.ru", "HH_EMPLOYER_ID": EMPLOYER,
            "HH_USER_AGENT": "RuwareHR-demo/1.0 (demo@example.invalid)", "WEB_HOSTS": "localhost,127.0.0.1",
            "SECRETS_KEY": Fernet.generate_key().decode(), "SESSION_KEY": secrets.token_urlsafe(32)}
    return env


def rid_of(key: str) -> str:
    """id резюме hh вымышленного человека: 32 шестнадцатеричных знака, как у hh."""
    return hashlib.sha256(f"demo-hh-{key}".encode()).hexdigest()[:32]


def stand_rid(kind: str) -> str:
    """Особые id резюме стенда: new — новое резюме (заглушка отдаёт по любому id), gone — скрыто или удалено на
    hh (404), limit — hh ответил «лимит просмотров исчерпан» (403 view_limit_exceeded)."""
    return {"new": "0a" * 16, "gone": "dead" + "0" * 28, "limit": "ffff" + "0" * 28}[kind]


def resume(key: str, rid: str | None = None, nid: str | None = None, full: bool = False) -> dict:
    """Резюме hh вымышленного человека, как его присылает hh: с ФИО и контактом; full — с текстом «о себе»."""
    last, first, middle, title, skills = PEOPLE[key]
    rid = rid or rid_of(key)
    city = ("53", "Краснодар")
    out = {"id": rid, "title": title, "first_name": first, "last_name": last, "middle_name": middle,
           "owner": {"id": f"own-{key}"}, "area": {"id": city[0], "name": city[1]},
           "salary": {"amount": 70000 if "клад" in title.lower() else 180000, "currency": "RUR"},
           "total_experience": {"months": 60 + 7 * (sum(map(ord, key)) % 9)},
           "experience": [{"company": f"ООО «Пример-{key}»", "position": title, "start": "2021-03-01", "end": None},
                          {"company": "АО «Вымысел»", "position": title, "start": "2017-01-01", "end": "2021-02-01"}],
           "skill_set": list(skills), "education": {"level": {"id": "higher", "name": "Высшее"}},
           "contact": [{"type": {"id": "email"}, "value": f"{key.lower()}@example.invalid"}],
           "updated_at": "2026-12-01T10:00:00+0300", "alternate_url": f"https://hh.ru/resume/{rid}",
           "url": f"{HH}/resumes/{rid}" + (f"?topic_id={nid}" if nid else ""),
           "job_search_status": {"id": "active_search"}, "relocation": {"type": {"id": "no_relocation"}}}
    if full:
        out["skills"] = f"О себе: {title.lower()}, {', '.join(skills)}."
    return out


# ------------------------------------------------------------------ заглушка hh

class Stub:
    """api.hh.ru внутри процесса: активные вакансии работодателя, коллекции откликов, резюме по id, проверка
    доступа и лимиты. Отвечает только на GET (и POST /token); любой другой метод — 405 и запись в calls."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.counters = {"9101": 0, "9102": 0}
        self.active = {v: n for v, n in HH_VACANCIES}
        self.cols: dict[tuple[str, str], list[dict]] = {}     # (вакансия hh, коллекция) → отклики, новые первыми
        self.resumes: dict[str, dict] = {}
        self.any_resume = False                                # стенд: новое резюме по любому id
        self.down = False

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self), headers={"User-Agent": "RuwareHR-demo/1.0"})

    def __call__(self, req: httpx.Request) -> httpx.Response:
        p, q = req.url.path, dict(req.url.params)
        if p == "/token" and req.method == "POST":
            return httpx.Response(200, json={"access_token": "demo-AT2", "refresh_token": "demo-RT2",
                                             "expires_in": 1209600})
        self.calls.append((req.method, p, q))
        if req.method != "GET":
            return httpx.Response(405)
        if self.down:
            return httpx.Response(503, json={"errors": [{"type": "service_unavailable"}]})
        if p == "/me":
            return httpx.Response(200, json={"is_employer": True, "employer": {"id": EMPLOYER},
                                             "manager": {"id": "55"}})
        if p.endswith("/method_access"):
            return httpx.Response(200, json={"items": [{"id": g, "description": d, "access": {"has_access": True}}
                                                       for g, d in (("1", "работа с откликами"),
                                                                    ("3", "резюме с откликом"),
                                                                    ("4", "просмотр резюме"))]})
        if p.endswith("/payable_api_actions/active"):
            return httpx.Response(200, json={"items": []})
        if p.endswith("/limits/resume"):
            return httpx.Response(200, json={"left": {"resume_view": 490}})
        if p == "/suggests/areas":
            return httpx.Response(200, json={"items": [{"id": "53", "text": "Краснодар"}]})
        if p == f"/employers/{EMPLOYER}/vacancies/active":
            items = [{"id": v, "name": n, "area": {"id": "53", "name": "Краснодар"},
                      "published_at": "2026-12-01T10:00:00+0300",
                      "counters": {"responses": self.counters.get(v, 0),
                                   "invitations_and_responses": self.counters.get(v, 0)}}
                     for v, n in self.active.items()]
            return httpx.Response(200, json={"items": items, "pages": 1, "page": 0, "found": len(items)})
        if p == "/negotiations":
            v = q.get("vacancy_id")
            return httpx.Response(200, json={"collections": [
                {"id": c, "url": f"{HH}/negotiations/{c}?vacancy_id={v}"}
                for (vv, c) in self.cols if vv == v]})
        if p.startswith("/negotiations/"):
            items = self.cols.get((q.get("vacancy_id", ""), p.split("/")[2]), [])
            per, page = int(q.get("per_page", 50)), int(q.get("page", 0))
            pages = max(1, -(-len(items) // per))
            return httpx.Response(200, json={"items": items[page * per:(page + 1) * per], "pages": pages,
                                             "page": page, "per_page": per})
        if p.startswith("/resumes/") and p.count("/") == 2:
            rid = p.rsplit("/", 1)[1]
            if rid == stand_rid("limit"):
                return httpx.Response(403, json={"errors": [{"type": "forbidden", "value": "view_limit_exceeded"}]})
            if rid in self.resumes:
                return httpx.Response(200, json=self.resumes[rid])
            if self.any_resume and rid != stand_rid("gone"):
                return httpx.Response(200, json=generated(rid))
            return httpx.Response(404)
        return httpx.Response(404)


def generated(rid: str) -> dict:
    """Стенд: новое вымышленное резюме по любому id — фамилия, должность и места работы свои у каждого id (иначе
    сшивка сочтёт их одним человеком)."""
    names = [("Кокосов", "Антон"), ("Черничкина", "Вера"), ("Орехов", "Денис"), ("Фисташкина", "Майя")]
    titles = ["Инженер-электронщик", "Кладовщик", "Менеджер по продажам", "Технолог SMT"]
    n = int(rid[:6], 16)
    last, first = names[n % len(names)]
    title = titles[n // 7 % len(titles)]
    out = resume("U1", rid=rid, full=True)
    out |= {"last_name": last, "first_name": first, "middle_name": None, "owner": {"id": f"own-{rid}"},
            "title": title, "skills": f"О себе: {title.lower()}.",
            "experience": [{"company": f"ООО «Стенд-{rid[:8]}»", "position": title, "start": "2020-05-01",
                            "end": None}],
            "contact": [{"type": {"id": "email"}, "value": "stand@example.invalid"}]}
    return out


def negotiation(nid: str, key: str, created: datetime, state: str = "response", rid: str | None = None) -> dict:
    return {"id": nid, "created_at": created.isoformat(), "state": {"id": state},
            "resume": resume(key, rid=rid, nid=nid)}


# ------------------------------------------------------------------ часы и рабочее место

class DemoClock(Clock):
    """Часы прогона: время ставит сценарий (час и минута 08.12.2026 по Москве); sleep не ждёт."""

    def __init__(self):
        self._now = datetime(*DAY, 8, 0, tzinfo=MSK)

    def at(self, hour: int, minute: int = 0) -> datetime:
        self._now = datetime(*DAY, hour, minute, tzinfo=MSK)
        return self._now

    def now(self) -> datetime:
        return self._now

    def sleep(self, seconds: float) -> None:
        pass


class DemoError(RuntimeError):
    """Шаг прогона не прошёл так, как его проходит рекрутер: прогон остановлен."""


class Desk:
    """Рабочее место: запросы к API под сессией пользователя; hh — заглушка, часы — прогона."""

    def __init__(self, conn_factory: ConnFactory, clock: DemoClock, users: dict[str, int], stub: Stub):
        from fastapi.testclient import TestClient

        from hr.deps import get_hh_http
        from hr.main import app, get_clock, get_conn_factory
        self.app, self.client_cls = app, TestClient
        self.cf, self.clock, self.users = conn_factory, clock, users
        self.sessions: dict[str, tuple] = {}
        app.dependency_overrides[get_conn_factory] = lambda: conn_factory
        app.dependency_overrides[get_clock] = lambda: clock
        app.dependency_overrides[get_hh_http] = stub.client

    def close(self) -> None:
        self.app.dependency_overrides.clear()

    def _session(self, login: str):
        s = self.sessions.get(login)
        if not s:
            with self.cf() as conn:
                cookie, csrf = auth.create_session(conn, self.users[login], self.clock.now())
            c = self.client_cls(self.app, base_url="https://localhost:8000")
            c.cookies.set(auth.COOKIE, cookie)
            s = self.sessions[login] = (c, {**ORIGIN, auth.CSRF_HEADER: csrf})
        return s

    def get(self, login: str, url: str, **params):
        return self._session(login)[0].get(url, params=params)

    def post(self, login: str, url: str, body: dict | None = None):
        c, h = self._session(login)
        return c.post(url, json=body if body is not None else {}, headers=h)

    def put(self, login: str, url: str, body: dict):
        c, h = self._session(login)
        return c.put(url, json=body, headers=h)

    def delete(self, login: str, url: str):
        c, h = self._session(login)
        return c.delete(url, headers=h)

    def anonymous(self):
        return self.client_cls(self.app, base_url="https://localhost:8000")

    def login(self, login: str, password: str) -> int:
        return self.anonymous().post("/api/login", json={"login": login, "password": password},
                                     headers=ORIGIN).status_code


def ok(r, what: str) -> dict:
    if r.status_code != 200:
        raise DemoError(f"{what}: ответ {r.status_code} {r.text}")
    return r.json()


# ------------------------------------------------------------------ данные до прогона

def seed(conn_factory: ConnFactory, clock: DemoClock) -> dict:
    """Пользователи с паролем, утверждённые профили трёх должностей, люди из поиска hh с сигналами."""
    from hr import hh, pipeline
    from hr.normalize import normalize
    out: dict = {"users": {}, "profiles": {}, "persons": {}}
    now = clock.now()
    with conn_factory() as conn:
        for login, name, role in USERS:
            out["users"][login] = auth.create_user(conn, login, name, role, PASSWORD)
        head = out["users"]["demo_head"]
        for key, (dept, dtitle, code, title, kws) in PROFILES.items():
            d = db.val(conn, """INSERT INTO department (code, title) VALUES (%s, %s)
                                ON CONFLICT (code) DO UPDATE SET title = EXCLUDED.title RETURNING id""", (dept, dtitle))
            out["profiles"][key] = db.val(conn, """
                INSERT INTO role_profile (department_id, code, title, version, geo, salary_min, salary_max, weights,
                                          keywords, approved_by, approved_at)
                VALUES (%s, %s, %s, '1.0', 'krasnodar', %s, %s, %s, %s, %s, %s) RETURNING id""",
                (d, code, title, 60000 if key == "store" else 150000, 90000 if key == "store" else 220000,
                 db.j(WEIGHTS), kws, head, now))
        hh.store_tokens(conn, {"access_token": "demo-AT", "refresh_token": "demo-RT", "expires_in": 30 * 86400},
                        EMPLOYER, now)
        src = db.one(conn, "SELECT * FROM source WHERE code = 'hh'")
        for key in ("E1", "E2", "S1", "S2", "W1"):
            raw = resume(key, full=True)
            out["persons"][key] = pipeline.process(conn, src, normalize("hh", raw), raw, now, force=True).person_id
        # сигналы «новый высокий балл»: E2 — по двум должностям и (до переоценки) по «Кладовщику» без совпадений
        for key, profs in (("E1", ("eng",)), ("E2", ("eng", "sales", "store")), ("S1", ("sales",)),
                           ("S2", ("sales",)), ("W1", ("store",))):
            for prof in profs:
                db.run(conn, """INSERT INTO alert (person_id, role_profile_id, reason, headline)
                                SELECT %s, %s, 'new_high_score', %s WHERE NOT EXISTS (
                                    SELECT 1 FROM alert WHERE person_id = %s AND role_profile_id = %s)""",
                       (out["persons"][key], out["profiles"][prof], f"Новое резюме: {PEOPLE[key][3]}",
                        out["persons"][key], out["profiles"][prof]))
                db.run(conn, "UPDATE alert SET state = 'new' WHERE person_id = %s AND role_profile_id = %s",
                       (out["persons"][key], out["profiles"][prof]))
    return out


# ------------------------------------------------------------------ сценарий

class Run:
    def __init__(self, conn_factory: ConnFactory, say: Callable[[str], None]):
        self.cf, self.say = conn_factory, say
        self.clock = DemoClock()
        self.stub = Stub()
        self.checks: dict[str, bool] = {}
        self.got: dict = {}
        self.vac: dict[str, int] = {}
        self.cand: dict[str, int] = {}

    def check(self, name: str, cond: bool, detail: str = "") -> None:
        self.checks[name] = bool(cond)
        self.say(f"  {'✓' if cond else '✗'} {name}{(' — ' + detail) if detail else ''}")

    def q(self, sql: str, params: tuple = ()):
        with self.cf() as conn:
            return db.val(conn, sql, params)

    def setting(self, key: str, raw: str) -> None:
        from hr import release
        with self.cf() as conn:   # как hr.cli setting set: правка человека, agent_change
            release.setting_set(conn, key, raw, "demo_head")

    def at(self, hour: int, minute: int = 0) -> datetime:
        return self.clock.at(hour, minute)

    def t(self, hour: int, minute: int) -> datetime:
        return datetime(*DAY, hour, minute, tzinfo=MSK)

    def collect(self, name: str) -> dict:
        from hr import tasks
        from hr.http import RateLimiter
        res = tasks.run("collect_hh_responses", self.cf, http=self.stub.client(), clock=self.clock,
                        limiter=RateLimiter(self.clock))
        extra = dict(res.stats.extra or {})
        self.got[name] = extra
        self.say(f"  Опрос откликов {self.clock.now():%H:%M}: " + (
            f"вакансий {extra.get('vacancies')}, новых {extra.get('new')}, повторных {extra.get('repeated')}, "
            f"уже принятых {extra.get('known')}, полных резюме {extra.get('full')}"
            if res.ok else f"пропущен — {res.error}") + (f" · {res.stats.note}" if res.stats.note else ""))
        return {"ok": res.ok, "error": res.error, "note": res.stats.note, **extra}

    def link_row(self, vkey: str) -> dict:
        with self.cf() as conn:
            return db.one(conn, """SELECT * FROM ops.hh_vacancy_link WHERE vacancy_id = %s AND unlinked_at IS NULL""",
                          (self.vac[vkey],)) or {}

    def selected(self, vkey: str) -> int:
        return self.q("""SELECT count(*) FROM ops.candidate_stage WHERE vacancy_id = %s AND report_row = 'selected'
                         AND cancelled_at IS NULL""", (self.vac[vkey],))

    # --- сцены

    def release(self) -> None:
        """08:00 · после выпуска v1.4.0 — переоценка базы (S10)."""
        from hr import tasks
        self.say("08:00 · выпуск v1.4.0: переоценка базы (rescore_all)")
        self.at(8, 0)
        res = tasks.run("rescore_all", self.cf, clock=self.clock)
        e2, store = self.ids["persons"]["E2"], self.ids["profiles"]["store"]
        state = self.q("SELECT state::text FROM alert WHERE person_id = %s AND role_profile_id = %s", (e2, store))
        kept = self.q("""SELECT count(*) FROM alert WHERE person_id = %s AND state = 'new'""", (e2,))
        self.check("S10 переоценка: не засчитанный сигнал снят", res.ok and state == "dismissed" and kept == 2,
                   "инженер по «Кладовщику» без ключей и названия — dismissed; по двум своим должностям сигналы есть")

    def vacancies(self) -> None:
        """09:00 · вакансии портала и связь с hh (S1)."""
        self.say("09:00 · вакансии портала, связь с hh (S1)")
        self.at(9, 0)
        boss = self.ids["users"]["demo_boss"]
        for vkey, who, prof in (("v1", "demo_rec1", "store"), ("v2", "demo_rec1", "eng"), ("v3", "demo_rec2", "sales")):
            body = {"role_profile_id": self.ids["profiles"][prof], "title": PROFILES[prof][3],
                    "hiring_manager_id": boss}
            self.vac[vkey] = ok(self.desk.post(who, "/api/vacancy", body), f"вакансия {vkey}")["id"]
        listing = ok(self.desk.get("demo_rec1", "/api/hh/vacancies"), "вакансии hh")
        self.check("S1 список вакансий hh", len(listing) == len(HH_VACANCIES)
                   and all(x["linked_vacancy"] is None for x in listing),
                   f"активных вакансий компании на hh: {len(listing)}")
        self.at(9, 10)
        r = ok(self.desk.put("demo_rec1", f"/api/vacancy/{self.vac['v1']}/hh-link", {"hh_vacancy_id": "9101"}),
               "связь v1")
        lk = self.link_row("v1")
        self.check("S1 связь сохранена", r["hh_vacancy_id"] == "9101" and lk.get("hh_vacancy_id") == "9101",
                   f"«{PROFILES['store'][3]}» ↔ hh 9101 «{r['name']}»")
        r = self.desk.put("demo_rec1", f"/api/vacancy/{self.vac['v2']}/hh-link", {"hh_vacancy_id": "9101"})
        body = r.json()
        self.check("S1 одна вакансия hh — одна вакансия портала",
                   r.status_code == 409 and body.get("error") == "hh_linked_elsewhere"
                   and body.get("vacancy_id") == self.vac["v1"], body.get("message", ""))
        ok(self.desk.put("demo_rec1", f"/api/vacancy/{self.vac['v2']}/hh-link", {"hh_vacancy_id": "9102"}),
           "связь v2")
        ok(self.desk.put("demo_rec2", f"/api/vacancy/{self.vac['v3']}/hh-link", {"hh_vacancy_id": "9103"}),
           "связь v3")
        d = self.desk.delete("demo_rec2", f"/api/vacancy/{self.vac['v3']}/hh-link")
        self.check("S1 отвязка", d.status_code == 204 and not self.link_row("v3"), "связь «продаж» снята — 204")
        vs = {v["id"]: v for v in ok(self.desk.get("demo_rec1", "/api/vacancies"), "вакансии")["open"]}
        hl = vs[self.vac["v1"]]["hh_link"] or {}
        listing = {x["hh_id"]: x for x in ok(self.desk.get("demo_rec1", "/api/hh/vacancies"), "вакансии hh")}
        self.check("S1 hh_link в списке вакансий",
                   hl.get("hh_vacancy_id") == "9101" and vs[self.vac["v3"]]["hh_link"] is None
                   and (listing["9101"]["linked_vacancy"] or {}).get("vacancy_id") == self.vac["v1"],
                   "у вакансии — hh 9101, в окне связи 9101 «связана с …»")

    def collect_first(self) -> None:
        """10:00 · первый опрос: шесть откликов и приглашение после связи, один отклик до неё (S2)."""
        self.say("10:00 · опрос откликов hh (S2): новые, предел полных резюме")
        s = self.stub
        times = {"R1": (9, 20), "R2": (9, 25), "R3": (9, 30), "R4": (9, 35), "R5": (9, 40), "W1": (9, 45)}
        resp = [negotiation(f"n-{k}", k, self.t(*hm)) for k, hm in sorted(times.items(), key=lambda x: x[1],
                                                                          reverse=True)]
        resp.append(negotiation("n-R0", "R0", self.t(8, 30)))
        s.cols[("9101", "response")] = resp
        s.cols[("9101", "invitation")] = [negotiation("n-I1", "I1", self.t(9, 50), state="invitation")]
        for k in (*times, "I1", "R0"):
            s.resumes[rid_of(k)] = resume(k, full=True)
        s.counters["9101"] = 8
        self.setting("hh_response_resume_per_day", "5")
        self.at(10, 0)
        before = len(s.calls)
        r = self.collect("run1")
        cid = {k: self.q("SELECT candidate_id FROM ops.hh_response WHERE negotiation_id = %s", (f"n-{k}",))
               for k in (*times, "I1")}
        self.cand.update(cid)
        self.check("S2 первый опрос — новые на «Отобранных»", r["ok"] and self.selected("v1") == 7,
                   f"на «Отобранных резюме» «{PROFILES['store'][3]}»: {self.selected('v1')} (шесть откликов и "
                   "приглашение)")
        self.check("S2 отклики до связи не берутся",
                   self.q("SELECT count(*) FROM ops.hh_response WHERE negotiation_id = 'n-R0'") == 0)
        origin = self.q("""SELECT count(*) FROM ops.candidate_vacancy WHERE vacancy_id = %s
                           AND origin = 'hh_response'""", (self.vac["v1"],))
        self.check("S2 пометка «отклик hh»", origin == 7)
        with self.cf() as conn:
            c = db.one(conn, "SELECT fio, owner_id FROM candidate WHERE id = %s", (cid["R1"],))
        self.check("S2 кандидат с ФИО и ответственным",
                   c["fio"] == "Яблоков Степан Игоревич" and c["owner_id"] == self.ids["users"]["demo_rec1"],
                   "ФИО из отклика, ответственный — рекрутер вакансии")
        w1 = self.ids["persons"]["W1"]
        state = self.q("""SELECT state::text FROM alert WHERE person_id = %s""", (w1,))
        same = self.q("SELECT person_id FROM candidate WHERE id = %s", (cid["W1"],)) == w1
        self.check("S2 сигнал человека → взят", same and state == "taken",
                   "откликнулся человек из поиска: тот же человек, сигнал «взят», в «Сегодня» его нет")
        self.full_after_run1 = self.q("SELECT count(*) FROM ops.hh_response WHERE full_at IS NOT NULL")
        self.calls_run1 = s.calls[before:]

    def collect_second(self) -> None:
        """10:31 · второй опрос: двое новых, один повтор другим резюме, приглашение уже принято (S2)."""
        self.say("10:31 · второй опрос: повторные и предел полных резюме")
        s = self.stub
        new = [negotiation("n-R10", "R1", self.t(10, 20), rid=rid_of("R1-2")),
               negotiation("n-R9", "R9", self.t(10, 15)), negotiation("n-R8", "R8", self.t(10, 10))]
        s.cols[("9101", "response")] = new + s.cols[("9101", "response")]
        for k in ("R8", "R9"):
            s.resumes[rid_of(k)] = resume(k, full=True)
        s.resumes[rid_of("R1-2")] = resume("R1", rid=rid_of("R1-2"), full=True)
        s.counters["9101"] = 11
        stages = self.q("SELECT count(*) FROM ops.candidate_stage")
        self.at(10, 31)
        r = self.collect("run2")
        self.cand.update({k: self.q("SELECT candidate_id FROM ops.hh_response WHERE negotiation_id = %s",
                                    (f"n-{k}",)) for k in ("R8", "R9")})
        self.check("S2 второй опрос — повтор без записи",
                   r["ok"] and self.selected("v1") == 9
                   and self.q("SELECT count(*) FROM ops.candidate_stage") == stages + 2
                   and self.q("SELECT repeated FROM ops.hh_response WHERE negotiation_id = 'n-R10'") is True,
                   "R1 откликнулся другим резюме — тот же кандидат, новой отметки нет")
        full = self.q("SELECT count(*) FROM ops.hh_response WHERE full_at IS NOT NULL")
        self.check("S2 предел полных резюме", self.full_after_run1 == 5 and full == 5
                   and "исчерпан" in (r["note"] or ""),
                   "5 из 5 за сутки; остальные — в воронке с коротким резюме, полные — следующим прогоном")
        self.check("S2 к hh только GET", {m for m, _, _ in s.calls} == {"GET"},
                   f"запросов к заглушке hh: {len(s.calls)}")

    def hh_down(self) -> None:
        """11:02 · hh не отвечает — опрос пропущен, причина в «Схеме»; 11:33 — снова собирает (S4)."""
        self.say("11:02 · hh не отвечает (S4)")
        self.stub.down = True
        self.at(11, 2)
        r = self.collect("run3")
        lk = self.link_row("v1")
        with self.cf() as conn:
            alarm = db.val(conn, """SELECT count(*) FROM notification WHERE kind = 'load_alarm'
                                    AND body->>'job' = 'collect_hh_responses'""")
            job = db.one(conn, """SELECT ok, error FROM ops.job_run WHERE job = 'collect_hh_responses'
                                  ORDER BY id DESC LIMIT 1""")
        self.check("S4 hh не отвечает — прогон пропущен, причина в «Схеме»",
                   not r["ok"] and job["ok"] is False and job["error"] == "hh не отвечает"
                   and lk.get("poll_error") == "hh не отвечает" and alarm > 0,
                   "журнал задачи и связь вакансии — «hh не отвечает», отделу персонала — тревога")
        sc = self.desk.get("demo_head", "/api/schema")
        vs = self.desk.get("demo_rec1", "/api/vacancies")
        today = self.desk.get("demo_rec1", "/api/today")
        hl = next(v for v in vs.json()["open"] if v["id"] == self.vac["v1"])["hh_link"] if vs.status_code == 200 \
            else {}
        self.check("S4 остальное работает", sc.status_code == vs.status_code == today.status_code == 200
                   and hl.get("error") == "hh не отвечает", "«Схема», «Вакансии», «Сегодня» открываются")
        self.stub.down = False
        del self.stub.active["9102"]    # вакансию «инженера» на hh сняли с публикации
        self.at(11, 33)
        r = self.collect("run4")
        self.check("S4 после восстановления — снова собирает",
                   r["ok"] and self.link_row("v1").get("poll_error") is None)
        self.check("S4 архив hh — причина у связи", self.link_row("v2").get("poll_error") == "на hh в архиве",
                   "вакансия hh 9102 не активна — у связи «на hh в архиве», остальные собираются")

    def slot_of(self, key: str, vkey: str = "v1") -> int | None:
        return self.q("""SELECT slot FROM ops.candidate_stage WHERE candidate_id = %s AND vacancy_id = %s
                         AND outcome IS NULL AND cancelled_at IS NULL""", (self.cand[key], self.vac[vkey]))

    def marks(self) -> None:
        """12:00 · общий итог нескольким (S3), «Другое» в один знак (S8)."""
        self.say("12:00 · разбор откликов: общий итог (S3)")
        self.at(12, 0)
        v = self.vac["v1"]
        n = len(self.stub.calls)
        r = ok(self.desk.post("demo_rec1", f"/api/vacancy/{v}/marks", {
            "items": [{"candidate_id": self.cand[k], "slot": self.slot_of(k)} for k in ("R1", "R5")],
            "outcome": "passed"}), "прошли")
        items = [{"candidate_id": self.cand[k], "slot": self.slot_of(k)} for k in ("R2", "R3")]
        items.append({"candidate_id": self.cand["R4"], "slot": self.slot_of("R4") + 1})   # экран устарел
        r2 = ok(self.desk.post("demo_rec1", f"/api/vacancy/{v}/marks",
                               {"items": items, "outcome": "failed", "reason": "skills"}), "не прошли")
        self.got["marks"] = {"saved": len(r2["saved"]), "failed": len(r2["failed"])}
        self.check("S3 общий итог: сохранены и нет",
                   len(r["saved"]) == 2 and not r["failed"] and r2["failed"]
                   and r2["failed"][0]["error"] == "stale" and r2["failed"][0]["candidate_id"] == self.cand["R4"],
                   f"«не прошли» трём: сохранено {len(r2['saved'])}, не сохранено {len(r2['failed'])} "
                   f"({r2['failed'][0].get('message') if r2['failed'] else ''})")
        r3 = self.desk.post("demo_rec1", f"/api/vacancy/{v}/candidate/{self.cand['R9']}/mark",
                            {"slot": self.slot_of("R9"), "outcome": "refused", "reason": "other", "comment": "!"})
        self.check("S8 «Другое» — 1 знак", r3.status_code == 200)
        self.check("S3 на hh ничего не отправляется", len(self.stub.calls) == n, "к hh — ни одного запроса")
        rep = ok(self.desk.get("demo_rec1", f"/api/vacancy/{v}/funnel-report"), "отчёт")
        rows = {x["code"]: (x["entered"], x["passed"], x["pct"]) for x in rep["rows"]}
        self.got["report_v1"] = {"selected": rows["selected"], "contact": rows["contact"]}
        accepted = self.q("SELECT count(*) FROM ops.hh_response WHERE NOT repeated AND candidate_id IS NOT NULL")
        self.check("S2 отчёт: отклики в первой строке", rows["selected"][0] == accepted,
                   f"«Отобранные резюме»: вошли {rows['selected'][0]} = принятых откликов {accepted}")

    def bookmark(self) -> None:
        """13:00 · закладка «В портал» (S6, S7)."""
        from hr import quota
        self.say("13:00 · закладка «В портал» (S6, S7)")
        self.at(13, 0)
        d, s, v2 = self.desk, self.stub, self.vac["v2"]
        e1 = rid_of("E1")
        s.resumes[e1] = resume("E1", full=True)
        s.resumes[rid_of("U1")] = resume("U1", full=True)

        def used() -> int:
            with self.cf() as conn:
                return quota.used(conn, quota.HH_FULL, now=self.clock.now())

        n = len(s.calls)
        p = ok(d.get("demo_rec1", f"/api/hh/resume/{e1}"), "превью")
        self.check("S6 превью без запроса к hh",
                   p["known"] and p["person"] and not p["in_funnel"] and len(s.calls) == n and used() == 0
                   and {x["id"] for x in p["open_vacancies"]} >= {self.vac["v1"], v2},
                   f"резюме в базе: «{p['person'] and p['person'].get('title')}», открытых вакансий "
                   f"{len(p['open_vacancies'])}, просмотров осталось {p['views_left']}")
        a = ok(d.post("demo_rec1", f"/api/hh/resume/{e1}/add", {"vacancy_id": v2}), "добавить")
        self.cand["E1"] = a["candidate_id"]
        origin = self.q("SELECT origin FROM ops.candidate_vacancy WHERE candidate_id = %s AND vacancy_id = %s",
                        (a["candidate_id"], v2))
        self.check("S6 «Добавить» — 1 просмотр, «добавлен с hh»",
                   used() == 1 and origin == "hh_bookmark" and a["person_id"] == self.ids["persons"]["E1"]
                   and ("GET", f"/resumes/{e1}", {}) in s.calls[n:],
                   "резюме скачано через API hh, человек на «Отобранных резюме»")
        r = d.post("demo_rec1", f"/api/hh/resume/{e1}/add", {"vacancy_id": v2})
        self.check("S6 уже в воронке — без списания",
                   r.status_code == 409 and r.json().get("error") == "already_in_funnel" and used() == 1)
        u1 = rid_of("U1")
        p = ok(d.get("demo_rec1", f"/api/hh/resume/{u1}"), "превью")
        a = d.post("demo_rec1", f"/api/hh/resume/{u1}/add", {"vacancy_id": v2})
        self.check("S6 новое резюме — новый человек", p["known"] is False and p["person"] is None
                   and a.status_code == 200 and used() == 2, "резюме не было в базе — человек заведён")
        self.got["bookmark"] = {"views_used": used()}
        r = d.get("demo_rec1", "/api/hh/resume/not-a-resume")
        self.check("S7 не резюме — bad_resume_id", r.status_code == 422 and r.json().get("error") == "bad_resume_id",
                   r.json().get("message", ""))
        r = d.post("demo_rec1", f"/api/hh/resume/{stand_rid('gone')}/add", {"vacancy_id": v2})
        self.check("S7 резюме скрыто — resume_gone", r.status_code == 404 and r.json().get("error") == "resume_gone",
                   r.json().get("message", ""))
        self.setting("hh_full_resume_per_day", str(used()))
        r = d.post("demo_rec1", f"/api/hh/resume/{rid_of('R0')}/add", {"vacancy_id": v2})
        self.check("S7 предел просмотров", r.status_code == 429 and r.json().get("error") == "view_limit"
                   and f"({used()} из {used()})" in r.json().get("message", ""), r.json().get("message", ""))
        self.setting("hh_full_resume_per_day", "300")
        r = d.anonymous().get(f"/api/hh/resume/{e1}")
        self.check("S7 без входа — 401", r.status_code == 401, "экран отправит на вход и вернёт к добавлению")

    def close_and_pause(self) -> None:
        """15:00 · закрытие «продаж» с «нет» (S9), комментарии в один знак (S8)."""
        self.say("15:00 · закрытие вакансии и поиск по должности (S8, S9)")
        self.at(15, 0)
        d, v3 = self.desk, self.vac["v3"]
        sales = self.ids["profiles"]["sales"]
        code = PROFILES["sales"][2]
        r = d.post("demo_rec2", f"/api/vacancy/{v3}/close", {"comment": "."})
        self.check("S9 последняя вакансия — без ответа 422", r.status_code == 422, r.json().get("message", ""))
        r = d.post("demo_rec2", f"/api/vacancy/{v3}/close", {"comment": ".", "keep_sourcing": False})
        self.check("S8 закрытие — 1 знак", r.status_code == 200, "комментарий «.»")
        prof = {p["code"]: p for p in ok(d.get("demo_head", "/api/profiles"), "профили")["items"]}
        base = ok(d.get("demo_head", "/api/base", fit=code), "база")
        self.check("S9 «нет» — поиск остановлен",
                   prof[code]["sourcing_paused"] is not None and base.get("paused") is not None,
                   "«поиск остановлен» у должности и в «Базе» с ?fit=")
        signals = ok(d.get("demo_rec1", "/api/today"), "сегодня")["signals"]
        self.check("S9 «Сегодня» без должности на паузе", not any(x["role_profile_id"] == sales for x in signals))
        r = ok(d.post("demo_rec2", "/api/vacancy", {"role_profile_id": sales, "title": "Менеджер проектных продаж (2)",
                                                     "hiring_manager_id": self.ids["users"]["demo_boss"]}),
               "новая вакансия")
        self.vac["v4"] = r["id"]
        signals = ok(d.get("demo_rec1", "/api/today"), "сегодня")["signals"]
        self.check("S9 новая вакансия включает поиск",
                   r.get("sourcing_resumed") is True and any(x["role_profile_id"] == sales for x in signals),
                   "«Поиск людей по должности снова включён»")
        s2 = self.ids["persons"]["S2"]
        r = d.post("demo_rec1", "/api/decision", {"person_id": s2, "kind": "reject", "comment": "нет",
                                                  "role_profile_id": sales})
        self.check("S8 «не наш» — 3 знака", r.status_code == 200)
        self.at(15, 30)   # для стенда: должность продаж снова на паузе — «поиск остановлен» видно на экранах
        ok(d.post("demo_rec2", f"/api/vacancy/{self.vac['v4']}/close", {"comment": "Заказчик отменил",
                                                                          "keep_sourcing": False}), "закрытие v4")

    def dossier_and_today(self) -> None:
        """14:00 · досье с должностью и «Сегодня» (S10)."""
        self.say("14:00 · досье по месту открытия (S10)")
        self.at(14, 0)
        d = self.desk
        r1 = self.q("SELECT person_id FROM candidate WHERE id = %s", (self.cand["R1"],))
        store, eng = self.ids["profiles"]["store"], self.ids["profiles"]["eng"]
        f = ok(d.get("demo_rec1", f"/api/person/{r1}/dossier", role_profile_id=store), "досье")["focus"] or {}
        self.check("S10 досье из вакансии — её должность", f.get("role_profile_id") == store and f.get("counted"),
                   f"«{f.get('role_title')}», балл {f.get('score')}")
        dd = ok(d.get("demo_rec1", f"/api/person/{r1}/dossier", role_profile_id=eng), "досье")
        f = dd["focus"] or {}
        self.check("S10 не засчитана — counted false",
                   f.get("role_profile_id") == eng and f.get("counted") is False
                   and all(m["role_profile_id"] != eng for m in dd["matches"]),
                   "кладовщик по «Ведущему инженеру» — не засчитан, в «Ещё подходит» его нет")
        signals = ok(d.get("demo_rec1", "/api/today"), "сегодня")["signals"]
        e2 = [x for x in signals if x["person_id"] == self.ids["persons"]["E2"]]
        best = max(e2, key=lambda x: x["score"] or 0)["role_profile_id"] if e2 else None
        self.check("S10 «Сегодня» — должность с наибольшим баллом",
                   len(e2) == 2 and all(x["focus_role_profile_id"] == best for x in e2) and best == eng,
                   "сигналы человека по двум должностям ведут в досье «Ведущего инженера-электронщика»")

    def search(self) -> None:
        """17:00 · поиск по фамилии в «Базе» (S11)."""
        self.say("17:00 · поиск по фамилии (S11)")
        self.at(17, 0)
        d = self.desk
        r = ok(d.get("demo_head", "/api/base", by="name", q="яблоков"), "поиск")
        it = r["items"][0] if r["items"] else {}
        self.check("S11 по фамилии — отклик hh",
                   r["total"] == 1 and any(st["origin"] == "hh_response" for st in it.get("stages", [])),
                   f"найдено {r['total']}: «{it.get('name')}», этап «{(it.get('stages') or [{}])[0].get('stage')}»")
        r = ok(d.get("demo_rec1", "/api/base", by="name", q="Елкина дарья"), "поиск")
        self.check("S11 ё = е", r["total"] == 1, "«Елкина Дарья» нашла «Ёлкину»")
        r = d.get("demo_boss", "/api/base", by="name", q="Яблоков")
        self.check("S11 руководителю — 403", r.status_code == 403, r.json().get("message", ""))
        r = d.get("demo_head", "/api/base", by="name", q="я")
        self.check("S11 короткий запрос — 422", r.status_code == 422, r.json().get("message", ""))
        with self.cf() as conn:
            det = db.rows(conn, "SELECT detail FROM audit_log WHERE action = 'search' ORDER BY id")
        self.check("S11 журнал без запроса", len(det) == 2 and all(set(x["detail"]) == {"by", "found"} for x in det),
                   "в audit_log — число найденных, без текста запроса")


def compare(got: dict, ref: dict) -> list[str]:
    bad = []
    for name, want in ref.items():
        have = got.get(name, {})
        for key, value in want.items():
            if have.get(key) != value:
                bad.append(f"{name}.{key}: ждали {value}, получили {have.get(key)}")
    return bad


def run_demo(conn_factory: ConnFactory, say: Callable[[str], None] = print, hh_down: bool = False) -> dict:
    """Ядро прогона на готовой схеме. Окружение — offline_env() (задаёт вызывающий). Возвращает итоги в форме
    эталона, расхождения, проверки сценариев и заглушку hh (для стенда). hh_down — после сценария заглушка «hh не
    отвечает» и ещё один опрос: в «Схеме» — пропущенный опрос откликов."""
    run = Run(conn_factory, say)
    run.ids = seed(conn_factory, run.clock)
    run.desk = Desk(conn_factory, run.clock, run.ids["users"], run.stub)
    try:
        run.release()
        run.vacancies()
        run.collect_first()
        run.collect_second()
        run.hh_down()
        run.marks()
        run.bookmark()
        run.dossier_and_today()
        run.close_and_pause()
        run.search()
        logins = [u[0] for u in USERS]
        run.check("вход по паролю", all(run.desk.login(u, PASSWORD) == 200 for u in logins), ", ".join(logins))
        if hh_down:
            run.stub.down = True
            run.at(17, 30)
            run.collect("stand_down")
    finally:
        run.desk.close()
    bad = compare(run.got, REFERENCE)
    failed = [k for k, v in run.checks.items() if not v]
    say("\nЭталон: " + ("совпадает" if not bad else "расхождения:\n  " + "\n  ".join(bad)))
    say(f"Проверки сценариев: {len(run.checks) - len(failed)} из {len(run.checks)}"
        + (f"; не прошли: {', '.join(failed)}" if failed else ""))
    return {"got": run.got, "mismatch": bad, "checks": run.checks, "logins": [u[0] for u in USERS],
            "password": PASSWORD, "vacancies": run.vac, "stub": run.stub,
            "rids": {"known": rid_of("E2"), "in_funnel": rid_of("E1"), "new": stand_rid("new"),
                     "gone": stand_rid("gone"), "limit": stand_rid("limit")}}


# ------------------------------------------------------------------ стенд

def stand(stub: Stub) -> None:
    """Портал стенда: get_hh_http — заглушка (новое резюме по любому id), часы и база — настоящие."""
    from hr.deps import get_hh_http
    from hr.main import app
    stub.any_resume = True
    app.dependency_overrides[get_hh_http] = stub.client


def port_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _reset(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("DROP SCHEMA IF EXISTS ops CASCADE")
        c.execute("DROP SCHEMA IF EXISTS public CASCADE")
        c.execute("CREATE SCHEMA public")


def _howto(port: int, out: dict, hh_down: bool) -> str:
    v, r = out["vacancies"], out["rids"]
    return "\n".join([
        f"\nСтенд: http://localhost:{port}/ (только 127.0.0.1; остановить — Ctrl+C)",
        f"  Вход: {', '.join(out['logins'])} · пароль {out['password']}",
        "  demo_head — руководитель ОП, demo_rec1 и demo_rec2 — рекрутеры, demo_boss — руководитель подразделения",
        f"  Вакансии: «Кладовщик» #{v['v1']} — связана с hh 9101, отклики; «Ведущий инженер-электронщик» #{v['v2']} "
        f"— связь 9102 «на hh в архиве», добавленные закладкой; «Менеджер проектных продаж» #{v['v3']}, #{v['v4']} "
        "— закрыты с «нет», поиск остановлен",
        f"  hh — заглушка в процессе: {len(out['stub'].active)} активных вакансий, резюме по любому id; к hh.ru "
        "запросов нет",
        f"  id резюме для закладки: в базе {r['known']} · уже в воронке {r['in_funnel']} · новое {r['new']} "
        f"(или любой 20–64 hex) · скрыто {r['gone']} · лимит hh {r['limit']}",
        "  hh не отвечает: " + ("включено (--hh-down)" if hh_down else "перезапустить с --hh-down")])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Сквозной прогон hh-integration на заглушке hh")
    parser.add_argument("--keep", action="store_true", help="оставить базу заполненной для стенда экранов")
    parser.add_argument("--serve", type=int, metavar="PORT", help="оставить базу и поднять портал на 127.0.0.1:PORT")
    parser.add_argument("--hh-down", action="store_true", help="со --serve: заглушка «hh не отвечает»")
    args = parser.parse_args(argv)
    dsn = os.environ.get("DATABASE_URL", "")
    if not urlparse(dsn).path.endswith("_demo"):
        print("DATABASE_URL должен указывать на базу *_demo: скрипт пересоздаёт её схемы")
        return 2
    if args.hh_down and not args.serve:
        print("--hh-down — только со --serve")
        return 2
    if args.serve and not (1024 <= args.serve <= 65535 and port_free(args.serve)):
        print(f"порт {args.serve} занят или недопустим — выберите другой (8010 занят чужим сервисом)")
        return 2
    os.environ.update(offline_env())      # свои ключи прогона: настоящие ключи hh не используются
    from hr.config import get_config
    get_config.cache_clear()
    _reset(dsn)
    print("схема:", ", ".join(db.migrate(dsn)))
    try:
        out = run_demo(db.tx, hh_down=args.hh_down)
        good = not out["mismatch"] and all(out["checks"].values())
        if args.serve:
            import uvicorn

            from hr.main import app
            stand(out["stub"])
            print(_howto(args.serve, out, args.hh_down), flush=True)
            uvicorn.run(app, host="127.0.0.1", port=args.serve, log_level="warning")
            return 0 if good else 1
    finally:
        db.close_pool()
    if args.keep:
        print(f"\nБаза оставлена для стенда. Вход: {', '.join(out['logins'])} · пароль {out['password']}")
    else:
        _reset(dsn)
        print("\nДанные прогона удалены (схемы базы пустые)")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
