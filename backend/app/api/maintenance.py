"""System maintenance endpoint callable BY WORKERS (TO_DO.jobs_scheduling).

The ``maintenance.cleanup_sessions`` job no longer touches the database
directly (D5: workers hold no DB credential) — the worker runs the handler,
which calls this endpoint with its worker JWT. It purges:

- dead session rows (expired or revoked older than keep_days),
- terminal job tokens (consumed/revoked) past their expiry (3.4),
- job logs older than the retention (chantier 8.3).
"""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter
from sqlalchemy import delete

from app.core.config import get_settings
from app.core.db import (JobLogRecord, JobTokenRecord, SessionRecord, utcnow)
from app.core.security import DbSession, WorkerAuth
from shared.enums import JobTokenStatus

router = APIRouter(tags=["maintenance"])


@router.post("/system/cleanup-sessions")
async def cleanup_sessions(worker: WorkerAuth, session: DbSession) -> dict:
    """Nightly purge, driven by the maintenance.cleanup_sessions schedule."""
    settings = get_settings()
    keep_days = 7
    cutoff = utcnow() - timedelta(days=keep_days)
    expired = await session.execute(
        delete(SessionRecord).where(SessionRecord.expires_at < cutoff))
    revoked = await session.execute(
        delete(SessionRecord).where(
            SessionRecord.revoked_at.is_not(None),
            SessionRecord.revoked_at < cutoff))
    # Terminal job tokens past expiry (3.4 purge).
    tok_cutoff = utcnow()
    tokens = await session.execute(
        delete(JobTokenRecord).where(
            JobTokenRecord.status.in_([JobTokenStatus.CONSUMED.value,
                                       JobTokenStatus.REVOKED.value]),
            JobTokenRecord.expires_at < tok_cutoff))
    # Job logs past retention (8.3).
    log_cutoff = utcnow() - timedelta(days=settings.job_log_retention_days)
    logs = await session.execute(
        delete(JobLogRecord).where(JobLogRecord.created_at < log_cutoff))
    await session.commit()
    return {
        "expired_deleted": expired.rowcount,
        "revoked_deleted": revoked.rowcount,
        "job_tokens_purged": tokens.rowcount,
        "job_logs_purged": logs.rowcount,
    }
