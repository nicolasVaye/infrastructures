"""Installable execution worker (D10): ``python -m app.worker``.

Depends ONLY on ``shared`` (+ httpx2/pyjwt) — no database driver, no
backend import: a compromised worker can never reach Postgres (D5).
"""
