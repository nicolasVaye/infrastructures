"""Jobs scheduling, part 3: job token JTIs (anti-replay, D3/D4) and job logs.

Adds ``job_tokens`` (one row per claimed job: jti, status
active/delivered/consumed/revoked, expiry, delivery counter) and
``job_logs`` (scrubbed stdout/stderr capture, chantier 8, retention-purged).

Idempotent: on a FRESH database the baseline ``create_all`` already has the
tables, so each create is guarded by an existence check.

Revision ID: 0018_job_tokens_logs
Revises: 0017_job_secrets
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018_job_tokens_logs"
down_revision = "0017_job_secrets"
branch_labels = None
depends_on = None


def _table_exists(bind, name: str) -> bool:
    return name in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()

    if not _table_exists(bind, "job_tokens"):
        op.create_table(
            "job_tokens",
            sa.Column("jti", sa.String(64), primary_key=True),
            sa.Column("job_id", sa.Integer(), sa.ForeignKey("jobs.id"), nullable=False),
            sa.Column("worker_id", sa.Integer(), sa.ForeignKey("workers.id"), nullable=True),
            sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'active'")),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("delivered_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("delivery_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        )
        op.create_index("ix_job_tokens_job_id", "job_tokens", ["job_id"])
        op.create_index("ix_job_tokens_worker_id", "job_tokens", ["worker_id"])
        op.create_index("ix_job_tokens_status", "job_tokens", ["status"])

    if not _table_exists(bind, "job_logs"):
        op.create_table(
            "job_logs",
            sa.Column("id", sa.Integer(), autoincrement=True, primary_key=True),
            sa.Column("job_id", sa.Integer(), sa.ForeignKey("jobs.id"), nullable=False,
                      unique=True),
            sa.Column("log", sa.Text(), nullable=False),
            sa.Column("truncated", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("bytes", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
        )
        op.create_index("ix_job_logs_job_id", "job_logs", ["job_id"], unique=True)
        op.create_index("ix_job_logs_created_at", "job_logs", ["created_at"])


def downgrade() -> None:
    bind = op.get_bind()
    for table in ("job_logs", "job_tokens"):
        if _table_exists(bind, table):
            op.drop_table(table)
