"""Room power sources + drop the room kind.

- rooms.kind ('room'|'datacenter') is DROPPED: a room is always a room
  (the datacenter/room distinction added no behavior — the map icon and
  the dialog select are removed with it).
- NEW table room_power_sources: the electrical SOURCES of a room, at
  most two (side 'A' / 'B', unique per room — the A/B redundancy
  convention). Each source carries:
    label        free name (e.g. "TGBT ondulé")
    type         'primary' | 'redundant'   (NetBox PowerFeed.type)
    supply       'ac' | 'dc'               (NetBox PowerFeed.supply)
    ups          bool — fed by a UPS (NetBox models the UPS as equipment
                 upstream of the panel; we keep a pragmatic flag)
    max_power_w  nullable — rated max power of the source; NULL =
                 unknown (the user explicitly wants to be able to say
                 "we don't know")
  A rack PDU's `feed` ('A'|'B') links it to the room source of that
  side; the rack power utilization uses source.max_power_w as the
  capacity when set (fallback: feed voltage x amperage x max_util%).

Idempotent pattern: on a FRESH database the baseline 0001 creates the
whole current metadata — including this — via ``create_all``, so this
revision must only add what is actually missing. ``batch_alter_table``
keeps it compatible with SQLite (tests) and PostgreSQL (production).

Revision ID: 0021_room_sources
Revises: 0020_power_props
Create Date: 2026-12-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0021_room_sources"
down_revision = "0020_power_props"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)

    room_cols = {c["name"] for c in insp.get_columns("rooms")}
    with op.batch_alter_table("rooms") as batch:
        if "kind" in room_cols:
            batch.drop_column("kind")

    tables = insp.get_table_names()
    if "room_power_sources" not in tables:
        op.create_table(
            "room_power_sources",
            sa.Column("id", sa.Integer(), autoincrement=True,
                      primary_key=True),
            sa.Column("room_id", sa.Integer(),
                      sa.ForeignKey("rooms.id"), nullable=False,
                      index=True),
            sa.Column("side", sa.String(1), nullable=False),
            sa.Column("label", sa.String(128), nullable=True),
            sa.Column("type", sa.String(16), nullable=False,
                      server_default=sa.text("'primary'")),
            sa.Column("supply", sa.String(8), nullable=False,
                      server_default=sa.text("'ac'")),
            sa.Column("ups", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("max_power_w", sa.Float(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True),
                      nullable=False),
            sa.Column("deleted_at", sa.DateTime(timezone=True),
                      nullable=True),
            sa.UniqueConstraint("room_id", "side",
                                name="uq_room_power_sources_room_side"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = insp.get_table_names()
    if "room_power_sources" in tables:
        op.drop_table("room_power_sources")
    room_cols = {c["name"] for c in insp.get_columns("rooms")}
    with op.batch_alter_table("rooms") as batch:
        if "kind" not in room_cols:
            batch.add_column(sa.Column(
                "kind", sa.String(16), nullable=False,
                server_default=sa.text("'room'")))
