"""Worker-side job runtime: one-shot credential delivery + log scrubbing.

This module is part of ``shared`` so the installable worker package
(``worker/``) depends on NOTHING but ``shared`` (D10) — no DB driver, no
backend import. It contains:

- :class:`JobCredentials` / :func:`job_credentials`: the
  ``async with job_credentials(...) as creds:`` wrapper that fetches the
  job's whole secrets scope ONCE from ``POST /jobs/{id}/credentials``
  (with the job JWT), keeps it in memory only, never lets
  ``repr``/``str`` leak a value, and drops every reference on exit;
- :func:`scrub_text`: the log scrubber (chantier 8) — exact substitution
  of every known secret value plus generic credential patterns. The worker
  scrubs everything it sends back (result / error / log); the backend
  re-scrubs on write as defense in depth, using this same function.
"""

from __future__ import annotations

import re
from types import TracebackType
from typing import Any

import httpx2

# -- log scrubbing (chantier 8) ------------------------------------------------

# Generic credential patterns — second line of defense, NEVER the only one:
# exact secret values are substituted first (line 1); the negative lookaheads
# keep these patterns from re-masking the [REDACTED:name] markers.
_GENERIC_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?i)(password|passwd|pwd)\s*[=:]\s*(?!\[REDACTED:)[^\s&\"']+"), r"\1=***"),
    (re.compile(r"(?i)(api[_-]?key|apikey|secret|token)\s*[=:]\s*(?!\[REDACTED:)[^\s&\"']+"), r"\1=***"),
    (re.compile(r"(?i)authorization:\s*bearer\s+(?!\[REDACTED:)\S+"), "Authorization: Bearer ***"),
    (re.compile(r"Bearer\s+(?!\[REDACTED:)[A-Za-z0-9._~+/=-]{8,}"), "Bearer ***"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
                re.DOTALL), "-----BEGIN PRIVATE KEY----- *** -----END PRIVATE KEY-----"),
    (re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*)://(?!\[REDACTED:)[^\s/:@]+:(?!\[REDACTED:)[^\s/@]+@"),
     r"\g<scheme>://***:***@"),
]


def scrub_text(text: str, secrets: dict[str, str] | list[str]) -> tuple[str, list[str]]:
    """Mask every known secret value, then generic credential patterns.

    ``secrets`` is a name -> value mapping (or a bare list of values).
    Returns ``(scrubbed_text, matched_names)`` — the names of the EXACT
    secrets that were found (for the ``log_redacted`` audit), never the
    values. Longest values first so overlapping secrets cannot partially
    survive.
    """
    if not text:
        return text, []
    matched: list[str] = []
    pairs: list[tuple[str, str]] = []
    if isinstance(secrets, dict):
        pairs = list(secrets.items())
    else:
        pairs = [(f"secret#{i}", v) for i, v in enumerate(secrets)]
    out = text
    for name, value in sorted(pairs, key=lambda kv: len(kv[1]), reverse=True):
        if not value:
            continue
        if value in out:
            matched.append(name)
            out = out.replace(value, f"[REDACTED:{name}]")
    for pattern, repl in _GENERIC_PATTERNS:
        out = pattern.sub(repl, out)
    return out, matched


# -- credential delivery (chantier 3) ------------------------------------------

class JobCredentials:
    """In-memory-only container for a job's delivered secrets.

    ``repr``/``str`` never include values; ``as_env()`` builds the child
    process environment (secrets go via env vars, NEVER via argv — argv is
    visible in ``ps``, P1). ``clear()`` drops every reference.
    """

    def __init__(self, job_id: int, secrets: dict[str, str],
                 by_id: dict[int, str] | None = None) -> None:
        self.job_id = job_id
        self._secrets: dict[str, str] = dict(secrets)
        self._by_id: dict[int, str] = dict(by_id or {})

    def get(self, name: str) -> str | None:
        return self._secrets.get(name)

    def get_by_id(self, secret_id: int) -> str | None:
        """Look up a delivered secret by its id (e.g. a job source's
        deploy_key_secret_id)."""
        return self._by_id.get(secret_id)

    def names(self) -> list[str]:
        return list(self._secrets)

    def values(self) -> list[str]:
        return list(self._secrets.values())

    def as_env(self, prefix: str = "JOB_SECRET_") -> dict[str, str]:
        """Child-process environment: secret names uppercased/sanitized."""
        env: dict[str, str] = {}
        for name, value in self._secrets.items():
            key = re.sub(r"[^A-Z0-9_]", "_", name.upper())
            env[f"{prefix}{key}"] = value
        return env

    def scrub(self, text: str) -> tuple[str, list[str]]:
        """Scrub text against THIS job's secrets (chantier 8)."""
        return scrub_text(text, self._secrets)

    def clear(self) -> None:
        for k in list(self._secrets):
            self._secrets[k] = ""
        self._secrets.clear()
        for k in list(self._by_id):
            self._by_id[k] = ""
        self._by_id.clear()

    def __len__(self) -> int:
        return len(self._secrets)

    def __contains__(self, name: str) -> bool:
        return name in self._secrets

    def __repr__(self) -> str:  # never leak values
        return f"<JobCredentials job_id={self.job_id} secrets={sorted(self._secrets)}>"

    __str__ = __repr__


class job_credentials:
    """Async context manager: fetch the job's whole secrets scope once.

        async with job_credentials(http, job_id=job.id, job_token=tok,
                                   worker_token=worker_jwt) as creds:
            ...  # creds.get("deploy_key"), creds.as_env(), creds.scrub(...)

    The secrets live only in memory for the duration of the block; on exit
    every reference is dropped (P1/P5). A re-delivery inside the job_type's
    ``redelivery_window`` is allowed by the backend (D3); outside it the
    endpoint refuses and this raises :class:`httpx2.HTTPStatusError`.
    """

    def __init__(self, http: httpx2.AsyncClient, *, job_id: int,
                 job_token: str, worker_token: str) -> None:
        self._http = http
        self._job_id = job_id
        self._job_token = job_token
        self._worker_token = worker_token
        self.creds: JobCredentials | None = None

    async def __aenter__(self) -> JobCredentials:
        resp = await self._http.post(
            f"/jobs/{self._job_id}/credentials",
            headers={
                "Authorization": f"Bearer {self._worker_token}",
                "X-Job-Token": self._job_token,
            },
        )
        resp.raise_for_status()
        data = resp.json()
        secrets = {s["name"]: s["value"] for s in data.get("secrets", [])}
        by_id = {int(s["id"]): s["value"] for s in data.get("secrets", [])}
        self.creds = JobCredentials(self._job_id, secrets, by_id)
        return self.creds

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self.creds is not None:
            self.creds.clear()
            self.creds = None


__all__ = ["JobCredentials", "job_credentials", "scrub_text"]
