"""Execution worker — a PURE API CLIENT of the central (D5/D10).

``python -m app.worker`` — depends only on ``shared`` (+httpx2/pyjwt): NO
database driver, NO backend import. A compromised worker can never reach
Postgres; everything goes through the authenticated API:

    POST /auth/worker-login        (name + api_key, CIDR-checked)
    POST /workers/heartbeat        (every ~30 s: refreshes the job leases,
                                    pulls cooperative-cancel flags — P5)
    POST /jobs/claim               (one batch; each job comes with a signed
                                    job JWT, typ="job", memory-only)
    POST /jobs/{id}/credentials    (ONE-SHOT delivery of the job's secrets
                                    scope, with the job JWT — chantier 3)
    POST /jobs/{id}/result         (scrubbed outcome + log — chantier 8)

Git-sourced job types (chantier 4): the worker fetches the PINNED commit
with the deploy key (a delivered secret, kept in memory / a 0700 tmpfs
file only), verifies the sha, requires a pinned lockfile (D9), installs in
a throwaway venv and runs the entrypoint confined (rlimits, wall-clock,
process-group kill — chantier 5). Everything is scrubbed before it leaves
the worker (chantier 8); the backend re-scrubs on write (defense in depth).

Handlers registered with @register keep the historical signature
``handler(job, params)`` — the extension point for new in-process actions.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import resource
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx2
import jwt

from shared.job_runtime import JobCredentials, job_credentials

logger = logging.getLogger(__name__)

# --- configuration (environment only — the worker holds no DB credential) ----

def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)

BACKEND_URL = _env("BACKEND_URL", "http://localhost:8000").rstrip("/")
WORKER_NAME = _env("WORKER_NAME")
WORKER_API_KEY = _env("WORKER_API_KEY")
POLL_INTERVAL = float(_env("WORKER_POLL_INTERVAL", "1.0"))
HEARTBEAT_INTERVAL = float(_env("WORKER_HEARTBEAT_INTERVAL", "30"))
HTTP_TIMEOUT = float(_env("WORKER_HTTP_TIMEOUT", "60"))
LOG_MAX_BYTES = int(_env("WORKER_LOG_MAX_BYTES", str(10 * 1024 * 1024)))
JOB_CPU_SECONDS = int(_env("WORKER_JOB_CPU_SECONDS", "600"))
JOB_MEM_MB = int(_env("WORKER_JOB_MEM_MB", "1024"))

# --- job registry --------------------------------------------------------------
# Register real in-process actions here. Signature is kept as
# ``handler(job, params)`` (job = the claimed job dict from POST /jobs/claim).

JobHandler = Callable[[dict, dict[str, Any]], Awaitable[dict[str, Any]]]

_REGISTRY: dict[str, JobHandler] = {}

# Context of the job currently executing in this task (for handlers that
# need the delivered credentials — see fetch_credentials()).
_CTX: contextvars.ContextVar[dict | None] = contextvars.ContextVar("job_ctx", default=None)


def register(job_type: str) -> Callable[[JobHandler], JobHandler]:
    def decorator(fn: JobHandler) -> JobHandler:
        _REGISTRY[job_type] = fn
        return fn
    return decorator


class CancelledError(Exception):
    pass


@register("demo.sleep")
async def demo_sleep(job: dict, params: dict[str, Any]) -> dict[str, Any]:
    """Demo action: sleeps for params['seconds'] (default 5), checks cancel."""
    seconds = float(params.get("seconds", 5))
    slept = 0.0
    while slept < seconds:
        if params.get("cancel_requested") or job["id"] in _cancelled_ids:
            raise CancelledError()
        chunk = min(1.0, seconds - slept)
        await asyncio.sleep(chunk)
        slept += chunk
    return {"slept": slept}


@register("maintenance.cleanup_sessions")
async def cleanup_sessions(job: dict, params: dict[str, Any]) -> dict[str, Any]:
    """Nightly purge — the worker has NO DB access (D5): the actual deletes
    happen central-side through POST /system/cleanup-sessions."""
    ctx = _CTX.get() or {}
    http: httpx2.AsyncClient = ctx["http"]
    headers = {"Authorization": f"Bearer {ctx['worker_token']}"}
    resp = await http.post("/system/cleanup-sessions", headers=headers,
                           json={"keep_days": int(params.get("keep_days", 7))})
    resp.raise_for_status()
    return resp.json()


async def fetch_credentials() -> JobCredentials:
    """Fetch the CURRENT job's whole secrets scope once (chantier 3) and
    keep it in this task's context — handlers call this when they need
    secrets. The backend enforces one-shot/anti-replay (D3)."""
    ctx = _CTX.get()
    if ctx is None:
        raise RuntimeError("fetch_credentials() outside a job execution")
    if ctx.get("creds") is not None:
        return ctx["creds"]
    async with job_credentials(
            ctx["http"], job_id=ctx["job"]["id"],
            job_token=ctx["job_token"], worker_token=ctx["worker_token"]) as creds:
        ctx["creds"] = creds  # keep the reference for the job's duration
        return creds


# --- cooperative cancel (pulled at heartbeat, P5) -------------------------------

_cancelled_ids: set[int] = set()


# --- git-sourced execution (chantiers 4, 5, 8) ----------------------------------

async def _run(cmd: list[str], *, env: dict, cwd: str | None = None,
               timeout: float | None = None) -> subprocess.CompletedProcess:
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=cwd, env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        out, err = await proc.communicate()
        raise TimeoutError(f"{' '.join(cmd[:2])} timed out after {timeout:.0f}s") from None
    return subprocess.CompletedProcess(cmd, proc.returncode,
                                       out or b"", err or b"")


def _git_env(tmpdir: str, deploy_key: str | None, repo_url: str) -> dict:
    """Env for git: the credential NEVER appears in argv (visible in ps, P1).
    - https URLs: token via an askpass script (0700, in the tmpfs workdir);
    - ssh/git@ URLs: the key written as a 0600 file + GIT_SSH_COMMAND."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": tmpdir,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    if not deploy_key:
        return env
    if "PRIVATE KEY" in deploy_key:
        key_path = os.path.join(tmpdir, "id_deploy")
        with open(key_path, "w") as fh:
            fh.write(deploy_key)
        os.chmod(key_path, stat.S_IRUSR | stat.S_IWUSR)
        env["GIT_SSH_COMMAND"] = (
            f"ssh -i {key_path} -o StrictHostKeyChecking=no "
            "-o UserKnownHostsFile=/dev/null")
    else:
        askpass = os.path.join(tmpdir, "askpass.sh")
        with open(askpass, "w") as fh:
            fh.write('#!/bin/sh\necho "$GIT_DEPLOY_TOKEN"\n')
        os.chmod(askpass, stat.S_IRWXU)
        env["GIT_ASKPASS"] = askpass
        env["GIT_DEPLOY_TOKEN"] = deploy_key
    return env


async def _git_fetch_pinned(http_env: dict, tmpdir: str, repo_url: str,
                            branch: str, commit_hash: str | None) -> str:
    """Fetch and checkout the PINNED commit; returns HEAD sha. Raises
    RuntimeError('source_mismatch: ...') when the fetched sha does not match
    the pin (a push after dispatch changes nothing, D8)."""
    init = await _run(["git", "init", "-q", "."], env=http_env, cwd=tmpdir, timeout=60)
    if init.returncode != 0:
        raise RuntimeError(f"git init failed: {init.stderr.decode(errors='replace')[:300]}")
    await _run(["git", "remote", "add", "origin", repo_url],
               env=http_env, cwd=tmpdir, timeout=30)
    if not commit_hash:
        raise RuntimeError("source_mismatch: job has no pinned commit "
                           "(scheduler could not resolve the branch)")
    # Prefer fetching the sha directly (works where allow*SHA1InWant is set),
    # fall back to the branch then checkout the sha.
    fetch = await _run(["git", "fetch", "-q", "--depth", "1", "origin", commit_hash],
                       env=http_env, cwd=tmpdir, timeout=120)
    if fetch.returncode != 0:
        fetch = await _run(["git", "fetch", "-q", "--depth", "1", "origin", branch],
                           env=http_env, cwd=tmpdir, timeout=120)
        if fetch.returncode != 0:
            raise RuntimeError(
                f"source_mismatch: cannot fetch {branch} from {repo_url}: "
                f"{fetch.stderr.decode(errors='replace')[:300]}")
    co = await _run(["git", "checkout", "-q", commit_hash], env=http_env,
                    cwd=tmpdir, timeout=60)
    if co.returncode != 0:
        raise RuntimeError(f"source_mismatch: pinned commit {commit_hash} not "
                           f"reachable: {co.stderr.decode(errors='replace')[:300]}")
    head = await _run(["git", "rev-parse", "HEAD"], env=http_env, cwd=tmpdir, timeout=30)
    sha = head.stdout.decode().strip()
    if sha != commit_hash:
        raise RuntimeError(f"source_mismatch: fetched {sha} != pinned {commit_hash}")
    return sha


def _check_lockfile(workdir: str, lockfile: str) -> None:
    """D9: a full lockfile with PINNED versions is mandatory; anything else
    (unpinned, options, editable, URL installs) is refused with an explicit
    error — pip install runs arbitrary code, so only frozen versions go in."""
    path = os.path.join(workdir, lockfile)
    if not os.path.isfile(path):
        raise RuntimeError(f"job refused: no lockfile {lockfile!r} at the repo root (D9)")
    if lockfile == "uv.lock":
        return  # uv.lock is frozen by construction (uv sync --locked)
    with open(path, encoding="utf-8", errors="replace") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("-"):
                raise RuntimeError(
                    f"job refused: lockfile {lockfile!r} line {lineno} is an option "
                    f"({line!r}) — only pinned requirements (name==version) are allowed (D9)")
            if "==" not in line:
                raise RuntimeError(
                    f"job refused: lockfile {lockfile!r} line {lineno} is not pinned "
                    f"({line!r}) — every requirement must be name==version (D9)")


async def _install_deps(workdir: str, lockfile: str) -> None:
    """Install ONLY from the lockfile into a throwaway venv (D9)."""
    venv = os.path.join(workdir, ".venv")
    r = await _run([sys.executable, "-m", "venv", venv],
                   env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
                   cwd=workdir, timeout=180)
    if r.returncode != 0:
        raise RuntimeError(f"venv creation failed: {r.stderr.decode(errors='replace')[:300]}")
    if lockfile == "uv.lock":
        uv = shutil.which("uv")
        if not uv:
            raise RuntimeError("job refused: uv.lock requires the uv binary on the worker (D9)")
        r = await _run([uv, "sync", "--locked", "--no-dev", "--python",
                        os.path.join(venv, "bin", "python")],
                       env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                            "HOME": workdir, "UV_NO_CONFIG": "1"},
                       cwd=workdir, timeout=600)
    else:
        pip = os.path.join(venv, "bin", "python")
        r = await _run([pip, "-m", "pip", "install", "--no-cache-dir", "--disable-pip-version-check",
                        "-r", lockfile],
                       env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                            "HOME": workdir},
                       cwd=workdir, timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"dependency install from {lockfile!r} failed: "
                           f"{r.stderr.decode(errors='replace')[-500:]}")


def _child_env(tmpdir: str, creds: JobCredentials | None) -> dict:
    """Minimal env for the job process: a whitelist of the worker's own env
    PLUS the delivered secrets as JOB_SECRET_* vars — NEVER via argv (ps)."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": tmpdir,
        "TMPDIR": tmpdir,
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONUNBUFFERED": "1",
    }
    if creds is not None:
        env.update(creds.as_env())
    return env


def _preexec_limits() -> None:
    """Resource limits for the job process (chantier 5): CPU seconds,
    address space, open files — set in the child before exec."""
    resource.setrlimit(resource.RLIMIT_CPU, (JOB_CPU_SECONDS, JOB_CPU_SECONDS + 5))
    mem = JOB_MEM_MB * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))


async def _run_confined(workdir: str, entrypoint: str, env: dict,
                        timeout: float) -> tuple[int, str, bool]:
    """Run the entrypoint confined: own session (killpg on timeout),
    rlimits, in-memory capped capture. Returns (rc, output, truncated)."""
    if entrypoint.endswith(".py"):
        argv = [os.path.join(workdir, ".venv", "bin", "python"), entrypoint]
    else:
        argv = ["/bin/bash", entrypoint]
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=workdir, env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        start_new_session=True, preexec_fn=_preexec_limits)
    chunks: list[bytes] = []
    state = {"total": 0, "truncated": False}

    async def _drain_and_wait() -> None:
        # The wall-clock wraps the WHOLE run (drain + wait): reading stdout
        # blocks until EOF, so the timeout must cover the read loop too.
        assert proc.stdout is not None
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                break
            state["total"] += len(chunk)
            if state["total"] <= LOG_MAX_BYTES:
                chunks.append(chunk)
            else:
                state["truncated"] = True
                # keep draining so the child never blocks on a full pipe
        await proc.wait()

    try:
        await asyncio.wait_for(_drain_and_wait(), timeout=max(5.0, timeout))
        rc = proc.returncode or 0
        timed_out = False
    except asyncio.TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await proc.wait()
        rc = -9
        timed_out = True
    truncated = state["truncated"]
    out = b"".join(chunks).decode(errors="replace")
    if truncated:
        out += f"\n...[TRUNCATED: output exceeded {LOG_MAX_BYTES} bytes]...\n"
    if timed_out:
        out += f"\n...[KILLED: wall-clock timeout after {timeout:.0f}s]...\n"
    return rc, out, truncated


async def _run_git_job(http: httpx2.AsyncClient, claim: dict,
                       worker_token: str) -> tuple[str, dict | None, str | None, str | None, bool]:
    """Fetch the pinned sources, verify, install from the lockfile, run
    confined. Returns (status, result, error, log, log_truncated)."""
    job = claim["job"]
    source = claim["source"]
    creds: JobCredentials | None = None
    tmpdir = tempfile.mkdtemp(prefix="infra-job-",
                               dir="/dev/shm" if os.path.isdir("/dev/shm") else None)
    os.chmod(tmpdir, 0o700)
    started = time.monotonic()
    try:
        # 1. one-shot credential delivery (chantier 3)
        async with job_credentials(http, job_id=job["id"],
                                   job_token=claim["job_token"],
                                   worker_token=worker_token) as c:
            creds = c
            deploy_key = creds.get_by_id(source["deploy_key_secret_id"])
            if not deploy_key:
                return ("failed", None,
                        f"deploy key secret #{source['deploy_key_secret_id']} "
                        "not in the delivered scope", None, False)
            # 2. fetch the pinned commit (D8) with the deploy key (memory/tmpfs only)
            genv = _git_env(tmpdir, deploy_key, source["repo_url"])
            try:
                await _git_fetch_pinned(genv, tmpdir, source["repo_url"],
                                        source["branch"], source.get("commit_hash"))
            except RuntimeError as exc:
                return ("failed", None, str(exc), None, False)
            # 3. lockfile policy (D9)
            try:
                _check_lockfile(tmpdir, source["lockfile"])
            except RuntimeError as exc:
                return ("failed", None, str(exc), None, False)
            # 4. throwaway venv, install ONLY from the lockfile (D9)
            try:
                await _install_deps(tmpdir, source["lockfile"])
            except RuntimeError as exc:
                return ("failed", None, str(exc), None, False)
            # 5. confined run (chantier 5)
            timeout = _job_timeout(claim["job_token"])
            rc, out, truncated = await _run_confined(
                tmpdir, source["entrypoint"], _child_env(tmpdir, creds), timeout)
            # 6. scrub EVERYTHING that leaves the worker (chantier 8)
            out, matched = creds.scrub(out)
            for name in matched:
                logger.warning("job %s: secret %r was present in the job output — redacted",
                               job["id"], name)
            result = {"exit_code": rc, "duration_s": round(time.monotonic() - started, 2),
                      "commit": source.get("commit_hash")}
            error = None if rc == 0 else f"{source['entrypoint']} exited with code {rc}"
            status = "succeeded" if rc == 0 else "failed"
            return (status, result, error, out, truncated)
    finally:
        if creds is not None:
            creds.clear()
        shutil.rmtree(tmpdir, ignore_errors=True)  # no trace on disk (4.3)


def _job_timeout(job_token: str, default: float = 900.0) -> float:
    """Wall-clock from the job JWT's exp (P3: the central's clock counts) —
    decoded WITHOUT verification purely as a local timeout hint."""
    try:
        payload = jwt.decode(job_token, options={"verify_signature": False})
        exp = float(payload.get("exp", 0))
        remaining = exp - time.time()
        return max(5.0, min(remaining, default)) if exp else default
    except Exception:  # noqa: BLE001 — a bad hint falls back to the default
        return default


# --- job execution ---------------------------------------------------------------

async def run_job(http: httpx2.AsyncClient, claim: dict, worker_token: str) -> None:
    """Execute one claimed job and report the scrubbed result."""
    job = claim["job"]
    status, result, error, log, truncated = "failed", None, None, None, False
    ctx = {"http": http, "job": job, "job_token": claim["job_token"],
           "worker_token": worker_token, "creds": None}
    token = _CTX.set(ctx)
    try:
        if claim.get("source"):
            status, result, error, log, truncated = await _run_git_job(
                http, claim, worker_token)
        else:
            handler = _REGISTRY.get(job["job_type"])
            if handler is None:
                raise RuntimeError(f"No handler registered for job_type {job['job_type']!r}")
            params = dict(job.get("params") or {})
            if params.get("cancel_requested") or job["id"] in _cancelled_ids:
                raise CancelledError()
            # One-shot delivery applies to in-process jobs too (chantier 3):
            # the scope is the perimeter — a handler reads its secrets via
            # fetch_credentials(), and the finally-scrub below keys off
            # ctx["creds"]. The manager is entered MANUALLY (not `async
            # with`) because __aexit__ clears the secrets and the scrub in
            # the finally must still see them; the exit runs at the very
            # end of the finally.
            mgr = job_credentials(http, job_id=job["id"],
                                  job_token=claim["job_token"],
                                  worker_token=worker_token)
            ctx["creds_mgr"] = mgr
            ctx["creds"] = await mgr.__aenter__()
            result = await handler(job, params)
            status = "succeeded"
    except CancelledError:
        status, error = "cancelled", "cancelled (cooperative)"
    except Exception as exc:  # noqa: BLE001 — the worker survives any job failure
        logger.exception("Job %s (%s) failed", job["id"], job["job_type"])
        status = "failed"
        error = f"{type(exc).__name__}: {exc}"[:2000]
    finally:
        _CTX.reset(token)
    # Scrub result/error/log with the delivered secrets when there are any
    # (chantier 8 — the worker is the only one that ever saw the raw values).
    creds: JobCredentials | None = ctx.get("creds")
    if creds is not None:
        if result is not None:
            # scrub the serialized form, then parse back: the result keeps
            # its structure while any secret value inside is masked
            result = json.loads(creds.scrub(json.dumps(result))[0])
        if error:
            error = creds.scrub(error)[0][:2000]
        if log:
            log = creds.scrub(log)[0]
        creds.clear()
    mgr = ctx.get("creds_mgr")
    if mgr is not None and mgr.creds is not None:
        await mgr.__aexit__(None, None, None)
    try:
        resp = await http.post(
            f"/jobs/{job['id']}/result",
            headers={"Authorization": f"Bearer {worker_token}"},
            json={"status": status, "result": result, "error": error,
                  "log": log, "log_truncated": truncated})
        if resp.status_code == 401:
            raise _NeedRelogin()
        resp.raise_for_status()
    except _NeedRelogin:
        raise
    except Exception:  # noqa: BLE001 — never die on a result POST failure
        logger.exception("Could not post result for job %s — will retry on next claim?", job["id"])


class _NeedRelogin(Exception):
    pass


# --- main loops -------------------------------------------------------------------

async def _login(http: httpx2.AsyncClient) -> str:
    resp = await http.post("/auth/worker-login",
                           json={"name": WORKER_NAME, "api_key": WORKER_API_KEY})
    resp.raise_for_status()
    data = resp.json()
    logger.info("Worker %r logged in (worker_id=%s, token ttl=%ss)",
                WORKER_NAME, data.get("worker_id"), data.get("expires_in"))
    return data["access_token"]


async def _heartbeat_loop(http: httpx2.AsyncClient, get_token: Callable[[], str],
                          relogin: Callable[[], Awaitable[str]]) -> None:
    """Every HEARTBEAT_INTERVAL seconds: refresh last_seen + job leases and
    pull the cooperative-cancel flags (P5 — no SSE needed). Best-effort: a
    central outage never breaks running jobs."""
    while True:
        await asyncio.sleep(HEARTBEAT_INTERVAL)
        try:
            resp = await http.post("/workers/heartbeat",
                                   headers={"Authorization": f"Bearer {get_token()}"})
            if resp.status_code == 401:
                await relogin()
                continue
            if resp.status_code == 200:
                for jid in resp.json().get("cancel_requested", []):
                    _cancelled_ids.add(int(jid))
        except Exception as exc:  # noqa: BLE001 — heartbeat is best-effort (P5)
            logger.debug("heartbeat failed (central down?): %s", exc)


async def _claim_loop(http: httpx2.AsyncClient, get_token: Callable[[], str],
                      relogin: Callable[[], Awaitable[str]]) -> None:
    """Poll POST /jobs/claim; execute each claimed job concurrently."""
    running: set[asyncio.Task] = set()
    while True:
        try:
            resp = await http.post("/jobs/claim",
                                   headers={"Authorization": f"Bearer {get_token()}"})
            if resp.status_code == 401:
                await relogin()
                continue
            resp.raise_for_status()
            claims = resp.json()
        except Exception as exc:  # noqa: BLE001 — poll again after a failure
            logger.debug("claim failed: %s", exc)
            await asyncio.sleep(POLL_INTERVAL * 5)
            continue
        for claim in claims:
            task = asyncio.create_task(
                run_job(http, claim, get_token()))
            running.add(task)
            task.add_done_callback(running.discard)
        if not claims:
            await asyncio.sleep(POLL_INTERVAL)


async def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if not WORKER_NAME or not WORKER_API_KEY:
        raise SystemExit(
            "WORKER_NAME and WORKER_API_KEY are required "
            "(create the worker in the admin UI — the api_key is shown once).")
    logger.info("Worker starting: name=%r backend=%s handlers=%s",
                WORKER_NAME, BACKEND_URL, ", ".join(_REGISTRY) or "none")
    async with httpx2.AsyncClient(base_url=BACKEND_URL,
                                 timeout=httpx2.Timeout(HTTP_TIMEOUT)) as http:
        token_box = {"token": ""}

        async def relogin() -> str:
            for attempt in range(5):
                try:
                    token_box["token"] = await _login(http)
                    return token_box["token"]
                except Exception as exc:  # noqa: BLE001
                    logger.warning("worker login failed (attempt %d): %s", attempt + 1, exc)
                    await asyncio.sleep(5)
            raise SystemExit("Worker cannot log in — check WORKER_NAME/WORKER_API_KEY/CIDR")

        await relogin()
        await asyncio.gather(
            _heartbeat_loop(http, lambda: token_box["token"], relogin),
            _claim_loop(http, lambda: token_box["token"], relogin),
        )


def entrypoint() -> None:
    """Console-script entry (infra-worker)."""
    asyncio.run(main())


if __name__ == "__main__":
    asyncio.run(main())
