"""Worker package tests (D10): the worker is a pure API client — everything
is exercised against an httpx2 MockTransport that mimics the central.

Covered: login/claim/result flow, the one-shot credentials wrapper, the
scrubber, the git path (fetch pinned commit, lockfile policy, confined run,
post-dispatch push changes nothing, mismatch aborts), timeout kill.
"""

from __future__ import annotations

import os
import subprocess
import time

import httpx2
import jwt
import pytest

# Worker config is read from the environment at import time.
os.environ.setdefault("BACKEND_URL", "http://test")
os.environ.setdefault("WORKER_NAME", "test-worker")
os.environ.setdefault("WORKER_API_KEY", "test-key")
os.environ.setdefault("WORKER_LOG_MAX_BYTES", str(1024 * 1024))

from app import worker as W  # noqa: E402
from shared.job_runtime import job_credentials, scrub_text  # noqa: E402


def _job_token(job_id: int = 1, exp_in: float = 900) -> str:
    return jwt.encode({"typ": "job", "job_id": job_id, "worker_id": 1,
                       "exp": int(time.time() + exp_in)}, "unused",
                      algorithm="HS256")


def _claim(job_id: int = 1, job_type: str = "demo.sleep",
           params: dict | None = None, source: dict | None = None,
           exp_in: float = 900) -> dict:
    return {"job": {"id": job_id, "job_type": job_type,
                    "params": params or {"seconds": 0.05},
                    "status": "running", "priority": 5},
            "job_token": _job_token(job_id, exp_in),
            "source": source}


class FakeCentral:
    """Minimal in-memory central: login, claim, credentials, result."""

    def __init__(self, *, secrets: dict | None = None, claims: list | None = None):
        self.secrets = secrets or {}
        self.claims = claims if claims is not None else [_claim()]
        self.results: list[dict] = []
        self.credentials_calls: list[dict] = []

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/auth/worker-login":
            return httpx2.Response(200, json={"access_token": "worker-jwt",
                                              "expires_in": 900, "worker_id": 1})
        if path == "/workers/heartbeat":
            return httpx2.Response(200, json={"cancel_requested": []})
        if path == "/jobs/claim":
            claims, self.claims = self.claims, []
            return httpx2.Response(200, json=claims)
        if path.endswith("/credentials"):
            self.credentials_calls.append(dict(request.headers))
            return httpx2.Response(200, json={
                "job_id": 1,
                "secrets": [{"id": i + 1, "name": n, "value": v}
                            for i, (n, v) in enumerate(self.secrets.items())],
                "delivery_count": 1})
        if path.endswith("/result"):
            self.results.append(request.read().decode())
            return httpx2.Response(200, json={"id": 1, "status": "succeeded"})
        return httpx2.Response(404, json={"detail": path})


def _client(central: FakeCentral) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(base_url="http://test",
                             transport=httpx2.MockTransport(central.handler))


# -- scrubber + credentials wrapper -------------------------------------------

def test_scrub_exact_and_generic():
    out, matched = scrub_text("pw=hunter2 token=abc123", {"db": "hunter2"})
    assert "hunter2" not in out
    assert "[REDACTED:db]" in out
    assert matched == ["db"]
    assert "token=***" in out


async def test_job_credentials_ctx_fetches_once_and_hides_values():
    central = FakeCentral(secrets={"deploy_key": "ssh-private", "pw": "hunter2"})
    async with _client(central) as http:
        async with job_credentials(http, job_id=1, job_token=_job_token(1),
                                   worker_token="worker-jwt") as creds:
            assert creds.get("pw") == "hunter2"
            assert creds.get_by_id(2) == "hunter2"
            assert "hunter2" not in repr(creds)
            assert "hunter2" not in str(creds)
            assert "ssh-private" in creds.as_env()["JOB_SECRET_DEPLOY_KEY"]
            out, _ = creds.scrub("leak hunter2 here")
            assert "hunter2" not in out
        assert len(creds) == 0  # cleared on exit
    assert len(central.credentials_calls) == 1


# -- in-process handler flow -----------------------------------------------------

async def test_run_job_demo_sleep_posts_scrubbed_result():
    central = FakeCentral()
    async with _client(central) as http:
        await W.run_job(http, _claim(), "worker-jwt")
    import json
    assert central.results, "result must be posted"
    body = json.loads(central.results[0])
    assert body["status"] == "succeeded"
    assert body["result"]["slept"] == pytest.approx(0.05, abs=0.05)


async def test_run_job_unknown_handler_fails():
    central = FakeCentral()
    async with _client(central) as http:
        await W.run_job(http, _claim(job_type="nope.handler"), "worker-jwt")
    import json
    body = json.loads(central.results[0])
    assert body["status"] == "failed"
    assert "No handler registered" in body["error"]


async def test_run_job_cancelled():
    central = FakeCentral()
    W._cancelled_ids.add(1)
    try:
        async with _client(central) as http:
            await W.run_job(http, _claim(), "worker-jwt")
    finally:
        W._cancelled_ids.discard(1)
    import json
    body = json.loads(central.results[0])
    assert body["status"] == "cancelled"


# -- git path (chantier 4) --------------------------------------------------------

def _make_repo(tmp_path, run_sh: str, requirements: str | None = "# pinned\n") -> str:
    """Create a local git repo; returns (repo_url, head_sha)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (repo / "run.sh").write_text(run_sh)
    if requirements is not None:
        (repo / "requirements.txt").write_text(requirements)
    git("add", "-A")
    git("commit", "-qm", "v1")
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True,
                         capture_output=True, text=True).stdout.strip()
    return f"file://{repo}", sha


def _source(repo_url: str, sha: str) -> dict:
    return {"repo_url": repo_url, "branch": "main", "commit_hash": sha,
            "deploy_key_secret_id": 1, "entrypoint": "run.sh",
            "lockfile": "requirements.txt"}


@pytest.fixture(autouse=True)
def _no_venv(monkeypatch):
    """Skip the real venv/pip install (no network in tests) — the lockfile
    CHECK still runs; run.sh executes via bash."""
    async def _noop(workdir, lockfile):
        return None
    monkeypatch.setattr(W, "_install_deps", _noop)


async def test_git_job_runs_pinned_commit_and_scrubs_output(tmp_path, monkeypatch):
    secret = "git-secret-PIN-1"
    repo_url, sha = _make_repo(tmp_path, '#!/bin/bash\necho "v1 out"\necho "pw is $JOB_SECRET_DB_PW"\n')
    central = FakeCentral(secrets={"db_pw": secret},
                          claims=[_claim(source=_source(repo_url, sha))])
    # a push AFTER dispatch must not change what runs
    (tmp_path / "repo" / "run.sh").write_text('#!/bin/bash\necho "v2 PUSHED"\n')
    subprocess.run(["git", "add", "-A"], cwd=tmp_path / "repo", check=True)
    subprocess.run(["git", "commit", "-qm", "v2"], cwd=tmp_path / "repo", check=True,
                   stdout=subprocess.DEVNULL)

    async with _client(central) as http:
        await W.run_job(http, central.claims[0] if central.claims else _claim(source=_source(repo_url, sha)), "worker-jwt")
    import json
    body = json.loads(central.results[0])
    assert body["status"] == "succeeded", body
    assert "v1 out" in body["log"]
    assert "v2 PUSHED" not in body["log"]          # pinned commit ran, not the branch head
    assert secret not in body["log"]                # scrubbed
    assert "[REDACTED:db_pw]" in body["log"]
    # the deploy key was requested exactly once
    assert len(central.credentials_calls) == 1


async def test_git_job_source_mismatch_aborts(tmp_path):
    repo_url, sha = _make_repo(tmp_path, '#!/bin/bash\necho hi\n')
    central = FakeCentral(secrets={"db_pw": "x"},
                          claims=[_claim(source=_source(repo_url, "f" * 40))])
    async with _client(central) as http:
        claim = _claim(source=_source(repo_url, "f" * 40))
        await W.run_job(http, claim, "worker-jwt")
    import json
    body = json.loads(central.results[0])
    assert body["status"] == "failed"
    assert "source_mismatch" in body["error"]


async def test_git_job_requires_lockfile(tmp_path):
    repo_url, sha = _make_repo(tmp_path, '#!/bin/bash\necho hi\n', requirements=None)
    central = FakeCentral(secrets={"db_pw": "x"})
    async with _client(central) as http:
        await W.run_job(http, _claim(source=_source(repo_url, sha)), "worker-jwt")
    import json
    body = json.loads(central.results[0])
    assert body["status"] == "failed"
    assert "no lockfile" in body["error"]


async def test_git_job_refuses_unpinned_lockfile(tmp_path):
    repo_url, sha = _make_repo(tmp_path, '#!/bin/bash\necho hi\n',
                               requirements="requests>=2\n")
    central = FakeCentral(secrets={"db_pw": "x"})
    async with _client(central) as http:
        await W.run_job(http, _claim(source=_source(repo_url, sha)), "worker-jwt")
    import json
    body = json.loads(central.results[0])
    assert body["status"] == "failed"
    assert "not pinned" in body["error"]


async def test_git_job_wall_clock_timeout_kills_process(tmp_path):
    repo_url, sha = _make_repo(tmp_path, '#!/bin/bash\nsleep 30\necho done\n')
    central = FakeCentral(secrets={"db_pw": "x"})
    async with _client(central) as http:
        claim = _claim(source=_source(repo_url, sha), exp_in=2.0)  # 2s wall clock
        await W.run_job(http, claim, "worker-jwt")
    import json
    body = json.loads(central.results[0])
    assert body["status"] == "failed"
    assert "KILLED" in body["log"] or body["result"]["exit_code"] == -9


async def test_log_cap_truncates_with_marker(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "LOG_MAX_BYTES", 256)
    repo_url, sha = _make_repo(tmp_path, '#!/bin/bash\nhead -c 5000 /dev/zero | tr "\\0" "x"\n')
    central = FakeCentral(secrets={"db_pw": "x"})
    async with _client(central) as http:
        await W.run_job(http, _claim(source=_source(repo_url, sha)), "worker-jwt")
    import json
    body = json.loads(central.results[0])
    assert body["log_truncated"] is True
    assert "TRUNCATED" in body["log"]
    assert len(body["log"]) < 5000
