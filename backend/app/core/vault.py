"""Password-vault cryptography: authenticated encryption at rest.

Threat model: an attacker seizes a FULL DATABASE DUMP (backup leak, SQL
injection exfiltration, stolen disk) but NOT the application server. The
vault entries must be unreadable: only ciphertext is stored, and the key
NEVER lives in the database.

Construction: Fernet (AES-128-CBC + HMAC-SHA256, per-message random IV)
from the ``cryptography`` package — already a backend dependency for OIDC
RS256 verification. The Fernet key is the master key:

- ``VAULT_MASTER_KEY`` (base64, 32 bytes) when set — the recommended
  production setup: the key can be rotated independently of the JWT
  secret and lives only in the environment;
- otherwise it is DERIVED from ``JWT_SECRET`` with PBKDF2-HMAC-SHA256
  (200k iterations, fixed salt) — zero configuration, still immune to a
  database-only compromise.

Key rotation caveat: entries encrypted with a previous key become
undecryptable (``InvalidToken``); the reveal endpoint surfaces that as
409 so the user can re-enter the secret instead of a silent 500.
"""

from __future__ import annotations

import base64
import hashlib
import logging

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)

_KDF_SALT = b"infrastructures-vault-v1"
_KDF_ITERATIONS = 200_000

# (fingerprint, key): the derived/explicit key, cached until the config
# fingerprint changes (v8.0 — PBKDF2 is ~27 ms per derivation).
_key_cache: tuple[str, bytes] | None = None


def master_key() -> bytes:
    """The 32-byte vault master key (from env, or derived from the JWT
    secret). Never persisted — a database dump does not contain it.

    v8.0 perf pass: the derivation (PBKDF2 200k, ~27 ms) is CACHED per
    process, keyed by the config fingerprint — the KDF protects against
    OFFLINE brute-force of a dump, deriving once per process does not
    weaken anything (the secret already lives in this process' env).
    """
    from app.core.config import get_settings
    settings = get_settings()
    fingerprint = f"{settings.vault_master_key}|{settings.jwt_secret}"
    global _key_cache
    if _key_cache is not None and _key_cache[0] == fingerprint:
        return _key_cache[1]
    raw = settings.vault_master_key
    if raw:
        try:
            key = base64.b64decode(raw)
        except Exception as exc:
            raise RuntimeError("VAULT_MASTER_KEY is not valid base64") from exc
        if len(key) != 32:
            raise RuntimeError("VAULT_MASTER_KEY must decode to 32 bytes")
    else:
        key = hashlib.pbkdf2_hmac(
            "sha256", settings.jwt_secret.encode(),
            _KDF_SALT, _KDF_ITERATIONS, dklen=32)
    _key_cache = (fingerprint, key)
    return key


def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(master_key()))


def encrypt(plaintext: str) -> str:
    """Secret -> Fernet token (random IV every call: encrypting the same
    password twice yields different ciphertext, so dumps leak nothing
    about equality either)."""
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(token: str) -> str:
    """Fernet token -> secret. Raises InvalidToken when the key changed
    or the ciphertext was tampered with (authenticated: corruption is
    detected, never silently decoded)."""
    return _fernet().decrypt(token.encode()).decode()


__all__ = ["encrypt", "decrypt", "master_key", "InvalidToken"]
