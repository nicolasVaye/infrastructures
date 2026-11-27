"""Sites: optional GPS coordinates (latitude/longitude).

Sites get optional map coordinates so the /dcim/sites map can place them
exactly (right-click "add site from map" stores the clicked point) instead
of relying on address geocoding.

Idempotent pattern: on a FRESH database the baseline 0001 creates the whole
current metadata — including these columns — via ``create_all``, so this
revision must only add what is actually missing. ``batch_alter_table``
keeps it compatible with SQLite (tests) and PostgreSQL (production).

Revision ID: 0003_site_coords
Revises: 0002_dcim
Create Date: 2026-10-16
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_site_coords"
down_revision = "0002_dcim"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    existing = {c["name"] for c in sa.inspect(bind).get_columns("sites")}
    with op.batch_alter_table("sites") as batch:
        if "latitude" not in existing:
            batch.add_column(sa.Column("latitude", sa.Float(), nullable=True))
        if "longitude" not in existing:
            batch.add_column(sa.Column("longitude", sa.Float(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    existing = {c["name"] for c in sa.inspect(bind).get_columns("sites")}
    with op.batch_alter_table("sites") as batch:
        if "latitude" in existing:
            batch.drop_column("latitude")
        if "longitude" in existing:
            batch.drop_column("longitude")
