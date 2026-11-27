"""Rotate the password-vault encryption key (one-time migration).

Run INSIDE the backend container AFTER the new secrets are live (new
JWT_SECRET or VAULT_MASTER_KEY), with the OLD secret passed through the
environment:

    docker compose cp scripts/rotate_vault_key.py backend:/tmp/
    docker compose exec -e OLD_JWT_SECRET='<old jwt secret>' backend \
        uv run python /tmp/rotate_vault_key.py
    # (or -e OLD_VAULT_MASTER_KEY='<old base64 key>' when the old vault
    #  key was explicit; OLD_JWT_SECRET takes the derived path)

Every entry is decrypted with the OLD key and re-encrypted with the
CURRENT settings (the process runs with the new environment). Idempotent
by construction: re-running re-encrypts with the same current key.
Entries that fail to decrypt under the old key are reported and left
untouched (they were already undecryptable — e.g. an earlier rotation
gap); the reveal endpoint surfaces them as 409 instead of a silent loss.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import sys

from cryptography.fernet import Fernet, InvalidToken

_KDF_SALT = b"infrastructures-vault-v1"
_KDF_ITERATIONS = 200_000


def _old_key() -> bytes:
    explicit = os.environ.get("OLD_VAULT_MASTER_KEY", "").strip()
    if explicit:
        key = base64.b64decode(explicit)
        if len(key) != 32:
            sys.exit("OLD_VAULT_MASTER_KEY must decode to 32 bytes")
        return key
    old_jwt = os.environ.get("OLD_JWT_SECRET", "")
    if not old_jwt:
        sys.exit("Set OLD_JWT_SECRET (or OLD_VAULT_MASTER_KEY) to the "
                 "pre-rotation value.")
    return hashlib.pbkdf2_hmac("sha256", old_jwt.encode(),
                               _KDF_SALT, _KDF_ITERATIONS, dklen=32)


async def main() -> int:
    from app.core import vault
    from app.core.db import PasswordEntryRecord, get_session_factory

    old = Fernet(base64.urlsafe_b64encode(_old_key()))
    new = vault._fernet()
    migrated, failed = 0, []
    async with get_session_factory()() as session:
        from sqlalchemy import select
        entries = (await session.scalars(
            select(PasswordEntryRecord))).all()
        if not entries:
            print("no vault entries: nothing to rotate.")
            return 0
        for e in entries:
            try:
                plaintext = old.decrypt(e.password_cipher.encode())
            except InvalidToken:
                failed.append((e.id, e.name))
                continue
            e.password_cipher = vault.encrypt(plaintext.decode())
            migrated += 1
        await session.commit()
    print(f"rotated {migrated} entr{'y' if migrated == 1 else 'ies'}.")
    if failed:
        print("UNDECRYPTABLE with the old key (left untouched):")
        for eid, name in failed:
            print(f"  - #{eid} {name!r}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
