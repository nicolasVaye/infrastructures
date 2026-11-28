"""Jobs scheduling, part 1: workers, job lease/pinning columns, job types.

Adds the ``workers`` table (identified API clients, D5), the ``job_types``
registry (D1/D3 per-type policy), and columns on ``jobs`` (tenant_id D6,
worker_id, commit_hash D8, lease_expires_at D7, job_token_jti D3) and
``schedules.missed_policy`` (6.4 degraded modes).

Idempotent pattern (see 0015): on a FRESH database the baseline
``create_all`` already creates the current metadata WITH everything, so this
revision only adds what is missing. ``batch_alter_table`` keeps it
compatible with SQLite (tests) and PostgreSQL (production).

Revision ID: 0016_workers
Revises: 0015_soft_delete
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016_workers"
down_revision = "0015_soft_delete"
branch_labels = None
depends_on = None


def _table_exists(bind, name: str) -> bool:
    return name in sa.inspect(bind).get_table_names()


def _columns(bind, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()

    if not _table_exists(bind, "workers"):
        op.create_table(
            "workers",
            sa.Column("id", sa.Integer(), autoincrement=True, primary_key=True),
            sa.Column("tenant_id", sa.Integer(), nullable=True),
            sa.Column("name", sa.String(64), nullable=False, unique=True),
            sa.Column("label", sa.String(255), nullable=True),
            sa.Column("cidr_allowlist", sa.JSON(), nullable=True),
            sa.Column("api_key_hash", sa.String(64), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("stale_alerted_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_workers_tenant_id", "workers", ["tenant_id"])

    if not _table_exists(bind, "job_types"):
        op.create_table(
            "job_types",
            sa.Column("job_type", sa.String(64), primary_key=True),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("max_duration_seconds", sa.Integer(), nullable=False,
                      server_default=sa.text("900")),
            sa.Column("redelivery_window_seconds", sa.Integer(), nullable=False,
                      server_default=sa.text("0")),
            sa.Column("idempotent", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        )

    job_cols = _columns(bind, "jobs")
    with op.batch_alter_table("jobs") as batch:
        if "tenant_id" not in job_cols:
            batch.add_column(sa.Column("tenant_id", sa.Integer(), nullable=True))
        if "worker_id" not in job_cols:
            batch.add_column(sa.Column("worker_id", sa.Integer(), nullable=True))
        if "commit_hash" not in job_cols:
            batch.add_column(sa.Column("commit_hash", sa.String(64), nullable=True))
        if "lease_expires_at" not in job_cols:
            batch.add_column(sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True))
        if "job_token_jti" not in job_cols:
            batch.add_column(sa.Column("job_token_jti", sa.String(64), nullable=True))
    if "tenant_id" not in job_cols:
        op.create_index("ix_jobs_tenant_id", "jobs", ["tenant_id"], if_not_exists=True)
    if "worker_id" not in job_cols:
        op.create_index("ix_jobs_worker_id", "jobs", ["worker_id"], if_not_exists=True)

    sched_cols = _columns(bind, "schedules")
    if "missed_policy" not in sched_cols:
        with op.batch_alter_table("schedules") as batch:
            batch.add_column(sa.Column("missed_policy", sa.String(16), nullable=False,
                                       server_default=sa.text("'alert'")))


def downgrade() -> None:
    bind = op.get_bind()
    for idx, table in (("ix_jobs_worker_id", "jobs"), ("ix_jobs_tenant_id", "jobs")):
        try:
            op.drop_index(idx, table)
        except Exception:
            pass
    job_cols = _columns(bind, "jobs")
    with op.batch_alter_table("jobs") as batch:
        for col in ("job_token_jti", "lease_expires_at", "commit_hash", "worker_id", "tenant_id"):
            if col in job_cols:
                batch.drop_column(col)
    sched_cols = _columns(bind, "schedules")
    if "missed_policy" in sched_cols:
        with op.batch_alter_table("schedules") as batch:
            batch.drop_column("missed_policy")
    if _table_exists(bind, "job_types"):
        op.drop_table("job_types")
    if _table_exists(bind, "workers"):
        op.drop_table("workers")
