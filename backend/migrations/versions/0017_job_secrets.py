"""Jobs scheduling, part 2: the job secret vault and git sources.

Adds ``job_secrets`` (system-owned secrets, Fernet ciphertext only — P6),
``job_secret_links`` (job_type -> secret_id, the delivery perimeter D2) and
``job_sources`` (git repo per job_type, deploy key referenced as a job
secret — D8/D9).

Idempotent: on a FRESH database the baseline ``create_all`` already has the
tables, so each create is guarded by an existence check.

Revision ID: 0017_job_secrets
Revises: 0016_workers
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017_job_secrets"
down_revision = "0016_workers"
branch_labels = None
depends_on = None


def _table_exists(bind, name: str) -> bool:
    return name in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()

    if not _table_exists(bind, "job_secrets"):
        op.create_table(
            "job_secrets",
            sa.Column("id", sa.Integer(), autoincrement=True, primary_key=True),
            sa.Column("tenant_id", sa.Integer(), nullable=True),
            sa.Column("name", sa.String(128), nullable=False, unique=True),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("ciphertext", sa.Text(), nullable=False),
            sa.Column("rotation_hint", sa.String(255), nullable=True),
            sa.Column("created_by", sa.String(64), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
        )
        op.create_index("ix_job_secrets_tenant_id", "job_secrets", ["tenant_id"])

    if not _table_exists(bind, "job_secret_links"):
        op.create_table(
            "job_secret_links",
            sa.Column("id", sa.Integer(), autoincrement=True, primary_key=True),
            sa.Column("tenant_id", sa.Integer(), nullable=True),
            sa.Column("job_type", sa.String(64), nullable=False),
            sa.Column("secret_id", sa.Integer(),
                      sa.ForeignKey("job_secrets.id"), nullable=False),
        )
        op.create_index("ix_job_secret_links_scope", "job_secret_links",
                        ["job_type", "tenant_id"])
        op.create_index("ix_job_secret_links_secret_id", "job_secret_links", ["secret_id"])

    if not _table_exists(bind, "job_sources"):
        op.create_table(
            "job_sources",
            sa.Column("id", sa.Integer(), autoincrement=True, primary_key=True),
            sa.Column("job_type", sa.String(64), nullable=False, unique=True),
            sa.Column("repo_url", sa.String(500), nullable=False),
            sa.Column("branch", sa.String(128), nullable=False, server_default=sa.text("'main'")),
            sa.Column("deploy_key_secret_id", sa.Integer(),
                      sa.ForeignKey("job_secrets.id"), nullable=False),
            sa.Column("entrypoint", sa.String(255), nullable=False,
                      server_default=sa.text("'run.sh'")),
            sa.Column("lockfile", sa.String(128), nullable=False,
                      server_default=sa.text("'requirements.txt'")),
            sa.Column("default_ref", sa.String(128), nullable=True),
        )
        op.create_index("ix_job_sources_job_type", "job_sources", ["job_type"], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    for table in ("job_sources", "job_secret_links", "job_secrets"):
        if _table_exists(bind, table):
            op.drop_table(table)
