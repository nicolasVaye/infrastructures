"""Database bootstrap: schema creation + seeding.

Called both by the API (lifespan) and by every worker/scheduler process on
startup, so whichever starts first creates the schema — no startup ordering
dependency between containers. ``create_all`` and the seed are idempotent.
"""

from __future__ import annotations

import logging

from sqlalchemy import select, text

from app.core.db import (Base, JobTypeRecord, RoleRecord, ScheduleRecord,
                         UserRecord, WorkerRecord, get_engine,
                         get_session_factory)
from app.core.security import hash_password, token_hash
from app.core.config import get_settings
from shared.enums import UserRole

logger = logging.getLogger(__name__)

_SEED_ROLES = [
    (UserRole.ADMIN.value, "Full administration"),
    (UserRole.OPERATOR.value, "Can submit and manage jobs"),
    (UserRole.USER.value, "Read-only dashboard access"),
]

# Reference job types, seeded idempotently (admin-tunable via /job-types).
# maintenance.cleanup_sessions runs close to the data (the worker calls it
# through the API); demo.sleep is the in-process reference handler.
_SEED_JOB_TYPES = [
    ("demo.sleep", "Demo sleep job (reference handler)", 900, 0, False),
    ("maintenance.cleanup_sessions",
     "Nightly purge of dead sessions, expired job tokens and old job logs",
     3600, 0, True),
]


async def run_migrations() -> None:
    """Run ``alembic upgrade head`` in a worker thread.

    Uses Alembic's programmatic API: the migration directory ships with the
    code (backend/migrations), the baseline revision creates the current
    schema, and every future schema change is a new revision — reviewable,
    revertible and applied exactly once per database, unlike the old
    "ALTER TABLE IF NOT EXISTS" bootstrap. The advisory lock held by the
    caller serializes concurrent container startups.

    env.py drives an asyncio loop of its own (``asyncio.run``), which is
    impossible inside the caller's already-running event loop — so the
    upgrade runs in a separate thread and env.py connects with its own
    engine. Startup serialization is preserved because the caller holds the
    transaction-scoped advisory lock for the whole duration of the upgrade.
    """
    import asyncio
    from alembic import command
    from alembic.config import Config
    from pathlib import Path

    migrations_dir = Path(__file__).resolve().parent.parent / "migrations"
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    # env.py reads the URL from the app settings (async driver included).
    await asyncio.to_thread(command.upgrade, cfg, "head")


# Advisory lock key: serialises schema creation/seeding when several
# processes (API, worker, scheduler) start at the same time.
_LOCK_KEY = 918273645

# Known-default / weak JWT secrets: deploying with one of these means anyone
# reading the public compose file can forge tokens. Refuse to boot instead.
_WEAK_SECRETS = {
    "change_me_in_production", "change-me-in-production", "changeme",
    "please-change-me", "secret", "test", "test-secret", "insecure",
    "admin",
    # The values shipped in the public .env.example / README: >= 32 chars
    # so the LENGTH check alone let them through (v7.100 — the live .env
    # actually ran with the README JWT_SECRET placeholder).
    "generate-a-long-random-string-here",
    "generate-another-long-random-string",
}


def validate_runtime_secrets() -> None:
    """Refuse to start with default/weak secrets (fail-fast).

    Covers JWT_SECRET, the seed admin password, the dedicated JOB_TOKEN_SECRET
    (job JWTs must never share a key with human/worker tokens — a weak one
    lets anyone forge a delivery credential) and VAULT_MASTER_KEY (the vault
    master key must be a well-formed 32-byte base64 value when set explicitly).
    Booting a production deployment with credentials that ship in the public
    docker-compose.yaml is the single most dangerous misconfiguration, so
    every process (API, scheduler) checks this via ensure_schema and dies
    loudly instead. Throw-away local environments opt out with INSECURE_DEV=1.
    """
    import os
    settings = get_settings()
    if os.environ.get("INSECURE_DEV") == "1":
        return
    secret = settings.jwt_secret.strip()
    if secret.lower() in _WEAK_SECRETS or len(secret) < 32:
        raise RuntimeError(
            "Refusing to start: JWT_SECRET is a known default or too weak "
            f"(< 32 chars, got {len(secret)}). Set a strong JWT_SECRET, or "
            "export INSECURE_DEV=1 only for throw-away local development."
        )
    if settings.seed_admin_password.lower() in _WEAK_SECRETS:
        raise RuntimeError(
            "Refusing to start: SEED_ADMIN_PASSWORD is a known default "
            f"({settings.seed_admin_password!r}). Anyone reading the public "
            "compose file could take over the bootstrap admin. Set a strong "
            "SEED_ADMIN_PASSWORD, or export INSECURE_DEV=1 for local dev."
        )
    job_secret = settings.job_token_secret.strip()
    if not job_secret:
        raise RuntimeError(
            "Refusing to start: JOB_TOKEN_SECRET is not set. Job tokens sign "
            "the one-shot credential delivery to workers and MUST use a "
            "dedicated strong key (>= 32 chars). Set JOB_TOKEN_SECRET, or "
            "export INSECURE_DEV=1 only for throw-away local development."
        )
    if job_secret.lower() in _WEAK_SECRETS or len(job_secret) < 32:
        raise RuntimeError(
            "Refusing to start: JOB_TOKEN_SECRET is a known default or too weak "
            f"(< 32 chars, got {len(job_secret)}). Set a strong JOB_TOKEN_SECRET."
        )
    if settings.vault_master_key:
        import base64
        try:
            key = base64.b64decode(settings.vault_master_key)
            ok = len(key) == 32
        except Exception:
            ok = False
        if not ok:
            raise RuntimeError(
                "Refusing to start: VAULT_MASTER_KEY is set but is not valid "
                "base64 decoding to 32 bytes. Generate one with: "
                "`head -c 32 /dev/urandom | base64`."
            )


async def ensure_schema() -> None:
    """Create all tables if missing, then seed roles and the bootstrap admin.

    Guarded by a transaction-scoped advisory lock so concurrent processes
    (backend, worker, scheduler all call this on startup) cannot race on
    ``CREATE TABLE`` (duplicate pg_type) or double-seed the admin.
    """
    settings = get_settings()
    validate_runtime_secrets()
    is_sqlite = settings.database_url.startswith("sqlite")
    engine = get_engine()
    async with engine.begin() as conn:
        if not is_sqlite:
            await conn.execute(
                text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_KEY}
            )
        # Versioned schema: Alembic owns the database shape from now on
        # (see migrations/). create_all + ad-hoc "ALTER TABLE IF NOT EXISTS"
        # statements cannot express RENAMES, type changes or data backfills,
        # which is exactly what a multi-customer production database will
        # eventually need. If Alembic is unavailable (stripped runtime), we
        # fall back to create_all for throw-away dev databases.
        try:
            await run_migrations()
        except ImportError:
            logger.warning("Alembic not installed — falling back to "
                           "create_all (dev only; production images must "
                           "ship alembic).")
            await conn.run_sync(Base.metadata.create_all)
        # Global SSE event sequence: every backend replica draws the next
        # event number from the SAME Postgres sequence, so Last-Event-ID
        # replay keeps a coherent order across a scaled-out backend fleet.
        if not is_sqlite:
            await conn.execute(text(
                "CREATE SEQUENCE IF NOT EXISTS infra_event_seq START 1"
            ))

    async with get_session_factory()() as session:
        if not is_sqlite:
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_KEY}
            )
        role_ids: dict[str, int] = {}
        for name, description in _SEED_ROLES:
            role = (await session.scalars(
                select(RoleRecord).where(RoleRecord.name == name)
            )).first()
            if role is None:
                session.add(RoleRecord(name=name, description=description))
                await session.flush()
                role = (await session.scalars(
                    select(RoleRecord).where(RoleRecord.name == name)
                )).first()
            role_ids[name] = role.id

        # Daily session purge (see maintenance.cleanup_sessions in the
        # worker). Seeded once, idempotently; admins can disable or retune
        # it through the schedules table.
        cleanup = (await session.scalars(
            select(ScheduleRecord).where(
                ScheduleRecord.job_type == "maintenance.cleanup_sessions")
        )).first()
        if cleanup is None:
            session.add(ScheduleRecord(
                job_type="maintenance.cleanup_sessions",
                params={"keep_days": 7},
                cron="0 3 * * *",  # daily at 03:00
                enabled=True,
            ))
            logger.info("Seeded daily session cleanup schedule (03:00, keep 7 days).")

        admin = (await session.scalars(
            select(UserRecord)
            .where(UserRecord.username == settings.seed_admin_username)
        )).first()
        if admin is None:
            session.add(UserRecord(
                username=settings.seed_admin_username,
                password_hash=hash_password(settings.seed_admin_password),
                role_id=role_ids[UserRole.ADMIN.value],
                is_active=True,
                must_change_password=True,
            ))
            logger.warning("Seeded default admin (%s/%s); change the password.",
                           settings.seed_admin_username, settings.seed_admin_password)

        # Job type registry (per-type max duration / redelivery / idempotent).
        for job_type, description, max_dur, redeliver, idempotent in _SEED_JOB_TYPES:
            exists = (await session.scalars(
                select(JobTypeRecord).where(JobTypeRecord.job_type == job_type)
            )).first()
            if exists is None:
                session.add(JobTypeRecord(
                    job_type=job_type, description=description,
                    max_duration_seconds=max_dur,
                    redelivery_window_seconds=redeliver, idempotent=idempotent))

        # Optional seed worker for the `local-worker` compose profile / CI:
        # when SEED_WORKER_API_KEY is set, ensure the named worker exists with
        # that key (only the sha256 hash is stored; the clear key lives in the
        # worker's environment only).
        if settings.seed_worker_api_key:
            worker = (await session.scalars(
                select(WorkerRecord).where(
                    WorkerRecord.name == settings.seed_worker_name)
            )).first()
            key_hash = token_hash(settings.seed_worker_api_key)
            if worker is None:
                session.add(WorkerRecord(
                    name=settings.seed_worker_name,
                    label="Seeded local dev worker",
                    cidr_allowlist=["10.0.0.0/8", "172.16.0.0/12",
                                     "192.168.0.0/16", "127.0.0.0/8", "::/0"],
                    api_key_hash=key_hash, is_active=True))
                logger.info("Seeded worker %r (api key from SEED_WORKER_API_KEY).",
                            settings.seed_worker_name)
            elif worker.api_key_hash != key_hash:
                worker.api_key_hash = key_hash
                logger.info("Updated seeded worker %r api key hash.",
                            settings.seed_worker_name)
        await session.commit()
