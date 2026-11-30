"""Chantier 2 — the job secret vault (P6: never readable by a human).

Acceptance: no endpoint ever returns a plaintext; update REPLACES the
secret; delete is blocked while a link exists; a DB dump holds only
Fernet ciphertext; the personal /passwords vault is untouched.
"""

from __future__ import annotations

from httpx2 import AsyncClient

from jobs_helpers import audit_actions

PLAINTEXT = "s3cr3t-value-DO-NOT-LEAK-42"


async def _create_secret(client: AsyncClient, admin_auth: dict, name: str = "deploy-key",
                         secret: str = PLAINTEXT) -> dict:
    resp = await client.post("/job-secrets",
                             json={"name": name, "secret": secret,
                                   "description": "test secret"},
                             headers=admin_auth)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_crud_and_no_plaintext_ever_returned(client: AsyncClient, admin_auth: dict):
    created = await _create_secret(client, admin_auth)
    assert created["name"] == "deploy-key"
    assert "ciphertext" not in created
    assert PLAINTEXT not in str(created)

    # list + get: metadata only, the plaintext appears NOWHERE in the payloads
    for path in ("/job-secrets", f"/job-secrets/{created['id']}"):
        resp = await client.get(path, headers=admin_auth)
        assert resp.status_code == 200
        assert PLAINTEXT not in resp.text
        assert "ciphertext" not in resp.text

    # update REPLACES the secret (old plaintext not returned either)
    resp = await client.patch(f"/job-secrets/{created['id']}",
                              json={"secret": "rotated-value-99"},
                              headers=admin_auth)
    assert resp.status_code == 200
    assert PLAINTEXT not in resp.text and "rotated-value-99" not in resp.text

    # reads require admin: a plain user gets 403
    # (register a user via admin API)
    reg = await client.post("/users", json={"username": "bob", "password": "Bob-Passw0rd!x",
                                            "role": "user"}, headers=admin_auth)
    assert reg.status_code in (200, 201), reg.text
    login = await client.post("/auth/login", json={"username": "bob", "password": "Bob-Passw0rd!x"})
    bob = {"Authorization": f"Bearer {login.json()['access_token']}"}
    resp = await client.get("/job-secrets", headers=bob)
    assert resp.status_code == 403


async def test_ciphertext_at_rest_is_fernet_not_plaintext(client: AsyncClient, admin_auth: dict):
    """A full DB dump must not reveal the plaintext: read the raw row."""
    await _create_secret(client, admin_auth, name="dump-check")
    from app.core.db import JobSecretRecord, get_session_factory
    async with get_session_factory()() as session:
        rec = (await session.scalars(
            __import__("sqlalchemy").select(JobSecretRecord))).first()
        assert rec.ciphertext != PLAINTEXT
        assert PLAINTEXT not in rec.ciphertext
        assert rec.ciphertext.startswith("gAAAAA")  # Fernet token
        # and the vault layer can decrypt it back (the delivery path)
        from app.core import vault
        assert vault.decrypt(rec.ciphertext) == PLAINTEXT


async def test_delete_blocked_while_linked(client: AsyncClient, admin_auth: dict):
    secret = await _create_secret(client, admin_auth, name="linked")
    link = await client.post("/job-secret-links",
                             json={"job_type": "demo.sleep", "secret_id": secret["id"]},
                             headers=admin_auth)
    assert link.status_code == 201, link.text
    resp = await client.delete(f"/job-secrets/{secret['id']}", headers=admin_auth)
    assert resp.status_code == 409
    # after unlinking, delete works
    await client.delete(f"/job-secret-links/{link.json()['id']}", headers=admin_auth)
    resp = await client.delete(f"/job-secrets/{secret['id']}", headers=admin_auth)
    assert resp.status_code == 204
    actions = await audit_actions(client, admin_auth)
    assert "job_secret_created" in actions
    assert "job_secret_linked" in actions
    assert "job_secret_unlinked" in actions
    assert "job_secret_deleted" in actions


async def test_link_matrix_crud_and_dupe(client: AsyncClient, admin_auth: dict):
    s1 = await _create_secret(client, admin_auth, name="s1", secret="v1")
    await _create_secret(client, admin_auth, name="s2", secret="v2")
    r = await client.post("/job-secret-links",
                          json={"job_type": "demo.sleep", "secret_id": s1["id"]},
                          headers=admin_auth)
    assert r.status_code == 201
    # duplicate link -> 409
    r = await client.post("/job-secret-links",
                          json={"job_type": "demo.sleep", "secret_id": s1["id"]},
                          headers=admin_auth)
    assert r.status_code == 409
    # unknown secret -> 404
    r = await client.post("/job-secret-links",
                          json={"job_type": "demo.sleep", "secret_id": 9999},
                          headers=admin_auth)
    assert r.status_code == 404
    # list shows the matrix with the secret NAME (never the value)
    resp = await client.get("/job-secret-links", headers=admin_auth)
    rows = resp.json()
    assert any(x["job_type"] == "demo.sleep" and x["secret_id"] == s1["id"]
               and x["secret_name"] == "s1" for x in rows)
    assert "v1" not in resp.text and "v2" not in resp.text


async def test_personal_vault_untouched(client: AsyncClient, admin_auth: dict):
    """The personal /passwords endpoint still works and reveals on purpose —
    the job vault is a separate domain (P6) and must not interfere."""
    resp = await client.post("/passwords",
                             json={"name": "perso", "login": "me", "password": "perso-pw"},
                             headers=admin_auth)
    assert resp.status_code == 201
    entry_id = resp.json()["id"]
    resp = await client.get(f"/passwords/{entry_id}/reveal", headers=admin_auth)
    assert resp.status_code == 200
    assert resp.json()["password"] == "perso-pw"
    # job-secrets list does NOT contain the personal entry
    resp = await client.get("/job-secrets", headers=admin_auth)
    assert all(s["name"] != "perso" for s in resp.json())
