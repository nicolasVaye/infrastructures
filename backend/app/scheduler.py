"""CRON scheduler — a CENTRAL component with database access (D5).

Run with ``python -m app.scheduler``. Unlike execution workers (pure API
clients), the scheduler stays inside the cluster: it enqueues jobs from the
``schedules`` table, pins git commits (D8, with its own read-only system
credential), sweeps expired job leases (D7) and stale workers.

HA (6.1): N instances may run at once — leader election via a Postgres
advisory lock taken for the whole tick transaction
(``pg_try_advisory_xact_lock``): exactly one instance executes each tick,
the standbys skip it. No job is ever enqueued twice. On SQLite (single dev
process) there is no advisory lock: the tick just runs.

Missed occurrences (central was down, 6.4): per-schedule ``missed_policy``
— catch_up enqueues one catch-up job + alert, skip fast-forwards silently,
alert (default) only raises an alert.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import select, text

from app.bootstrap import ensure_schema
from app.core.config import get_settings
from app.core.db import (JobRecord, JobTokenRecord, ScheduleRecord, WorkerRecord,
                         as_utc, get_session_factory, utcnow)
from app.events import notify_event
from app.job_git import resolve_commit, scheduler_git_token
from app.notifications import emit_alert
from app.services import record
from shared.enums import AuditAction, JobStatus, JobTokenStatus

logger = logging.getLogger(__name__)


async def _pin_commit(session, job: JobRecord) -> None:
    """D8: resolve branch -> commit hash for git-sourced job types."""
    from app.core.db import JobSourceRecord
    source = (await session.scalars(
        select(JobSourceRecord).where(JobSourceRecord.job_type == job.job_type)
    )).first()
    if source is None or job.commit_hash:
        return
    token = await scheduler_git_token(session)
    sha = await resolve_commit(source.repo_url, source.default_ref or source.branch, token)
    if sha:
        job.commit_hash = sha
    else:
        logger.warning("Could not pin commit for job_type %s (%s) — worker will refuse it",
                       job.job_type, source.repo_url)


async def _enqueue_due_schedules(session) -> int:
    """One pass over enabled schedules. Returns the number of jobs enqueued."""
    from croniter import croniter as _Croniter
    now = utcnow()
    enqueued = 0
    schedules = (await session.scalars(
        select(ScheduleRecord).where(ScheduleRecord.enabled.is_(True)))).all()
    for schedule in schedules:
        # SQLite returns naive datetimes: normalize before comparing (as_utc).
        last_run = as_utc(schedule.last_run_at) if schedule.last_run_at else None
        base = last_run or (now - timedelta(seconds=1))
        iterator = _Croniter(schedule.cron, base)
        fires: list[datetime] = []
        while True:
            nf = as_utc(iterator.get_next(datetime))
            if nf > now or len(fires) > 1000:  # safety cap
                break
            fires.append(nf)
        policy = schedule.missed_policy or "alert"
        if last_run is None:
            enqueue = True  # first run: enqueue immediately
        elif not fires:
            continue
        else:
            missed = len(fires) > 1  # more than one fire since last_run_at = downtime
            if not missed:
                enqueue = True  # normal due fire
            elif policy == "catch_up":
                enqueue = True
                await emit_alert(session, "schedule_missed", severity="warning",
                                 title=f"Schedule {schedule.job_type!r} missed {len(fires)} "
                                       f"occurrence(s) — catch-up enqueued",
                                 details=f"schedule#{schedule.id} cron={schedule.cron}")
            elif policy == "skip":
                enqueue = False
            else:  # alert (default): notify only, do not run missed occurrences
                enqueue = False
                await emit_alert(session, "schedule_missed", severity="warning",
                                 title=f"Schedule {schedule.job_type!r} missed {len(fires)} "
                                       f"occurrence(s) during downtime — skipped (policy=alert)",
                                 details=f"schedule#{schedule.id} cron={schedule.cron}")
        if enqueue:
            job = JobRecord(
                job_type=schedule.job_type,
                params=schedule.params,
                created_by=f"schedule#{schedule.id}",
                status=JobStatus.QUEUED.value,
            )
            session.add(job)
            await session.flush()
            await _pin_commit(session, job)
            enqueued += 1
            await notify_event(session, "job_updated", job_id=job.id, status=job.status)
        schedule.last_run_at = now
    return enqueued


async def _sweep_expired_leases(session) -> int:
    """D7: RUNNING jobs whose lease expired (worker died mid-job) become
    failed(lease_expired) + alert — NEVER re-queued (D1)."""
    now = utcnow()
    rows = (await session.scalars(
        select(JobRecord).where(
            JobRecord.status == JobStatus.RUNNING.value,
            JobRecord.lease_expires_at.is_not(None),
            JobRecord.lease_expires_at <= now,
        ))).all()
    for job in rows:
        job.status = JobStatus.FAILED.value
        job.error = "lease_expired: the worker stopped heartbeating"
        job.finished_at = now
        if job.job_token_jti:
            tok = await session.get(JobTokenRecord, job.job_token_jti)
            if tok is not None and tok.status in (JobTokenStatus.ACTIVE.value,
                                                  JobTokenStatus.DELIVERED.value):
                tok.status = JobTokenStatus.REVOKED.value
        await record(session, AuditAction.JOB_LEASE_EXPIRED,
                     username="scheduler", target=f"job#{job.id}",
                     details=f"worker#{job.worker_id}")
        await notify_event(session, "job_updated", job_id=job.id, status=job.status)
        await emit_alert(session, "lease_expired", severity="error",
                         title=f"Job #{job.id} ({job.job_type}) lease expired",
                         details="worker stopped heartbeating — job failed, NOT re-queued (D1)",
                         job_id=job.id, worker_id=job.worker_id)
    return len(rows)


async def _sweep_stale_workers(session) -> int:
    """Workers silent longer than worker_stale_seconds are reported once
    (audit worker_heartbeat_stale + alert worker_stale)."""
    settings = get_settings()
    now = utcnow()
    threshold = timedelta(seconds=settings.worker_stale_seconds)
    workers = (await session.scalars(
        select(WorkerRecord).where(WorkerRecord.is_active.is_(True)))).all()
    n = 0
    for w in workers:
        ref = w.last_seen_at or w.created_at
        if ref is None or now - as_utc(ref) <= threshold:
            continue
        if w.stale_alerted_at is not None and now - as_utc(w.stale_alerted_at) <= threshold:
            continue  # already alerted recently — no audit spam
        w.stale_alerted_at = now
        await record(session, AuditAction.WORKER_HEARTBEAT_STALE,
                     username=w.name, target=f"worker#{w.id}",
                     details=f"last seen {as_utc(ref).isoformat()}")
        await emit_alert(session, "worker_stale", severity="warning",
                         title=f"Worker {w.name!r} is silent "
                               f"({(now - as_utc(ref)).total_seconds():.0f}s)",
                         details="heartbeat missing — check the host",
                         worker_id=w.id)
        n += 1
    if n:
        await notify_event(session, "workers_changed")
    return n


async def scheduler_tick() -> None:
    """One scheduler pass. On Postgres the whole tick runs under a
    transaction-scoped advisory lock: exactly one instance (the leader)
    executes it; the others skip (standby)."""
    settings = get_settings()
    is_sqlite = settings.database_url.startswith("sqlite")
    async with get_session_factory()() as session:
        if not is_sqlite:
            got = (await session.execute(
                text("SELECT pg_try_advisory_xact_lock(:k)"),
                {"k": settings.scheduler_leader_lock_key})).scalar()
            if not got:
                return  # standby instance: the leader runs this tick
        enqueued = await _enqueue_due_schedules(session)
        expired = await _sweep_expired_leases(session)
        stale = await _sweep_stale_workers(session)
        await session.commit()
        if enqueued or expired or stale:
            logger.info("Scheduler tick: enqueued=%d lease_expired=%d stale_workers=%d",
                        enqueued, expired, stale)


async def scheduler_loop() -> None:
    settings = get_settings()
    logger.info("Scheduler started (leader election via advisory lock, interval=%.0fs)",
                settings.scheduler_interval_seconds)
    while True:
        try:
            await scheduler_tick()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — the scheduler must survive any failure
            logger.exception("Scheduler tick failed")
        await asyncio.sleep(settings.scheduler_interval_seconds)


async def main() -> None:
    logging.basicConfig(level="INFO",
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    # Schema + seed are idempotent and advisory-locked (same as the API boot).
    await ensure_schema()
    await scheduler_loop()


if __name__ == "__main__":
    asyncio.run(main())
