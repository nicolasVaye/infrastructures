"""Security layer: password hashing (PBKDF2, same wire format as the frontend
template), JWT access/refresh tokens and request-scoped auth dependencies."""

from __future__ import annotations

import hashlib
import hmac
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import (SessionRecord, UserRecord, WorkerRecord, as_utc,
                         get_session, utcnow)

# -- password hashing (pbkdf2_sha256$iterations$salt$hash) ------------------

_PBKDF2_ITERATIONS = 260_000
_SALT_BYTES = 16

# Dummy hash used to equalize verification time for unknown usernames.
_DUMMY_PASSWORD_HASH: str | None = None


def hash_password(password: str) -> str:
    salt = os.urandom(_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, _PBKDF2_ITERATIONS)
    return f'pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}'


def token_hash(token: str) -> str:
    """Stable one-way hash of a token, for replay-detection anchors."""
    return hashlib.sha256(token.encode()).hexdigest()


# Random initial passwords (user creation / admin reset): unambiguous
# alphabet, shown once to the admin, change forced on first login.
_PASSWORD_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789'


def generate_initial_password(length: int = 12) -> str:
    """Random per-account password — NEVER a shared constant: a known shared
    default let anyone take over a reset account before its first login."""
    import secrets  # noqa: PLC0415  stdlib, kept local like os.urandom usage
    return ''.join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(length))


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_hex, hash_hex = encoded.split('$')
        if algorithm != 'pbkdf2_sha256':
            return False
        digest = hashlib.pbkdf2_hmac(
            'sha256', password.encode(), bytes.fromhex(salt_hex), int(iterations)
        )
        expected = bytes.fromhex(hash_hex)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


def burn_password_time(password: str) -> None:
    """Burn the same CPU time as a real verification (anti user enumeration)."""
    verify_password(password, _dummy_hash())


def _dummy_hash() -> str:
    global _DUMMY_PASSWORD_HASH
    if _DUMMY_PASSWORD_HASH is None:
        _DUMMY_PASSWORD_HASH = hash_password(os.urandom(16).hex())
    return _DUMMY_PASSWORD_HASH


# -- JWT ---------------------------------------------------------------------

def _create_token(user_id: int, session_id: str, kind: str, ttl_seconds: int) -> tuple[str, str, datetime]:
    settings = get_settings()
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)
    payload = {
        "sub": str(user_id),
        "sid": session_id,
        "typ": kind,  # "access" or "refresh"
        "jti": uuid.uuid4().hex,
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm="HS256")
    return token, payload["jti"], expires_at


def create_token_pair(user_id: int, session_id: str) -> tuple[str, str, int]:
    settings = get_settings()
    access, _, _ = _create_token(user_id, session_id, "access", settings.access_token_ttl_seconds)
    refresh, _, _ = _create_token(user_id, session_id, "refresh", settings.refresh_token_ttl_seconds)
    return access, refresh, settings.access_token_ttl_seconds


def decode_token(token: str, *, expected_kind: str = "access") -> dict:
    try:
        payload = jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid token") from exc
    if payload.get("typ") != expected_kind:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid token type")
    return payload


# -- worker tokens (typ="worker") ----------------------------------------------
#
# Workers are identified API clients (TO_DO.jobs_scheduling, D5): they hold
# an api_key (hashed at rest) + a CIDR allowlist, and receive a SHORT-LIVED
# JWT (typ="worker", signed with jwt_secret — worker tokens are NOT job
# tokens; the delivery endpoint additionally requires a job JWT signed with
# the dedicated JOB_TOKEN_SECRET, so the two classes never mix).

def create_worker_token(worker_id: int) -> tuple[str, int]:
    """Mint a short-lived worker access token. Returns (token, ttl_seconds)."""
    settings = get_settings()
    expires_at = datetime.now(timezone.utc) + timedelta(
        seconds=settings.worker_token_ttl_seconds)
    payload = {
        "sub": str(worker_id),
        "typ": "worker",
        "jti": uuid.uuid4().hex,
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm="HS256")
    return token, settings.worker_token_ttl_seconds


def ip_allowed(ip: str, cidrs: list | None) -> bool:
    """True when ``ip`` falls inside one of the worker's CIDR allowlist
    entries. An empty/None allowlist means 'no restriction configured' —
    the admin should always set one; the login endpoint still audits."""
    if not cidrs:
        return True
    import ipaddress
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in ipaddress.ip_network(c, strict=False) for c in cidrs)


# -- FastAPI dependencies ------------------------------------------------------

_bearer = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> UserRecord:
    if credentials is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    payload = decode_token(credentials.credentials)
    # The access token alone is not enough: check that the session it belongs
    # to is still valid. Without this, a revoked session (logout or admin
    # kick from another tab) would keep working until the token expires.
    record = await session.get(SessionRecord, payload["sid"])
    if (record is None or record.revoked_at is not None
            or as_utc(record.expires_at) <= utcnow()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session revoked or expired")
    user = await session.get(UserRecord, int(payload["sub"]))
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Inactive or unknown user")
    return user


async def require_admin(
    user: Annotated[UserRecord, Depends(get_current_user)],
) -> UserRecord:
    """Admin gate for READS: role only. An admin SEES every admin page
    (users, sessions, IdPs, audit, DCIM, …); sensitive WRITES additionally
    require require_elevated_admin — the 'sudo' step when the account has
    2FA enabled."""
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin role required")
    return user


async def require_elevated_admin(
    user: Annotated[UserRecord, Depends(require_admin)],
    sid: SessionId,
    session: DbSession,
) -> UserRecord:
    """Sensitive admin actions ('sudo'): admin role AND a live elevation
    on the CALLING session when the account has 2FA.

    When the deployment mandates 2FA (admin_2fa_required, the default),
    an admin account WITHOUT 2FA gets 403 "Two-factor required" here —
    the super-power cannot exist without a second factor. With 2FA
    enabled, a validated TOTP code unlocks sensitive endpoints for
    elevation_ttl_minutes on that one session (per browser), then the
    403 "Elevation required" comes back until the next code. Both detail
    strings are stable markers the frontend recognizes.
    """
    if not user.totp_enabled:
        if get_settings().admin_2fa_required:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Two-factor required — enable 2FA on your admin account first")
        return user  # legacy mode (ADMIN_2FA_REQUIRED=0): no 2FA -> no gate
    record = await session.get(SessionRecord, sid)
    if (record is None or record.elevated_until is None
            or as_utc(record.elevated_until) <= utcnow()):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                             "Elevation required — enter your 2FA code")
    return user


async def get_current_worker(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    session: Annotated[AsyncSession, Depends(get_session)],
    request: Request,
) -> WorkerRecord:
    """Authenticate a WORKER: typ="worker" JWT + active worker record + the
    caller's IP inside the worker's CIDR allowlist (checked at every
    authenticated worker call, at minimum claim and credentials)."""
    if credentials is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    payload = decode_token(credentials.credentials, expected_kind="worker")
    worker = await session.get(WorkerRecord, int(payload["sub"]))
    if worker is None or not worker.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Unknown or disabled worker")
    if not ip_allowed(client_ip(request), worker.cidr_allowlist):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Source IP not in the worker's CIDR allowlist")
    return worker


CurrentUser = Annotated[UserRecord, Depends(get_current_user)]
AdminUser = Annotated[UserRecord, Depends(require_admin)]
ElevatedAdmin = Annotated[UserRecord, Depends(require_elevated_admin)]
DbSession = Annotated[AsyncSession, Depends(get_session)]
WorkerAuth = Annotated[WorkerRecord, Depends(get_current_worker)]


async def get_session_id(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> str:
    """JWT session id ('sid') — pair with CurrentUser on endpoints that need
    to attribute an action to a specific browser/client. Only decodes the
    token (no DB roundtrip); the auth check is CurrentUser's job."""
    if credentials is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    return str(decode_token(credentials.credentials)["sid"])


SessionId = Annotated[str, Depends(get_session_id)]


def _is_trusted_proxy(host: str | None) -> bool:
    """True when the peer IP belongs to a configured trusted proxy range.

    X-Forwarded-For is CLIENT-CONTROLLED: an untrusted caller can spoof the
    header and rotate fake IPs to defeat the login rate limiter (which keys
    on this value). The header is therefore only honoured when the TCP peer
    itself comes from a trusted network (the frontend container / reverse
    proxy), and the actual peer IP is used otherwise.
    """
    if not host:
        return False
    import ipaddress
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(addr in ipaddress.ip_network(cidr)
               for cidr in get_settings().trusted_proxies)


def client_ip(request) -> str:
    host = request.client.host if request.client else None
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded and _is_trusted_proxy(host):
        # Left-most entry = the original client as added by OUR proxy chain.
        return forwarded.split(',')[0].strip()
    return host or "unknown"
