"""Реестр фоновых задач core и workplace. Имена — из раздела 8 ТЗ; расписание задаёт фича deploy."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from . import (
    alerts,
    collect,
    explain,
    files,
    hh_responses,
    jobs,
    learning,
    load_check,
    mailer,
    photos,
    pipeline,
    search,
    social,
    staff_1c,
    tweaks,
)
from .clock import SYSTEM, Clock
from .db import ConnFactory, rows, tx
from .db import run as sql
from .jobs import JobStats


def score(conn_factory: ConnFactory, *, http=None, clock: Clock | None = None, **_) -> JobStats:
    """06:50: объяснения моделью для пар выше порога и досчёт векторов — одна пачка, остальное ночью
    (S16, S19, S31; semantic-search S10)."""
    stats = explain.explain_pending(conn_factory, http=http)
    vec = search.reembed(conn_factory, only_stale=True, clock=clock, max_batches=1)
    stats.extra = {"vectors": vec.changed, "vector_errors": vec.errors}
    return stats


def alerts_pass(conn_factory: ConnFactory, *, clock: Clock | None = None, **_) -> JobStats:
    """06:58: страховочный проход по событиям, которые не прошли через конвейер (например, disappeared)."""
    now = (clock or SYSTEM).now()
    stats = JobStats()
    with conn_factory() as conn:
        pids = [r["person_id"] for r in rows(conn, """SELECT DISTINCT person_id FROM obs_event
                                                       WHERE NOT processed AND person_id IS NOT NULL""")]
    for pid in pids:
        with conn_factory() as conn:
            evs = rows(conn, """SELECT id, kind, detail FROM obs_event WHERE person_id = %s AND NOT processed
                                ORDER BY happened_at FOR UPDATE""", (pid,))
            scores = pipeline.rescore_person(conn, pid)
            stats.alerts += alerts.evaluate(conn, pid, [(e["kind"], e["detail"]) for e in evs], scores, now)
            sql(conn, "UPDATE obs_event SET processed = true WHERE id = ANY(%s)", ([e["id"] for e in evs],))
        stats.seen += 1
    return stats


@dataclass(frozen=True)
class Task:
    func: Callable[..., JobStats]
    locks: tuple[str, ...] = ()
    # частый таймер: причина пропустить такт без прогона и без записи в журнал задач (None — пора)
    due: Callable[[ConnFactory, datetime], str | None] | None = None


TASKS: dict[str, Task] = {
    "collect_hh": Task(collect.collect_hh, ("source:hh",)),
    "collect_hh_daily": Task(collect.collect_hh_daily, ("source:hh",)),
    "collect_trudvsem": Task(collect.collect_trudvsem, ("source:trudvsem",)),
    "import_files": Task(files.import_files),
    "mark_gone": Task(collect.mark_gone, ("source:hh",)),
    "score": Task(score),
    "alerts": Task(alerts_pass),
    "collect_social": Task(social.collect_social, ("source:github",)),
    "photos": Task(photos.fetch_photos, ("source:hh",)),
    "digest": Task(lambda cf, clock=None, **kw: learning.build_digest(cf, (clock or SYSTEM).now(), **kw)),
    "apply_digest": Task(learning.apply_digest),
    "digest_mail": Task(mailer.digest_mail),
    "weekly_report": Task(mailer.weekly_report),
    "user_rescore": Task(tweaks.user_rescore),
    "load_watchdog": Task(load_check.load_watchdog),
    "feedback_week": Task(learning.feedback_week),
    "staff_sync": Task(staff_1c.sync_task),
    "reembed_night": Task(search.reembed_night, ("embed",)),
    # своя блокировка (job:<имя>), не source:hh: сбор 18:00 опрос откликов не держит; частоту держит ops.rate_gate
    "collect_hh_responses": Task(hh_responses.collect_hh_responses, due=hh_responses.due),
    # hh-integration S10: один раз после выпуска v1.4.0 — правило «не засчитано» для всей базы. Блокировки всех
    # задач, которые пишут match и сигналы (сборы, отклики hh, импорт, оценка, сигналы): долгие пачки по 200 человек
    # не идут с ними одновременно — занято с любой стороны, вторая получает «уже идёт» (ревью m3).
    "rescore_all": Task(lambda cf, clock=None, **_: pipeline.rescore_all(cf, (clock or SYSTEM).now()),
                        ("source:hh", "source:trudvsem", "job:collect_hh_responses", "job:import_files",
                         "job:score", "job:alerts")),
}


def run(name: str, conn_factory: ConnFactory | None = None, **kw) -> jobs.JobResult:
    t = TASKS[name]
    if t.due is not None:
        why = t.due(conn_factory or tx, (kw.get("clock") or SYSTEM).now())
        if why:
            return jobs.JobResult(True, JobStats(note=why))
    return jobs.run(name, t.func, conn_factory, locks=t.locks, **kw)
