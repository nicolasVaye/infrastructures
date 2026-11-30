"""Shared fixtures for the jobs-scheduling test-suite (TO_DO.jobs_scheduling).

One ASGI app per test module on a fresh SQLite file; the admin is seeded by
ensure_schema (INSECURE_DEV=1, ADMIN_2FA_REQUIRED=0 so ElevatedAdmin passes
without TOTP). The ASGI transport's ``client`` tuple sets the peer IP:
127.0.0.1 = inside the workers' CIDR allowlist, 203.0.113.9 = outside.

Plain async helpers (create_worker, worker_login, submit_job, claim_one,
audit_actions, make_client) live in jobs_helpers.py and are imported by the
test modules that need them.
"""

from __future__ import annotations

import pytest
from httpx2 import AsyncClient

from jobs_helpers import make_client


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def app_env(tmp_path, monkeypatch):
    """Fresh settings/engine on a temp SQLite DB."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("JWT_SECRET", "x" * 40)
    monkeypatch.setenv("JOB_TOKEN_SECRET", "j" * 40)
    monkeypatch.setenv("INSECURE_DEV", "1")
    monkeypatch.setenv("ADMIN_2FA_REQUIRED", "0")
    monkeypatch.setenv("VAULT_MASTER_KEY", "")

    from app.core import config
    config.get_settings.cache_clear()
    import app.core.db as db

    async def _dispose_old() -> None:
        # Close pooled aiosqlite connections BEFORE their event loop closes
        # and before the next test swaps the engine — otherwise aiosqlite's
        # worker thread raises "Event loop is closed" at GC time
        # (PytestUnhandledThreadExceptionWarning on CI).
        if db._engine is not None:
            await db._engine.dispose()
        db._engine = None
        db._session_factory = None

    await _dispose_old()

    from app.bootstrap import ensure_schema
    await ensure_schema()
    from app.main import app
    yield app
    await _dispose_old()


@pytest.fixture
async def client(app_env):
    async with make_client(app_env) as c:
        yield c


@pytest.fixture
async def admin_auth(client: AsyncClient) -> dict:
    """Login as the seeded admin; returns Authorization headers."""
    resp = await client.post("/auth/login",
                             json={"username": "admin", "password": "admin"})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}
