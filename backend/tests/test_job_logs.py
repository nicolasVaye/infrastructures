"""Chantier 8 — job logs: capture cap, scrub before persistence, audit
log_redacted, restricted read, retention purge.

The worker scrubs before sending AND the backend re-scrubs on write
(defense in depth): these tests attack the BACKEND endpoint with raw
secret-laden payloads, as a compromised worker would.
"""

from __future__ import annotations

from httpx2 import AsyncClient

from jobs_helpers import (claim_one, create_worker, submit_job,
                         worker_login)

SECRET = "Sup3rSecret-Log-Test-77"


async def _claimed_job_with_secret(client: AsyncClient, admin_auth: dict):
    w = await create_worker(client, admin_auth, name="w-log")
    wauth = await worker_login(client, "w-log", w["api_key"])
    s = await client.post("/job-secrets", json={"name": "db-password", "secret": SECRET},
                          headers=admin_auth)
    await client.post("/job-secret-links",
                      json={"job_type": "demo.sleep", "secret_id": s.json()["id"]},
                      headers=admin_auth)
    job = await submit_job(client, admin_auth, "demo.sleep", {"seconds": 0.1})
    claim = await claim_one(client, wauth)
    return w, wauth, job, claim


async def test_result_log_scrubbed_before_persistence(client: AsyncClient, admin_auth: dict):
    """A job whose output contains the secret must NOT persist it (8.2)."""
    w, wauth, job, claim = await _claimed_job_with_secret(client, admin_auth)
    raw_log = (f"starting\nconnecting with password={SECRET}\n"
               f"db password: {SECRET}\nBearer abcdefghijklmnopqrstuvwxyz\n"
               f"see https://user:{SECRET}@db.internal/x\n"
               f"-----BEGIN PRIVATE KEY-----\n{SECRET}\n-----END PRIVATE KEY-----\n"
               f"api_key={SECRET}\n"
               f"token=not-a-known-secret-123456\n"  # generic-only pattern
               f"done\n")
    resp = await client.post(
        f"/jobs/{job['id']}/result",
        json={"status": "failed",
              "error": f"RuntimeError: auth failed for {SECRET}",
              "result": {"leak": SECRET},
              "log": raw_log, "log_truncated": False},
        headers=wauth)
    assert resp.status_code == 200, resp.text
    body = resp.text
    assert SECRET not in body  # not in result, not in error

    # the stored log is scrubbed (exact + generic patterns)
    log = await client.get(f"/jobs/{job['id']}/log", headers=admin_auth)
    assert log.status_code == 200
    stored = log.json()["log"]
    assert SECRET not in stored
    # line 1 (exact values): the marker wins over the generic patterns
    assert "password=[REDACTED:db-password]" in stored
    assert "db password: [REDACTED:db-password]" in stored
    assert "https://user:[REDACTED:db-password]@db.internal/x" in stored
    assert "api_key=[REDACTED:db-password]" in stored
    # line 2 (generic patterns, values unknown to the scrubber)
    assert "Bearer ***" in stored
    assert "token=***" in stored
    assert "PRIVATE KEY----- ***" in stored
    # audit log_redacted recorded (secret concerned, never the value)
    resp = await client.get("/audit", params={"action": "log_redacted"},
                            headers=admin_auth)
    assert resp.status_code == 200
    rows = resp.json()
    assert rows, "log_redacted audit expected"
    assert SECRET not in resp.text


async def test_log_truncation_marker(client: AsyncClient, admin_auth: dict, monkeypatch):
    """8.1: output beyond the cap is truncated WITH an explicit marker, and
    the job is not failed for that alone."""
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "job_log_max_bytes", 1024)
    w, wauth, job, claim = await _claimed_job_with_secret(client, admin_auth)
    big = "x" * 5000
    resp = await client.post(
        f"/jobs/{job['id']}/result",
        json={"status": "succeeded", "result": {"ok": True},
              "log": big, "log_truncated": True},
        headers=wauth)
    assert resp.status_code == 200
    log = await client.get(f"/jobs/{job['id']}/log", headers=admin_auth)
    data = log.json()
    assert data["truncated"] is True
    assert "TRUNCATED" in data["log"]
    assert len(data["log"]) < 5000


async def test_full_log_requires_admin(client: AsyncClient, admin_auth: dict):
    """8.3: the full log is admin-only — a regular user gets 403."""
    w, wauth, job, claim = await _claimed_job_with_secret(client, admin_auth)
    await client.post(f"/jobs/{job['id']}/result",
                      json={"status": "succeeded", "log": "hello"}, headers=wauth)
    reg = await client.post("/users", json={"username": "eve", "password": "Eve-Passw0rd!x",
                                            "role": "user"}, headers=admin_auth)
    assert reg.status_code == 201
    login = await client.post("/auth/login", json={"username": "eve", "password": "Eve-Passw0rd!x"})
    eve = {"Authorization": f"Bearer {login.json()['access_token']}"}
    resp = await client.get(f"/jobs/{job['id']}/log", headers=eve)
    assert resp.status_code == 403
    # admin reads it fine
    resp = await client.get(f"/jobs/{job['id']}/log", headers=admin_auth)
    assert resp.status_code == 200
    assert resp.json()["log"] == "hello"


async def test_retention_purge_via_maintenance_endpoint(client: AsyncClient, admin_auth: dict):
    """8.3: logs older than the retention are purged by the maintenance job
    (worker calls POST /system/cleanup-sessions)."""
    from datetime import timedelta
    from app.core.db import JobLogRecord, get_session_factory, utcnow
    w, wauth, job, claim = await _claimed_job_with_secret(client, admin_auth)
    await client.post(f"/jobs/{job['id']}/result",
                      json={"status": "succeeded", "log": "old log"}, headers=wauth)
    async with get_session_factory()() as session:
        rec = (await session.scalars(
            __import__("sqlalchemy").select(JobLogRecord))).first()
        rec.created_at = utcnow() - timedelta(days=90)
        await session.commit()
    resp = await client.post("/system/cleanup-sessions", headers=wauth)
    assert resp.status_code == 200
    assert resp.json()["job_logs_purged"] == 1
    async with get_session_factory()() as session:
        remaining = (await session.scalars(
            __import__("sqlalchemy").select(JobLogRecord))).all()
        assert remaining == []
    # a human cannot call the maintenance endpoint
    resp = await client.post("/system/cleanup-sessions", headers=admin_auth)
    assert resp.status_code == 401
