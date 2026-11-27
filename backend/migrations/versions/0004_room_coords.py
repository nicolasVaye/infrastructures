"""Rooms: optional GPS coordinates (latitude/longitude).

A site is a more or less wide zone hosting rooms at precise spots: rooms
get their own optional point on the site map (defaulted to the site's own
coordinates at creation). Same idempotent pattern as 0003_site_coords: on
a fresh database the baseline 0001 already creates the current metadata.

Revision ID: 0004_room_coords
Revises: 0003_site_coords
Create Date: 2026-10-28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_room_coords"
down_revision = "0003_site_coords"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    existing = {c["name"] for c in sa.inspect(bind).get_columns("rooms")}
    with op.batch_alter_table("rooms") as batch:
        if "latitude" not in existing:
            batch.add_column(sa.Column("latitude", sa.Float(), nullable=True))
        if "longitude" not in existing:
            batch.add_column(sa.Column("longitude", sa.Float(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    existing = {c["name"] for c in sa.inspect(bind).get_columns("rooms")}
    with op.batch_alter_table("rooms") as batch:
        if "latitude" in existing:
            batch.drop_column("latitude")
        if "longitude" in existing:
            batch.drop_column("longitude")
