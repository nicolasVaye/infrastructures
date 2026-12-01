"""DCIM power phase: PDU rear mounting + graphical power cabling.

- device_models.outlet_count (PDU models: number of outlets)
- devices.face ('front'|'rear') / side ('left'|'right') / feed ('A'|'B')
- power_panels (site -> panel), power_feeds (panel -> rack, side A/B,
  unique per (rack, side)), power_connections (PDU outlet -> device PSU,
  unique per outlet and per PSU; hard links, ondelete CASCADE)

Idempotent pattern: on a FRESH database the baseline 0001 creates the
whole current metadata — including these — via ``create_all``, so this
revision must only add what is actually missing. ``batch_alter_table``
keeps it compatible with SQLite (tests) and PostgreSQL (production).

Revision ID: 0019_power
Revises: 0018_job_tokens_logs
Create Date: 2026-11-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019_power"
down_revision = "0018_job_tokens_logs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)

    dm_cols = {c["name"] for c in insp.get_columns("device_models")}
    with op.batch_alter_table("device_models") as batch:
        if "outlet_count" not in dm_cols:
            batch.add_column(sa.Column("outlet_count", sa.Integer(),
                                       nullable=True))

    dev_cols = {c["name"] for c in insp.get_columns("devices")}
    with op.batch_alter_table("devices") as batch:
        if "face" not in dev_cols:
            batch.add_column(sa.Column(
                "face", sa.String(8), nullable=False,
                server_default=sa.text("'front'")))
        if "side" not in dev_cols:
            batch.add_column(sa.Column("side", sa.String(8), nullable=True))
        if "feed" not in dev_cols:
            batch.add_column(sa.Column("feed", sa.String(1), nullable=True))

    tables = insp.get_table_names()
    if "power_panels" not in tables:
        op.create_table(
            "power_panels",
            sa.Column("id", sa.Integer(), autoincrement=True,
                      primary_key=True),
            sa.Column("site_id", sa.Integer(),
                      sa.ForeignKey("sites.id"), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True),
                      nullable=False),
            sa.Column("deleted_at", sa.DateTime(timezone=True),
                      nullable=True),
        )
        op.create_index("ix_power_panels_site_id", "power_panels",
                        ["site_id"])
    if "power_feeds" not in tables:
        op.create_table(
            "power_feeds",
            sa.Column("id", sa.Integer(), autoincrement=True,
                      primary_key=True),
            sa.Column("panel_id", sa.Integer(),
                      sa.ForeignKey("power_panels.id"), nullable=False),
            sa.Column("rack_id", sa.Integer(),
                      sa.ForeignKey("racks.id"), nullable=False),
            sa.Column("side", sa.String(1), nullable=False),
            sa.Column("name", sa.String(128), nullable=True),
            sa.Column("voltage", sa.Integer(), nullable=True),
            sa.Column("amperage", sa.Float(), nullable=True),
            sa.Column("phase", sa.String(16), nullable=False,
                      server_default=sa.text("'single'")),
            sa.Column("max_utilization", sa.Integer(), nullable=False,
                      server_default=sa.text("80")),
            sa.Column("created_at", sa.DateTime(timezone=True),
                      nullable=False),
            sa.Column("deleted_at", sa.DateTime(timezone=True),
                      nullable=True),
            sa.UniqueConstraint("rack_id", "side", name="uq_feed_rack_side"),
        )
        op.create_index("ix_power_feeds_panel_id", "power_feeds",
                        ["panel_id"])
        op.create_index("ix_power_feeds_rack_id", "power_feeds",
                        ["rack_id"])
    if "power_connections" not in tables:
        op.create_table(
            "power_connections",
            sa.Column("id", sa.Integer(), autoincrement=True,
                      primary_key=True),
            sa.Column("rack_id", sa.Integer(),
                      sa.ForeignKey("racks.id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("pdu_id", sa.Integer(),
                      sa.ForeignKey("devices.id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("outlet_index", sa.Integer(), nullable=False),
            sa.Column("device_id", sa.Integer(),
                      sa.ForeignKey("devices.id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("psu_index", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True),
                      nullable=False),
            sa.UniqueConstraint("pdu_id", "outlet_index",
                                name="uq_conn_outlet"),
            sa.UniqueConstraint("device_id", "psu_index",
                                name="uq_conn_psu"),
        )
        op.create_index("ix_conn_rack", "power_connections", ["rack_id"])


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = insp.get_table_names()
    if "power_connections" in tables:
        op.drop_table("power_connections")
    if "power_feeds" in tables:
        op.drop_table("power_feeds")
    if "power_panels" in tables:
        op.drop_table("power_panels")
    dev_cols = {c["name"] for c in insp.get_columns("devices")}
    with op.batch_alter_table("devices") as batch:
        for col in ("feed", "side", "face"):
            if col in dev_cols:
                batch.drop_column(col)
    dm_cols = {c["name"] for c in insp.get_columns("device_models")}
    with op.batch_alter_table("device_models") as batch:
        if "outlet_count" in dm_cols:
            batch.drop_column("outlet_count")
