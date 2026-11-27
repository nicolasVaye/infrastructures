"""Rooms carry the physical address; sites become a pure grouping.

A site is a logical set of rooms, not a physical place: it has no
address and no GPS of its own anymore (v8.24). The address moves to the
ROOMS (each room sits at its own place), and the rooms that never got
explicit coordinates first inherit their site's point — the data is not
lost, only the (already unused) site-level duplicate is.

Idempotent pattern: on a FRESH database the baseline creates the whole
current metadata — sites WITHOUT address/latitude/longitude and rooms
WITH address — via ``create_all``, so this revision must only touch what
actually exists. ``batch_alter_table`` keeps it compatible with SQLite
(tests) and PostgreSQL (production); the UPDATE uses scalar subqueries
(UPDATE ... FROM does not exist on SQLite).

Revision ID: 0012_room_address
Revises: 0011_password_tenant
Create Date: 2026-12-04
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012_room_address"
down_revision = "0011_password_tenant"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspect = sa.inspect(bind)

    room_cols = {c["name"] for c in inspect.get_columns("rooms")}
    site_cols = {c["name"] for c in inspect.get_columns("sites")}

    with op.batch_alter_table("rooms") as batch:
        if "address" not in room_cols:
            batch.add_column(sa.Column("address", sa.String(255),
                                       nullable=True))

    if site_cols & {"address", "latitude", "longitude"}:
        # Backfill BEFORE dropping the site columns: rooms without their
        # own point inherit the site's, every room takes the site's
        # address as its own new one. The guards are per-column: the
        # baseline never has sites.address (a scalar subquery on a
        # missing column FAILS, the SQL is not lazy).
        if {"latitude", "longitude"} <= site_cols:
            op.execute("""
                UPDATE rooms SET
                    latitude = COALESCE(latitude,
                        (SELECT s.latitude FROM sites s WHERE s.id = rooms.site_id)),
                    longitude = COALESCE(longitude,
                        (SELECT s.longitude FROM sites s WHERE s.id = rooms.site_id))
            """)
        if "address" in site_cols:
            op.execute("""
                UPDATE rooms SET
                    address = COALESCE(address,
                        (SELECT s.address FROM sites s WHERE s.id = rooms.site_id))
            """)
        with op.batch_alter_table("sites") as batch:
            if "address" in site_cols:
                batch.drop_column("address")
            if "latitude" in site_cols:
                batch.drop_column("latitude")
            if "longitude" in site_cols:
                batch.drop_column("longitude")


def downgrade() -> None:
    bind = op.get_bind()
    inspect = sa.inspect(bind)
    site_cols = {c["name"] for c in inspect.get_columns("sites")}
    room_cols = {c["name"] for c in inspect.get_columns("rooms")}

    with op.batch_alter_table("sites") as batch:
        if "address" not in site_cols:
            batch.add_column(sa.Column("address", sa.String(255),
                                       nullable=True))
        if "latitude" not in site_cols:
            batch.add_column(sa.Column("latitude", sa.Float(),
                                       nullable=True))
        if "longitude" not in site_cols:
            batch.add_column(sa.Column("longitude", sa.Float(),
                                       nullable=True))

    # Best effort: the first room of each site gives the site its
    # legacy address back.
    if "address" in room_cols:
        op.execute("""
            UPDATE sites SET
                address = (SELECT r.address FROM rooms r
                           WHERE r.site_id = sites.id
                           ORDER BY r.id LIMIT 1)
        """)

    with op.batch_alter_table("rooms") as batch:
        if "address" in room_cols:
            batch.drop_column("address")
