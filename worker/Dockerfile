FROM python:3.12-slim

# git + ssh client for source fetch (chantier 4); the worker runs as a
# DEDICATED NON-ROOT user (chantier 5.1) — jobs get rlimits on top (5.2).
RUN apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -r worker && useradd -r -g worker -d /home/worker -m worker

WORKDIR /srv

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
COPY shared/ /srv/shared/
COPY worker/pyproject.toml worker/uv.lock* /srv/worker/

WORKDIR /srv/worker
RUN uv sync --no-dev --no-install-project

COPY worker/ /srv/worker/
# Local checkouts can carry restrictive modes (600): the worker user must be
# able to read the whole project tree.
RUN chmod -R a+rX /srv/worker /srv/shared
RUN uv sync --no-dev \
    && chown -R worker:worker /srv/worker   # `uv run` re-syncs into .venv at start

USER worker
# Keep WORKDIR on the project so `uv run` resolves the venv; HOME points at
# the writable home for the uv cache. The worker's scratch dirs go to
# tempfile.mkdtemp() (TMPDIR=/tmp, world-writable), never into /srv.
ENV HOME=/home/worker

# The worker is a pure API client (D5): it gets NO DATABASE_URL, only the
# central's URL and its own api_key (shown once at creation, admin UI).
# NOTE (chantier 8.2): the container log driver must not keep raw job
# output — the worker only ever logs SCRUBBED text; for full safety,
# deploy with a log driver that discards or ships only that scrubbed stream
# (see docs/ops-egress-logs.md).
ENV BACKEND_URL=http://localhost:8000 \
    WORKER_NAME= \
    WORKER_API_KEY=

CMD ["uv", "run", "python", "-m", "app.worker"]
