"""Job endpoints: submit, follow, cancel, claim, result, credentials, log;
plus schedule management.

POST /jobs answers 202 Accepted with the created job — execution happens
asynchronously on the worker fleet. This is the "action" entrypoint used by
both the frontend and external automations.

Jobs scheduling (TO_DO.jobs_scheduling): workers are API clients (D5) —
``POST /jobs/claim`` runs the ``SELECT ... FOR UPDATE SKIP LOCKED`` HERE,
side of the backend, and attaches a signed job JWT (typ="job", dedicated
JOB_TOKEN_SECRET) to each claimed job; ``POST /jobs/{id}/result`` receives
the scrubbed outcome; ``POST /jobs/{id}/credentials`` is the one-shot
secret delivery (chantier 3).
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta

from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import (JobLogRecord, JobRecord, JobSecretLinkRecord,
                         JobSecretRecord, JobSourceRecord, JobTokenRecord,
                         JobTypeRecord, ScheduleRecord, as_utc, utcnow)
from app.core.job_tokens import create_job_token, decode_job_token
from app.core.security import (AdminUser, CurrentUser, DbSession, ElevatedAdmin,
                               WorkerAuth)
from app import job_git
from app.core import vault
from app.events import notify_event
from app.services import record
from shared.enums import AuditAction, JobStatus, JobTokenStatus
from shared.job_runtime import scrub_text
from shared.models import (JobClaimOut, JobCreate, JobCredentialOut, JobLogOut,
                           JobOut, JobResultIn, JobSourceInfo, ScheduleCreate,
                           ScheduleOut, ScheduleUpdate)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["jobs"])


async def _attach_has_log(session: DbSession, jobs: list[JobRecord]) -> None:
    """Set the transient ``has_log`` marker on JobOut-ready records (one query)."""
    if not jobs:
        return
    ids = [j.id for j in jobs]
    logged = set((await session.scalars(
        select(JobLogRecord.job_id).where(JobLogRecord.job_id.in_(ids)))).all())
    for j in jobs:
        j.__dict__["has_log"] = j.id in logged


def _job_out(job: JobRecord) -> JobOut:
    out = JobOut.model_validate(job)
    out.has_log = bool(job.__dict__.get("has_log", False))
    return out


async def _pin_commit_if_sourced(session: DbSession, job: JobRecord) -> None:
    """D8: pin branch -> commit hash for git-sourced job types, at creation
    (best effort — a git outage here leaves commit_hash NULL and the worker
    will refuse the job with an explicit error + source_mismatch audit)."""
    source = (await session.scalars(
        select(JobSourceRecord).where(JobSourceRecord.job_type == job.job_type)
    )).first()
    if source is None or job.commit_hash:
        return
    token = await job_git.scheduler_git_token(session)
    ref = source.default_ref or source.branch
    sha = await job_git.resolve_commit(source.repo_url, ref, token)
    if sha:
        job.commit_hash = sha


@router.post("/jobs", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
async def submit_job(body: JobCreate, user: CurrentUser, session: DbSession) -> JobOut:
    """Submit an action for asynchronous execution. Returns immediately."""
    job = JobRecord(
        job_type=body.job_type,
        params=body.params,
        priority=body.priority,
        created_by=body.created_by or user.username,
        status=JobStatus.QUEUED,
    )
    session.add(job)
    await session.flush()
    await _pin_commit_if_sourced(session, job)
    await record(session, AuditAction.JOB_SUBMITTED, user_id=user.id,
                 username=user.username, target=body.job_type, details=f"job #{job.id}")
    await notify_event(session, "job_updated", job_id=job.id, status=job.status)
    # Commit BEFORE the response leaves: the dependency teardown commits too
    # late (after the 202 is sent) — read-after-write on the job row, and a
    # silent loss if the teardown commit fails. pg_notify above is delivered
    # by THIS commit (notify_event runs inside the transaction).
    await session.commit()
    return _job_out(job)


@router.get("/jobs", response_model=list[JobOut])
async def list_jobs(
    user: CurrentUser,
    session: DbSession,
    status_filter: JobStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[JobOut]:
    from sqlalchemy import select
    stmt = select(JobRecord).order_by(JobRecord.id.desc())
    if status_filter:
        stmt = stmt.where(JobRecord.status == status_filter.value)
    jobs = (await session.scalars(stmt.limit(limit).offset(offset))).all()
    await _attach_has_log(session, jobs)
    return [_job_out(j) for j in jobs]


@router.get("/jobs/{job_id}", response_model=JobOut)
async def get_job(job_id: int, user: CurrentUser, session: DbSession) -> JobOut:
    job = await session.get(JobRecord, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    await _attach_has_log(session, [job])
    return _job_out(job)


@router.post("/jobs/{job_id}/cancel", response_model=JobOut)
async def cancel_job(job_id: int, user: CurrentUser, session: DbSession) -> JobOut:
    """Cancel a queued job. A running job is flagged for cooperative cancel."""
    job = await session.get(JobRecord, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    if job.status == JobStatus.QUEUED:
        job.status = JobStatus.CANCELLED
        job.finished_at = utcnow()
    elif job.status == JobStatus.RUNNING:
        job.params = {**job.params, "cancel_requested": True}
    else:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Job already finished ({job.status})")
    # 3.4: cancelling a job REVOKES its job-token jti — the delivery endpoint
    # refuses any further use (audit job_token_revoked).
    if job.job_token_jti:
        tok = await session.get(JobTokenRecord, job.job_token_jti)
        if tok is not None and tok.status in (JobTokenStatus.ACTIVE.value,
                                              JobTokenStatus.DELIVERED.value):
            tok.status = JobTokenStatus.REVOKED.value
            await record(session, AuditAction.JOB_TOKEN_REVOKED,
                         user_id=user.id, username=user.username,
                         target=f"job#{job.id}", details="job cancelled")
    await record(session, AuditAction.JOB_CANCELLED, user_id=user.id,
                 username=user.username, details=f"job #{job.id}")
    await notify_event(session, "job_updated", job_id=job.id, status=job.status)
    await session.commit()  # persist before the response (see submit_job)
    return _job_out(job)


# -- worker-facing: claim / result / credentials / log (D5, chantiers 1 & 3) --

async def _secrets_scope(session: DbSession, job: JobRecord) -> list[tuple[JobSecretLinkRecord, JobSecretRecord]]:
    """The delivery perimeter (D2/D6): secrets linked to the job's type whose
    tenant matches the job's (NULL link = global)."""
    links = (await session.scalars(
        select(JobSecretLinkRecord).where(
            JobSecretLinkRecord.job_type == job.job_type,
            JobSecretLinkRecord.tenant_id == job.tenant_id,
        ))).all()
    out: list[tuple[JobSecretLinkRecord, JobSecretRecord]] = []
    for link in links:
        secret = await session.get(JobSecretRecord, link.secret_id)
        if secret is not None:
            out.append((link, secret))
    return out


async def _job_type_record(session: DbSession, job_type: str) -> JobTypeRecord | None:
    return (await session.scalars(
        select(JobTypeRecord).where(JobTypeRecord.job_type == job_type))).first()


@router.post("/jobs/claim", response_model=list[JobClaimOut])
async def claim_jobs(worker: WorkerAuth, session: DbSession) -> list[JobClaimOut]:
    """Atomically claim queued jobs for this worker (the SKIP LOCKED stays,
    but runs HERE, backend-side — the worker holds no DB credential, D5).

    Each claimed job gets: worker_id, lease_expires_at (D7), a job-token jti
    (job_tokens row, active) and a signed job JWT (typ="job",
    JOB_TOKEN_SECRET) carrying the secrets scope. The JWT lives in the
    worker's memory only.
    """
    settings = get_settings()
    now = utcnow()
    result = await session.execute(
        select(JobRecord)
        .where(JobRecord.status == JobStatus.QUEUED.value)
        .order_by(JobRecord.priority, JobRecord.id)
        .limit(settings.worker_batch_size)
        .with_for_update(skip_locked=True)
    )
    jobs = list(result.scalars().all())
    claims: list[JobClaimOut] = []
    for job in jobs:
        job.status = JobStatus.RUNNING.value
        job.started_at = now
        job.worker_id = worker.id
        job.lease_expires_at = now + timedelta(seconds=settings.job_lease_seconds)
        jtype = await _job_type_record(session, job.job_type)
        max_dur = jtype.max_duration_seconds if jtype else 900
        scope = [link.secret_id for link, _ in await _secrets_scope(session, job)]
        token, jti, expires_at = create_job_token(
            job_id=job.id, worker_id=worker.id, job_type=job.job_type,
            tenant_id=job.tenant_id, secrets_scope=scope,
            max_duration_seconds=max_dur)
        session.add(JobTokenRecord(
            jti=jti, job_id=job.id, worker_id=worker.id,
            status=JobTokenStatus.ACTIVE.value, expires_at=expires_at))
        job.job_token_jti = jti
        source = (await session.scalars(
            select(JobSourceRecord).where(JobSourceRecord.job_type == job.job_type)
        )).first()
        source_info = None
        if source is not None:
            source_info = JobSourceInfo(
                repo_url=source.repo_url, branch=source.branch,
                commit_hash=job.commit_hash,
                deploy_key_secret_id=source.deploy_key_secret_id,
                entrypoint=source.entrypoint, lockfile=source.lockfile)
        await record(session, AuditAction.JOB_CLAIMED, username=worker.name,
                     target=job.job_type, details=f"job #{job.id} worker#{worker.id}")
        await notify_event(session, "job_updated", job_id=job.id, status=job.status)
        await _attach_has_log(session, [job])
        claims.append(JobClaimOut(job=_job_out(job), job_token=token,
                                  source=source_info))
    await session.commit()  # persist before the response (claim is read-after-write)
    return claims


@router.post("/jobs/{job_id}/result", response_model=JobOut)
async def post_result(job_id: int, body: JobResultIn, worker: WorkerAuth,
                      session: DbSession) -> JobOut:
    """A worker reports the outcome of a job it claimed. The result, error
    and log are SCRUBBED HERE against the job's whole secrets scope (defense
    in depth — the worker already scrubbed; a compromised worker cannot
    persist a secret through this endpoint, chantier 8)."""
    job = await session.get(JobRecord, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    if job.worker_id != worker.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Job is not claimed by this worker")
    if job.status != JobStatus.RUNNING.value:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Job is not running ({job.status})")

    # Defense in depth: re-scrub with every linked secret value.
    values: dict[str, str] = {}
    for link, secret in await _secrets_scope(session, job):
        try:
            values[secret.name] = vault.decrypt(secret.ciphertext)
        except vault.InvalidToken:
            logger.warning("job %s: secret %s undecryptable (key rotated)", job_id, secret.name)

    def _scrub_str(text: str | None) -> tuple[str | None, list[str]]:
        if text is None:
            return None, []
        return scrub_text(text, values)

    error, err_matches = _scrub_str(body.error)
    result = body.result
    if result is not None:
        scrubbed, res_matches = scrub_text(json.dumps(result), values)
        try:
            result = json.loads(scrubbed)
        except ValueError:
            result = {"scrubbed": scrubbed}
    else:
        res_matches = []
    log, log_matches = _scrub_str(body.log)
    for name in err_matches + res_matches + log_matches:
        await record(session, AuditAction.LOG_REDACTED, username=worker.name,
                     target=f"job#{job_id}", details=f"secret {name!r} redacted from output")

    job.status = body.status
    job.result = result
    job.error = (error or "")[:2000] if error else None
    job.finished_at = utcnow()
    if log is not None:
        # 8.1: hard cap enforced HERE too (a misbehaving/compromised worker
        # cannot push an unbounded log) — truncation is marked IN the log.
        cap = get_settings().job_log_max_bytes
        raw_bytes = len(log.encode(errors="replace"))
        truncated = body.log_truncated
        if raw_bytes > cap:
            log = log.encode(errors="replace")[:cap].decode(errors="replace")
            truncated = True
            log += f"\n...[TRUNCATED: output exceeded {cap} bytes]...\n"
        session.add(JobLogRecord(
            job_id=job.id, log=log[: 50 * 1024 * 1024], truncated=truncated,
            bytes=raw_bytes))
    # The job is terminal: its token can never deliver again.
    if job.job_token_jti:
        tok = await session.get(JobTokenRecord, job.job_token_jti)
        if tok is not None and tok.status in (JobTokenStatus.ACTIVE.value,
                                              JobTokenStatus.DELIVERED.value):
            tok.status = JobTokenStatus.CONSUMED.value
    await notify_event(session, "job_updated", job_id=job.id, status=job.status)
    await session.commit()
    await _attach_has_log(session, [job])
    return _job_out(job)


@router.post("/jobs/{job_id}/credentials", response_model=JobCredentialOut)
async def deliver_credentials(
    job_id: int,
    worker: WorkerAuth,
    session: DbSession,
    request: Request,
    x_job_token: str | None = Header(default=None, alias="X-Job-Token"),
) -> JobCredentialOut:
    """ONE-SHOT delivery of the job's whole secrets scope (chantier 3, D3).

    Accepts ONLY a job JWT (typ="job", dedicated JOB_TOKEN_SECRET) in
    X-Job-Token, presented by the authenticated worker (Bearer). Cross-job
    use, replay of a consumed jti, expiry, revocation, tenant mismatch,
    CIDR mismatch and the system:scheduler scope are all refused + audited.
    """
    from app.core.security import client_ip, ip_allowed

    if not x_job_token:
        await record(session, AuditAction.SECRET_DELIVERY_DENIED, username=worker.name,
                     target=f"job#{job_id}", details="missing X-Job-Token")
        await session.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Job token required")

    try:
        payload = decode_job_token(x_job_token)
    except HTTPException:
        await record(session, AuditAction.SECRET_DELIVERY_DENIED, username=worker.name,
                     target=f"job#{job_id}", details="invalid job token signature/expiry")
        await session.commit()
        raise

    async def _deny_async(details: str, *, revoked: bool = False) -> None:
        action = (AuditAction.JOB_TOKEN_REVOKED if revoked
                  else AuditAction.SECRET_DELIVERY_DENIED)
        await record(session, action, username=worker.name, target=f"job#{job_id}",
                     details=details)
        await session.commit()

    # P2: the token's job_id must match the URL — cross-job = 403 + audit.
    if payload.get("job_id") != job_id:
        await _deny_async("cross-job token")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Job token does not match this job")
    if payload.get("worker_id") != worker.id:
        await _deny_async("worker_id mismatch")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Job token belongs to another worker")
    if not ip_allowed(client_ip(request), worker.cidr_allowlist):
        await _deny_async("ip outside CIDR allowlist")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Source IP not allowed")

    job = await session.get(JobRecord, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    # D6: tenant coherence between the token, the job and the links.
    if payload.get("tenant_id") != job.tenant_id:
        await _deny_async("tenant mismatch")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Tenant mismatch")
    # The scheduler's own git credential is NEVER deliverable to workers.
    if job.job_type == "system:scheduler":
        await _deny_async("system:scheduler scope is not deliverable")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Scope not deliverable to workers")

    jti = str(payload.get("jti") or "")
    tok = await session.get(JobTokenRecord, jti)
    now = utcnow()
    if tok is None or tok.job_id != job_id:
        await _deny_async("unknown jti")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Unknown job token")
    if tok.status == JobTokenStatus.REVOKED.value:
        await _deny_async("jti revoked", revoked=True)
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Job token revoked")
    if tok.status == JobTokenStatus.CONSUMED.value:
        await _deny_async("jti already consumed (replay)")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Job token already consumed")
    if as_utc(tok.expires_at) <= now:
        await _deny_async("jti expired")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Job token expired")
    if tok.status == JobTokenStatus.DELIVERED.value and tok.delivered_until is not None \
            and as_utc(tok.delivered_until) <= now:
        await _deny_async("redelivery window closed")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Redelivery window closed")

    # Deliver the WHOLE scope in one response (no per-secret fetch).
    scope = await _secrets_scope(session, job)
    secrets_out: list[dict] = []
    undecryptable: list[str] = []
    for link, secret in scope:
        if secret.id not in (payload.get("secrets_scope") or []):
            # Token scope is authoritative (P2): a link added after the
            # claim is NOT delivered by this token.
            continue
        try:
            value = vault.decrypt(secret.ciphertext)
        except vault.InvalidToken:
            undecryptable.append(secret.name)
            continue
        secrets_out.append({"id": secret.id, "name": secret.name, "value": value})

    jtype = await _job_type_record(session, job.job_type)
    window = jtype.redelivery_window_seconds if jtype else 0
    tok.delivery_count += 1
    tok.delivered_at = now
    if window <= 0:
        tok.status = JobTokenStatus.CONSUMED.value  # one-shot strict (D3)
    else:
        tok.status = JobTokenStatus.DELIVERED.value
        tok.delivered_until = min(now + timedelta(seconds=window), as_utc(tok.expires_at))

    await record(session, AuditAction.SECRET_DELIVERED, username=worker.name,
                 target=f"job#{job_id}",
                 details=f"worker#{worker.id} secrets={[s['id'] for s in secrets_out]} "
                         f"delivery={tok.delivery_count}"
                         + (f" undecryptable={undecryptable}" if undecryptable else ""))
    for name in undecryptable:
        await record(session, AuditAction.SECRET_DELIVERY_DENIED, username=worker.name,
                     target=f"job#{job_id}", details=f"secret {name!r} undecryptable (key rotated)")
    await session.commit()
    return JobCredentialOut(job_id=job_id, secrets=secrets_out,
                            delivery_count=tok.delivery_count)


@router.get("/jobs/{job_id}/log", response_model=JobLogOut)
async def get_job_log(job_id: int, admin: ElevatedAdmin, session: DbSession) -> JobLogOut:
    """Full (scrubbed) log of a job — admin + live TOTP elevation only
    (8.3): even scrubbed, logs stay sensitive (hostnames, paths, emails)."""
    job = await session.get(JobRecord, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    log = (await session.scalars(
        select(JobLogRecord).where(JobLogRecord.job_id == job_id))).first()
    if log is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No log for this job")
    return JobLogOut(job_id=job_id, truncated=log.truncated, bytes=log.bytes,
                     created_at=log.created_at, log=log.log)


# -- schedules ---------------------------------------------------------------

@router.get("/schedules", response_model=list[ScheduleOut])
async def list_schedules(admin: AdminUser, session: DbSession) -> list[ScheduleOut]:
    from sqlalchemy import select
    schedules = (await session.scalars(select(ScheduleRecord))).all()
    return [ScheduleOut.model_validate(s) for s in schedules]


@router.post("/schedules", response_model=ScheduleOut, status_code=201)
async def create_schedule(body: ScheduleCreate, admin: ElevatedAdmin, session: DbSession) -> ScheduleOut:
    try:
        from apscheduler.triggers.cron import CronTrigger
        CronTrigger.from_crontab(body.cron)
    except Exception as exc:
        raise HTTPException(400, f"Invalid cron expression: {exc}") from exc
    schedule = ScheduleRecord(
        job_type=body.job_type, params=body.params, cron=body.cron,
        enabled=body.enabled, missed_policy=body.missed_policy.value,
    )
    session.add(schedule)
    await session.flush()
    await notify_event(session, "schedule_updated", schedule_id=schedule.id)
    await session.commit()  # persist before the 201 (teardown commits too late)
    return ScheduleOut.model_validate(schedule)


@router.patch("/schedules/{schedule_id}", response_model=ScheduleOut)
async def update_schedule(schedule_id: int, body: ScheduleUpdate,
                          admin: ElevatedAdmin, session: DbSession) -> ScheduleOut:
    """Update a schedule's cron expression, params or enabled flag."""
    schedule = await session.get(ScheduleRecord, schedule_id)
    if schedule is None:
        raise HTTPException(404, "Schedule not found")
    if body.cron is not None:
        try:
            from apscheduler.triggers.cron import CronTrigger
            CronTrigger.from_crontab(body.cron)
        except Exception as exc:
            raise HTTPException(400, f"Invalid cron expression: {exc}") from exc
        schedule.cron = body.cron
    if body.params is not None:
        schedule.params = body.params
    if body.enabled is not None:
        schedule.enabled = body.enabled
    if body.missed_policy is not None:
        schedule.missed_policy = body.missed_policy.value
    await session.flush()
    await notify_event(session, "schedule_updated", schedule_id=schedule.id)
    await session.commit()  # persist before the response
    return ScheduleOut.model_validate(schedule)


@router.delete("/schedules/{schedule_id}", status_code=204)
async def delete_schedule(schedule_id: int, admin: ElevatedAdmin, session: DbSession) -> None:
    schedule = await session.get(ScheduleRecord, schedule_id)
    if schedule is None:
        raise HTTPException(404, "Schedule not found")
    await session.delete(schedule)
    await notify_event(session, "schedule_updated", schedule_id=schedule_id)
    await session.commit()  # persist before the 204
