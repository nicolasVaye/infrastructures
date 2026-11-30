"""Two-factor (TOTP) + time-limited admin elevation: security invariants.

Covers the whole chain introduced with 2FA:
- the TOTP implementation itself (RFC 6238 math, drift window, rejects);
- enrollment: setup is inert until a LIVE code confirms it, and a wrong
  code is audited (twofa_failed) without enabling anything;
- the elevation GATE ('sudo'): with 2FA on, admin READS stay open to the
  role, but SENSITIVE WRITES (users/IdP/session/audit/schedules/DCIM
  mutations) answer 403 "Elevation required" until the CALLING session
  elevates — a second browser stays locked out even when the first one
  elevated (the super-power is per session, not per account);
- TTL: an expired elevation re-locks the sensitive writes;
- disable: requires a valid code (not just the password) and drops the
  elevation from every session of the account.
"""

from __future__ import annotations

import time

import pytest
from httpx2 import ASGITransport, AsyncClient

from app.core import totp


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("JWT_SECRET", "x" * 40)
    monkeypatch.setenv("INSECURE_DEV", "1")
    monkeypatch.setenv("ADMIN_2FA_REQUIRED", "0")
    from app.core import config
    config.get_settings.cache_clear()
    import app.core.db as db
    db._engine = None
    db._session_factory = None
    from app.bootstrap import ensure_schema
    await ensure_schema()
    from app.main import app
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


def _code(secret: str) -> str:
    """The code an authenticator displays RIGHT NOW for this secret."""
    return totp._code_at(secret, int(time.time()) // totp.STEP_SECONDS)


async def _login(client: AsyncClient, username="admin", password="admin"):
    r = await client.post("/auth/login",
                          json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


# -- TOTP implementation ------------------------------------------------------

def test_totp_accepts_current_and_previous_step():
    secret = totp.generate_secret()
    now = int(time.time())
    # Current step and one step behind (drift window) are accepted...
    assert totp.verify(secret, totp._code_at(secret, now // totp.STEP_SECONDS))
    assert totp.verify(secret, totp._code_at(
        secret, now // totp.STEP_SECONDS - 1))
    # ...but not two steps behind, not a wrong code, not garbage.
    assert not totp.verify(secret, totp._code_at(
        secret, now // totp.STEP_SECONDS - 2))
    assert not totp.verify(secret, "000000")
    assert not totp.verify(secret, "")
    assert not totp.verify("", "123456")


def test_provisioning_uri_is_importable():
    secret = totp.generate_secret()
    uri = totp.provisioning_uri(secret, "alice")
    assert uri.startswith("otpauth://totp/Infrastructures:alice?secret=")
    assert f"secret={secret}" in uri and "digits=6" in uri


# -- Enrollment ---------------------------------------------------------------

async def test_setup_then_enable_requires_a_live_code(client):
    tok = await _login(client)
    auth = {"Authorization": f"Bearer {tok['access_token']}"}

    setup = await client.post("/auth/2fa/setup", headers=auth)
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    assert setup.json()["uri"].startswith("otpauth://totp/")

    # Inert until enabled: /auth/me exposes the flag, elevation is not.
    me = await client.get("/auth/me", headers=auth)
    assert me.json()["totp_enabled"] is False

    # Wrong code: 400, audited, still not enabled.
    bad = await client.post("/auth/2fa/enable", headers=auth,
                           json={"code": "000000"})
    assert bad.status_code == 400
    assert (await client.get("/auth/me", headers=auth)) \
        .json()["totp_enabled"] is False

    # The account must stay usable — the gate only applies once enabled.
    assert (await client.get("/auth/me", headers=auth)).status_code == 200

    # Valid code: enrollment completes and the session is elevated.
    ok = await client.post("/auth/2fa/enable", headers=auth,
                           json={"code": _code(secret)})
    assert ok.status_code == 200, ok.text
    state = ok.json()
    assert state["enabled"] is True and state["elevated"] is True
    assert state["elevated_until"] is not None


async def test_setup_is_admin_only(client):
    tok = await _login(client)
    # Create a plain user through the admin API.
    auth = {"Authorization": f"Bearer {tok['access_token']}"}
    created = await client.post("/users", headers=auth, json={
        "username": "alice", "password": "Alice-password-123", "role": "user"})
    assert created.status_code == 201, created.text
    alice = await _login(client, "alice", "Alice-password-123")
    r = await client.post(
        "/auth/2fa/setup",
        headers={"Authorization": f"Bearer {alice['access_token']}"})
    assert r.status_code == 403


# -- Elevation gate -----------------------------------------------------------

async def _enrolled_admin(client):
    """Login + enroll: returns (auth headers, secret)."""
    tok = await _login(client)
    auth = {"Authorization": f"Bearer {tok['access_token']}"}
    secret = (await client.post("/auth/2fa/setup", headers=auth)).json()["secret"]
    r = await client.post("/auth/2fa/enable", headers=auth,
                          json={"code": _code(secret)})
    assert r.status_code == 200, r.text
    return auth, secret


async def test_reads_open_to_admin_sensitive_writes_locked_until_elevated(client):
    auth, secret = await _enrolled_admin(client)

    # A SECOND browser (fresh login) is NOT elevated by the first one's
    # enable: the super-power is per session.
    tok2 = await _login(client)
    auth2 = {"Authorization": f"Bearer {tok2['access_token']}"}

    # READS: an admin SEES every admin page without elevating.
    for path in ("/users", "/sessions", "/idps", "/audit", "/schedules",
                 "/activity/users", "/dcim/sites", "/dcim/racks"):
        r = await client.get(path, headers=auth2)
        assert r.status_code == 200, (path, r.status_code, r.text)

    # SENSITIVE WRITES: locked with 403 "Elevation required".
    writes = [
        ("post", "/users",
         {"username": "bob", "password": "Bob-password-123", "role": "user"}),
        ("patch", "/users/1", {"display_name": "Admin"}),
        ("delete", "/users/1", None),
        ("post", "/users/1/reset-password", {}),
        ("delete", "/sessions/whatever", None),
        ("post", "/idps", {"name": "x", "issuer_url": "https://idp.example",
                           "client_id": "c", "client_secret": "s"}),
        ("patch", "/idps/1", {"enabled": False}),
        ("delete", "/idps/1", None),
        ("delete", "/audit", None),
        ("post", "/schedules",
         {"name": "s", "cron": "* * * * *", "job_type": "noop"}),
        ("delete", "/dcim/sites/1", None),
    ]
    for method, path, body in writes:
        r = await client.request(method, path, headers=auth2, json=body)
        assert r.status_code == 403, (method, path, r.status_code, r.text)
        assert "Elevation required" in r.json()["detail"]

    # Not elevated: CurrentUser endpoints still work — only writes are gated.
    assert (await client.get("/auth/me", headers=auth2)).status_code == 200
    st = await client.get("/auth/elevation", headers=auth2)
    assert st.json() == {"enabled": True, "elevated": False,
                         "elevated_until": None, "ttl_minutes": 30,
                         "required": False}

    # Wrong code does not unlock; the valid one does.
    bad = await client.post("/auth/elevate", headers=auth2,
                            json={"code": "000000"})
    assert bad.status_code == 400
    ok = await client.post("/auth/elevate", headers=auth2,
                           json={"code": _code(secret)})
    assert ok.status_code == 200 and ok.json()["elevated"] is True
    # A sensitive write now goes through.
    r = await client.post("/users", headers=auth2,
                          json={"username": "bob", "password": "Bob-password-123",
                                "role": "user"})
    assert r.status_code == 201, r.text


async def test_expired_elevation_relocks_sensitive_writes(client):
    auth, secret = await _enrolled_admin(client)
    # Read open + write allowed while elevated.
    assert (await client.get("/users", headers=auth)).status_code == 200
    r = await client.post("/users", headers=auth,
                          json={"username": "bob", "password": "Bob-password-123",
                                "role": "user"})
    assert r.status_code == 201, r.text

    # Fast-forward: force the elevation of the caller's session into the
    # past, directly in the database (the TTL itself is minutes long).
    from datetime import timedelta

    from app.core.db import SessionRecord, get_session_factory, utcnow
    from app.core.security import decode_token
    async with get_session_factory()() as sess:
        token = auth["Authorization"].split(" ", 1)[1]
        rec = await sess.get(SessionRecord, decode_token(token)["sid"])
        assert rec.elevated_until is not None
        rec.elevated_until = utcnow() - timedelta(seconds=1)
        await sess.commit()

    # Read still open, write re-locked.
    assert (await client.get("/users", headers=auth)).status_code == 200
    r = await client.post("/users", headers=auth,
                          json={"username": "carol", "password": "Carol-password-1",
                                "role": "user"})
    assert r.status_code == 403
    assert "Elevation required" in r.json()["detail"]
    st = await client.get("/auth/elevation", headers=auth)
    assert st.json()["elevated"] is False


async def test_disable_requires_a_code_and_clears_every_session(client):
    auth, secret = await _enrolled_admin(client)
    # A second session elevates too — disable must clear BOTH.
    tok2 = await _login(client)
    auth2 = {"Authorization": f"Bearer {tok2['access_token']}"}
    r = await client.post("/auth/elevate", headers=auth2,
                          json={"code": _code(secret)})
    assert r.status_code == 200

    # Wrong code: refuse.
    bad = await client.post("/auth/2fa/disable", headers=auth,
                           json={"code": "000000"})
    assert bad.status_code == 400
    # Still enabled + elevated: the write goes through.
    r = await client.post("/users", headers=auth,
                          json={"username": "bob", "password": "Bob-password-123",
                                "role": "user"})
    assert r.status_code == 201, r.text

    ok = await client.post("/auth/2fa/disable", headers=auth,
                           json={"code": _code(secret)})
    assert ok.status_code == 200 and ok.json()["enabled"] is False
    # Both sessions lost their super-power...
    st2 = await client.get("/auth/elevation", headers=auth2)
    assert st2.json()["elevated"] is False
    # ...but with no 2FA there is no gate at all: reads AND writes work.
    assert (await client.get("/users", headers=auth2)).status_code == 200
    r = await client.post("/users", headers=auth2,
                          json={"username": "carol", "password": "Carol-password-1",
                                "role": "user"})
    assert r.status_code == 201, r.text


async def test_disable_without_2fa_conflicts(client):
    tok = await _login(client)
    auth = {"Authorization": f"Bearer {tok['access_token']}"}
    r = await client.post("/auth/2fa/disable", headers=auth,
                          json={"code": "123456"})
    assert r.status_code == 409


async def test_mandatory_2fa_blocks_admin_writes_until_enabled(client, monkeypatch):
    """ADMIN_2FA_REQUIRED=1 (the deployment default): an admin account
    WITHOUT 2FA gets 403 "Two-factor required" on sensitive writes — the
    sudo gate cannot exist without a second factor. Reads stay open."""
    monkeypatch.setenv("ADMIN_2FA_REQUIRED", "1")
    from app.core import config
    config.get_settings.cache_clear()

    tok = await _login(client)
    auth = {"Authorization": f"Bearer {tok['access_token']}"}
    # Reads stay open (role gate only).
    assert (await client.get("/users", headers=auth)).status_code == 200
    st = await client.get("/auth/elevation", headers=auth)
    assert st.json()["required"] is True and st.json()["enabled"] is False
    # Sensitive writes: locked with the "Two-factor required" marker.
    r = await client.post("/users", headers=auth,
                          json={"username": "bob", "password": "Bob-password-123",
                                "role": "user"})
    assert r.status_code == 403 and "Two-factor required" in r.json()["detail"]
    # Once 2FA is enabled, the gate becomes "Elevation required" until a
    # valid code elevates the session. (2fa/enable elevates ITS OWN
    # session, so use a FRESH login for the locked checks.)
    _, secret = await _enrolled_admin(client)
    tok2 = await _login(client)
    auth2 = {"Authorization": f"Bearer {tok2['access_token']}"}
    r = await client.post("/users", headers=auth2,
                          json={"username": "bob", "password": "Bob-password-123",
                                "role": "user"})
    assert r.status_code == 403 and "Elevation required" in r.json()["detail"]
    ok = await client.post("/auth/elevate", headers=auth2,
                           json={"code": _code(secret)})
    assert ok.status_code == 200 and ok.json()["elevated"] is True
    assert ok.json()["required"] is True
    r = await client.post("/users", headers=auth2,
                          json={"username": "bob", "password": "Bob-password-123",
                                "role": "user"})
    assert r.status_code == 201, r.text


async def test_legacy_mode_without_2fa_has_no_gate(client):
    """ADMIN_2FA_REQUIRED=0 (fixture default, throwaway sandboxes only):
    an admin without 2FA keeps full write access — no elevation marker."""
    tok = await _login(client)
    auth = {"Authorization": f"Bearer {tok['access_token']}"}
    st = await client.get("/auth/elevation", headers=auth)
    assert st.json()["required"] is False and st.json()["enabled"] is False
    r = await client.post("/users", headers=auth,
                          json={"username": "bob", "password": "Bob-password-123",
                                "role": "user"})
    assert r.status_code == 201, r.text
