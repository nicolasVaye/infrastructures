"""Password vault: optional tenant link on password_entries.

Some secrets belong to a CUSTOMER's world (tenant), not only to the
user's personal one — an entry can now carry the tenant it relates to.
Plain integer column, NO foreign key: the tenants table arrives with the
multi-tenant phase (roadmap D); this is the same forward-looking pattern
as racks.owner_tenant_id (see the DCIM section of app/core/db.py).

Idempotent pattern: on a FRESH database the baseline 0001 creates the
whole current metadata — including this column — via ``create_all``, so
this revision must only add what is actually missing.

Revision ID: 0011_password_tenant
Revises: 0010_drop_rack_position
Create Date: 2026-10-31
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011_password_tenant"
down_revision = "0010_drop_rack_position"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    existing = {c["name"] for c in sa.inspect(bind)
                .get_columns("password_entries")}
    if "tenant_id" in existing:
        return
    with op.batch_alter_table("password_entries") as batch:
        batch.add_column(sa.Column("tenant_id", sa.Integer(),
                                   nullable=True))
        batch.create_index("ix_password_entries_tenant_id",
                           ["tenant_id"])


def downgrade() -> None:
    bind = op.get_bind()
    existing = {c["name"] for c in sa.inspect(bind)
                .get_columns("password_entries")}
    if "tenant_id" not in existing:
        return
    with op.batch_alter_table("password_entries") as batch:
        batch.drop_index("ix_password_entries_tenant_id")
        batch.drop_column("tenant_id")
