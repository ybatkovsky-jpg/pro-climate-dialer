"""Studio authentication and authorization; no network or legacy state."""
from hashlib import sha256
import hmac
import re
import secrets
from threading import BoundedSemaphore
import time
from uuid import uuid4

from fastapi import HTTPException, Request

from .operator import LOGIN, verify_password

SESSION_COOKIE = "__Host-studio-session"
CSRF_COOKIE = "__Host-studio-csrf"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)
TTL = 8 * 60 * 60
DUMMY_PASSWORD_HASH = "scrypt-v1:" + "00"*16 + ":" + "00"*32
HASH_SLOTS = BoundedSemaphore(2)


def digest(value):
    return sha256(value.encode("ascii")).hexdigest()


def valid_token(value):
    return isinstance(value, str) and TOKEN.fullmatch(value) is not None


def audit(conn, request_id, action, outcome, *, org_id=None, actor_id=None, entity_id=None):
    conn.execute("INSERT INTO audit_log VALUES(?,?,?,?,?,?,?,?)",
                 (str(uuid4()), org_id, actor_id, action, entity_id, outcome,
                  int(time.time()), request_id))


def _limit(conn, bucket, maximum, now, period):
    # Fixed window using server time. Do not clear the bucket on a failed login.
    row = conn.execute("SELECT window_start,attempts FROM rate_limits WHERE bucket=?",
                       (bucket,)).fetchone()
    if row and now < row["window_start"] + period:
        if row["attempts"] >= maximum:
            return False
        conn.execute("UPDATE rate_limits SET attempts=attempts+1 WHERE bucket=?", (bucket,))
    else:
        conn.execute("""INSERT INTO rate_limits VALUES(?,?,1)
            ON CONFLICT(bucket) DO UPDATE SET window_start=excluded.window_start, attempts=1""",
            (bucket, now))
    return True


def rate_login(store, login, peer, request_id):
    now = int(time.time())
    with store.connection(write=True) as conn:
        # Count peer first to bound cardinality and expensive password checks.
        conn.execute("DELETE FROM rate_limits WHERE window_start < ?", (now - 3600,))
        peer_ok = _limit(conn, "peer:" + sha256(peer.encode()).hexdigest(), 30, now, 300)
        login_ok = peer_ok and _limit(conn, "login:" + digest(login), 5, now, 300)
        if not login_ok:
            audit(conn, request_id, "login", "rate_limited")
    if not login_ok:
        raise HTTPException(429, "rate_limited")


def rate_mutation(store, principal, request_id):
    now = int(time.time())
    with store.connection(write=True) as conn:
        ok = _limit(conn, "user:" + principal["user_id"], 60, now, 60)
        if not ok:
            audit(conn, request_id, "mutation", "rate_limited", actor_id=principal["user_id"])
    if not ok:
        raise HTTPException(429, "rate_limited")


def check_origin(request):
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        raise HTTPException(403, "csrf_failed")
    expected = f"{request.url.scheme}://{request.url.netloc}"
    if origin is not None and origin != expected:
        raise HTTPException(403, "csrf_failed")


def issue(conn, user_id, now):
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    # First MVP permits one active browser session per account. New login
    # or explicit rotation invalidates every older credential for the account.
    conn.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                 (now, user_id))
    conn.execute("INSERT INTO sessions VALUES(?,?,?,?,?,NULL)",
                 (digest(token), user_id, digest(csrf), now, now + TTL))
    return token, csrf


def set_cookies(response, token, csrf):
    response.set_cookie(SESSION_COOKIE, token, max_age=TTL, secure=True,
                        httponly=True, samesite="strict", path="/")
    response.set_cookie(CSRF_COOKIE, csrf, max_age=TTL, secure=True,
                        httponly=False, samesite="strict", path="/")


def clear_cookies(response):
    response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True,
                           samesite="strict", path="/")
    response.delete_cookie(CSRF_COOKIE, secure=True, httponly=False,
                           samesite="strict", path="/")


def principal(conn, request, *, mutation=False):
    token = request.cookies.get(SESSION_COOKIE)
    if not valid_token(token):
        raise HTTPException(401, "unauthenticated")
    row = conn.execute("""SELECT s.token_hash,s.user_id,s.csrf_hash,s.expires_at,u.login
        FROM sessions s JOIN users u ON u.id=s.user_id
        WHERE s.token_hash=? AND s.revoked_at IS NULL AND s.expires_at>? AND u.enabled=1""",
        (digest(token), int(time.time()))).fetchone()
    if row is None:
        raise HTTPException(401, "unauthenticated")
    if mutation:
        check_origin(request)
        csrf = request.headers.get("x-csrf-token")
        cookie = request.cookies.get(CSRF_COOKIE)
        if (not valid_token(csrf) or not valid_token(cookie)
                or not hmac.compare_digest(csrf, cookie)
                or not hmac.compare_digest(digest(csrf), row["csrf_hash"])):
            raise HTTPException(403, "csrf_failed")
    return dict(row)


def membership(conn, user_id, org_id, *, roles=None):
    row = conn.execute("""SELECT m.role FROM memberships m JOIN organizations o ON o.id=m.org_id
        JOIN users u ON u.id=m.user_id WHERE m.user_id=? AND m.org_id=?
        AND m.enabled=1 AND u.enabled=1""", (user_id, org_id)).fetchone()
    if row is None:
        raise HTTPException(404, "not_found")
    if roles is not None and row["role"] not in roles:
        raise HTTPException(403, "forbidden")
    return row["role"]


def organizations(conn, user_id):
    return [dict(row) for row in conn.execute("""SELECT o.id,o.name,m.role FROM organizations o
        JOIN memberships m ON m.org_id=o.id JOIN users u ON u.id=m.user_id
        WHERE m.user_id=? AND m.enabled=1 AND u.enabled=1 ORDER BY o.id""", (user_id,))]


def login(store, request: Request, login_name, password):
    check_origin(request)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(422, "invalid_request")
    if not LOGIN.fullmatch(login_name):
        raise HTTPException(422, "invalid_request")
    rid = request.state.request_id
    peer = request.client.host if request.client else "unknown"
    rate_login(store, login_name, peer, rid)
    with store.connection() as conn:
        user = conn.execute("SELECT id,password_hash,enabled FROM users WHERE login=?",
                            (login_name,)).fetchone()
    if not HASH_SLOTS.acquire(blocking=False):
        raise HTTPException(429, "rate_limited")
    try:
        valid = verify_password(password, user["password_hash"] if user else DUMMY_PASSWORD_HASH)
    finally:
        HASH_SLOTS.release()
    result = None
    with store.connection(write=True) as conn:
        # Re-read after the costly hash; concurrent disable or password reset
        # must not authenticate an obsolete credential.
        current = conn.execute("SELECT id,password_hash,enabled FROM users WHERE login=?",
                               (login_name,)).fetchone()
        if (valid and user and current and current["enabled"] and
                current["id"] == user["id"] and current["password_hash"] == user["password_hash"]):
            result = issue(conn, current["id"], int(time.time()))
            audit(conn, rid, "login", "success", actor_id=current["id"])
        else:
            audit(conn, rid, "login", "denied")
    if result is None:
        raise HTTPException(401, "invalid_credentials")
    return result
