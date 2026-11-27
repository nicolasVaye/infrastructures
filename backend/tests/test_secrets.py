"""Fail-fast secret validation (app.bootstrap.validate_runtime_secrets).

The gate must refuse the shipped defaults in every process (API, worker,
scheduler) and accept explicitly-configured strong values.
"""

from __future__ import annotations

import pytest


def _validate(jwt: str, seed_pw: str) -> None:
    import os
    os.environ["JWT_SECRET"] = jwt
    os.environ["SEED_ADMIN_PASSWORD"] = seed_pw
    from app.core import config
    config.get_settings.cache_clear()
    from app.bootstrap import validate_runtime_secrets
    validate_runtime_secrets()


@pytest.fixture(autouse=True)
def _restore_env(monkeypatch):
    # _validate() writes JWT_SECRET / SEED_ADMIN_PASSWORD through
    # os.environ directly (no monkeypatch): snapshot them before each
    # test and RESTORE afterwards — the strong seed password of one test
    # leaked into every later test file and broke their admin/admin
    # bootstrap logins (v8.0, caught by the new placeholder test).
    import os
    saved = {k: os.environ.get(k)
             for k in ("JWT_SECRET", "SEED_ADMIN_PASSWORD")}
    monkeypatch.delenv("INSECURE_DEV", raising=False)
    yield
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    from app.core import config
    config.get_settings.cache_clear()


def test_default_jwt_secret_refused():
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        _validate("change-me-in-production", "S0me-Strong-Seed-PW!")


def test_short_jwt_secret_refused():
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        _validate("tooshort", "S0me-Strong-Seed-PW!")


def test_default_seed_admin_password_refused():
    with pytest.raises(RuntimeError, match="SEED_ADMIN_PASSWORD"):
        _validate("a" * 40, "admin")


def test_strong_values_accepted():
    _validate("a" * 40, "S0me-Strong-Seed-PW!")  # must not raise


def test_insecure_dev_opt_out():
    import os
    os.environ["INSECURE_DEV"] = "1"
    _validate("change-me-in-production", "admin")  # must not raise


def test_readme_placeholder_jwt_secret_refused():
    """The >= 32-char placeholders from the public README/.env.example
    pass the LENGTH check — they must be rejected as KNOWN DEFAULTS
    (v7.100: the live .env actually ran with the README JWT_SECRET)."""
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        _validate("generate-a-long-random-string-here", "S0me-Strong-Seed-PW!")
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        _validate("generate-another-long-random-string",
                  "S0me-Strong-Seed-PW!")
