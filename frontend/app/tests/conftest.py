"""Shared pytest fixtures.

The NiceGUI testing plugin is enabled in the TOP-LEVEL frontend/conftest.py
(pytest >= 8 refuses ``pytest_plugins`` in a non-top-level conftest). The
frontend is a pure REST client of the backend, so there is no local database
to isolate anymore; service-layer tests use a fake API session instead of
HTTP calls.
"""

import pytest


class FakeApiSession:
    """Minimal stand-in for core.database.ApiSession used in service tests."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict | None]] = []

    def _record(self, method: str, path: str, **kwargs):
        self.calls.append((method, path, kwargs.get('json')))
        return {}

    def get(self, path, **kwargs):
        self.calls.append(('GET', path, kwargs.get('params')))
        return kwargs.get('returns', [])
    def post(self, path, **kwargs):
        self._record('POST', path, **kwargs)
        if path == '/users':
            # POST /users answers with the created user (UserOut) plus the
            # one-time initial password — mirror that shape.
            body = kwargs.get('json') or {}
            return {
                'id': 1,
                'username': body.get('username'),
                'role': body.get('role', 'user'),
                'is_active': True,
                'must_change_password': bool(body.get('must_change_password', True)),
                'initial_password': 'one-time-password',
            }
        return {}
    def put(self, path, **kwargs):
        return self._record('PUT', path, **kwargs)
    def patch(self, path, **kwargs):
        return self._record('PATCH', path, **kwargs)
    def delete(self, path, **kwargs):
        self._record('DELETE', path, **kwargs)
        return None


@pytest.fixture
def fake_api_session() -> FakeApiSession:
    return FakeApiSession()
