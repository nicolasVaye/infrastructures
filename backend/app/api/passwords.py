"""Personal password vault: table + endpoints.

Security model (see app/core/vault.py for the cryptography):
- AT REST: only a Fernet token is stored; the key comes from the
  environment (VAULT_MASTER_KEY) or is derived from the JWT secret — a
  full database dump reveals nothing.
- ACCESS: every entry belongs to its creator; other users — admins
  included — get a plain 404 (no existence leak). Only the dedicated
  reveal endpoint ever returns the secret, and EVERY reveal is audited.
- SEARCH: name/login/description are searchable plaintext metadata
  (they are not secrets); the password is never part of any filter.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from app.core import vault
from app.core.db import PasswordEntryRecord, utcnow
from app.core.security import CurrentUser, DbSession
from app.events import notify_event
from app.services import record
from shared.enums import AuditAction
from shared.models import (PasswordCreate, PasswordOut, PasswordRevealOut,
                           PasswordUpdate)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/passwords", tags=["passwords"])


async def _own_entry(entry_id: int, user, session) -> PasswordEntryRecord:
    """Load the entry FOR ITS OWNER; anyone else gets 404 (a 403 would
    confirm the id exists — the vault must not leak existence)."""
    entry = await session.get(PasswordEntryRecord, entry_id)
    if entry is None or entry.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Entry not found")
    return entry


def _out(e: PasswordEntryRecord) -> PasswordOut:
    return PasswordOut(id=e.id, name=e.name, login=e.login,
                       description=e.description, tenant_id=e.tenant_id,
                       created_at=e.created_at, updated_at=e.updated_at)


@router.get("", response_model=list[PasswordOut])
async def list_entries(q: str | None = Query(default=None),
                       tenant_id: int | None = Query(default=None),
                       user: CurrentUser = None,
                       session: DbSession = None) -> list[PasswordOut]:
    """The caller's entries, metadata only (the secret never rides in a
    list). ``q`` matches the non-secret fields, case-insensitive;
    ``tenant_id`` filters to one tenant's secrets (a personal entry has
    no tenant and never matches a tenant filter)."""
    stmt = select(PasswordEntryRecord).where(
        PasswordEntryRecord.user_id == user.id)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(
            (PasswordEntryRecord.name.ilike(like))
            | (PasswordEntryRecord.login.ilike(like))
            | (PasswordEntryRecord.description.ilike(like)))
    if tenant_id is not None:
        stmt = stmt.where(PasswordEntryRecord.tenant_id == tenant_id)
    entries = (await session.scalars(
        stmt.order_by(PasswordEntryRecord.name))).all()
    return [_out(e) for e in entries]


@router.post("", response_model=PasswordOut, status_code=201)
async def create_entry(body: PasswordCreate, user: CurrentUser = None,
                       session: DbSession = None) -> PasswordOut:
    entry = PasswordEntryRecord(
        user_id=user.id, name=body.name, login=body.login,
        description=body.description, tenant_id=body.tenant_id,
        password_cipher=vault.encrypt(body.password))
    session.add(entry)
    await session.flush()
    await record(session, AuditAction.PASSWORD_ENTRY_CREATED,
                 user_id=user.id, username=user.username,
                 details=f"name={body.name!r}")
    # Signal INSIDE the transaction (delivered at commit): a second tab
    # of the same user refreshes its table live — user_id rides in the
    # payload so other users never react to someone else's vault.
    await notify_event(session, "vault_changed", user_id=user.id)
    await session.commit()
    return _out(entry)


@router.get("/{entry_id}", response_model=PasswordOut)
async def get_entry(entry_id: int, user: CurrentUser = None,
                    session: DbSession = None) -> PasswordOut:
    return _out(await _own_entry(entry_id, user, session))


@router.get("/{entry_id}/reveal", response_model=PasswordRevealOut)
async def reveal_entry(entry_id: int, user: CurrentUser = None,
                       session: DbSession = None) -> PasswordRevealOut:
    """Return the decrypted secret — the ONLY endpoint that does, and
    every call lands in the audit trail (the vault's sensitive read)."""
    entry = await _own_entry(entry_id, user, session)
    try:
        secret = vault.decrypt(entry.password_cipher)
    except vault.InvalidToken:
        # Key rotated since the entry was saved: the ciphertext is
        # integrity-checked, so this is a key change, not corruption.
        await record(session, AuditAction.PASSWORD_REVEAL_FAILED,
                     user_id=user.id, username=user.username,
                     details=f"entry={entry.id} (vault key changed)")
        await session.commit()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Vault key changed since this entry was saved — re-enter it.")
    await record(session, AuditAction.PASSWORD_REVEALED,
                 user_id=user.id, username=user.username,
                 details=f"entry={entry.id} name={entry.name!r}")
    await session.commit()
    return PasswordRevealOut(id=entry.id, password=secret)


@router.put("/{entry_id}", response_model=PasswordOut)
async def update_entry(entry_id: int, body: PasswordUpdate,
                       user: CurrentUser = None,
                       session: DbSession = None) -> PasswordOut:
    entry = await _own_entry(entry_id, user, session)
    if body.name is not None:
        entry.name = body.name
    if body.login is not None:
        entry.login = body.login
    if body.description is not None:
        entry.description = body.description
    # Explicit-presence semantics: sending the KEY re-links (null =
    # back to personal), omitting it keeps the current tenant — the
    # other fields above keep their ignore-null behavior.
    if "tenant_id" in body.model_fields_set:
        entry.tenant_id = body.tenant_id
    if body.password is not None:
        # Fresh IV every save: identical passwords never share ciphertext.
        entry.password_cipher = vault.encrypt(body.password)
    entry.updated_at = utcnow()
    await record(session, AuditAction.PASSWORD_ENTRY_UPDATED,
                 user_id=user.id, username=user.username,
                 details=f"entry={entry.id} name={entry.name!r}")
    await notify_event(session, "vault_changed", user_id=user.id)
    await session.commit()
    return _out(entry)


@router.delete("/{entry_id}", status_code=204)
async def delete_entry(entry_id: int, user: CurrentUser = None,
                       session: DbSession = None) -> None:
    entry = await _own_entry(entry_id, user, session)
    name = entry.name
    await session.delete(entry)
    await record(session, AuditAction.PASSWORD_ENTRY_DELETED,
                 user_id=user.id, username=user.username,
                 details=f"entry={entry.id} name={name!r}")
    # Inside the transaction (delivered at commit) — this used to sit
    # AFTER the commit, so the pg_notify never fired on Postgres (no
    # listener existed to notice).
    await notify_event(session, "vault_changed", user_id=user.id)
    await session.commit()
