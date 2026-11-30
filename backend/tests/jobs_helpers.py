"""Plain async helpers for the jobs-scheduling test-suite.

Fixtures (app_env, client, admin_auth, anyio_backend) live in conftest.py;
these are callables the tests invoke explicitly, so they are imported from
here by name (importing fixtures and reusing their names as test parameters
trips ruff F811).
"""

from __future__ import annotations

from httpx2 import ASGITransport, AsyncClient


def make_client(app, ip: str = "127.0.0.1") -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, client=(ip, 50000)),
        base_url="http://test",
    )


async def create_worker(client: AsyncClient, admin_auth: dict, *,
                        name: str = "w1",
                        cidrs: list[str] | None = None) -> dict:
    """Create a worker through the admin API; returns the response incl. the
    one-time api_key."""
    resp = await client.post(
        "/workers",
        json={"name": name, "cidr_allowlist": cidrs or ["127.0.0.0/8"]},
        headers=admin_auth)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def worker_login(client: AsyncClient, name: str, api_key: str) -> dict:
    resp = await client.post("/auth/worker-login",
                             json={"name": name, "api_key": api_key})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    return {"Authorization": f"Bearer {data['access_token']}"}


async def submit_job(client: AsyncClient, admin_auth: dict, job_type: str = "demo.sleep",
                     params: dict | None = None) -> dict:
    resp = await client.post("/jobs", json={"job_type": job_type,
                                            "params": params or {"seconds": 0.1}},
                             headers=admin_auth)
    assert resp.status_code == 202, resp.text
    return resp.json()


async def claim_one(client: AsyncClient, worker_auth: dict) -> dict:
    """Claim a batch; returns the first claim (job + job_token + source)."""
    resp = await client.post("/jobs/claim", headers=worker_auth)
    assert resp.status_code == 200, resp.text
    claims = resp.json()
    assert claims, "no job claimed"
    return claims[0]


async def audit_actions(client: AsyncClient, admin_auth: dict) -> list[str]:
    resp = await client.get("/audit", params={"limit": 1000}, headers=admin_auth)
    assert resp.status_code == 200
    return [r["action"] for r in resp.json()]
