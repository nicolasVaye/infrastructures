"""Racks: drop the unused free-text `position` column.

That column was a manual "row/aisle" label (e.g. "A03") that duplicated
what the room's 2D plan (x_m/y_m, revision 0007) and the rack NAME
already express — the UI field was never filled in practice and the
backend never consumed it. The plan position (x_m/y_m/rotation) is a
DIFFERENT concept and stays untouched.

Idempotent pattern: on a FRESH database the baseline 0001 creates the
whole current metadata — WITHOUT this column — via ``create_all`` (the
SQLAlchemy model no longer has it), so this revision must only drop what
actually exists. ``batch_alter_table`` keeps it compatible with SQLite
(tests) and PostgreSQL (production).

Revision ID: 0010_drop_rack_position
Revises: 0009_password_entries
Create Date: 2026-10-31
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010_drop_rack_position"
down_revision = "0009_password_entries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    existing = {c["name"] for c in sa.inspect(bind).get_columns("racks")}
    with op.batch_alter_table("racks") as batch:
        if "position" in existing:
            batch.drop_column("position")


def downgrade() -> None:
    bind = op.get_bind()
    existing = {c["name"] for c in sa.inspect(bind).get_columns("racks")}
    with op.batch_alter_table("racks") as batch:
        if "position" not in existing:
            batch.add_column(sa.Column("position", sa.String(64),
                                       nullable=True))
