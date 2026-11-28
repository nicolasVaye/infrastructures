"""DTOs for the jobs-scheduling platform (TO_DO.jobs_scheduling).

Workers (identified API clients), the job secret vault (system-owned,
never readable by a human through the API), the job_type -> secret
link matrix (the delivery perimeter, D2), git sources (D8) and the
job-token / job-log payloads.

P6: NO DTO in this module ever carries a secret plaintext to a human —
``JobSecretOut`` has metadata only; the single delivery endpoint returns
plaintext exclusively to an authenticated worker holding the job's JWT.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from shared.enums import JobTokenStatus
from shared.models.jobs import JobOut


# -- workers -----------------------------------------------------------------

class WorkerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    label: str | None = Field(default=None, max_length=255)
    # CIDR allowlist of the worker's source IPs (login + sensitive calls).
    cidr_allowlist: list[str] = Field(default_factory=lambda: ["0.0.0.0/0", "::/0"])
    tenant_id: int | None = None  # forward-looking (D6), no FK yet


class WorkerCreatedOut(BaseModel):
    """Answer of POST /workers: the api_key is shown ONCE, never stored
    in clear (only its hash is persisted)."""

    id: int
    name: str
    api_key: str


class WorkerUpdate(BaseModel):
    label: str | None = None
    cidr_allowlist: list[str] | None = None
    is_active: bool | None = None


class WorkerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    label: str | None = None
    cidr_allowlist: list[str] = Field(default_factory=list)
    tenant_id: int | None = None
    is_active: bool
    created_at: datetime
    last_seen_at: datetime | None = None
    # Computed server-side: last_seen_at within the stale threshold.
    connected: bool = False


class WorkerLoginRequest(BaseModel):
    name: str
    api_key: str


class WorkerTokenOut(BaseModel):
    access_token: str
    expires_in: int
    worker_id: int


class WorkerHeartbeatOut(BaseModel):
    status: str = "ok"
    # Running jobs of this worker flagged for cooperative cancel (pull).
    cancel_requested: list[int] = Field(default_factory=list)


# -- job secret vault (P6: metadata only, NEVER plaintext) --------------------

class JobSecretCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str | None = None
    secret: str = Field(min_length=1)  # plaintext accepted ONCE at write time
    rotation_hint: str | None = Field(default=None, max_length=255)
    tenant_id: int | None = None


class JobSecretUpdate(BaseModel):
    description: str | None = None
    rotation_hint: str | None = None
    # When present, REPLACES the stored secret (never returns the old one).
    secret: str | None = Field(default=None, min_length=1)
    tenant_id: int | None = None  # explicit-presence semantics, like passwords


class JobSecretOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str | None = None
    rotation_hint: str | None = None
    tenant_id: int | None = None
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime


class JobSecretLinkIn(BaseModel):
    """Link a secret to a job_type — this IS the delivery perimeter (D2)."""

    job_type: str = Field(min_length=1, max_length=64)
    secret_id: int
    tenant_id: int | None = None


class JobSecretLinkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    job_type: str
    secret_id: int
    secret_name: str = ""  # denormalized for the matrix view
    tenant_id: int | None = None


# -- git sources (chantier 4, D8/D9) ------------------------------------------

class JobSourceCreate(BaseModel):
    job_type: str = Field(min_length=1, max_length=64)
    repo_url: str = Field(min_length=1, max_length=500)
    branch: str = Field(default="main", max_length=128)
    # The deploy key is a JOB SECRET (delivered to the worker, never stored
    # on it persistently); this points at that secret.
    deploy_key_secret_id: int
    entrypoint: str = Field(default="run.sh", max_length=255)
    lockfile: str = Field(default="requirements.txt", max_length=128)
    default_ref: str | None = Field(default=None, max_length=128)


class JobSourceUpdate(BaseModel):
    repo_url: str | None = None
    branch: str | None = None
    deploy_key_secret_id: int | None = None
    entrypoint: str | None = None
    lockfile: str | None = None
    default_ref: str | None = None


class JobSourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    job_type: str
    repo_url: str
    branch: str
    deploy_key_secret_id: int
    entrypoint: str
    lockfile: str
    default_ref: str | None = None


# -- job types registry (D1 idempotent flag, D3 redelivery window, max duration)

class JobTypeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    job_type: str
    description: str | None = None
    max_duration_seconds: int
    redelivery_window_seconds: int
    idempotent: bool = False


class JobTypeUpdate(BaseModel):
    description: str | None = None
    max_duration_seconds: int | None = Field(default=None, ge=1, le=86400)
    redelivery_window_seconds: int | None = Field(default=None, ge=0, le=86400)
    idempotent: bool | None = None


# -- claim / result / credentials (chantiers 1 and 3) -------------------------

class JobSourceInfo(BaseModel):
    """Sent to the worker at claim time when the job_type is git-sourced."""

    repo_url: str
    branch: str
    commit_hash: str | None  # pinned by the scheduler (D8)
    deploy_key_secret_id: int
    entrypoint: str
    lockfile: str


class JobClaimOut(BaseModel):
    job: JobOut
    job_token: str  # signed JWT (typ=job), memory-only on the worker
    source: JobSourceInfo | None = None


class JobResultIn(BaseModel):
    status: str = Field(pattern="^(succeeded|failed|cancelled)$")
    result: dict[str, Any] | None = None
    error: str | None = None
    log: str | None = None          # raw worker-side capture; scrubbed BOTH
    log_truncated: bool = False     # sides (worker + backend defense)


class JobCredentialOut(BaseModel):
    """One-shot delivery of the whole secrets scope (P2/P4)."""

    job_id: int
    secrets: list[dict[str, Any]]  # [{id, name, value}]
    delivery_count: int


class JobTokenOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    jti: str
    job_id: int
    worker_id: int | None = None
    status: JobTokenStatus
    created_at: datetime
    expires_at: datetime
    delivered_at: datetime | None = None
    delivery_count: int = 0


class JobLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    job_id: int
    truncated: bool
    bytes: int
    created_at: datetime
    log: str


# -- alerts (D11 notification module) ------------------------------------------

class AlertOut(BaseModel):
    """One alert as shown on the health panel (audit-backed)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    kind: str
    severity: str
    title: str
    details: str | None = None

