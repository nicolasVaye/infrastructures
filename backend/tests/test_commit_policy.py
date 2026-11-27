"""Gate: every write route must COMMIT BEFORE its response is sent.

Scans app/api/*.py with the AST: any handler decorated with
@router.post/put/patch/delete must await a commit — either
``session.commit()`` or a helper whose name contains "commit"
(e.g. ``commit_with_events``).

Why: the ``get_session`` dependency commits in its teardown, and since
FastAPI 0.106 that teardown runs AFTER the response is on the wire. A
handler that only flushes therefore answers 200 while the data lands (or
is lost, if the teardown commit fails) later — the "success toast but the
old value in the DB" bug found in idps/jobs/sessions/users/activity/audit.

Also unit-tests commit_with_events: events are emitted INSIDE the
transaction (pg_notify is delivered only by the commit) and the commit
runs last, before the handler returns.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import app.events as events

API_DIR = Path(__file__).resolve().parent.parent / "app" / "api"
WRITE_METHODS = {"post", "put", "patch", "delete"}


def _write_handlers(path: Path):
    """Yield every function decorated with @router.<write-method>(...)."""
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if (isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr in WRITE_METHODS):
                yield node
                break


def _awaits_commit(fn) -> bool:
    """True when the handler awaits session.commit() or a *commit* helper."""
    for node in ast.walk(fn):
        if isinstance(node, ast.Await) and isinstance(node.value, ast.Call):
            f = node.value.func
            if isinstance(f, ast.Attribute) and f.attr == "commit":
                return True
            if isinstance(f, ast.Name) and "commit" in f.id.lower():
                return True
    return False


def test_every_write_route_commits_before_response():
    missing = []
    for path in sorted(API_DIR.glob("*.py")):
        for fn in _write_handlers(path):
            if not _awaits_commit(fn):
                missing.append(f"{path.name}:{fn.lineno} {fn.name}")
    assert not missing, (
        "write route(s) without commit before the response "
        "(teardown commits after the response — data race / silent loss):\n"
        + "\n".join(missing)
    )


def test_commit_with_events_emits_events_inside_tx_then_commits(monkeypatch):
    order: list[tuple[str, object]] = []
    monkeypatch.setattr(
        events, "_fanout",
        lambda raw, seq=None: order.append(("event", json.loads(raw)["type"])))

    session = AsyncMock()

    async def _commit():
        order.append(("commit", None))

    session.commit = _commit  # type: ignore[assignment]

    asyncio.run(events.commit_with_events(
        session,
        ("dcim_changed", {"kind": "rack"}),
        ("sessions_changed", {}),
    ))

    # every event first (inside the transaction), the commit last
    assert order == [
        ("event", "dcim_changed"),
        ("event", "sessions_changed"),
        ("commit", None),
    ]
