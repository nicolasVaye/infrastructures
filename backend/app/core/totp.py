"""RFC 6238 TOTP (time-based one-time passwords), stdlib only.

Standard parameters so ANY authenticator app works (Google Authenticator,
Aegis, 1Password, FreeOTP...): HMAC-SHA1, 6 digits, 30 s step, and a
+/-1 step drift window for clock skew and slow typing. No external
dependency: the whole algorithm is ~40 lines and stays auditable.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP_SECONDS = 30
DIGITS = 6
# Accept codes from the previous/next step (client clock skew, typing).
DRIFT_STEPS = 1


def generate_secret() -> str:
    """A fresh base32 secret (160 bits of entropy, the RFC 4226 default)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _decode_secret(secret: str) -> bytes:
    padded = secret + "=" * ((8 - len(secret) % 8) % 8)
    return base64.b32decode(padded, casefold=True)


def _code_at(secret: str, counter: int) -> str:
    key = _decode_secret(secret)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0xF
    value = (struct.unpack(">I", digest[offset:offset + 4])[0]
             & 0x7FFFFFFF) % (10 ** DIGITS)
    return str(value).zfill(DIGITS)


def verify(secret: str, code: str, *, at: float | None = None) -> bool:
    """True when ``code`` matches the secret at ``at`` (default: now),
    within the drift window. Constant-time comparison per candidate."""
    if not secret or not code or not code.strip().isdigit():
        return False
    counter = int(time.time() if at is None else at) // STEP_SECONDS
    code = code.strip()
    return any(hmac.compare_digest(_code_at(secret, counter + i), code)
               for i in range(-DRIFT_STEPS, DRIFT_STEPS + 1))


def provisioning_uri(secret: str, account: str,
                     issuer: str = "Infrastructures") -> str:
    """otpauth:// URI — the portable way to import the secret."""
    return (f"otpauth://totp/{quote(issuer)}:{quote(account)}"
            f"?secret={secret}&issuer={quote(issuer)}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}")
