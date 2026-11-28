"""Central-side git helpers (chantier 4, D8).

The SCHEDULER resolves ``branch -> commit hash`` at enqueue time with its
OWN read-only credential — a system secret stored in ``job_secrets`` under
the reserved scope ``system:scheduler`` (Fernet-encrypted like every job
secret, NEVER deliverable to workers: the credentials endpoint refuses that
scope). The token reaches git through the ENVIRONMENT (GIT_CONFIG_* env
config), never through argv — argv is visible in ``ps`` (P1).

The worker only ever fetches the PINNED sha with the job's deploy key.
"""

from __future__ import annotations

import asyncio
import logging
import os

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import vault
from app.core.db import JobSecretLinkRecord, JobSecretRecord

logger = logging.getLogger(__name__)

SYSTEM_SCHEDULER_SCOPE = "system:scheduler"


async def scheduler_git_token(session: AsyncSession) -> str | None:
    """Decrypt the system:scheduler credential (central-side only)."""
    link = (await session.scalars(
        select(JobSecretLinkRecord).where(
            JobSecretLinkRecord.job_type == SYSTEM_SCHEDULER_SCOPE)
    )).first()
    if link is None:
        return None
    secret = await session.get(JobSecretRecord, link.secret_id)
    if secret is None:
        return None
    try:
        return vault.decrypt(secret.ciphertext)
    except vault.InvalidToken:
        logger.warning("system:scheduler secret is undecryptable (key rotated?)")
        return None


async def resolve_commit(repo_url: str, ref: str, token: str | None) -> str | None:
    """``git ls-remote`` the ref and return its commit hash (None on failure).

    The token (when set) is passed via GIT_CONFIG_COUNT/KEY/VALUE env vars —
    git merges env config like -c flags, and env is NOT visible in ``ps``.
    """
    env = dict(os.environ)
    if token:
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
        env["GIT_CONFIG_VALUE_0"] = f"Authorization: Bearer {token}"
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", "ls-remote", repo_url, f"refs/heads/{ref}",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout=30)
    except Exception as exc:  # noqa: BLE001 — git missing / timeout / network
        logger.warning("ls-remote failed for %s ref=%s: %s", repo_url, ref, exc)
        return None
    if proc.returncode != 0:
        logger.warning("ls-remote rc=%s for %s ref=%s: %s",
                       proc.returncode, repo_url, ref,
                       err.decode(errors="replace")[:300])
        return None
    for line in out.decode(errors="replace").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == f"refs/heads/{ref}":
            return parts[0]
    return None
