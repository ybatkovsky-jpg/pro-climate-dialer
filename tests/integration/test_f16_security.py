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


def mutation_cases(env, *, keys=None, templates=False):
    """Schema-valid inputs for every non-login mutation; no provider invocation."""
    from datetime import date, timedelta
    from tests.integration.test_f06_knowledge import card
    from tests.integration import test_f11_campaigns as f11, test_f12_experiments as f12
    from tests.integration import test_f14_proposals as f14
    from voice_studio import repositories as repo
    import time
    db,org,ids,profile,version=env
    with db.connection() as conn:
        v=repo.scoped_version(conn,ids["owner"],version)
        g=repo.verify_version(conn,v)
    uid=str(uuid4())
    dg="a"*64
    key={"scenario_id":g.scenario_id,"version_id":version,"profile_id":profile,
         "item_id":uid,"job_id":uid,"asset_id":uid,"campaign_id":uid,
         "experiment_id":uid,"pid":uid,"oid":uid}
    key.update(keys or {})
    cas={"expected_revision":g.revision,"expected_digest":dg}
    graph=g.model_dump(mode="json")
    graph["revision"]+=1
    kb=card(ids["owner"])
    arms=[dict(key=k,version_id=str(uuid4()),graph_digest=dg,manifest_digest=dg,
               weight=1,control=k=="A") for k in ("A","B")]
    proposal=f14.body(g,version,[uid])
    binding={"id":uid,"portal":"synthetic","external_org":"fixture"}
    operation=dict(operation_id=uid,binding_id=uid,portal="synthetic",external_org="fixture",
                   kind="read_deal",fields={"deal_id":"D1"})
    scope={"org_id":org}
    cases={
        "/auth/logout":{}, "/auth/rotate":{},
        "/voice-profiles":scope|{"label":"F16"},
        "/scenarios":scope|{"name":"F16"},
        "/scenarios/{scenario_id}/draft":{"expected_revision":g.revision,"graph":graph},
        "/scenarios/{scenario_id}/validate":{},
        "/scenarios/{scenario_id}/versions":cas,
        "/versions/{version_id}/approve":{"expected_digest":dg},
        "/knowledge/items":scope|{"card":kb},
        "/knowledge/items/{item_id}/draft":{"expected_revision":1,"card":kb},
        "/knowledge/items/{item_id}/validate":{},
        "/knowledge/items/{item_id}/versions":cas,
        "/knowledge/versions/{version_id}/approve":{"expected_digest":dg},
        "/generation/jobs":{"scenario_id":g.scenario_id,"voice_profile_id":profile,
            "expected_revision":g.revision,"idempotency_key":uid,"brief":{"goal":"Test","product":"Test","tone":"business"}},
        "/generation/jobs/{job_id}/apply":cas|{"alternative_id":"A"},
        "/generation/jobs/{job_id}/reject":{},
        "/recording/profiles/{profile_id}/consent":{"dictor_id":ids["dictor"],"expected_version":1,
            "reference":"Synthetic consent","signed_on":date.today().isoformat(),
            "expires_on":(date.today()+timedelta(days=1)).isoformat(),"confirmed":True},
        "/recording/profiles/{profile_id}/revoke":{"expected_version":1},
        "/recording/assignments":{"version_id":version,"utterance_id":g.utterances[0].id,"dictor_id":ids["dictor"]},
        "/audio/assets":None,
        "/audio/assets/{asset_id}/process":{},
        "/recording/versions/{version_id}/prepare":{},
        "/versions/{version_id}/publish-offline":{"expected_digest":dg,"expected_manifest_digest":dg},
        "/simulations":{"version_id":version,"turns":[]},
        "/campaigns":scope|{"version_id":version,"graph_digest":dg,"manifest_digest":dg,"draft":f11.draft()},
        "/campaigns/{campaign_id}/draft":cas|{"draft":f11.draft()},
        "/campaigns/{campaign_id}/contacts/import":{"contacts":[f11.basis()]},
        "/campaign-suppressions":scope|{"identity":"+12025550101","reason":"opt_out","evidence_ref":"Synthetic"},
        "/campaigns/{campaign_id}/runs":cas|{"request_key":uid,"mode":"dry_run"},
        "/experiments":scope|{"design":f12.design(arms)},
        "/experiments/{experiment_id}/assign":{"identity":"+12025550101","stratum":"north"},
        "/experiments/{experiment_id}/observe":f12.observation(101,int(time.time())),
        "/experiments/{experiment_id}/stop":{"evidence_ref":"Synthetic"},
        "/experience/events":scope|{"source":"offline_simulation","simulation_id":uid},
        "/experience/sample":scope|{"seed":"synthetic","limit":1},
        "/proposals":scope|{"proposal":proposal},
        "/proposals/{pid}/draft":cas|{"proposal":proposal},
        "/proposals/{pid}/submit":cas,
        "/proposals/{pid}/approve":{"expected_digest":dg},
        "/proposals/{pid}/reject":{"expected_digest":dg,"reason":"Synthetic"},
        "/crm/bindings":scope|{"binding":binding},
        "/crm/operations":scope|{"operation":operation},
        "/crm/operations/{oid}/readback":scope,
        "/crm/operations/{oid}/retry":scope,
        "/crm/reconcile":scope|{"operation":operation|{"kind":"reconcile","fields":{"deal_id":"D1"}}},
        "/crm/outcomes":scope|{"outcome":{"operation_id":uid,"binding_id":uid,"deal_id":"D1",
             "stage":"won","identity":"+12025550101","campaign_id":uid,"source":"manual_import",
             "amount_micro_rub":None,"occurred_at":int(time.time())}},
        "/crm/outcomes/{oid}/confirm":scope|{"expected_digest":dg},
    }
    mutations=[(m,p) for m,p,_,_ in ROUTES if m!="GET" and p!="/auth/login"]
    assert set(cases)=={p for _,p in mutations}
    for method,path in mutations:
        params={}
        if path.startswith("/recording/profiles/"):
            params={"org_id":org}
        if path=="/audio/assets":
            params={"assignment_id":uid,"idempotency_key":str(uuid4())}
        kwargs={"params":params}
        if cases[path] is None:
            kwargs["content"]=b"synthetic"
        else:
            kwargs["json"]=cases[path]
        yield method,path if templates else path.format(**key),kwargs


def test_all_mutations_reject_missing_wrong_and_foreign_csrf(env):
    db,org,ids,_,_=env
    with TestClient(create_app(db),base_url="https://localhost") as owner, TestClient(create_app(db),base_url="https://localhost") as other:
        signin(owner,"owner")
        foreign=signin(other,"manager")
        cases=list(mutation_cases(env))
        request_ids=set()
        for method,path,kwargs in cases:
            for headers in ({},{"x-csrf-token":"a"*43},foreign):
                r=owner.request(method,P+path,headers=headers,**kwargs)
                envelope(r,403,"csrf_failed")
                request_ids.add(r.headers["x-request-id"])
        assert len(request_ids)==len(cases)*3
        assert owner.get(P+"/me").status_code==200
        with db.connection() as conn:
            audits=list(conn.execute("SELECT actor_id,request_id FROM audit_log WHERE action='csrf' AND outcome='denied'"))
            assert {a["request_id"] for a in audits}==request_ids
            assert {a["actor_id"] for a in audits}=={ids["owner"]}


def test_rate_limits_login_and_mutation_isolation(env):
    from voice_studio import auth
    from fastapi import HTTPException
    db,org,ids,_,_=env
    # Exercise exact production buckets without repeated password hashing.
    for i in range(5):
        auth.rate_login(db,"synthetic-attacker","peer-one",str(uuid4()))
    with pytest.raises(HTTPException) as exc:
        auth.rate_login(db,"synthetic-attacker","peer-two",str(uuid4()))
    assert exc.value.status_code==429
    # Per-login exhaustion does not exhaust a different login at that peer.
    auth.rate_login(db,"owner","peer-two",str(uuid4()))
    for i in range(30):
        auth.rate_login(db,"synthetic-"+str(i),"peer-exhausted",str(uuid4()))
    with pytest.raises(HTTPException) as exc:
        auth.rate_login(db,"owner","peer-exhausted",str(uuid4()))
    assert exc.value.status_code==429
    # Shared peer exhaustion is a real residual DoS risk; a different peer works.
    auth.rate_login(db,"owner","peer-independent",str(uuid4()))
    for _ in range(60):
        auth.rate_mutation(db,{"user_id":ids["manager"]},str(uuid4()))
    with pytest.raises(HTTPException) as exc:
        auth.rate_mutation(db,{"user_id":ids["manager"]},str(uuid4()))
    assert exc.value.status_code==429
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"manager")
        envelope(c.post(P+"/scenarios",headers=h,json={"org_id":org,"name":"F16"}),429,"rate_limited")
        h=signin(c,"owner")
        assert c.post(P+"/scenarios",headers=h,json={"org_id":org,"name":"F16"}).status_code==201
    with db.connection() as conn:
        assert conn.execute("SELECT count(*) FROM audit_log WHERE outcome='rate_limited'").fetchone()[0]==4


def test_api_upload_limits_and_path_probes(env):
    from voice_studio.audio_formats import MAX_BYTES
    from tests.integration.test_f07_recording import assign,consent,upload,wav
    db,org,ids,profile,version=env
    with TestClient(create_app(db),base_url="https://localhost") as owner, TestClient(create_app(db),base_url="https://localhost") as d:
        h=signin(owner,"owner");hd=signin(d,"dictor")
        a=assign(owner,h,version,ids["dictor"])
        assert consent(owner,h,org,profile,ids["dictor"]).status_code==200
        envelope(d.post(P+"/audio/assets",params={"assignment_id":a["id"],"idempotency_key":str(uuid4())},
                    headers={**hd,"content-length":str(MAX_BYTES+1)},content=b"x"),413,"audio_too_large")
        envelope(upload(d,hd,a["id"],b"<html>not audio</html>",mime="text/html"),422,"audio_invalid")
        r=upload(d,hd,a["id"],wav());assert r.status_code==201,r.text
        asset=r.json()["id"]
        assert d.get(P+"/audio/assets/"+asset+"/original").content==wav()
        for path in ("/audio/assets/../original","/audio/assets/%2e%2e%2fstate.db/original",
                     "/audio/assets/%252e%252e%252fstate.db/original","/audio/assets/%2e%2e%5cstate.db/original",
                     "/audio/assets","/static/","/state.db","/audio/"):
            if path=="/audio/assets":
                # Collection requires a valid assignment, not a file directory.
                envelope(d.get(P+path),422,"invalid_request")
            else:
                r=d.get(P+path)
                assert r.status_code==404,(path,r.status_code)
        with TestClient(create_app(db),base_url="https://localhost") as other:
            signin(other,"foreign")
            for suffix in ("","/original","/pcm","/processing"):
                envelope(other.get(P+"/audio/assets/"+asset+suffix),404,"not_found")
        with TestClient(create_app(db),base_url="https://localhost") as second:
            signin(second,"second")
            envelope(second.get(P+"/audio/assets/"+asset+"/original"),404,"not_found")


# Reuse real F07/F10/F12 data, never insert fabricated publication or asset
# rows. One isolated fixture per role keeps permitted mutations independent.
from tests.integration.test_f09_duplex import ready
from tests.integration.test_f10_simulation import published
from tests.integration.test_f12_experiments import variants


@pytest.fixture(scope="function")
def matrix_data(env, published, variants):
    from tests.integration import test_f06_knowledge as f06, test_f11_campaigns as f11
    from tests.integration import test_f12_experiments as f12, test_f14_proposals as f14
    from tests.integration import test_f15_crm as f15
    from tests.integration.test_f13_experience import collect, event
    from voice_studio import repositories as repo
    db,org,ids,profile,version=env
    _,g,m=published
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        k=f06.create(c,h,org,f06.card(ids["owner"]))
        kv=f06.submit(c,h,k)
        draft,job_body=f06.scenario(c,h,org,profile)
        job=f11.expect(c.post(P+"/generation/jobs",headers=h,json=job_body),201)
        campaign=f11.create((c,h),env,published)
        contact=f11.basis(identity=f15.PHONE)
        f11.import_rows((c,h),campaign,[contact])
        f11.run((c,h),campaign,f11.request(campaign,"assign"))
        exp=f12.create((c,h),env,variants)
        assignment=f12.assign_api((c,h),exp,101)
        # F12's variants fixture advances the draft to arm B before this
        # fixture runs. F14 submit requires that current draft, not arm A.
        from voice_studio.graph import graph_digest
        base=next(a for a in variants if a["key"]=="B")
        with db.connection() as conn:
            base_row=repo.scoped_version(conn,ids["owner"],base["version_id"])
            current=repo.get_draft(conn,repo.scoped_scenario(conn,ids["owner"],g.scenario_id))
            base_graph=repo.verify_version(conn,base_row)
            assert current.revision==base_graph.revision
            assert graph_digest(current)==graph_digest(base_graph)==base["graph_digest"]
        ev=collect((c,h),org,[event(kind="unknown_question",segment="north",
            version_id=base["version_id"],graph_digest=base["graph_digest"],
            manifest_digest=base["manifest_digest"])])["items"][0]
        assert (ev["version_id"],ev["graph_digest"],ev["manifest_digest"]) == (
            base["version_id"],base["graph_digest"],base["manifest_digest"])
        proposal=f14.body(current,base["version_id"],[ev["id"]],
                          base_manifest_digest=base["manifest_digest"])
        assert proposal["base_graph_digest"]==base["graph_digest"]
        p=f14.create(c,h,org,proposal)
        b=f15.binding(c,h,org)
        outcome=f15.import_result(c,h,org,f15.outcome(b,campaign))
    with db.connection(write=True) as conn:
        asset=dict(conn.execute("""SELECT r.asset_id,r.assignment_id,a.utterance_id
            FROM recording_originals r JOIN recording_assignments a
            ON a.org_id=r.org_id AND a.id=r.assignment_id
            WHERE r.org_id=? AND a.version_id=? AND a.dictor_id=? LIMIT 1""",
            (org,version,ids["dictor"])).fetchone())
        v=repo.scoped_version(conn,ids["owner"],version)
        current=repo.get_draft(conn,repo.scoped_scenario(conn,ids["owner"],g.scenario_id))
        # Fixture setup must not consume the matrix's production rate budget.
        # Rate thresholds are independently exercised by the dedicated test.
        conn.execute("DELETE FROM rate_limits")
    return dict(keys=dict(scenario_id=g.scenario_id,version_id=version,profile_id=profile,
            item_id=k["id"],job_id=job["id"],asset_id=asset["asset_id"],campaign_id=campaign["id"],
            experiment_id=exp["id"],pid=p["id"],oid=outcome["operation_id"]),
        k=k,kv=kv,job=job,job_body=job_body,campaign=campaign,exp=exp,assignment=assignment,
        proposal=proposal,p=p,b=b,outcome=outcome,asset=asset,v=v,current=current,m=m,contact=contact)


@pytest.mark.parametrize("role",["owner","admin","manager","dictor","foreign"])
def test_rbac_route_matrix(env,matrix_data,role,record_property):
    """Every registered method/path, real scoped IDs, exact denied statuses.

    Allowed business-state conflicts are explicit, not treated as 2xx.
    Session routes have no organization scope. Foreign is an owner of a
    different organization. Owner/admin cannot upload as another recorder.
    """
    from tests.integration import test_f11_campaigns as f11, test_f12_experiments as f12
    from tests.integration import test_f15_crm as f15
    from tests.integration.test_f13_experience import event
    from tests.integration.test_f07_recording import wav
    db,org,ids,_,_=env
    d=matrix_data
    keys=d["keys"]
    raw={(m,p):kw for m,p,kw in mutation_cases(env,keys=keys,templates=True)}
    # Exact per-route business payloads. Stale CAS inputs deliberately leave
    # published graphs/consent untouched and still exercise authorization.
    stale={"expected_revision":1,"expected_digest":"a"*64}
    patch=d["current"].model_dump(mode="json")
    patch["revision"]+=1
    overrides={
        "/scenarios/{scenario_id}/draft":{"expected_revision":1,"graph":patch},
        "/knowledge/items/{item_id}/draft":{"expected_revision":999,"card":d["k"]["card"]},
        "/knowledge/items/{item_id}/versions":stale,
        "/knowledge/versions/{version_id}/approve":{"expected_digest":d["kv"]["digest"]},
        "/generation/jobs":d["job_body"]|{"idempotency_key":str(uuid4())},
        "/generation/jobs/{job_id}/apply":stale|{"alternative_id":"A"},
        "/recording/profiles/{profile_id}/revoke":{"expected_version":1},
        "/campaigns":{"org_id":org,"version_id":keys["version_id"],"graph_digest":d["m"]["graph_digest"],
             "manifest_digest":d["m"]["digest"],"draft":f11.draft()},
        "/campaigns/{campaign_id}/contacts/import":{"contacts":[d["contact"]]},
        "/campaigns/{campaign_id}/runs":f11.request(d["campaign"]),
        "/experiments":{"org_id":org,"design":d["exp"]["design"]},
        "/experiments/{experiment_id}/assign":{"identity":d["assignment"]["identity"],"stratum":"north"},
        "/experiments/{experiment_id}/observe":f12.observation(101,d["assignment"]["assigned_at"]),
        "/experience/events":{"org_id":org,"source":"manual_import","events":[
            event()]},
        "/proposals":{"org_id":org,"proposal":d["proposal"]},
        "/proposals/{pid}/draft":stale|{"proposal":d["proposal"]},
        "/proposals/{pid}/submit":{"expected_revision":d["p"]["revision"],"expected_digest":d["p"]["digest"]},
        "/proposals/{pid}/approve":{"expected_digest":"a"*64},
        "/proposals/{pid}/reject":{"expected_digest":"a"*64,"reason":"Synthetic"},
        # Exercise admission, not the unique-key conflict already covered by F15.
        "/crm/bindings":{"org_id":org,"binding":{"id":str(uuid4()),
            "portal":"synthetic-matrix","external_org":"fixture-matrix"}},
        "/crm/operations":{"org_id":org,"operation":f15.op(d["b"])},
        "/crm/reconcile":{"org_id":org,"operation":f15.op(d["b"],"reconcile",{"deal_id":"D1"})},
        "/crm/outcomes":{"org_id":org,"outcome":d["outcome"]["payload"]},
        "/crm/outcomes/{oid}/confirm":{"org_id":org,"expected_digest":d["outcome"]["digest"]},
    }
    # For version approval the knowledge version and scenario version IDs
    # are distinct. Route paths use the correct concrete object.
    conflicts={
        "/scenarios/{scenario_id}/draft","/scenarios/{scenario_id}/versions",
        "/versions/{version_id}/approve","/knowledge/items/{item_id}/draft",
        "/knowledge/items/{item_id}/versions","/generation/jobs/{job_id}/apply",
        "/recording/profiles/{profile_id}/consent","/recording/profiles/{profile_id}/revoke",
        "/versions/{version_id}/publish-offline","/campaigns/{campaign_id}/draft",
        "/proposals/{pid}/draft","/proposals/{pid}/approve","/proposals/{pid}/reject",
    }
    results=[]
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,role)
        # Read before mutations. Rotate/logout last; login already exercised.
        ordered=sorted(ROUTES,key=lambda row: 3 if row[1]=="/auth/logout" else 2 if row[1]=="/auth/rotate" else 0 if row[0]=="GET" else 1)
        for method,path,policy,scope in ordered:
            if path=="/auth/login":
                results.append((method,path,200,"fixture signin"))
                continue
            mapped=keys|({"version_id":d["kv"]["id"]} if path.startswith("/knowledge/versions/") else {})
            url=P+path.format(**mapped)
            kwargs={"params":{"org_id":org}} if scope=="O" or path in ("/recording/assignments","/crm/operations/{oid}","/recording/profiles/{profile_id}/consent") else {}
            if method=="GET":
                if path=="/generation/jobs":kwargs["params"]={"scenario_id":d["job"]["scenario_id"]}
                if path=="/audio/assets":kwargs["params"]={"assignment_id":d["asset"]["assignment_id"]}
                if path=="/recording/versions/{version_id}/audio":kwargs["params"]={"utterance_id":d["asset"]["utterance_id"]}
            else:
                kwargs=raw[(method,path)].copy()
                if path in overrides:kwargs["json"]=overrides[path]
                if path=="/audio/assets":
                    kwargs={"params":{"assignment_id":d["asset"]["assignment_id"],"idempotency_key":str(uuid4())},"content":wav()}
            r=c.request(method,url,headers=h,**kwargs)
            if role=="foreign" and scope not in ("P","S"):
                envelope(r,404,"not_found")
            elif policy in ROLES and role not in ROLES[policy]:
                envelope(r,403,"forbidden")
            elif path=="/audio/assets" and method=="POST" and role in ("owner","admin"):
                envelope(r,404,"not_found")
            elif method!="GET" and path in conflicts:
                assert r.status_code==409,(role,method,path,r.text)
                assert r.json()["code"] in ("revision_conflict","digest_conflict","invalid_state")
            else:
                assert 200<=r.status_code<300,(role,method,path,r.text)
            if path=="/crm/bindings" and method=="POST" and role in ("owner","admin"):
                assert r.status_code==201
                assert r.json()["portal"]=="synthetic-matrix"
                assert r.json()["external_org"]=="fixture-matrix"
            if path=="/proposals/{pid}/submit" and role in ("owner","admin","manager"):
                assert r.json()["status"]=="submitted"
            results.append((method,path,r.status_code,r.json().get("code") if r.status_code>=400 else "allowed"))
            if path=="/auth/rotate":h={"x-csrf-token":c.cookies.get(CSRF_COOKIE)}
    assert len(results)==96
    record_property("rbac_matrix",str(results))


def test_error_envelopes_do_not_echo_sensitive_inputs(env,caplog):
    from voice_studio import auth
    db,org,ids,_,version=env
    marker="F16_PRIVATE_SENTINEL_TOKEN"
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        cases=[
            (c.get(P+"/health",headers={"Host":marker+".invalid"}),400,"invalid_request"),
            (c.post(P+"/scenarios",json={"org_id":org,"name":marker}),403,"csrf_failed"),
            (c.get(P+"/missing-"+marker),404,"not_found"),
            (c.put(P+"/health",json={"marker":marker}),405,"method_not_allowed"),
            (c.post(P+"/versions/"+version+"/approve",headers=h,json={"expected_digest":"0"*64}),409,"digest_conflict"),
            (c.post(P+"/scenarios",headers={**h,"content-length":"1048577"},content=marker),413,"body_too_large"),
            (c.post(P+"/scenarios",headers=h,json={"org_id":marker,"name":marker}),422,"invalid_request"),
        ]
        for _ in range(60):
            try:auth.rate_mutation(db,{"user_id":ids["owner"]},str(uuid4()))
            except Exception as exc:
                assert getattr(exc,"status_code",None)==429
                break
        cases.append((c.post(P+"/scenarios",headers=h,json={"org_id":org,"name":marker}),429,"rate_limited"))
        with TestClient(create_app(db),base_url="https://localhost") as anon:
            cases.append((anon.get(P+"/me"),401,"unauthenticated"))
        for r,status,code in cases:
            envelope(r,status,code)
            assert marker not in r.text and "Traceback" not in r.text
        assert marker not in caplog.text
