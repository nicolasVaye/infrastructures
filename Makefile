# Infrastructures — dependency & ops helpers.
# `make help` lists all targets.

.DEFAULT_GOAL := help

PY := python3

help:  ## List available targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "} {printf "  \033[1m%-18s\033[0m %s\n", $$1, $$2}'

# ── Docker: everyday lifecycle ──────────────────────────────────────────────

up:  ## Build and start the full stack (with Keycloak)
	docker compose --profile keycloak up -d --build

rebuild:  ## Force a full rebuild + recreate of every container (picks up code changes)
	docker compose --profile keycloak down
	docker compose --profile keycloak build --no-cache
	docker compose --profile keycloak up -d --force-recreate

up-core:  ## Build and start the stack WITHOUT Keycloak (CI / local E2E)
	docker compose up -d --build --wait --wait-timeout 300

restart:  ## Restart the containers WITHOUT rebuilding (config/panic reload)
	docker compose --profile keycloak restart

logs:  ## Tail the logs of every service
	docker compose logs -f --tail=100

ps:  ## Show container status (health included)
	docker compose ps

down:  ## Stop the stack
	docker compose --profile keycloak down

# ── Tests & quality (the CI gate, runnable locally) ────────────────────────

test-backend:  ## Run backend tests (SQLite, in-process, no Docker needed)
	@echo "==> backend tests (pytest, SQLite in-process)"
	cd backend && uv sync --extra dev --quiet && uv run --extra dev pytest -q
	@echo "==> backend: PASSED"

test-worker:  ## Run the worker package tests (pure API client, httpx mock)
	@echo "==> worker package tests (pytest)"
	cd worker && uv sync --extra dev --quiet && uv run --extra dev pytest -q
	@echo "==> worker: PASSED"

test-frontend:  ## Frontend gates: byte-compile + i18n + pytest (NiceGUI user simulation, no browser/backend needed)
	@echo "==> frontend gates (byte-compile + i18n + pytest)"
	$(PY) -m compileall -q frontend/app shared/src
	$(PY) scripts/check_i18n.py
	cd frontend && uv sync --extra dev --quiet && uv run --extra dev pytest -q
	@echo "==> frontend: PASSED"

test: test-backend test-worker test-frontend  ## Run every check the CI runs (backend + worker + frontend)
	@echo "==> ALL TESTS PASSED"

# ── Database migrations (Alembic owns the schema, backend/migrations/) ────
# Procedure: 1) edit the SQLAlchemy model (backend/app/core/db.py),
#           2) `make migration msg="drop site code"` → generates an EMPTY
#              revision file in backend/migrations/versions/,
#           3) fill its upgrade()/downgrade() (IDEMPOTENT: on fresh
#              databases the baseline create_all already has the final
#              shape — inspect the existing columns and only touch what
#              exists, cf. 0003/0006; batch_alter_table for SQLite),
#           4) restart the backend (boot runs `alembic upgrade head` via
#              ensure_schema) or `make migrate` against the running stack.

migration:  ## Generate an EMPTY Alembic revision: make migration msg="..."
	@test -n "$(msg)" || (echo 'usage: make migration msg="drop site code"' && exit 2)
	docker compose exec backend uv run alembic revision -m '$(msg)'
	@echo "==> fill backend/migrations/versions/*_$(shell echo $(msg) | tr ' ' '_').py now"

migrate:  ## Apply every pending revision to the RUNNING database
	docker compose exec backend uv run alembic upgrade head

migrate-history:  ## Show the revision chain (applied + pending)
	docker compose exec backend uv run alembic history

perf:  ## Time every UI endpoint against the RUNNING stack (login + p50/p95)
	PERF_PASSWORD=$${PERF_PASSWORD:?export PERF_PASSWORD first} \
	  $(PY) scripts/perf_probe.py

perf-ui:  ## Browser-level page-load timing (needs: uv run --with playwright -- playwright install chromium)
	$(PY) scripts/perf_ui.py

test-sse-ui:  ## Live-update acceptance test: login/avatar/logout seen from an open /settings page
	PERF_UI_PASSWORD=$${PERF_UI_PASSWORD:?export PERF_UI_PASSWORD first} \
	  uv run --with playwright -- $(PY) scripts/sse_check.py

test-identity-ui:  ## Identity swap from a 2nd tab must reload the 1st tab's stale page
	PERF_UI_PASSWORD=$${PERF_UI_PASSWORD:?export PERF_UI_PASSWORD first} \
	  uv run --with playwright -- $(PY) scripts/identity_check.py

E2E_PW ?= $(shell grep -E '^SEED_ADMIN_PASSWORD=' .env 2>/dev/null | cut -d= -f2)
# E2E loops run EVERY scenario (never stop at the first failure): each
# scenario is independent and self-cleaning, so one red scenario must not
# hide the state of the others. The target exits non-zero at the END if
# at least one scenario failed, listing them.
test-e2e:  ## DCIM end-to-end regression against the RUNNING stack (Playwright; password: .env, override: E2E_PW=...) — ALL scenarios run, fails at the end if any failed
	@test -n "$(E2E_PW)" || (echo 'no SEED_ADMIN_PASSWORD in .env — run as: make test-e2e E2E_PW=<admin password>' && exit 2)
	@failed=""; for t in scripts/e2e/test_*.py; do \
	  echo "===> $$t"; \
	  if PW="$(E2E_PW)" E2E_BASE=$${E2E_BASE:-http://localhost:8080} \
	    uv run --with playwright -- $(PY) $$t; then :; \
	  else echo "!!! SCENARIO FAILED: $$t"; failed="$$failed $$t"; fi; \
	done; \
	if [ -n "$$failed" ]; then echo "==> E2E SUITE: FAILED —$$failed"; exit 1; fi; \
	echo "==> E2E SUITE: PASSED (all scenarios)"

# Critical-path scenarios (~5 min): the ones that catch regressions in the
# exact interactions that broke before (drag & drop, tree rowClick, blocked
# delete). CI plays this on every push; the full suite stays on demand.
E2E_SMOKE ?= test_rack_dot test_tree_clicks test_rack_delete_blocked

test-e2e-smoke:  ## E2E critical path only (~5 min, RUNNING stack; same E2E_PW rules) — all smoke scenarios run, fails at the end if any failed
	@test -n "$(E2E_PW)" || (echo 'no SEED_ADMIN_PASSWORD in .env — run as: make test-e2e-smoke E2E_PW=<admin password>' && exit 2)
	@failed=""; for t in $(E2E_SMOKE); do \
	  echo "===> $$t"; \
	  if PW="$(E2E_PW)" E2E_BASE=$${E2E_BASE:-http://localhost:8080} \
	    uv run --with playwright -- $(PY) scripts/e2e/$$t.py; then :; \
	  else echo "!!! SCENARIO FAILED: $$t"; failed="$$failed $$t"; fi; \
	done; \
	if [ -n "$$failed" ]; then echo "==> E2E SMOKE: FAILED —$$failed"; exit 1; fi; \
	echo "==> E2E SMOKE: PASSED (all scenarios)"

gate: check test-e2e-smoke  ## Everything CI enforces: quality gates + E2E smoke (RUNNING stack)
	@echo "==> GATE: PASSED"

gate-full: check test-e2e  ## Whole net: quality gates + full 12-scenario E2E (RUNNING stack)
	@echo "==> GATE-FULL: PASSED"

# ── Git hooks (optional, local only) ───────────────────────────────────────
# `make install-hooks` points git at the versioned .githooks/ directory
# (core.hooksPath): pre-push then runs `make check` (~1 min). Bypass a
# blocked push with `git push --no-verify`.

install-hooks:  ## Point git at .githooks/ (pre-push = make check; remove: git config --unset core.hooksPath)
	git config core.hooksPath .githooks
	@echo "==> hooks installed (pre-push: make check). Uninstall: git config --unset core.hooksPath"

seed-dcim:  ## Load the example DCIM dataset (sites/rooms/racks/devices) into the RUNNING stack
	SEED_PASSWORD=$${SEED_PASSWORD:?export SEED_PASSWORD (admin password) first} \
	  $(PY) scripts/seed_dcim_example.py

import-devicetypes:  ## Import the NetBox devicetype-library (models + images) into the RUNNING stack; ARGS="--manufacturer Dell --limit 20 --dry-run"
	SEED_PASSWORD=$${SEED_PASSWORD:?export SEED_PASSWORD (admin password) first} \
	  $(PY) scripts/import_devicetype_library.py $(ARGS)

# `check` runs EVERY gate (no early stop on the first failure) and exits
# non-zero at the end if any of them failed — same contract as the CI
# workflows (each step continue-on-error + a final verdict step).
check:  ## CI gate (compileall + i18n + ui-conventions + ruff + pytest backend + worker + frontend) — ALL gates run, fails at the end if any failed
	@echo "==> CI gate (compileall + i18n + ui-conventions + ruff + pytest backend + worker + frontend)"
	@rc=0; \
	$(PY) -m compileall -q backend/app frontend/app frontend/conftest.py shared/src worker/app || { echo "!!! compileall FAILED"; rc=1; }; \
	$(PY) scripts/check_i18n.py || { echo "!!! i18n FAILED"; rc=1; }; \
	uvx ruff@0.17.3 check backend worker || { echo "!!! ruff FAILED"; rc=1; }; \
	(cd backend && uv sync --extra dev --quiet && uv run --extra dev pytest -q) || { echo "!!! backend pytest FAILED"; rc=1; }; \
	(cd worker && uv sync --extra dev --quiet && uv run --extra dev pytest -q) || { echo "!!! worker pytest FAILED"; rc=1; }; \
	(cd frontend && uv sync --extra dev --quiet && uv run --extra dev pytest app/tests/test_ui_conventions.py -q) || { echo "!!! ui-conventions FAILED"; rc=1; }; \
	(cd frontend && uv run --extra dev pytest -q) || { echo "!!! frontend pytest FAILED"; rc=1; }; \
	if [ $$rc -ne 0 ]; then echo "==> CI GATE: FAILED (see above)"; exit 1; fi; \
	echo "==> CI GATE: PASSED"

# ── Local development (uv, no Docker) ────────────────────────────────────────

dev-backend:  ## Run the API locally with auto-reload (SQLite fallback, INSECURE_DEV)
	cd backend && INSECURE_DEV=1 $${JWT_SECRET:-dev-secret-dev-secret-dev-secret-32ch} \
	  uv run uvicorn app.main:app --reload --port 8000

dev-worker:  ## Run one execution worker locally (API client only, no DB access; needs BACKEND_URL + WORKER_NAME + WORKER_API_KEY)
	cd worker && uv sync --quiet && BACKEND_URL=$${BACKEND_URL:-http://localhost:8000} \
	  WORKER_NAME=$${WORKER_NAME:?set WORKER_NAME} WORKER_API_KEY=$${WORKER_API_KEY:?set WORKER_API_KEY} \
	  uv run python -m app.worker

dev-scheduler:  ## Run the CRON scheduler locally (central component, keeps DB access)
	cd backend && INSECURE_DEV=1 uv run python -m app.scheduler

dev-frontend:  ## Run the NiceGUI frontend locally against the local backend
	cd frontend/app && BACKEND_URL=http://localhost:8000 uv run python main.py

# ── Housekeeping ────────────────────────────────────────────────────────────

outdated:  ## List available upgrades for installed packages (frontend + backend)
	@echo "── frontend (uv) ───────────────────────────────"
	@docker compose exec frontend uv pip list --outdated 2>/dev/null || \
	  echo "(frontend not running — run 'make up' first)"
	@echo ""
	@echo "── backend / workers (uv) ──────────────────────"
	@docker compose exec backend uv pip list --outdated 2>/dev/null || \
	  echo "(backend not running — run 'make up' first)"

versions:  ## Show the versions actually running in the containers
	@docker compose exec frontend uv pip list 2>/dev/null | head -30
	@docker compose exec backend uv pip list 2>/dev/null | head -30

# Both components resolve from their pyproject.toml and write uv.lock —
# commit the lockfiles! The Dockerfiles copy uv.lock when present, so a
# committed lock makes every image build install the exact same tree.
lock:  ## (re)generate backend/uv.lock + frontend/uv.lock → commit both
	cd backend && uv lock
	cd frontend && uv lock

upgrade:  ## Refresh both lockfiles to the newest compatible versions
	cd backend && uv lock --upgrade
	cd frontend && uv lock --upgrade

.PHONY: help up up-core rebuild restart logs ps down test-backend test-frontend test \
        check dev-backend dev-worker dev-frontend outdated versions lock \
        upgrade perf perf-ui test-sse-ui test-identity-ui test-e2e \
        test-e2e-smoke gate gate-full install-hooks
