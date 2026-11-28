"""Job JWTs (typ="job"): signed with the DEDICATED ``JOB_TOKEN_SECRET``.

A job token is minted by the backend when a worker claims a job (chantier
3.1) and is the ONLY credential accepted by ``POST /jobs/{id}/credentials``
to receive the job's secrets. It never shares a key with human or worker
tokens, so the three token classes cannot be confused or forged into each
other:

- human access/refresh: jwt_secret, typ=access|refresh
- worker access:       jwt_secret, typ=worker
- job (one-shot):      job_token_secret, typ=job

Claims: typ, job_id, worker_id, job_type, tenant_id (nullable, D6),
secrets_scope (list of job_secret ids), exp (now + job_type max duration),
jti (unique, anchored in the job_tokens table — active/consumed/revoked).

P3: the clock that counts is the central's — exp is verified here, never
trusted from the worker.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import HTTPException, status

from app.core.config import get_settings

ALGORITHM = "HS256"


def job_token_key() -> str:
    """The signing key: JOB_TOKEN_SECRET when set (production, fail-fast
    enforced at boot), else derived from JWT_SECRET — allowed only under
    INSECURE_DEV, which the boot-time validation guarantees."""
    settings = get_settings()
    if settings.job_token_secret:
        return settings.job_token_secret
    import os
    if os.environ.get("INSECURE_DEV") == "1":
        # Dev-only fallback so the SQLite test-suite can run with short
        # fixture secrets. Production refuses to boot without a strong
        # JOB_TOKEN_SECRET (see bootstrap.validate_runtime_secrets).
        return f"job-token:{settings.jwt_secret}"
    raise RuntimeError(
        "Refusing to sign job tokens: JOB_TOKEN_SECRET is not set. "
        "Set a strong JOB_TOKEN_SECRET (>= 32 chars), or export "
        "INSECURE_DEV=1 for throw-away local development."
    )


def create_job_token(*, job_id: int, worker_id: int | None, job_type: str,
                     tenant_id: int | None, secrets_scope: list[int],
                     max_duration_seconds: int) -> tuple[str, str, datetime]:
    """Mint a job JWT; returns (token, jti, expires_at). The caller persists
    the jti in job_tokens (status active) in the SAME transaction."""
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=max_duration_seconds)
    jti = uuid.uuid4().hex
    payload = {
        "typ": "job",
        "job_id": job_id,
        "worker_id": worker_id,
        "job_type": job_type,
        "tenant_id": tenant_id,
        "secrets_scope": [int(s) for s in secrets_scope],
        "jti": jti,
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, job_token_key(), algorithm=ALGORITHM)
    return token, jti, expires_at


def decode_job_token(token: str) -> dict:
    """Verify signature (dedicated key) + expiry; raises 401 otherwise.
    A worker or human token presented here fails the signature check —
    the endpoint never accepts them."""
    try:
        payload = jwt.decode(token, job_token_key(), algorithms=[ALGORITHM])
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                            "Invalid job token") from exc
    if payload.get("typ") != "job":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not a job token")
    return payload
