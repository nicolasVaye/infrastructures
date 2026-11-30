"""Chantier 1 — worker identity, auth, heartbeat, claim/result over the API.

The worker holds NO database credential (D5): claiming is an endpoint
(POST /jobs/claim, SKIP LOCKED backend-side), the result goes to
POST /jobs/{id}/result, the heartbeat to POST /workers/heartbeat.
"""

from __future__ import annotations

from datetime import timedelta

from httpx2 import AsyncClient

from jobs_helpers import (audit_actions, claim_one, create_worker,
                         make_client, submit_job, worker_login)


async def test_create_worker_returns_api_key_once_and_never_exposes_it(
        client: AsyncClient, admin_auth: dict):
    created = await create_worker(client, admin_auth, name="w-once")
    api_key = created["api_key"]
    assert api_key and len(api_key) >= 32

    # GET /workers never contains the key nor its hash
    resp = await client.get("/workers", headers=admin_auth)
    assert resp.status_code == 200
    body = resp.text
    assert api_key not in body
    assert "api_key_hash" not in body

    # duplicate name -> 409
    resp = await client.post("/workers", json={"name": "w-once"}, headers=admin_auth)
    assert resp.status_code == 409


async def _admin(c: AsyncClient) -> dict:
    resp = await c.post("/auth/login", json={"username": "admin", "password": "admin"})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_worker_login_ok_from_allowed_cidr_and_refused_outside(app_env):
    async with make_client(app_env) as c:
        auth = await _admin(c)
        created = await create_worker(c, auth, name="w-cidr", cidrs=["127.0.0.0/8"])
        # allowed IP
        ok = await c.post("/auth/worker-login",
                          json={"name": "w-cidr", "api_key": created["api_key"]})
        assert ok.status_code == 200, ok.text
        assert ok.json()["worker_id"] == created["id"]
        # wrong key from the allowed IP -> 401
        wrong = await c.post("/auth/worker-login",
                             json={"name": "w-cidr", "api_key": "wrong"})
        assert wrong.status_code == 401
    # outside IP (TEST-NET-3, not in the allowlist) -> 403 + audit
    async with make_client(app_env, ip="203.0.113.9") as c2:
        bad = await c2.post("/auth/worker-login",
                            json={"name": "w-cidr", "api_key": created["api_key"]})
        assert bad.status_code == 403
        async with make_client(app_env) as c3:
            actions = await audit_actions(c3, await _admin(c3))
            assert "worker_login_failed" in actions


async def test_worker_login_rate_limited_after_repeated_failures(
        client: AsyncClient, admin_auth: dict):
    created = await create_worker(client, admin_auth, name="w-rl")
    for _ in range(10):
        resp = await client.post("/auth/worker-login",
                                 json={"name": "w-rl", "api_key": "nope"})
        assert resp.status_code == 401
    resp = await client.post("/auth/worker-login",
                             json={"name": "w-rl", "api_key": created["api_key"]})
    assert resp.status_code == 429
    actions = await audit_actions(client, admin_auth)
    assert "worker_login_failed" in actions


async def test_worker_jwt_accepted_and_human_token_rejected_on_worker_endpoints(
        client: AsyncClient, admin_auth: dict):
    created = await create_worker(client, admin_auth, name="w-jwt")
    wauth = await worker_login(client, "w-jwt", created["api_key"])
    # claim with the worker JWT works (empty queue -> 200 [])
    resp = await client.post("/jobs/claim", headers=wauth)
    assert resp.status_code == 200
    assert resp.json() == []
    # a HUMAN token is refused on the same endpoint (typ mismatch)
    resp = await client.post("/jobs/claim", headers=admin_auth)
    assert resp.status_code == 401


async def test_claim_executes_demo_job_end_to_end_over_api(
        client: AsyncClient, admin_auth: dict):
    """Full D5 flow: submit -> claim (job JWT attached) -> result -> succeeded."""
    created = await create_worker(client, admin_auth, name="w-e2e")
    wauth = await worker_login(client, "w-e2e", created["api_key"])

    job = await submit_job(client, admin_auth, "demo.sleep", {"seconds": 0.1})
    claim = await claim_one(client, wauth)
    assert claim["job"]["id"] == job["id"]
    assert claim["job"]["status"] == "running"
    assert claim["job"]["worker_id"] == created["id"]
    assert claim["job"]["lease_expires_at"] is not None
    assert claim["job_token"].count(".") == 2  # a JWT

    # the worker reports the result
    resp = await client.post(f"/jobs/{job['id']}/result",
                             json={"status": "succeeded", "result": {"slept": 0.1}},
                             headers=wauth)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "succeeded"

    got = await client.get(f"/jobs/{job['id']}", headers=admin_auth)
    assert got.json()["status"] == "succeeded"
    assert got.json()["result"] == {"slept": 0.1}
    actions = await audit_actions(client, admin_auth)
    assert "job_claimed" in actions


async def test_result_from_another_worker_is_403(client: AsyncClient, admin_auth: dict):
    w1 = await create_worker(client, admin_auth, name="w-a")
    w2 = await create_worker(client, admin_auth, name="w-b")
    auth_a = await worker_login(client, "w-a", w1["api_key"])
    auth_b = await worker_login(client, "w-b", w2["api_key"])
    await submit_job(client, admin_auth)
    claim = await claim_one(client, auth_a)
    resp = await client.post(f"/jobs/{claim['job']['id']}/result",
                             json={"status": "succeeded"}, headers=auth_b)
    assert resp.status_code == 403


async def test_heartbeat_refreshes_lease_and_pulls_cancel(
        client: AsyncClient, admin_auth: dict):
    from app.core.db import JobRecord, get_session_factory
    w = await create_worker(client, admin_auth, name="w-hb")
    wauth = await worker_login(client, "w-hb", w["api_key"])
    job = await submit_job(client, admin_auth)
    await claim_one(client, wauth)

    async with get_session_factory()() as session:
        rec = await session.get(JobRecord, job["id"])
        first_lease = rec.lease_expires_at
        rec.lease_expires_at = rec.lease_expires_at - timedelta(minutes=10)  # simulate age
        await session.commit()

    resp = await client.post("/workers/heartbeat", headers=wauth)
    assert resp.status_code == 200
    assert resp.json()["cancel_requested"] == []

    # cancel the running job -> next heartbeat reports it (pull, P5)
    await client.post(f"/jobs/{job['id']}/cancel", headers=admin_auth)
    resp = await client.post("/workers/heartbeat", headers=wauth)
    assert job["id"] in resp.json()["cancel_requested"]

    async with get_session_factory()() as session:
        rec = await session.get(JobRecord, job["id"])
        assert rec.lease_expires_at > first_lease - timedelta(minutes=10)


async def test_lease_expiry_fails_job_without_requeue(
        app_env, client: AsyncClient, admin_auth: dict):
    """D7: a RUNNING job whose worker stops heartbeating fails with
    lease_expired after the bail — and is NOT re-queued (D1)."""
    from app.core.db import JobRecord, get_session_factory, utcnow
    w = await create_worker(client, admin_auth, name="w-lease")
    wauth = await worker_login(client, "w-lease", w["api_key"])
    job = await submit_job(client, admin_auth)
    await claim_one(client, wauth)

    # age the lease into the past
    async with get_session_factory()() as session:
        rec = await session.get(JobRecord, job["id"])
        rec.lease_expires_at = utcnow() - timedelta(seconds=1)
        await session.commit()

    from app.scheduler import _sweep_expired_leases
    async with get_session_factory()() as session:
        n = await _sweep_expired_leases(session)
        await session.commit()
    assert n == 1

    async with get_session_factory()() as session:
        rec = await session.get(JobRecord, job["id"])
        assert rec.status == "failed"
        assert "lease_expired" in rec.error
    # not re-queued: still failed, not queued
    actions = await audit_actions(client, admin_auth)
    assert "job_lease_expired" in actions
    # and the job token was revoked
    from app.core.db import JobTokenRecord
    async with get_session_factory()() as session:
        tok = await session.get(JobTokenRecord, rec.job_token_jti)
        assert tok.status == "revoked"


async def test_revoke_worker_revokes_its_job_tokens(
        client: AsyncClient, admin_auth: dict):
    from app.core.db import JobTokenRecord, get_session_factory
    w = await create_worker(client, admin_auth, name="w-kick")
    wauth = await worker_login(client, "w-kick", w["api_key"])
    await submit_job(client, admin_auth)
    claim = await claim_one(client, wauth)

    resp = await client.post(f"/workers/{w['id']}/revoke", headers=admin_auth)
    assert resp.status_code == 200
    # the worker JWT is now refused (worker disabled)
    resp = await client.post("/jobs/claim", headers=wauth)
    assert resp.status_code == 401
    # and its job token is revoked
    async with get_session_factory()() as session:
        tok = await session.get(JobTokenRecord, claim["job"]["job_token_jti"])
        assert tok.status == "revoked"
    actions = await audit_actions(client, admin_auth)
    assert "worker_revoked" in actions
    assert "job_token_revoked" in actions


async def test_stale_worker_detected_by_scheduler_sweep(
        client: AsyncClient, admin_auth: dict):
    from app.core.db import WorkerRecord, get_session_factory, utcnow
    w = await create_worker(client, admin_auth, name="w-stale")
    wauth = await worker_login(client, "w-stale", w["api_key"])
    await client.post("/workers/heartbeat", headers=wauth)
    # age last_seen beyond the stale threshold
    async with get_session_factory()() as session:
        rec = await session.get(WorkerRecord, w["id"])
        rec.last_seen_at = utcnow() - timedelta(seconds=3600)
        await session.commit()
    from app.scheduler import _sweep_stale_workers
    async with get_session_factory()() as session:
        n = await _sweep_stale_workers(session)
        await session.commit()
    assert n == 1
    actions = await audit_actions(client, admin_auth)
    assert "worker_heartbeat_stale" in actions
    # health endpoint reports it disconnected
    resp = await client.get("/workers/health", headers=admin_auth)
    entry = [x for x in resp.json()["workers"] if x["id"] == w["id"]][0]
    assert entry["connected"] is False
