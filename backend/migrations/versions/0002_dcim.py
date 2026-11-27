"""DCIM phase A: sites, rooms, rack/device models, racks, devices, attachments.

Idempotent pattern: on a FRESH database the baseline 0001 may or may not have
run before this revision, and ``Base.metadata.create_all`` creates the whole
metadata anyway — so we create only the DCIM tables here. On EXISTING
databases (v0.1.0 upgraded in place), the baseline already created everything
except the DCIM tables, and create_all(tables=...) is a no-op for what exists.
Every future schema change remains a new revision.

Revision ID: 0002_dcim
Revises: 0001_baseline
Create Date: 2026-10-16
"""

from __future__ import annotations

from alembic import op

from app.core.db import Base
import app.core.db  # noqa: F401  registers all records on the metadata

revision = "0002_dcim"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None

_DCIM_TABLES = ("sites", "rooms", "rack_models", "device_models", "racks",
                "devices", "attachments")


def upgrade() -> None:
    bind = op.get_bind()
    tables = [Base.metadata.tables[name] for name in _DCIM_TABLES]
    Base.metadata.create_all(bind=bind, tables=tables)


def downgrade() -> None:
    bind = op.get_bind()
    tables = [Base.metadata.tables[name] for name in _DCIM_TABLES]
    Base.metadata.drop_all(bind=bind, tables=tables)
