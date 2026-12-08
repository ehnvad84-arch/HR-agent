"""Журнал версий и проверки для update.sh: идущие задачи, недостающие переменные .env, итог копии базы."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import psycopg

from . import db

SERVER = Path(__file__).resolve().parents[1]
KINDS = ("update", "auto_rollback", "rollback", "baseline")
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")


def jobs_running(conn: psycopg.Connection) -> tuple[list[dict], list[dict]]:
    """Незавершённые прогоны ops.job_run: (идут — моложе load_stuck_hours, зависшие — старше)."""
    hours = float(db.setting(conn, "load_stuck_hours", 3))
    found = db.rows(conn, """SELECT id, job, started_at, started_at < now() - %s * interval '1 hour' AS stuck
                             FROM ops.job_run WHERE finished_at IS NULL ORDER BY started_at""", (hours,))
    return [r for r in found if not r["stuck"]], [r for r in found if r["stuck"]]


def record(conn: psycopg.Connection, kind: str, to_version: str, *, from_version: str | None = None,
           git_commit: str | None = None, migrations: list[str] | None = None, actor: str | None = None,
           ok: bool = True, note: str | None = None) -> int:
    """Строка ops.release (S2, S4, S5): обновление, автоматический возврат, откат или исходная точка."""
    if kind not in KINDS:
        raise ValueError(f"вид записи — один из {', '.join(KINDS)}")
    return db.val(conn, """INSERT INTO ops.release (kind, from_version, to_version, git_commit, migrations, actor,
                                                    finished_at, ok, note)
                           VALUES (%s, %s, %s, %s, %s, %s, now(), %s, %s) RETURNING id""",
                  (kind, from_version, to_version, git_commit, migrations or [], actor, ok, note))


def last(conn: psycopg.Connection, kind: str = "update") -> dict | None:
    """Последняя удачная запись вида kind: откуда и куда (S5 — дальше from_version обновления не откатываемся)."""
    return db.one(conn, """SELECT from_version, to_version FROM ops.release WHERE ok AND kind = %s
                           ORDER BY coalesce(finished_at, started_at) DESC, id DESC LIMIT 1""", (kind,))


_HHMM = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


def _same_type(key: str, cur: Any, value: Any) -> None:
    """Новое значение — того же вида, что текущее: иначе `llm_assist_enabled "False"` молча выключает модель
    (сравнение `is True`), а неверное время роняет ночную задачу."""
    if isinstance(cur, bool):
        ok, want = isinstance(value, bool), "true или false"
    elif isinstance(cur, (int, float)):
        ok, want = isinstance(value, (int, float)) and not isinstance(value, bool), "число"
    elif isinstance(cur, str) and _HHMM.fullmatch(cur):
        ok, want = isinstance(value, str) and bool(_HHMM.fullmatch(value)), "время ЧЧ:ММ, например 06:30"
    elif isinstance(cur, str):
        ok, want = isinstance(value, str), "строка"
    elif isinstance(cur, list):
        ok, want = isinstance(value, list), "список в JSON, например [\"a\", \"b\"]"
    else:
        ok, want = True, ""
    if not ok:
        raise ValueError(f"{key} — {want}")


def setting_set(conn: psycopg.Connection, key: str, raw: str, login: str) -> tuple[Any, Any]:
    """Правка настройки человеком без экрана (S12): agent_change с applied_by — ops.change_default её не перетрёт.

    Значение — JSON (`false`, `300`, `"06:30"`); не JSON — строка как есть. Вид — как у текущего значения
    (_same_type), иначе ValueError и ничего не меняется. Возвращает (было, стало).
    """
    try:
        value = json.loads(raw)
    except ValueError:
        value = raw
    uid = db.val(conn, "SELECT id FROM app_user WHERE lower(login) = lower(%s) AND is_active", (login.strip(),))
    if uid is None:
        raise ValueError(f"нет пользователя {login}")
    cur = db.one(conn, "SELECT value FROM settings WHERE key = %s FOR UPDATE", (key,))
    if cur is None:
        raise ValueError(f"нет настройки {key}")
    _same_type(key, cur["value"], value)
    db.run(conn, "UPDATE settings SET value = %s, updated_at = now() WHERE key = %s", (db.j(value), key))
    db.run(conn, """INSERT INTO agent_change (kind, before, after, applied_by, note)
                    VALUES ('threshold', %s, %s, %s, 'hr.cli setting set')""",
           (db.j({"setting": key, "value": cur["value"]}), db.j({"setting": key, "value": value}), uid))
    return cur["value"], value


def notices(conn: psycopg.Connection, migrations: list[str]) -> list[str]:
    """Что сказали миграции этого прогона: «настройка X оставлена как есть» (S8)."""
    if not migrations or not db.val(conn, "SELECT to_regclass('ops.release_notice') IS NOT NULL"):
        return []
    return [r["message"] for r in db.rows(conn, """SELECT message FROM ops.release_notice
                                                   WHERE migration = ANY(%s) ORDER BY id""", (migrations,))]


def _env_names(path: Path) -> dict[str, bool]:
    """Имя переменной → задано ли непустое значение. Значения дальше не идут."""
    out: dict[str, bool] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _ENV_LINE.match(line)
        if m:
            out[m.group(1)] = bool(m.group(2).strip().strip("'\""))
    return out


def env_missing(example: Path | None = None, env: Path | None = None) -> list[str]:
    """Имена из .env.example (корень репозитория), которых нет в server/.env или они пустые (S9).
    Значения не возвращаются."""
    example = example or SERVER.parent / ".env.example"
    env = env or SERVER / ".env"
    have = _env_names(env) if env.is_file() else {}
    return [name for name in _env_names(example) if not have.get(name)]


def job_record(conn: psycopg.Connection, job: str, ok: bool, error: str | None = None,
               stats: dict[str, Any] | None = None) -> int:
    """Итог задачи, которая идёт вне hr (копия базы db_copy): строка ops.job_run, видна в «Схеме»."""
    return db.val(conn, """INSERT INTO ops.job_run (job, finished_at, ok, stats, error)
                           VALUES (%s, now(), %s, %s, %s) RETURNING id""", (job, ok, db.j(stats or {}), error))


_VERSION = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


def parse_version(v: str | None) -> tuple[int, int, int] | None:
    """`vX.Y.Z` → (X, Y, Z) для сравнения чисел: v1.10.0 > v1.4.0. Иное — None."""
    m = _VERSION.match((v or "").strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def job_done_after_crossing(conn: psycopg.Connection, job: str, ver: str) -> tuple[str, Any]:
    """Сделана ли задача job после перехода через версию ver (one-step-upgrade S3, S7).

    Переход — последняя удачная запись ops.release вида update с to_version ≥ ver и from_version пустой или < ver;
    откат и возврат дают новый переход. Факт — удачный завершённый прогон ops.job_run, начатый после перехода.
    Возвращает ("not_needed", None) — перехода нет; ("done", время прогона); ("needed", время перехода).
    """
    x = parse_version(ver)
    if x is None:
        raise ValueError(f"версия — vX.Y.Z, а не {ver}")
    crossing = None
    for r in db.rows(conn, """SELECT from_version, to_version, coalesce(finished_at, started_at) AS at
                              FROM ops.release WHERE ok AND kind = 'update'
                              ORDER BY coalesce(finished_at, started_at) DESC, id DESC"""):
        to, frm = parse_version(r["to_version"]), parse_version(r["from_version"])
        if to is not None and to >= x and (not (r["from_version"] or "").strip() or (frm is not None and frm < x)):
            crossing = r["at"]
            break
    if crossing is None:
        return "not_needed", None
    done = db.val(conn, """SELECT max(finished_at) FROM ops.job_run
                           WHERE job = %s AND ok AND finished_at IS NOT NULL AND started_at > %s""", (job, crossing))
    return ("done", done) if done is not None else ("needed", crossing)
