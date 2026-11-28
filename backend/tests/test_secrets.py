"""Fail-fast secret validation (app.bootstrap.validate_runtime_secrets).

The gate must refuse the shipped defaults in every process (API, worker,
scheduler) and accept explicitly-configured strong values.
"""

from __future__ import annotations

import pytest


def _validate(jwt: str, seed_pw: str, job_secret: str = "j" * 40,
              vault_key: str = "") -> None:
    import os
    os.environ["JWT_SECRET"] = jwt
    os.environ["SEED_ADMIN_PASSWORD"] = seed_pw
    os.environ["JOB_TOKEN_SECRET"] = job_secret
    os.environ["VAULT_MASTER_KEY"] = vault_key
    from app.core import config
    config.get_settings.cache_clear()
    from app.bootstrap import validate_runtime_secrets
    validate_runtime_secrets()


@pytest.fixture(autouse=True)
def _restore_env(monkeypatch):
    # _validate() writes the secrets through os.environ directly (no
    # monkeypatch): snapshot them before each test and RESTORE afterwards —
    # the strong seed password of one test leaked into every later test file
    # and broke their admin/admin bootstrap logins (v8.0, caught by the new
    # placeholder test).
    import os
    saved = {k: os.environ.get(k)
             for k in ("JWT_SECRET", "SEED_ADMIN_PASSWORD", "JOB_TOKEN_SECRET",
                       "VAULT_MASTER_KEY")}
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
    _validate("change-me-in-production", "admin", job_secret="")  # must not raise


def test_missing_job_token_secret_refused():
    with pytest.raises(RuntimeError, match="JOB_TOKEN_SECRET"):
        _validate("a" * 40, "S0me-Strong-Seed-PW!", job_secret="")


def test_weak_job_token_secret_refused():
    with pytest.raises(RuntimeError, match="JOB_TOKEN_SECRET"):
        _validate("a" * 40, "S0me-Strong-Seed-PW!", job_secret="short")
    with pytest.raises(RuntimeError, match="JOB_TOKEN_SECRET"):
        _validate("a" * 40, "S0me-Strong-Seed-PW!", job_secret="secret")


def test_malformed_vault_master_key_refused():
    import base64
    with pytest.raises(RuntimeError, match="VAULT_MASTER_KEY"):
        _validate("a" * 40, "S0me-Strong-Seed-PW!",
                  vault_key="not-base64!!")
    with pytest.raises(RuntimeError, match="VAULT_MASTER_KEY"):
        _validate("a" * 40, "S0me-Strong-Seed-PW!",
                  vault_key=base64.b64encode(b"too-short").decode())


def test_wellformed_vault_master_key_accepted():
    import base64
    _validate("a" * 40, "S0me-Strong-Seed-PW!",
              vault_key=base64.b64encode(b"k" * 32).decode())  # must not raise


def test_readme_placeholder_jwt_secret_refused():
    """The >= 32-char placeholders from the public README/.env.example
    pass the LENGTH check — they must be rejected as KNOWN DEFAULTS
    (v7.100: the live .env actually ran with the README JWT_SECRET)."""
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        _validate("generate-a-long-random-string-here", "S0me-Strong-Seed-PW!")
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        _validate("generate-another-long-random-string",
                  "S0me-Strong-Seed-PW!")
