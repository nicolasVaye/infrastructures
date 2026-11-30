"""Chantier 3 — one-shot credential delivery (the core of the design).

Acceptance (TO_DO 3.2, tests obligatoires) :
- worker + JWT of job A asking credentials of job B -> 403 + audit ;
- same jti replayed -> refusal + audit ;
- expired jti -> refusal ;
- a worker token (typ="worker") alone is NOT enough for the endpoint ;
plus: tenant mismatch, system:scheduler scope refused, revocation on
cancel (3.4), redelivery window (D3), whole-scope single response.
"""

from __future__ import annotations

from datetime import timedelta

from httpx2 import AsyncClient

from jobs_helpers import (audit_actions, claim_one, create_worker,
                         submit_job, worker_login)

SECRET_VALUE = "delivery-secret-XYZ"


async def _setup(client: AsyncClient, admin_auth: dict, *, job_type: str = "demo.sleep",
                 redelivery_window: int | None = None):
    """Create a worker, a secret linked to the job type, return handles."""
    w = await create_worker(client, admin_auth, name=f"w-{job_type}")
    wauth = await worker_login(client, w["name"], w["api_key"])
    s = await client.post("/job-secrets", json={"name": f"sec-{job_type}",
                                                "secret": SECRET_VALUE},
                          headers=admin_auth)
    assert s.status_code == 201
    link = await client.post("/job-secret-links",
                             json={"job_type": job_type, "secret_id": s.json()["id"]},
                             headers=admin_auth)
    assert link.status_code == 201
    if redelivery_window is not None:
        r = await client.patch(f"/job-types/{job_type}",
                               json={"redelivery_window_seconds": redelivery_window},
                               headers=admin_auth)
        assert r.status_code == 200, r.text
    return w, wauth


async def _claim(client, wauth, job_type="demo.sleep"):
    return await claim_one(client, wauth)


async def test_happy_path_delivers_whole_scope_once(client: AsyncClient, admin_auth: dict):
    w, wauth = await _setup(client, admin_auth)
    await submit_job(client, admin_auth, "demo.sleep", {"seconds": 0.1})
    claim = await _claim(client, wauth)
    job_id = claim["job"]["id"]

    resp = await client.post(
        f"/jobs/{job_id}/credentials",
        headers={**wauth, "X-Job-Token": claim["job_token"]})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["job_id"] == job_id
    assert data["delivery_count"] == 1
    assert len(data["secrets"]) == 1
    assert data["secrets"][0]["name"] == "sec-demo.sleep"
    assert data["secrets"][0]["value"] == SECRET_VALUE

    actions = await audit_actions(client, admin_auth)
    assert "secret_delivered" in actions
    # the audit entry lists the secret ID, never the value
    resp = await client.get("/audit", params={"action": "secret_delivered"},
                            headers=admin_auth)
    assert SECRET_VALUE not in resp.text

    # REPLAY of the same (now consumed) jti -> 403 + audit
    resp = await client.post(
        f"/jobs/{job_id}/credentials",
        headers={**wauth, "X-Job-Token": claim["job_token"]})
    assert resp.status_code == 403
    actions = await audit_actions(client, admin_auth)
    assert "secret_delivery_denied" in actions


async def test_cross_job_token_is_403_and_audited(client: AsyncClient, admin_auth: dict):
    """P2: JWT of job A must not deliver credentials of job B."""
    w, wauth = await _setup(client, admin_auth)
    job_a = await submit_job(client, admin_auth, "demo.sleep", {"seconds": 0.1})
    job_b = await submit_job(client, admin_auth, "demo.sleep", {"seconds": 0.1})
    claims = (await client.post("/jobs/claim", headers=wauth)).json()
    assert len(claims) == 2
    claim_a = next(c for c in claims if c["job"]["id"] == job_a["id"])
    # ask for job B's credentials with job A's token
    resp = await client.post(
        f"/jobs/{job_b['id']}/credentials",
        headers={**wauth, "X-Job-Token": claim_a["job_token"]})
    assert resp.status_code == 403
    actions = await audit_actions(client, admin_auth)
    assert "secret_delivery_denied" in actions


async def test_worker_token_alone_is_not_enough(client: AsyncClient, admin_auth: dict):
    """A typ="worker" token presented as the job token fails the dedicated
    signature check — the endpoint requires the job JWT."""
    w, wauth = await _setup(client, admin_auth)
    job = await submit_job(client, admin_auth)
    claim = await _claim(client, wauth)
    worker_jwt = wauth["Authorization"].split(" ", 1)[1]
    # no X-Job-Token at all -> 401
    resp = await client.post(f"/jobs/{job['id']}/credentials", headers=wauth)
    assert resp.status_code == 401
    # the WORKER token in X-Job-Token -> 401 (wrong key/type)
    resp = await client.post(f"/jobs/{job['id']}/credentials",
                             headers={**wauth, "X-Job-Token": worker_jwt})
    assert resp.status_code == 401
    # a HUMAN token in X-Job-Token -> 401 as well
    human_jwt = admin_auth["Authorization"].split(" ", 1)[1]
    resp = await client.post(f"/jobs/{job['id']}/credentials",
                             headers={**wauth, "X-Job-Token": human_jwt})
    assert resp.status_code == 401
    # sanity: the real job token works
    resp = await client.post(f"/jobs/{job['id']}/credentials",
                             headers={**wauth, "X-Job-Token": claim["job_token"]})
    assert resp.status_code == 200


async def test_tampered_or_expired_job_token_refused(client: AsyncClient, admin_auth: dict):
    from app.core.db import JobTokenRecord, get_session_factory, utcnow
    w, wauth = await _setup(client, admin_auth)
    job = await submit_job(client, admin_auth)
    claim = await _claim(client, wauth)
    # tampered signature
    bad = claim["job_token"][:-2] + "xx"
    resp = await client.post(f"/jobs/{job['id']}/credentials",
                             headers={**wauth, "X-Job-Token": bad})
    assert resp.status_code == 401
    # expired jti
    async with get_session_factory()() as session:
        tok = await session.get(JobTokenRecord, claim["job"]["job_token_jti"])
        tok.expires_at = utcnow() - timedelta(seconds=1)
        await session.commit()
    resp = await client.post(f"/jobs/{job['id']}/credentials",
                             headers={**wauth, "X-Job-Token": claim["job_token"]})
    assert resp.status_code == 403
    actions = await audit_actions(client, admin_auth)
    assert "secret_delivery_denied" in actions


async def test_cancel_revokes_jti(client: AsyncClient, admin_auth: dict):
    """3.4: cancelling a job revokes its jti — replaying the token after is
    refused + audited job_token_revoked."""
    w, wauth = await _setup(client, admin_auth)
    job = await submit_job(client, admin_auth)
    claim = await _claim(client, wauth)
    await client.post(f"/jobs/{job['id']}/cancel", headers=admin_auth)
    resp = await client.post(f"/jobs/{job['id']}/credentials",
                             headers={**wauth, "X-Job-Token": claim["job_token"]})
    assert resp.status_code == 403
    actions = await audit_actions(client, admin_auth)
    assert "job_token_revoked" in actions


async def test_system_scheduler_scope_never_deliverable(client: AsyncClient, admin_auth: dict):
    """The scheduler's own git credential lives in job_secrets under the
    reserved scope system:scheduler — workers must never receive it."""
    w = await create_worker(client, admin_auth, name="w-sys")
    wauth = await worker_login(client, "w-sys", w["api_key"])
    s = await client.post("/job-secrets", json={"name": "scheduler-git", "secret": "tok"},
                          headers=admin_auth)
    await client.post("/job-secret-links",
                      json={"job_type": "system:scheduler", "secret_id": s.json()["id"]},
                      headers=admin_auth)
    job = await submit_job(client, admin_auth, "system:scheduler", {})
    claim = await _claim(client, wauth)
    resp = await client.post(f"/jobs/{job['id']}/credentials",
                             headers={**wauth, "X-Job-Token": claim["job_token"]})
    assert resp.status_code == 403
    assert "tok" not in resp.text


async def test_redelivery_window_allows_second_call_within_window(
        client: AsyncClient, admin_auth: dict):
    """D3: redelivery_window_seconds > 0 lets the same jti re-deliver inside
    the window (counted + audited), one-shot strict otherwise."""
    w, wauth = await _setup(client, admin_auth, redelivery_window=600)
    await submit_job(client, admin_auth, "demo.sleep", {"seconds": 0.1})
    claim = await _claim(client, wauth)
    job_id = claim["job"]["id"]
    h = {**wauth, "X-Job-Token": claim["job_token"]}
    r1 = await client.post(f"/jobs/{job_id}/credentials", headers=h)
    r2 = await client.post(f"/jobs/{job_id}/credentials", headers=h)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r2.json()["delivery_count"] == 2
    # finish the job -> token consumed -> further delivery refused
    await client.post(f"/jobs/{job_id}/result", json={"status": "succeeded"},
                      headers=wauth)
    r3 = await client.post(f"/jobs/{job_id}/credentials", headers=h)
    assert r3.status_code == 403


async def test_tenant_mismatch_refused(client: AsyncClient, admin_auth: dict):
    """D6: a job token whose tenant_id differs from the job's is refused."""
    from app.core.db import JobRecord, get_session_factory
    w, wauth = await _setup(client, admin_auth)
    job = await submit_job(client, admin_auth)
    claim = await _claim(client, wauth)
    async with get_session_factory()() as session:
        rec = await session.get(JobRecord, job["id"])
        rec.tenant_id = 7  # the job now belongs to tenant 7, token says None
        await session.commit()
    resp = await client.post(f"/jobs/{job['id']}/credentials",
                             headers={**wauth, "X-Job-Token": claim["job_token"]})
    assert resp.status_code == 403


async def test_credentials_from_ip_outside_cidr_refused(app_env):
    """The CIDR allowlist is re-checked on the sensitive call, not only at
    login."""
    from jobs_helpers import make_client
    async with make_client(app_env) as c:
        auth = await _admin_local(c)
        w = await create_worker(c, auth, name="w-cidr2", cidrs=["127.0.0.0/8"])
        await client_post_secret_link(c, auth)
        job = await submit_job(c, auth)
        wauth = await worker_login(c, "w-cidr2", w["api_key"])
        claim = await claim_one(c, wauth)
    async with make_client(app_env, ip="203.0.113.9") as c2:
        # login from outside is already refused; forge: login inside then
        # call credentials from outside is impossible with one token per
        # connection — emulate by calling with the worker token from the
        # outside client (token itself is valid, IP is not).
        resp = await c2.post(f"/jobs/{job['id']}/credentials",
                             headers={**wauth, "X-Job-Token": claim["job_token"]})
        assert resp.status_code in (401, 403)  # worker auth itself checks CIDR


async def _admin_local(c):
    resp = await c.post("/auth/login", json={"username": "admin", "password": "admin"})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def client_post_secret_link(c, auth):
    s = await c.post("/job-secrets", json={"name": "sec-cidr", "secret": "v"},
                     headers=auth)
    await c.post("/job-secret-links",
                 json={"job_type": "demo.sleep", "secret_id": s.json()["id"]},
                 headers=auth)
