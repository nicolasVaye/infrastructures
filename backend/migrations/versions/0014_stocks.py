"""Named stocks attached to a room (or datacenter), and devices.stock_id.

A stock is a named place inside a room where spare (non-racked) hardware
lives. Rule enforced by the API: a room may only rack devices coming
from stocks of the SAME SITE — devices.stock_id is checked against the
rack's room site when a device is racked.

Idempotent pattern (see 0013): on a FRESH database the baseline
``create_all`` already creates the current metadata WITH the stocks
table and devices.stock_id, so this revision only adds what is missing.
``batch_alter_table`` keeps it compatible with SQLite (tests) and
PostgreSQL (production).

Revision ID: 0014_stocks
Revises: 0013_ui_prefs
Create Date: 2026-12-05
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014_stocks"
down_revision = "0013_ui_prefs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "stocks" not in tables:
        op.create_table(
            "stocks",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("room_id", sa.Integer(),
                      sa.ForeignKey("rooms.id", ondelete="CASCADE"),
                      nullable=False, index=True),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True),
                      nullable=False, server_default=sa.func.now()),
        )
    cols = {c["name"] for c in sa.inspect(bind).get_columns("devices")}
    with op.batch_alter_table("devices") as batch:
        if "stock_id" not in cols:
            batch.add_column(sa.Column("stock_id", sa.Integer(), nullable=True))
    fks = {fk["referred_table"] for fk in sa.inspect(bind).get_foreign_keys("devices")
           if fk["referred_table"] == "stocks"}
    if not fks:
        with op.batch_alter_table("devices") as batch:
            batch.create_foreign_key(
                "fk_devices_stock_id", "stocks", ["stock_id"], ["id"],
                ondelete="SET NULL")
    idx = {i["name"] for i in sa.inspect(bind).get_indexes("devices")}
    if "ix_devices_stock_id" not in idx:
        with op.batch_alter_table("devices") as batch:
            batch.create_index("ix_devices_stock_id", ["stock_id"])


def downgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"] for c in sa.inspect(bind).get_columns("devices")}
    with op.batch_alter_table("devices") as batch:
        if "stock_id" in cols:
            batch.drop_column("stock_id")
    tables = set(sa.inspect(bind).get_table_names())
    if "stocks" in tables:
        op.drop_table("stocks")
