"""Soft delete for the DCIM inventory: sites, rooms, racks, stocks, devices.

Adds a nullable ``deleted_at`` timestamp to each table. DELETE endpoints no
longer remove the row: they set ``deleted_at`` (the row stays restorable via
POST /dcim/<kind>s/<id>/restore — the Ctrl+Z undo), and a global ORM filter
(hides soft-deleted rows from every SELECT) keeps them out of the API.

Idempotent pattern (see 0014): on a FRESH database the baseline
``create_all`` already creates the current metadata WITH the column, so this
revision only adds what is missing. ``batch_alter_table`` keeps it
compatible with SQLite (tests) and PostgreSQL (production).

Revision ID: 0015_soft_delete
Revises: 0014_stocks
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015_soft_delete"
down_revision = "0014_stocks"
branch_labels = None
depends_on = None

_TABLES = ("sites", "rooms", "racks", "stocks", "devices")


def upgrade() -> None:
    bind = op.get_bind()
    for table in _TABLES:
        cols = {c["name"] for c in sa.inspect(bind).get_columns(table)}
        if "deleted_at" not in cols:
            with op.batch_alter_table(table) as batch:
                batch.add_column(
                    sa.Column("deleted_at", sa.DateTime(timezone=True),
                              nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    for table in _TABLES:
        cols = {c["name"] for c in sa.inspect(bind).get_columns(table)}
        if "deleted_at" in cols:
            with op.batch_alter_table(table) as batch:
                batch.drop_column("deleted_at")
