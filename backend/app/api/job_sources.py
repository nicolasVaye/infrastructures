"""Git sources of job types (chantier 4) + the job_types registry.

``job_sources`` maps a job_type to its git repo; the deploy key is a JOB
SECRET (never stored here, never on the worker). At enqueue the scheduler
pins branch -> commit (D8); the worker fetches that sha only and aborts on
mismatch (audit source_mismatch).

``job_types`` carries the per-type execution policy: max duration (job JWT
exp), redelivery window (D3) and the idempotent flag (D1 — documented, no
auto-retry in this perimeter).
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.core.db import JobSecretRecord, JobSourceRecord, JobTypeRecord
from app.core.security import CurrentUser, DbSession, ElevatedAdmin
from app.events import notify_event
from app.services import record
from shared.enums import AuditAction
from shared.models import (JobSourceCreate, JobSourceOut, JobSourceUpdate,
                           JobTypeOut, JobTypeUpdate)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["job-sources"])


# -- git sources ----------------------------------------------------------------

@router.get("/job-sources", response_model=list[JobSourceOut])
async def list_sources(user: CurrentUser, session: DbSession) -> list[JobSourceOut]:
    rows = (await session.scalars(
        select(JobSourceRecord).order_by(JobSourceRecord.job_type))).all()
    return [JobSourceOut.model_validate(r) for r in rows]


@router.post("/job-sources", response_model=JobSourceOut, status_code=status.HTTP_201_CREATED)
async def create_source(body: JobSourceCreate, admin: ElevatedAdmin,
                        session: DbSession) -> JobSourceOut:
    secret = await session.get(JobSecretRecord, body.deploy_key_secret_id)
    if secret is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "deploy_key_secret_id must reference an existing job secret")
    dupe = (await session.scalars(
        select(JobSourceRecord).where(JobSourceRecord.job_type == body.job_type))).first()
    if dupe is not None:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"job_type {body.job_type!r} already has a source")
    row = JobSourceRecord(
        job_type=body.job_type, repo_url=body.repo_url, branch=body.branch,
        deploy_key_secret_id=body.deploy_key_secret_id,
        entrypoint=body.entrypoint, lockfile=body.lockfile,
        default_ref=body.default_ref)
    session.add(row)
    await session.flush()
    await record(session, AuditAction.JOB_SOURCE_CREATED, user_id=admin.id,
                 username=admin.username, target=body.job_type,
                 details=f"repo={body.repo_url} branch={body.branch}")
    await notify_event(session, "job_sources_changed")
    await session.commit()
    return JobSourceOut.model_validate(row)


@router.patch("/job-sources/{source_id}", response_model=JobSourceOut)
async def update_source(source_id: int, body: JobSourceUpdate, admin: ElevatedAdmin,
                        session: DbSession) -> JobSourceOut:
    row = await session.get(JobSourceRecord, source_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job source not found")
    if body.deploy_key_secret_id is not None:
        secret = await session.get(JobSecretRecord, body.deploy_key_secret_id)
        if secret is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                "deploy_key_secret_id must reference an existing job secret")
        row.deploy_key_secret_id = body.deploy_key_secret_id
    for field in ("repo_url", "branch", "entrypoint", "lockfile", "default_ref"):
        value = getattr(body, field)
        if value is not None:
            setattr(row, field, value)
    await record(session, AuditAction.JOB_SOURCE_UPDATED, user_id=admin.id,
                 username=admin.username, target=row.job_type, details=f"source#{source_id}")
    await notify_event(session, "job_sources_changed")
    await session.commit()
    return JobSourceOut.model_validate(row)


@router.delete("/job-sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_source(source_id: int, admin: ElevatedAdmin, session: DbSession) -> None:
    row = await session.get(JobSourceRecord, source_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job source not found")
    await record(session, AuditAction.JOB_SOURCE_DELETED, user_id=admin.id,
                 username=admin.username, target=row.job_type, details=f"source#{source_id}")
    await session.delete(row)
    await notify_event(session, "job_sources_changed")
    await session.commit()


# -- job types registry -----------------------------------------------------------

@router.get("/job-types", response_model=list[JobTypeOut])
async def list_job_types(user: CurrentUser, session: DbSession) -> list[JobTypeOut]:
    rows = (await session.scalars(
        select(JobTypeRecord).order_by(JobTypeRecord.job_type))).all()
    return [JobTypeOut.model_validate(r) for r in rows]


@router.patch("/job-types/{job_type}", response_model=JobTypeOut)
async def update_job_type(job_type: str, body: JobTypeUpdate, admin: ElevatedAdmin,
                          session: DbSession) -> JobTypeOut:
    row = (await session.scalars(
        select(JobTypeRecord).where(JobTypeRecord.job_type == job_type))).first()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown job_type")
    for field in ("description", "max_duration_seconds",
                  "redelivery_window_seconds", "idempotent"):
        value = getattr(body, field)
        if value is not None:
            setattr(row, field, value)
    await record(session, AuditAction.JOB_TYPE_UPDATED, user_id=admin.id,
                 username=admin.username, target=job_type,
                 details=f"max_duration={row.max_duration_seconds} "
                         f"redelivery_window={row.redelivery_window_seconds} "
                         f"idempotent={row.idempotent}")
    await notify_event(session, "job_sources_changed")
    await session.commit()
    return JobTypeOut.model_validate(row)
