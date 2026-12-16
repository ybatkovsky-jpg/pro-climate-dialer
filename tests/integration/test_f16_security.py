"""F16 route contract and API security perimeter regression (offline only).

Policies are explicit, not generated from the implementation under test.
A = all organization roles; E = owner/admin/manager; L = owner/admin;
R = owner/admin/dictor with own-assignment restrictions where applicable.
S = session only; P = public. Every mutation except login requires CSRF.
"""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from voice_studio.app import create_app
from voice_studio.auth import CSRF_COOKIE, SESSION_COOKIE
from tests.integration.test_f07_recording import env, signin, P

# Method, relative path, role policy, scope. O=org, I=object, M=mixed,
# U=own assignment, S=session, P=public. No implicit live routes.
POLICY = """
GET /health P P
POST /auth/login P P
POST /auth/logout S S
POST /auth/rotate S S
GET /me S S
GET /organizations S S
GET /voice-profiles A O
POST /voice-profiles E O
GET /scenarios/{scenario_id}/versions A I
GET /scenarios A O
POST /scenarios E O
GET /scenarios/{scenario_id} A I
PATCH /scenarios/{scenario_id}/draft E I
POST /scenarios/{scenario_id}/validate A I
POST /scenarios/{scenario_id}/versions E I
POST /versions/{version_id}/approve L I
GET /knowledge/items E O
GET /knowledge/approved E O
POST /knowledge/items E O
GET /knowledge/items/{item_id} E I
PATCH /knowledge/items/{item_id}/draft E I
POST /knowledge/items/{item_id}/validate E I
GET /knowledge/items/{item_id}/versions E I
POST /knowledge/items/{item_id}/versions E I
POST /knowledge/versions/{version_id}/approve L I
POST /generation/jobs E M
GET /generation/jobs E I
GET /generation/jobs/{job_id} E I
POST /generation/jobs/{job_id}/apply E I
POST /generation/jobs/{job_id}/reject E I
GET /recording/people L O
GET /recording/versions L O
GET /recording/versions/{version_id}/utterances L I
GET /recording/profiles/{profile_id}/consent L M
POST /recording/profiles/{profile_id}/consent L M
POST /recording/profiles/{profile_id}/revoke L M
GET /recording/assignments R U
POST /recording/assignments L M
GET /audio/assets R U
POST /audio/assets R U
GET /audio/assets/{asset_id} R U
GET /audio/assets/{asset_id}/original R U
POST /audio/assets/{asset_id}/process L I
GET /audio/assets/{asset_id}/pcm R U
GET /audio/assets/{asset_id}/processing R U
GET /recording/versions/{version_id}/audio L I
GET /recording/versions/{version_id}/manifest L I
POST /recording/versions/{version_id}/prepare L I
POST /versions/{version_id}/publish-offline L I
GET /versions/{version_id}/publication L I
GET /publications L O
POST /simulations L I
GET /simulations L O
GET /campaigns E O
POST /campaigns L M
GET /campaigns/{campaign_id} E I
PATCH /campaigns/{campaign_id}/draft L I
POST /campaigns/{campaign_id}/contacts/import L I
GET /campaigns/{campaign_id}/contacts E I
GET /campaign-suppressions E O
POST /campaign-suppressions L O
POST /campaigns/{campaign_id}/runs L I
GET /campaigns/{campaign_id}/runs E I
GET /campaigns/{campaign_id}/assignments E I
GET /experiments E O
POST /experiments L M
GET /experiments/{experiment_id} E I
POST /experiments/{experiment_id}/assign L I
GET /experiments/{experiment_id}/assignments E I
POST /experiments/{experiment_id}/observe L I
POST /experiments/{experiment_id}/stop L I
GET /experiments/{experiment_id}/report E I
POST /experience/events L M
GET /experience/events E O
GET /experience/analytics E O
POST /experience/sample L O
GET /proposals/bases E O
GET /proposals E O
GET /proposals/{pid} E I
POST /proposals E M
PATCH /proposals/{pid}/draft E I
POST /proposals/{pid}/submit E I
POST /proposals/{pid}/approve L I
POST /proposals/{pid}/reject L I
GET /crm/bindings E O
POST /crm/bindings L O
GET /crm/operations E O
POST /crm/operations L M
GET /crm/operations/{oid} E M
POST /crm/operations/{oid}/readback L M
POST /crm/operations/{oid}/retry L M
POST /crm/reconcile L M
GET /crm/outcomes E O
POST /crm/outcomes L M
POST /crm/outcomes/{oid}/confirm L M
GET /crm/finance/report E O
"""
ROUTES = [tuple(line.split()) for line in POLICY.strip().splitlines()]
ROLES = {"A": {"owner", "admin", "manager", "dictor"},
         "E": {"owner", "admin", "manager"},
         "L": {"owner", "admin"},
         "R": {"owner", "admin", "dictor"}}


def test_exact_studio_route_inventory(env):
    app = create_app(env[0])
    actual = {(method, route.path) for route in app.routes for method in route.methods}
    expected = {(method, P + path) for method, path, _, _ in ROUTES}
    assert len(ROUTES) == len(expected) == 96
    assert actual == expected
    assert app.debug is False
    assert app.docs_url is None and app.redoc_url is None and app.openapi_url is None


def envelope(r, status, code):
    assert r.status_code == status, r.text
    value = r.json()
    assert set(value) == {"code", "request_id"}
    assert value["code"] == code
    assert value["request_id"] == r.headers["x-request-id"]
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert "microphone=()" in r.headers["permissions-policy"]


def test_api_boundary_errors_and_method_misuse(env):
    with TestClient(create_app(env[0]), base_url="https://localhost") as c:
        envelope(c.get(P + "/health", headers={"Host": "attacker.invalid"}), 400, "invalid_request")
        envelope(c.get(P + "/health", headers={"Host": "127x0x0x1"}), 400, "invalid_request")
        assert c.get(P + "/health", headers={"Host": "localhost:8081"}).status_code == 200
        envelope(c.get(P + "/missing"), 404, "not_found")
        r = c.post(P + "/health", json={})
        envelope(r, 405, "method_not_allowed")
        assert "GET" in r.headers["allow"]
        for path in ("/docs", "/redoc", "/openapi.json", "/debug", P+"/live", P+"/esl", P+"/originate", P+"/worker"):
            envelope(c.get(path), 404, "not_found")
        envelope(c.get(P+"/me"), 401, "unauthenticated")
        envelope(c.post(P+"/auth/login", json={"login":"secret-path", "password":"TOKEN_DO_NOT_ECHO", "extra":"private"}), 422, "invalid_request")
        envelope(c.post(P+"/auth/login", content=b"{", headers={"content-type":"application/json"}), 422, "invalid_request")
        envelope(c.post(P+"/auth/login", content=b"x", headers={"content-length":"1048577"}), 413, "body_too_large")
        envelope(c.post(P+"/auth/login", content=b"x", headers={"transfer-encoding":"chunked"}), 400, "invalid_request")


def test_org_read_matrix_and_foreign_scope(env):
    db, org, _, _, _ = env
    # Org list endpoints admit no arbitrary object IDs or business mutations.
    paths = [(path, role) for method,path,role,scope in ROUTES
             if method=="GET" and (scope=="O" or path=="/recording/assignments")]
    assert len(paths) >= 20
    with db.connection() as conn:
        foreign = conn.execute("SELECT id FROM organizations WHERE id!=?",(org,)).fetchone()[0]
    for role in ("owner","admin","manager","dictor"):
        with TestClient(create_app(db),base_url="https://localhost") as c:
            signin(c,role)
            for path,policy in paths:
                r=c.get(P+path,params={"org_id":org})
                if role in ROLES[policy]:
                    assert r.status_code==200,(role,path,r.text)
                else:
                    envelope(r,403,"forbidden")
                envelope(c.get(P+path,params={"org_id":foreign}),404,"not_found")


def test_session_rotation_revocation_and_csrf(env):
    db,org,_,_,_=env
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        old=c.cookies.get(SESSION_COOKIE)
        old_csrf=c.cookies.get(CSRF_COOKIE)
        body={"org_id":org,"name":"F16 synthetic"}
        for headers in ({}, {"x-csrf-token":"a"*43}, {**h,"origin":"https://attacker.invalid"},
                        {**h,"sec-fetch-site":"cross-site"}):
            envelope(c.post(P+"/scenarios",json=body,headers=headers),403,"csrf_failed")
        assert c.post(P+"/auth/rotate",headers=h,json={}).status_code==200
        assert c.cookies.get(SESSION_COOKIE)!=old
        assert c.cookies.get(CSRF_COOKIE)!=old_csrf
        envelope(c.post(P+"/scenarios",json=body,headers=h),403,"csrf_failed")
        with TestClient(create_app(db),base_url="https://localhost") as stale:
            stale.cookies.set(SESSION_COOKIE,old)
            envelope(stale.get(P+"/me"),401,"unauthenticated")
        h={"x-csrf-token":c.cookies.get(CSRF_COOKIE)}
        assert c.post(P+"/auth/logout",headers=h,json={}).status_code==200
        envelope(c.get(P+"/me"),401,"unauthenticated")


def test_object_idor_scenario_and_recording(env):
    db,org,ids,profile,version=env
    with db.connection() as conn:
        scenario=conn.execute("SELECT scenario_id FROM scenario_versions WHERE id=?",(version,)).fetchone()[0]
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"foreign")
        for path in (f"/scenarios/{scenario}",f"/scenarios/{scenario}/versions",
                     f"/recording/versions/{version}/utterances",f"/recording/versions/{version}/manifest",
                     f"/recording/profiles/{profile}/consent?org_id={org}"):
            envelope(c.get(P+path),404,"not_found")
        envelope(c.post(P+f"/versions/{version}/approve",headers=h,json={"expected_digest":"a"*64}),404,"not_found")
        envelope(c.get(P+"/audio/assets/"+str(uuid4())+"/original"),404,"not_found")
