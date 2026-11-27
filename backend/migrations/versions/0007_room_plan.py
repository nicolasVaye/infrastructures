"""Rooms & racks: 2D room plan (option B).

Rooms get a rectangular footprint in meters (width_m/length_m/height_m —
a room is assumed rectangular) so the /dcim/racks page can draw a 2D
top-down plan; racks get a position on that plan (x_m/y_m, meters from
the room's top-left corner) plus a front-face rotation (0/90/180/270).
All columns are nullable: rooms without dimensions and unplaced racks
stay valid until they are described/positioned.

Idempotent pattern: on a FRESH database the baseline 0001 creates the
whole current metadata — including these columns — via ``create_all``,
so this revision must only add what is actually missing.
``batch_alter_table`` keeps it compatible with SQLite (tests) and
PostgreSQL (production).

Revision ID: 0007_room_plan
Revises: 0006_drop_site_code
Create Date: 2026-10-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007_room_plan"
down_revision = "0006_drop_site_code"
branch_labels = None
depends_on = None

_ROOM_DIMS = ("width_m", "length_m", "height_m")
_RACK_PLAN = ("x_m", "y_m", "rotation")


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    room_cols = {c["name"] for c in insp.get_columns("rooms")}
    with op.batch_alter_table("rooms") as batch:
        for col in _ROOM_DIMS:
            if col not in room_cols:
                batch.add_column(sa.Column(col, sa.Float(), nullable=True))
    rack_cols = {c["name"] for c in insp.get_columns("racks")}
    with op.batch_alter_table("racks") as batch:
        for col in ("x_m", "y_m"):
            if col not in rack_cols:
                batch.add_column(sa.Column(col, sa.Float(), nullable=True))
        if "rotation" not in rack_cols:
            batch.add_column(sa.Column("rotation", sa.Integer(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    room_cols = {c["name"] for c in insp.get_columns("rooms")}
    with op.batch_alter_table("rooms") as batch:
        for col in _ROOM_DIMS:
            if col in room_cols:
                batch.drop_column(col)
    rack_cols = {c["name"] for c in insp.get_columns("racks")}
    with op.batch_alter_table("racks") as batch:
        for col in _RACK_PLAN:
            if col in rack_cols:
                batch.drop_column(col)
