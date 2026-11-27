"""Per-user UI preferences as a JSON column on users.

The frontend keeps UI state (sidebar width, dcim splitter widths, plan
height, carte/plan toggle choice...) in app.storage.user AND mirrors it
here via PUT /me/ui-prefs, so the preferences survive a logout or a new
browser: GET /me/ui-prefs is merged back into the session storage at
page load.

Idempotent pattern (see 0012): on a FRESH database the baseline
``create_all`` already creates the current metadata WITH ui_prefs, so
this revision only adds the column when it is actually missing.
``batch_alter_table`` keeps it compatible with SQLite (tests) and
PostgreSQL (production).

Revision ID: 0013_ui_prefs
Revises: 0012_room_address
Create Date: 2026-12-05
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013_ui_prefs"
down_revision = "0012_room_address"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"] for c in sa.inspect(bind).get_columns("users")}
    with op.batch_alter_table("users") as batch:
        if "ui_prefs" not in cols:
            batch.add_column(sa.Column("ui_prefs", sa.JSON(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"] for c in sa.inspect(bind).get_columns("users")}
    with op.batch_alter_table("users") as batch:
        if "ui_prefs" in cols:
            batch.drop_column("ui_prefs")
