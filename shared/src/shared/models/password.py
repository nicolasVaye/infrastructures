"""Password vault DTOs.

The password itself is NEVER serialized in a list response: entries carry
only metadata (name/login/description/dates); the secret is returned by
the dedicated REVEAL endpoint, which is audited on every call.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class PasswordCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    login: str = Field(default="", max_length=255)
    # The plaintext travels over TLS and is encrypted AT REST by the
    # backend (Fernet); it is never logged (audit records carry ids).
    password: str = Field(min_length=1, max_length=512)
    description: str | None = Field(default=None, max_length=2048)
    # Optional tenant link (no FK yet: the tenants table arrives with
    # the multi-tenant phase D, cf. racks.owner_tenant_id).
    tenant_id: int | None = None


class PasswordUpdate(BaseModel):
    """Partial edit; the password is re-encrypted only when provided."""
    name: str | None = Field(default=None, min_length=1, max_length=128)
    login: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, min_length=1, max_length=512)
    description: str | None = Field(default=None, max_length=2048)
    # Sending the KEY (even null) re-links the entry; omitting it keeps
    # the current tenant (explicit-presence semantics, unlike the other
    # fields which ignore null).
    tenant_id: int | None = None


class PasswordOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    login: str
    description: str | None = None
    tenant_id: int | None = None
    created_at: datetime
    updated_at: datetime


class PasswordRevealOut(BaseModel):
    id: int
    password: str
