"""Job secret vault (TO_DO.jobs_scheduling, chantier 2) + link matrix.

P6: this vault is SYSTEM-OWNED and strictly separated from the personal
password vault (/passwords): NO endpoint here ever returns a plaintext to
a human. Secrets are written once (create/update replaces the ciphertext),
listed as metadata, linked to job_types (the delivery perimeter, D2), and
the only plaintext path is the worker delivery endpoint (chantier 3).

All writes require admin + live TOTP elevation (ElevatedAdmin) and are
audited. Ciphertexts use the shared Fernet layer (app/core/vault.py) —
VAULT_MASTER_KEY from env, never in the database.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.core import vault
from app.core.db import JobSecretLinkRecord, JobSecretRecord, utcnow
from app.core.security import AdminUser, DbSession, ElevatedAdmin
from app.events import notify_event
from app.services import record
from shared.enums import AuditAction
from shared.models import (JobSecretCreate, JobSecretLinkIn, JobSecretLinkOut,
                           JobSecretOut, JobSecretUpdate)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["job-secrets"])


def _out(s: JobSecretRecord) -> JobSecretOut:
    # NEVER the ciphertext, NEVER a plaintext — metadata only (P6).
    return JobSecretOut(
        id=s.id, name=s.name, description=s.description,
        rotation_hint=s.rotation_hint, tenant_id=s.tenant_id,
        created_by=s.created_by, created_at=s.created_at, updated_at=s.updated_at)


@router.get("/job-secrets", response_model=list[JobSecretOut])
async def list_job_secrets(admin: AdminUser, session: DbSession) -> list[JobSecretOut]:
    secrets = (await session.scalars(
        select(JobSecretRecord).order_by(JobSecretRecord.name))).all()
    return [_out(s) for s in secrets]


@router.get("/job-secrets/{secret_id}", response_model=JobSecretOut)
async def get_job_secret(secret_id: int, admin: AdminUser,
                         session: DbSession) -> JobSecretOut:
    """Metadata of one secret — never the value, never the ciphertext (P6)."""
    secret = await session.get(JobSecretRecord, secret_id)
    if secret is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job secret not found")
    return _out(secret)


@router.post("/job-secrets", response_model=JobSecretOut, status_code=status.HTTP_201_CREATED)
async def create_job_secret(body: JobSecretCreate, admin: ElevatedAdmin,
                            session: DbSession) -> JobSecretOut:
    """Create a job secret. The plaintext is accepted ONCE here, encrypted
    immediately (fresh IV) and never returned."""
    existing = (await session.scalars(
        select(JobSecretRecord).where(JobSecretRecord.name == body.name))).first()
    if existing is not None:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"A job secret named {body.name!r} already exists")
    secret = JobSecretRecord(
        name=body.name, description=body.description,
        ciphertext=vault.encrypt(body.secret),  # fresh IV per save
        rotation_hint=body.rotation_hint, tenant_id=body.tenant_id,
        created_by=admin.username)
    session.add(secret)
    await session.flush()
    await record(session, AuditAction.JOB_SECRET_CREATED, user_id=admin.id,
                 username=admin.username, target=body.name,
                 details=f"job_secret#{secret.id}")
    await notify_event(session, "job_secrets_changed")
    await session.commit()
    return _out(secret)


@router.patch("/job-secrets/{secret_id}", response_model=JobSecretOut)
async def update_job_secret(secret_id: int, body: JobSecretUpdate,
                            admin: ElevatedAdmin, session: DbSession) -> JobSecretOut:
    """Update metadata and/or REPLACE the secret (the old plaintext is
    never exposed — P6)."""
    secret = await session.get(JobSecretRecord, secret_id)
    if secret is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job secret not found")
    if body.description is not None:
        secret.description = body.description
    if body.rotation_hint is not None:
        secret.rotation_hint = body.rotation_hint
    if "tenant_id" in body.model_fields_set:
        secret.tenant_id = body.tenant_id
    if body.secret is not None:
        # Replace, never reveal: fresh IV, new ciphertext.
        secret.ciphertext = vault.encrypt(body.secret)
    secret.updated_at = utcnow()
    await record(session, AuditAction.JOB_SECRET_UPDATED, user_id=admin.id,
                 username=admin.username, target=secret.name,
                 details=f"job_secret#{secret.id}"
                         + (" (value replaced)" if body.secret is not None else ""))
    await notify_event(session, "job_secrets_changed")
    await session.commit()
    return _out(secret)


@router.delete("/job-secrets/{secret_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_job_secret(secret_id: int, admin: ElevatedAdmin,
                            session: DbSession) -> None:
    """Delete a job secret — refused while a link still references it
    (detach explicitly first, or the delivery scope would silently change)."""
    secret = await session.get(JobSecretRecord, secret_id)
    if secret is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job secret not found")
    link = (await session.scalars(
        select(JobSecretLinkRecord).where(
            JobSecretLinkRecord.secret_id == secret_id).limit(1))).first()
    if link is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Job secret {secret.name!r} is still linked to job_type "
            f"{link.job_type!r} — unlink it first (DELETE /job-secret-links/{link.id})")
    name = secret.name
    await session.delete(secret)
    await record(session, AuditAction.JOB_SECRET_DELETED, user_id=admin.id,
                 username=admin.username, target=name, details=f"job_secret#{secret_id}")
    await notify_event(session, "job_secrets_changed")
    await session.commit()


# -- link matrix (job_type -> secret_id): THE perimeter (D2) -------------------

@router.get("/job-secret-links", response_model=list[JobSecretLinkOut])
async def list_links(admin: AdminUser, session: DbSession) -> list[JobSecretLinkOut]:
    links = (await session.scalars(
        select(JobSecretLinkRecord).order_by(JobSecretLinkRecord.job_type))).all()
    return [JobSecretLinkOut(id=link.id, job_type=link.job_type,
                             secret_id=link.secret_id,
                             secret_name=link.secret.name if link.secret else "",
                             tenant_id=link.tenant_id)
            for link in links]


@router.post("/job-secret-links", response_model=JobSecretLinkOut,
             status_code=status.HTTP_201_CREATED)
async def create_link(body: JobSecretLinkIn, admin: ElevatedAdmin,
                      session: DbSession) -> JobSecretLinkOut:
    secret = await session.get(JobSecretRecord, body.secret_id)
    if secret is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job secret not found")
    dupe = (await session.scalars(
        select(JobSecretLinkRecord).where(
            JobSecretLinkRecord.job_type == body.job_type,
            JobSecretLinkRecord.secret_id == body.secret_id,
            JobSecretLinkRecord.tenant_id == body.tenant_id))).first()
    if dupe is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Link already exists")
    link = JobSecretLinkRecord(job_type=body.job_type, secret_id=body.secret_id,
                               tenant_id=body.tenant_id)
    session.add(link)
    await session.flush()
    await record(session, AuditAction.JOB_SECRET_LINKED, user_id=admin.id,
                 username=admin.username, target=body.job_type,
                 details=f"job_secret#{body.secret_id} ({secret.name})")
    await notify_event(session, "job_secrets_changed")
    await session.commit()
    return JobSecretLinkOut(id=link.id, job_type=link.job_type,
                            secret_id=link.secret_id, secret_name=secret.name,
                            tenant_id=link.tenant_id)


@router.delete("/job-secret-links/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_link(link_id: int, admin: ElevatedAdmin, session: DbSession) -> None:
    link = await session.get(JobSecretLinkRecord, link_id)
    if link is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Link not found")
    await record(session, AuditAction.JOB_SECRET_UNLINKED, user_id=admin.id,
                 username=admin.username, target=link.job_type,
                 details=f"job_secret#{link.secret_id} link#{link_id}")
    await session.delete(link)
    await notify_event(session, "job_secrets_changed")
    await session.commit()
