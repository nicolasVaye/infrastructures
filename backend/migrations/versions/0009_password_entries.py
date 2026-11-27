"""Password vault: the password_entries table.

Each row stores a Fernet token in password_cipher — the key lives in the
environment (VAULT_MASTER_KEY) or is derived from the JWT secret, never
in the database (a full dump cannot decrypt the vault).

Idempotent pattern: on a FRESH database the baseline 0001 creates the
whole current metadata — including this table — via ``create_all``, so
this revision must only create what is actually missing.

Revision ID: 0009_password_entries
Revises: 0008_totp
Create Date: 2026-10-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009_password_entries"
down_revision = "0008_totp"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "password_entries" in insp.get_table_names():
        return
    op.create_table(
        "password_entries",
        sa.Column("id", sa.Integer(), autoincrement=True,
                  primary_key=True),
        sa.Column("user_id", sa.Integer(),
                  sa.ForeignKey("users.id"), nullable=False, index=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("login", sa.String(255), nullable=False,
                  server_default=sa.text("''")),
        sa.Column("password_cipher", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "password_entries" in insp.get_table_names():
        op.drop_table("password_entries")
