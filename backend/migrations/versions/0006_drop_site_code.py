"""Sites: drop the unused `code` column.

A site is a logical grouping, its identity is the NAME (the UI stopped
showing or editing the code in v7.60.1 and the DTOs no longer carry it).
The column is dropped, not nulled: leaving dead columns in a schema that
Alembic owns would drift the metadata and the real database apart.

Idempotent pattern: on a FRESH database the baseline 0001 creates the
whole current metadata — WITHOUT this column — via ``create_all`` (the
SQLAlchemy model no longer has it), so this revision must only drop what
actually exists. ``batch_alter_table`` keeps it compatible with SQLite
(tests) and PostgreSQL (production).

Revision ID: 0006_drop_site_code
Revises: 0005_room_coords_backfill
Create Date: 2026-10-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_drop_site_code"
down_revision = "0005_room_coords_backfill"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    existing = {c["name"] for c in sa.inspect(bind).get_columns("sites")}
    with op.batch_alter_table("sites") as batch:
        if "code" in existing:
            batch.drop_column("code")


def downgrade() -> None:
    bind = op.get_bind()
    existing = {c["name"] for c in sa.inspect(bind).get_columns("sites")}
    with op.batch_alter_table("sites") as batch:
        if "code" not in existing:
            batch.add_column(sa.Column("code", sa.String(32), nullable=True))
