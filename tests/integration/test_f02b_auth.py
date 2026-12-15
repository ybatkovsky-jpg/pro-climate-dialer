import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from voice_studio.app import create_app
from voice_studio.auth import CSRF_COOKIE, SESSION_COOKIE, digest
from voice_studio.operator import bootstrap, password_hash
from voice_studio.storage import StudioDB, BASE_SCHEMA, MIGRATIONS

P = "/studio/api/v1"
PASSWORD = "synthetic-password"


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / "studio"
    root.mkdir(mode=0o700)
    db = StudioDB(root / "state.db",
                  protected=(tmp_path / "middleware.db", tmp_path / "staging.db"))
    db.initialize()
    org, user = bootstrap(db, "Demo", "owner", PASSWORD)
    with TestClient(create_app(db), base_url="https://localhost") as client:
        yield db, client, org, user


def sign_in(client, login="owner", password=PASSWORD, **kwargs):
    return client.post(P + "/auth/login", json={"login": login, "password": password}, **kwargs)


def csrf(client):
    return {"x-csrf-token": client.cookies.get(CSRF_COOKIE)}


def test_session_hash_cookie_flags_and_audit(setup):
    db, client, org, user = setup
    assert client.get(P + "/me").status_code == 401
    res = sign_in(client)
    assert res.status_code == 200
    token, anti = client.cookies.get(SESSION_COOKIE), client.cookies.get(CSRF_COOKIE)
    assert token and anti and token != anti
    cookie = next(x for x in res.headers.get_list("set-cookie") if x.startswith(SESSION_COOKIE))
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=strict" in cookie
    assert "Domain=" not in cookie and "Path=/" in cookie
    assert res.json() == {"status": "authenticated"}
    with db.connection() as conn:
        row = dict(conn.execute("SELECT * FROM sessions").fetchone())
        assert row["token_hash"] == digest(token) and row["csrf_hash"] == digest(anti)
        assert token not in str(row) and anti not in str(row)
        assert row["expires_at"] > int(time.time())
        assert conn.execute("SELECT outcome FROM audit_log WHERE action='login'").fetchone()[0] == "success"
    assert client.get(P + "/me").json()["id"] == user
    assert client.get(P + "/organizations").json()["items"] == [
        {"id": org, "name": "Demo", "role": "owner"}]


def test_csrf_and_origin_and_logout(setup):
    db, client, org, user = setup
    assert sign_in(client, headers={"Origin": "https://evil.example"}).status_code == 403
    assert sign_in(client).status_code == 200
    old = client.cookies.get(SESSION_COOKIE)
    assert client.post(P + "/auth/logout").status_code == 403
    assert client.post(P + "/auth/logout", headers={"x-csrf-token": "a"*43}).status_code == 403
    assert client.post(P + "/auth/logout", headers={**csrf(client), "Origin":"https://evil.example"}).status_code == 403
    assert client.get(P + "/me").status_code == 200
    assert client.post(P + "/auth/logout", headers=csrf(client)).status_code == 200
    assert client.get(P + "/me", headers={"Cookie": f"{SESSION_COOKIE}={old}"}).status_code == 401
    with db.connection() as conn:
        assert conn.execute("SELECT revoked_at FROM sessions").fetchone()[0] is not None


def test_rotation_and_reauthentication_revoke_old_tokens(setup):
    db, client, org, user = setup
    assert sign_in(client).status_code == 200
    old = client.cookies.get(SESSION_COOKIE)
    assert client.post(P + "/auth/rotate", headers=csrf(client)).status_code == 200
    newer = client.cookies.get(SESSION_COOKIE)
    assert old != newer
    with TestClient(create_app(db), base_url="https://localhost") as foreign:
        assert foreign.get(P + "/me", headers={"Cookie": f"{SESSION_COOKIE}={old}"}).status_code == 401
    assert sign_in(client).status_code == 200
    assert client.cookies.get(SESSION_COOKIE) != newer
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions WHERE revoked_at IS NULL").fetchone()[0] == 1


@pytest.mark.parametrize("reason", ["expired", "disabled"])
def test_expired_or_disabled_sessions_fail(setup, reason):
    db, client, org, user = setup
    assert sign_in(client).status_code == 200
    with db.connection(write=True) as conn:
        if reason == "expired":
            now = int(time.time())
            conn.execute("UPDATE sessions SET created_at=?,expires_at=?", (now-10, now-1))
        else:
            conn.execute("UPDATE users SET enabled=0 WHERE id=?", (user,))
    assert client.get(P + "/me").status_code == 401


def test_membership_filters_other_organizations(setup):
    db, client, org, user = setup
    with db.connection(write=True) as conn:
        conn.execute("INSERT INTO organizations VALUES(?,?)", (str(uuid4()), "Other"))
    assert sign_in(client).status_code == 200
    assert [r["id"] for r in client.get(P + "/organizations").json()["items"]] == [org]
    with db.connection(write=True) as conn:
        conn.execute("UPDATE memberships SET enabled=0 WHERE org_id=?", (org,))
    assert client.get(P + "/organizations").json() == {"items": []}


def test_durable_login_rate_limit_and_safe_errors(setup):
    db, client, org, user = setup
    for _ in range(5):
        response = sign_in(client, password="wrong-password")
        assert response.status_code == 401
        assert response.json()["code"] == "invalid_credentials"
    response = sign_in(client)
    assert response.status_code == 429
    assert response.json()["request_id"] == response.headers["X-Request-ID"]
    with TestClient(create_app(db), base_url="https://localhost") as restarted:
        assert sign_in(restarted).status_code == 429
    invalid = client.post(P + "/auth/login", json={"login":"owner","password":"PRIVATE","unexpected":"SECRET"})
    assert invalid.status_code == 422
    assert "PRIVATE" not in invalid.text and "SECRET" not in invalid.text
    with db.connection() as conn:
        assert "wrong-password" not in str([dict(row) for row in conn.execute("SELECT * FROM audit_log")])


def test_authenticated_mutation_rate_limit(setup):
    db, client, org, user = setup
    assert sign_in(client).status_code == 200
    with db.connection(write=True) as conn:
        conn.execute("INSERT INTO rate_limits VALUES(?,?,?)",
                     ("user:" + user, int(time.time()), 60))
    assert client.post(P + "/auth/rotate", headers=csrf(client)).status_code == 429
    assert client.get(P + "/me").status_code == 200


def test_upgrade_from_f02a_preserves_owner(tmp_path):
    root = tmp_path / "studio"
    root.mkdir(mode=0o700)
    protected = (tmp_path / "middleware.db", tmp_path / "staging.db")
    old = StudioDB(root / "state.db", protected=protected, migrations=(BASE_SCHEMA,))
    old.initialize()
    org, user = bootstrap(old, "Demo", "owner", PASSWORD)
    new = StudioDB(old.path, protected=protected)
    new.initialize()
    assert len(list(root.glob("*.backup"))) == 1
    with TestClient(create_app(new), base_url="https://localhost") as client:
        assert sign_in(client).status_code == 200
        assert client.get(P + "/me").json()["id"] == user
    with new.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)


def test_request_size_and_no_registration(setup):
    db, client, org, user = setup
    response = client.post(P + "/auth/login", content=b"x"*(1024*1024+1))
    assert response.status_code == 413
    assert client.post(P + "/register", json={}).status_code == 404
    assert client.get(P + "/health").headers["Cache-Control"] == "no-store"
