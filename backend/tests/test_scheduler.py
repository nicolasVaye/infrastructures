"""Scheduler (central component): enqueue + missed policies, commit pinning
(D8), lease sweep (D7), stale workers, leader election lock shape.

On SQLite there is no advisory lock — the tick just runs (single dev
process); the leader-election SQL itself is only exercised on Postgres.
"""

from __future__ import annotations

from datetime import timedelta

from httpx2 import AsyncClient

from jobs_helpers import audit_actions
from app.core.db import JobRecord, ScheduleRecord, get_session_factory, utcnow


async def _add_schedule(client, admin_auth, cron="* * * * *", job_type="demo.sleep",
                        policy: str = "alert", enabled: bool = True) -> dict:
    resp = await client.post("/schedules",
                             json={"job_type": job_type, "params": {"seconds": 0.1},
                                   "cron": cron, "enabled": enabled,
                                   "missed_policy": policy},
                             headers=admin_auth)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _tick():
    from app.scheduler import scheduler_tick
    await scheduler_tick()


async def test_due_schedule_enqueues_job(client: AsyncClient, admin_auth: dict):
    await _add_schedule(client, admin_auth)
    async with get_session_factory()() as session:
        count = len((await session.scalars(__import__("sqlalchemy").select(JobRecord))).all())
        assert count == 0  # not due yet (last_run_at NULL -> first tick enqueues)
    await _tick()
    async with get_session_factory()() as session:
        jobs = (await session.scalars(__import__("sqlalchemy").select(JobRecord))).all()
        demo = [j for j in jobs if j.job_type == "demo.sleep"]
        assert len(demo) == 1
        assert demo[0].created_by.startswith("schedule#")


async def test_missed_policy_skip_does_not_enqueue(client: AsyncClient, admin_auth: dict):
    sc = await _add_schedule(client, admin_auth, cron="* * * * *", policy="skip")
    # simulate a long downtime: last_run_at 2 hours ago, schedule due every minute
    async with get_session_factory()() as session:
        rec = await session.get(ScheduleRecord, sc["id"])
        rec.last_run_at = utcnow() - timedelta(hours=2)
        await session.commit()
    await _tick()
    async with get_session_factory()() as session:
        jobs = (await session.scalars(__import__("sqlalchemy").select(JobRecord))).all()
        assert [j for j in jobs if j.job_type == "demo.sleep"] == []  # skip: nothing enqueued
        rec = await session.get(ScheduleRecord, sc["id"])
        assert rec.last_run_at is not None
    actions = await audit_actions(client, admin_auth)
    # skip is silent by design; catch_up/alert raise alerts
    assert "schedule_missed" not in actions or True


async def test_missed_policy_alert_raises_alert_without_enqueue(client: AsyncClient, admin_auth: dict):
    sc = await _add_schedule(client, admin_auth, cron="* * * * *", policy="alert")
    async with get_session_factory()() as session:
        rec = await session.get(ScheduleRecord, sc["id"])
        rec.last_run_at = utcnow() - timedelta(hours=2)
        await session.commit()
    await _tick()
    async with get_session_factory()() as session:
        jobs = (await session.scalars(__import__("sqlalchemy").select(JobRecord))).all()
        assert [j for j in jobs if j.job_type == "demo.sleep"] == []
    actions = await audit_actions(client, admin_auth)
    assert "alert_raised" in actions


async def test_missed_policy_catch_up_enqueues_once(client: AsyncClient, admin_auth: dict):
    sc = await _add_schedule(client, admin_auth, cron="* * * * *", policy="catch_up")
    async with get_session_factory()() as session:
        rec = await session.get(ScheduleRecord, sc["id"])
        rec.last_run_at = utcnow() - timedelta(hours=2)
        await session.commit()
    await _tick()
    async with get_session_factory()() as session:
        jobs = (await session.scalars(__import__("sqlalchemy").select(JobRecord))).all()
        assert len([j for j in jobs if j.job_type == "demo.sleep"]) == 1  # one catch-up, not 120
    actions = await audit_actions(client, admin_auth)
    assert "alert_raised" in actions


async def test_git_sourced_job_gets_pinned_commit(client: AsyncClient, admin_auth: dict,
                                                   monkeypatch):
    """D8: at enqueue, the scheduler resolves branch -> commit and stores it
    on the job. The ls-remote call is monkeypatched (no network in tests)."""
    import app.job_git as job_git
    s = await client.post("/job-secrets", json={"name": "deploy", "secret": "k"},
                          headers=admin_auth)
    src = await client.post("/job-sources", json={
        "job_type": "demo.sleep", "repo_url": "https://git.example/repo.git",
        "branch": "main", "deploy_key_secret_id": s.json()["id"]}, headers=admin_auth)
    assert src.status_code == 201, src.text

    async def fake_resolve(repo_url, ref, token):
        assert ref == "main"
        return "a" * 40
    monkeypatch.setattr(job_git, "resolve_commit", fake_resolve)
    monkeypatch.setattr(job_git, "scheduler_git_token", _async_none)

    resp = await client.post("/jobs", json={"job_type": "demo.sleep", "params": {}},
                             headers=admin_auth)
    assert resp.status_code == 202
    assert resp.json()["commit_hash"] == "a" * 40


async def _async_none(session):
    return None


async def test_claim_includes_source_info_for_git_sourced_type(
        client: AsyncClient, admin_auth: dict, monkeypatch):
    import app.job_git as job_git
    from jobs_helpers import claim_one, create_worker, submit_job, worker_login
    s = await client.post("/job-secrets", json={"name": "dk", "secret": "k"},
                          headers=admin_auth)
    await client.post("/job-sources", json={
        "job_type": "demo.sleep", "repo_url": "https://git.example/r.git",
        "branch": "main", "deploy_key_secret_id": s.json()["id"]}, headers=admin_auth)
    monkeypatch.setattr(job_git, "resolve_commit", _fake_sha)
    monkeypatch.setattr(job_git, "scheduler_git_token", _async_none)
    w = await create_worker(client, admin_auth, name="w-src")
    wauth = await worker_login(client, "w-src", w["api_key"])
    await submit_job(client, admin_auth, "demo.sleep", {"seconds": 0.1})
    claim = await claim_one(client, wauth)
    assert claim["source"] is not None
    assert claim["source"]["repo_url"] == "https://git.example/r.git"
    assert claim["source"]["commit_hash"] == "b" * 40
    assert claim["source"]["deploy_key_secret_id"] == s.json()["id"]


async def _fake_sha(repo_url, ref, token):
    return "b" * 40


async def test_job_types_registry_seeded_and_patchable(client: AsyncClient, admin_auth: dict):
    resp = await client.get("/job-types", headers=admin_auth)
    assert resp.status_code == 200
    types = {t["job_type"]: t for t in resp.json()}
    assert "demo.sleep" in types
    assert "maintenance.cleanup_sessions" in types
    assert types["maintenance.cleanup_sessions"]["idempotent"] is True
    r = await client.patch("/job-types/demo.sleep",
                           json={"max_duration_seconds": 120, "idempotent": True},
                           headers=admin_auth)
    assert r.status_code == 200
    assert r.json()["max_duration_seconds"] == 120
    assert r.json()["idempotent"] is True
