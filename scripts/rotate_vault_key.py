"""Rotate the vault encryption key (one-time migration): personal password
entries AND job secrets (job_secrets.ciphertext, TO_DO.jobs_scheduling
chantier 2 rotation procedure).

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
gap); the personal-vault reveal endpoint surfaces them as 409, and a job
secret that became undecryptable must be RE-ENTERED by an admin (P6:
there is no reveal path for job secrets — never silently ignore it).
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
    from app.core.db import JobSecretRecord, PasswordEntryRecord, get_session_factory

    old = Fernet(base64.urlsafe_b64encode(_old_key()))
    migrated, failed = 0, []
    async with get_session_factory()() as session:
        from sqlalchemy import select
        entries = (await session.scalars(
            select(PasswordEntryRecord))).all()
        job_secrets = (await session.scalars(
            select(JobSecretRecord))).all()
        if not entries and not job_secrets:
            print("no vault entries and no job secrets: nothing to rotate.")
            return 0
        for e in entries:
            try:
                plaintext = old.decrypt(e.password_cipher.encode())
            except InvalidToken:
                failed.append(("password", e.id, e.name))
                continue
            e.password_cipher = vault.encrypt(plaintext.decode())
            migrated += 1
        job_migrated, job_failed = 0, []
        for s in job_secrets:
            try:
                plaintext = old.decrypt(s.ciphertext.encode())
            except InvalidToken:
                job_failed.append((s.id, s.name))
                continue
            s.ciphertext = vault.encrypt(plaintext.decode())
            job_migrated += 1
        await session.commit()
    print(f"rotated {migrated} password entr{'y' if migrated == 1 else 'ies'}, "
          f"{job_migrated} job secret(s).")
    if failed:
        print("UNDECRYPTABLE password entries with the old key (left untouched):")
        for kind, eid, name in failed:
            print(f"  - {kind} #{eid} {name!r}")
    if job_failed:
        print("UNDECRYPTABLE job secrets with the old key (left untouched — "
              "RE-ENTER them via the admin UI, P6 has no reveal path):")
        for eid, name in job_failed:
            print(f"  - job_secret #{eid} {name!r}")
    return 1 if (failed or job_failed) else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
