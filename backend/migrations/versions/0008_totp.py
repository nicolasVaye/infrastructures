"""Two-factor (TOTP) + admin elevation columns.

Admins can enroll a TOTP authenticator (users.totp_secret/totp_enabled).
Once enabled, admin-only endpoints additionally require a RECENT
elevation: POST /auth/elevate validates one code and stamps
sessions.elevated_until (per browser session, dies with the session —
logout or admin kick ends the super-power immediately). The UI draws a
countdown gauge from GET /auth/elevation.

Idempotent pattern: on a FRESH database the baseline 0001 creates the
whole current metadata — including these columns — via ``create_all``,
so this revision must only add what is actually missing.
``batch_alter_table`` keeps it compatible with SQLite (tests) and
PostgreSQL (production).

Revision ID: 0008_totp
Revises: 0007_room_plan
Create Date: 2026-10-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008_totp"
down_revision = "0007_room_plan"
branch_labels = None
depends_on = None

_USER_COLS = {"totp_secret": sa.String(64),
              "totp_enabled": sa.Boolean()}
_SESSION_COLS = {"elevated_until": sa.DateTime(timezone=True)}


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)

    users = {c["name"] for c in insp.get_columns("users")}
    with op.batch_alter_table("users") as batch:
        for name, col in _USER_COLS.items():
            if name not in users:
                batch.add_column(sa.Column(
                    name, col,
                    nullable=(name == "totp_secret"),
                    server_default=(sa.text("false")
                                    if name == "totp_enabled" else None)))

    sessions = {c["name"] for c in insp.get_columns("sessions")}
    with op.batch_alter_table("sessions") as batch:
        for name, col in _SESSION_COLS.items():
            if name not in sessions:
                batch.add_column(sa.Column(name, col, nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)

    users = {c["name"] for c in insp.get_columns("users")}
    with op.batch_alter_table("users") as batch:
        for name in _USER_COLS:
            if name in users:
                batch.drop_column(name)

    sessions = {c["name"] for c in insp.get_columns("sessions")}
    with op.batch_alter_table("sessions") as batch:
        for name in _SESSION_COLS:
            if name in sessions:
                batch.drop_column(name)
