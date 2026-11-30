"""Password vault: encryption at rest + per-user isolation.

The invariants an attacker (or a regression) would benefit from most:
- the SECRET never appears in the database, and identical passwords never
  share ciphertext (fresh IV every save);
- a database-only compromise cannot decrypt anything: the key comes from
  the environment / is derived from the JWT secret, and rotating the
  secret makes old tokens undecryptable (surfaced as 409, not a 500);
- entries are private: another user — admin included — cannot list, read,
  reveal, edit or delete them, and probing a foreign id yields 404
  (no existence leak);
- every REVEAL lands in the audit trail.
"""

from __future__ import annotations

import pytest
from httpx2 import ASGITransport, AsyncClient

from app.core import vault


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("JWT_SECRET", "x" * 40)
    monkeypatch.setenv("INSECURE_DEV", "1")
    monkeypatch.setenv("ADMIN_2FA_REQUIRED", "0")
    from app.core import config
    config.get_settings.cache_clear()
    import app.core.db as db
    db._engine = None
    db._session_factory = None
    from app.bootstrap import ensure_schema
    await ensure_schema()
    from app.main import app
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def _login(client, username="admin", password="admin"):
    r = await client.post("/auth/login",
                          json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _create_user(client, auth, username, password):
    r = await client.post("/users", headers=auth, json={
        "username": username, "password": password, "role": "user"})
    assert r.status_code == 201, r.text


# -- cryptography -------------------------------------------------------------

def test_encrypt_decrypt_roundtrip_and_fresh_iv():
    token = vault.encrypt("s3cret!")
    assert vault.decrypt(token) == "s3cret!"
    # Fresh IV: the same plaintext twice -> different ciphertext (a dump
    # cannot even tell two entries share a password).
    assert vault.encrypt("same") != vault.encrypt("same")


def test_wrong_key_cannot_decrypt():
    token = vault.encrypt("secret-one")
    # Simulate a key rotation: derive with a different JWT secret.
    import base64
    import hashlib
    from cryptography.fernet import Fernet, InvalidToken
    other = Fernet(base64.urlsafe_b64encode(hashlib.pbkdf2_hmac(
        "sha256", b"other-secret", b"infrastructures-vault-v1",
        200_000, dklen=32)))
    with pytest.raises(InvalidToken):
        other.decrypt(token.encode())


# -- API ----------------------------------------------------------------------

async def test_create_list_reveal_and_ciphertext_at_rest(client):
    auth = await _login(client)
    created = await client.post("/passwords", headers=auth, json={
        "name": "GitLab", "login": "nico", "password": "hunter2!",
        "description": "self-hosted"})
    assert created.status_code == 201, created.text
    entry = created.json()
    assert "password" not in entry           # metadata only in lists

    listed = (await client.get("/passwords", headers=auth)).json()
    assert [e["name"] for e in listed] == ["GitLab"]

    reveal = await client.get(f"/passwords/{entry['id']}/reveal",
                              headers=auth)
    assert reveal.status_code == 200
    assert reveal.json()["password"] == "hunter2!"

    # AT REST: the plaintext is nowhere in the row, only a Fernet token.
    from app.core.db import PasswordEntryRecord, get_session_factory
    async with get_session_factory()() as db:
        row = await db.get(PasswordEntryRecord, entry["id"])
        assert "hunter2" not in row.password_cipher
        assert row.password_cipher.startswith("gAAAAA")  # Fernet token
        assert vault.decrypt(row.password_cipher) == "hunter2!"


async def test_tenant_link_and_filter(client):
    """Some secrets belong to a TENANT's world: the link rides on the
    DTOs, the list can filter by tenant, and the UPDATE semantics are
    explicit-presence (sending the key re-links, null clears it,
    OMITTING the key keeps the current tenant)."""
    auth = await _login(client)
    made = await client.post("/passwords", headers=auth, json={
        "name": "ESX cluster", "login": "root", "password": "hunter2!",
        "tenant_id": 7})
    assert made.status_code == 201, made.text
    assert made.json()["tenant_id"] == 7
    personal = await client.post("/passwords", headers=auth, json={
        "name": "GitLab", "login": "nico", "password": "hunter3!"})
    assert personal.json()["tenant_id"] is None

    # Tenant filter: only the tenant-linked entry matches; a personal
    # entry never does.
    listed = (await client.get("/passwords?tenant_id=7",
                              headers=auth)).json()
    assert [e["name"] for e in listed] == ["ESX cluster"]
    assert (await client.get("/passwords?tenant_id=8",
                            headers=auth)).json() == []

    # Omitting the key keeps the tenant; sending null CLEARS it.
    eid = made.json()["id"]
    kept = await client.put(f"/passwords/{eid}", headers=auth,
                            json={"name": "ESX cluster A"})
    assert kept.json()["tenant_id"] == 7
    cleared = await client.put(f"/passwords/{eid}", headers=auth,
                               json={"name": "ESX cluster A",
                                     "tenant_id": None})
    assert cleared.json()["tenant_id"] is None
    assert (await client.get("/passwords?tenant_id=7",
                             headers=auth)).json() == []


async def test_search_matches_non_secret_fields_only(client):
    auth = await _login(client)
    for name in ("GitLab", "Gitea", "grafana"):
        r = await client.post("/passwords", headers=auth,
                              json={"name": name, "login": "",
                                    "password": f"pw-{name}"})
        assert r.status_code == 201
    hits = (await client.get("/passwords", params={"q": "git"},
                             headers=auth)).json()
    assert {e["name"] for e in hits} == {"GitLab", "Gitea"}
    none = (await client.get("/passwords", params={"q": "pw-GitLab"},
                             headers=auth)).json()
    assert none == []  # the PASSWORD is not searchable — by design


async def test_update_reencrypts_only_when_password_changes(client):
    auth = await _login(client)
    entry = (await client.post("/passwords", headers=auth, json={
        "name": "Router", "login": "root", "password": "first-pw"})).json()
    from app.core.db import PasswordEntryRecord, get_session_factory

    async def cipher():
        async with get_session_factory()() as db:
            return (await db.get(PasswordEntryRecord,
                                 entry["id"])).password_cipher

    c1 = await cipher()
    r = await client.put(f"/passwords/{entry['id']}", headers=auth,
                         json={"name": "Box"})
    assert r.status_code == 200 and r.json()["name"] == "Box"
    assert await cipher() == c1        # no password change -> same token

    r = await client.put(f"/passwords/{entry['id']}", headers=auth,
                         json={"password": "second-pw"})
    assert r.status_code == 200
    c2 = await cipher()
    assert c2 != c1                    # re-encrypted with a fresh IV
    reveal = await client.get(f"/passwords/{entry['id']}/reveal",
                              headers=auth)
    assert reveal.json()["password"] == "second-pw"


async def test_entries_are_private_404_without_existence_leak(client):
    admin = await _login(client)
    await _create_user(client, admin, "alice", "Alice-password-123")
    alice = await _login(client, "alice", "Alice-password-123")
    entry = (await client.post("/passwords", headers=alice, json={
        "name": "alice-secret", "login": "a", "password": "top"})).json()

    # The ADMIN cannot see, reveal, edit or delete alice's entry — and
    # gets 404 everywhere (a 403 would confirm the id exists).
    assert (await client.get("/passwords", headers=admin)).json() == []
    for method, path in (("get", f"/passwords/{entry['id']}"),
                         ("get", f"/passwords/{entry['id']}/reveal"),
                         ("put", f"/passwords/{entry['id']}"),
                         ("delete", f"/passwords/{entry['id']}")):
        kwargs = {"json": {"name": "x"}} if method == "put" else {}
        r = await getattr(client, method)(path, headers=admin, **kwargs)
        assert r.status_code == 404, (method, r.status_code)
    # Alice still owns an untouched entry.
    assert (await client.get(f"/passwords/{entry['id']}/reveal",
                            headers=alice)).json()["password"] == "top"


async def test_every_reveal_is_audited(client):
    auth = await _login(client)
    entry = (await client.post("/passwords", headers=auth, json={
        "name": "Audited", "login": "", "password": "pw"})).json()
    for _ in range(2):
        await client.get(f"/passwords/{entry['id']}/reveal", headers=auth)
    audit = (await client.get("/audit", headers=auth)).json()
    actions = [a["action"] for a in audit
               if a.get("action") == "password_revealed"]
    assert len(actions) >= 2
    assert "password_entry_created" in [a["action"] for a in audit]


async def test_delete(client):
    auth = await _login(client)
    entry = (await client.post("/passwords", headers=auth, json={
        "name": "Temp", "login": "", "password": "pw"})).json()
    r = await client.delete(f"/passwords/{entry['id']}", headers=auth)
    assert r.status_code == 204
    assert (await client.get("/passwords", headers=auth)).json() == []
    assert (await client.get(f"/passwords/{entry['id']}/reveal",
                             headers=auth)).status_code == 404
