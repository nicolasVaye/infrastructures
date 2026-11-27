"""Rooms: backfill GPS coordinates from the parent site.

Legacy rooms created before rooms carried coordinates (0004) have NULL
latitude/longitude: a room without an explicit position lives at its site's
point (the same rule create_room applies since v7.55). One-shot data fix —
rooms whose site has no coordinates stay NULL.

Revision ID: 0005_room_coords_backfill
Revises: 0004_room_coords
Create Date: 2026-10-28
"""

from __future__ import annotations

from alembic import op

revision = "0005_room_coords_backfill"
down_revision = "0004_room_coords"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        UPDATE rooms
        SET latitude = (SELECT s.latitude FROM sites s WHERE s.id = rooms.site_id),
            longitude = (SELECT s.longitude FROM sites s WHERE s.id = rooms.site_id)
        WHERE rooms.latitude IS NULL AND rooms.longitude IS NULL
    """)


def downgrade() -> None:
    # No-op: the original NULLs cannot be meaningfully restored (they were
    # either "legacy" or already equal to the site's point).
    pass
