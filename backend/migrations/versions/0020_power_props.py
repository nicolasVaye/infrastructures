"""DCIM power phase 2: max power ratings.

- racks.max_power_w  (nullable Float, >= 0): max electrical power the
  rack may draw (feeds A+B combined), used by the per-feed utilization
  gauge denominator on the rack power view.
- devices.max_power_w (nullable Float, >= 0): rated power of the device
  (a PDU model carries the rating of its outlets/inlet — the sum of the
  connected devices is compared against it).

Idempotent pattern: on a FRESH database the baseline 0001 creates the
whole current metadata — including these — via ``create_all``, so this
revision must only add what is actually missing. ``batch_alter_table``
keeps it compatible with SQLite (tests) and PostgreSQL (production).

Revision ID: 0020_power_props
Revises: 0019_power
Create Date: 2026-12-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0020_power_props"
down_revision = "0019_power"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)

    rack_cols = {c["name"] for c in insp.get_columns("racks")}
    with op.batch_alter_table("racks") as batch:
        if "max_power_w" not in rack_cols:
            batch.add_column(sa.Column("max_power_w", sa.Float(),
                                       nullable=True))

    dev_cols = {c["name"] for c in insp.get_columns("devices")}
    with op.batch_alter_table("devices") as batch:
        if "max_power_w" not in dev_cols:
            batch.add_column(sa.Column("max_power_w", sa.Float(),
                                       nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)

    rack_cols = {c["name"] for c in insp.get_columns("racks")}
    with op.batch_alter_table("racks") as batch:
        if "max_power_w" in rack_cols:
            batch.drop_column("max_power_w")

    dev_cols = {c["name"] for c in insp.get_columns("devices")}
    with op.batch_alter_table("devices") as batch:
        if "max_power_w" in dev_cols:
            batch.drop_column("max_power_w")
