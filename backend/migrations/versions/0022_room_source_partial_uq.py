"""Partial unique index on room_power_sources (room_id, side).

0021 created a PLAIN UniqueConstraint on (room_id, side): a soft-deleted
source (deleted_at set) kept occupying its side forever, so re-creating a
source on side A after a delete failed with a 409 "room already has a
power source on side A" (IntegrityError from the constraint). The app
layer already filters soft-deleted rows (with_loader_criteria), so the
constraint must only cover ALIVE rows: replace it with a PARTIAL unique
index ``WHERE deleted_at IS NULL`` (Postgres and SQLite both support
partial indexes).

Idempotent pattern: on a FRESH database the baseline 0001 creates the
whole current metadata — including the partial index — via
``create_all``, so this revision only fixes databases where 0021 ran with
the old metadata.

Revision ID: 0022_room_source_partial_uq
Revises: 0021_room_sources
Create Date: 2026-12-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0022_room_source_partial_uq"
down_revision = "0021_room_sources"
branch_labels = None
depends_on = None

_CONSTR = "uq_room_power_sources_room_side"
_IDX = "uq_room_power_sources_room_side_alive"


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "room_power_sources" not in insp.get_table_names():
        return
    cons = {c.get("name") for c in
            insp.get_unique_constraints("room_power_sources")}
    if _CONSTR in cons:
        with op.batch_alter_table("room_power_sources") as batch:
            batch.drop_constraint(_CONSTR, type_="unique")
    idxs = {i.get("name") for i in insp.get_indexes("room_power_sources")}
    if _IDX not in idxs:
        op.create_index(
            _IDX, "room_power_sources", ["room_id", "side"], unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"))


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "room_power_sources" not in insp.get_table_names():
        return
    idxs = {i.get("name") for i in insp.get_indexes("room_power_sources")}
    if _IDX in idxs:
        op.drop_index(_IDX, table_name="room_power_sources")
    cons = {c.get("name") for c in
            insp.get_unique_constraints("room_power_sources")}
    if _CONSTR not in cons:
        with op.batch_alter_table("room_power_sources") as batch:
            batch.create_unique_constraint(_CONSTR, ["room_id", "side"])
