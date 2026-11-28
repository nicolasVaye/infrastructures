"""Worker administration + worker-facing endpoints (TO_DO.jobs_scheduling,
chantier 1).

Admin side (humans): CRUD of workers, revoke (kick), list with live state.
The api_key is generated at creation and returned ONCE — only its sha256
hash is stored (same pattern as initial passwords).

Worker side (machines, WorkerAuth = typ="worker" JWT + CIDR check):
``POST /workers/heartbeat`` refreshes last_seen_at AND the lease of the
worker's running jobs (D7), and PULLS the cooperative-cancel flags (the
worker learns cancellations here — no SSE needed, P5).
"""

from __future__ import annotations

import logging
import secrets
from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import JobRecord, JobTokenRecord, WorkerRecord, as_utc, utcnow
from app.core.security import (AdminUser, DbSession, ElevatedAdmin, WorkerAuth,
                               token_hash)
from app.events import notify_event
from app.services import record
from shared.enums import AuditAction, JobStatus, JobTokenStatus
from shared.models import (WorkerCreate, WorkerCreatedOut, WorkerHeartbeatOut,
                           WorkerOut, WorkerUpdate)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["workers"])


def _out(w: WorkerRecord, *, stale_seconds: int | None = None) -> WorkerOut:
    settings = get_settings()
    stale = stale_seconds if stale_seconds is not None else settings.worker_stale_seconds
    connected = bool(
        w.is_active and w.last_seen_at is not None
        and (utcnow() - as_utc(w.last_seen_at)).total_seconds() <= stale
    )
    return WorkerOut(
        id=w.id, name=w.name, label=w.label,
        cidr_allowlist=list(w.cidr_allowlist or []),
        tenant_id=w.tenant_id, is_active=w.is_active,
        created_at=w.created_at, last_seen_at=w.last_seen_at,
        connected=connected,
    )


# -- admin CRUD ----------------------------------------------------------------

@router.get("/workers", response_model=list[WorkerOut])
async def list_workers(admin: AdminUser, session: DbSession) -> list[WorkerOut]:
    workers = (await session.scalars(
        select(WorkerRecord).order_by(WorkerRecord.id))).all()
    return [_out(w) for w in workers]


@router.post("/workers", response_model=WorkerCreatedOut, status_code=status.HTTP_201_CREATED)
async def create_worker(body: WorkerCreate, admin: ElevatedAdmin,
                        session: DbSession) -> WorkerCreatedOut:
    """Create a worker. The api_key is returned ONCE here; only its hash
    is persisted."""
    import ipaddress
    for cidr in body.cidr_allowlist:
        try:
            ipaddress.ip_network(cidr, strict=False)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                f"Invalid CIDR {cidr!r}: {exc}") from exc
    existing = (await session.scalars(
        select(WorkerRecord).where(WorkerRecord.name == body.name))).first()
    if existing is not None:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Worker {body.name!r} already exists")
    api_key = secrets.token_urlsafe(32)
    worker = WorkerRecord(
        name=body.name, label=body.label, tenant_id=body.tenant_id,
        cidr_allowlist=list(body.cidr_allowlist),
        api_key_hash=token_hash(api_key), is_active=True,
    )
    session.add(worker)
    await session.flush()
    await record(session, AuditAction.WORKER_CREATED, user_id=admin.id,
                 username=admin.username, target=body.name,
                 details=f"worker#{worker.id} cidrs={body.cidr_allowlist}")
    await notify_event(session, "workers_changed")
    await session.commit()  # persist before the 201 (teardown commits too late)
    return WorkerCreatedOut(id=worker.id, name=worker.name, api_key=api_key)


@router.patch("/workers/{worker_id}", response_model=WorkerOut)
async def update_worker(worker_id: int, body: WorkerUpdate, admin: ElevatedAdmin,
                        session: DbSession) -> WorkerOut:
    worker = await session.get(WorkerRecord, worker_id)
    if worker is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Worker not found")
    import ipaddress
    if body.cidr_allowlist is not None:
        for cidr in body.cidr_allowlist:
            try:
                ipaddress.ip_network(cidr, strict=False)
            except ValueError as exc:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                    f"Invalid CIDR {cidr!r}: {exc}") from exc
        worker.cidr_allowlist = list(body.cidr_allowlist)
    if body.label is not None:
        worker.label = body.label
    if body.is_active is not None and body.is_active != worker.is_active:
        worker.is_active = body.is_active
        if not body.is_active:
            # Deactivation kicks the worker: revoke every active job token
            # of its running jobs (3.4).
            await _revoke_worker_tokens(session, worker, reason="worker disabled")
    await record(session, AuditAction.WORKER_UPDATED, user_id=admin.id,
                 username=admin.username, target=worker.name,
                 details=f"worker#{worker.id}")
    await notify_event(session, "workers_changed")
    await session.commit()
    return _out(worker)


async def _revoke_worker_tokens(session, worker: WorkerRecord, *, reason: str) -> int:
    """Revoke every non-terminal job token of the worker's jobs (kick)."""
    rows = (await session.scalars(
        select(JobTokenRecord).where(
            JobTokenRecord.worker_id == worker.id,
            JobTokenRecord.status.in_([JobTokenStatus.ACTIVE.value,
                                        JobTokenStatus.DELIVERED.value]),
        ))).all()
    for row in rows:
        row.status = JobTokenStatus.REVOKED.value
        await record(session, AuditAction.JOB_TOKEN_REVOKED,
                     username=worker.name, target=f"job#{row.job_id}",
                     details=reason)
    return len(rows)


@router.post("/workers/{worker_id}/revoke", response_model=WorkerOut)
async def revoke_worker(worker_id: int, admin: ElevatedAdmin,
                        session: DbSession) -> WorkerOut:
    """Kick a worker: deactivate it and revoke the jti of all its jobs in
    flight (3.4) — the delivery endpoint then refuses any further use."""
    worker = await session.get(WorkerRecord, worker_id)
    if worker is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Worker not found")
    worker.is_active = False
    n = await _revoke_worker_tokens(session, worker, reason="worker revoked by admin")
    await record(session, AuditAction.WORKER_REVOKED, user_id=admin.id,
                 username=admin.username, target=worker.name,
                 details=f"worker#{worker.id} revoked_job_tokens={n}")
    await notify_event(session, "workers_changed")
    await session.commit()
    return _out(worker)


@router.delete("/workers/{worker_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_worker(worker_id: int, admin: ElevatedAdmin,
                        session: DbSession) -> None:
    worker = await session.get(WorkerRecord, worker_id)
    if worker is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Worker not found")
    jobs = (await session.scalars(
        select(JobRecord.id).where(JobRecord.worker_id == worker.id).limit(1))).first()
    if jobs is not None:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "Worker has jobs attached — revoke it instead")
    await record(session, AuditAction.WORKER_DELETED, user_id=admin.id,
                 username=admin.username, target=worker.name,
                 details=f"worker#{worker.id}")
    await session.delete(worker)
    await notify_event(session, "workers_changed")
    await session.commit()


@router.get("/workers/health")
async def workers_health(admin: AdminUser, session: DbSession) -> dict:
    """Health panel payload: per-worker state + job lease overview."""
    settings = get_settings()
    workers = (await session.scalars(select(WorkerRecord).order_by(WorkerRecord.id))).all()
    running = (await session.scalars(
        select(JobRecord).where(JobRecord.status == JobStatus.RUNNING.value))).all()
    now = utcnow()
    lease_expired = [j.id for j in running
                     if j.lease_expires_at is not None
                     and as_utc(j.lease_expires_at) <= now]
    return {
        "workers": [_out(w) for w in workers],
        "stale_seconds": settings.worker_stale_seconds,
        "running_jobs": len(running),
        "lease_expired_running": lease_expired,
    }


# -- worker-facing --------------------------------------------------------------

@router.post("/workers/heartbeat", response_model=WorkerHeartbeatOut)
async def worker_heartbeat(worker: WorkerAuth, request: Request,
                           session: DbSession) -> WorkerHeartbeatOut:
    """Worker heartbeat (every ~30 s while running, best-effort P5):
    refreshes last_seen_at and the lease of the worker's RUNNING jobs (D7),
    and pulls the cooperative-cancel flags of those jobs."""
    settings = get_settings()
    now = utcnow()
    was_connected = worker.last_seen_at is not None and (
        now - as_utc(worker.last_seen_at)).total_seconds() <= settings.worker_stale_seconds
    worker.last_seen_at = now
    worker.stale_alerted_at = None

    lease_until = now + timedelta(seconds=settings.job_lease_seconds)
    running = (await session.scalars(
        select(JobRecord).where(
            JobRecord.worker_id == worker.id,
            JobRecord.status == JobStatus.RUNNING.value,
        ))).all()
    cancel_requested: list[int] = []
    for job in running:
        job.lease_expires_at = lease_until
        if (job.params or {}).get("cancel_requested"):
            cancel_requested.append(job.id)
    if not was_connected:
        # State flip: let the admin health panel react live.
        await notify_event(session, "workers_changed")
    await session.commit()
    return WorkerHeartbeatOut(cancel_requested=cancel_requested)
