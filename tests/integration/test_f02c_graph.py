"""F02c graph and repository integration regressions."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from voice_studio.app import create_app
from voice_studio.auth import CSRF_COOKIE
from voice_studio.graph import Graph, canonical_graph, graph_digest, validate_graph
from voice_studio.operator import bootstrap, password_hash
from voice_studio.storage import StudioDB, BASE_SCHEMA, AUTH_SCHEMA, MIGRATIONS
from voice_studio import repositories as repo

P = "/studio/api/v1"
PW = "synthetic-password"


def graph_for(scenario_id, profile_id, revision=2):
    return {
        "schema_version": 1, "scenario_id": scenario_id, "revision": revision,
        "entry": "hello", "voice_profile_id": profile_id,
        "nodes": [
            {"id":"hello","type":"say","utterance_id":"hello","next":"ask"},
            {"id":"ask","type":"ask","utterance_id":"question",
             "routes":[{"intent":"yes","target":"finish"},{"intent":"repeat","target":"ask"}],
             "fallback":"finish","captures":[{"field":"area","type":"number"}]},
            {"id":"finish","type":"end","outcome":"completed","utterance_id":"bye"},
            {"id":"no","type":"end","outcome":"declined","utterance_id":"bye"},
            {"id":"stop","type":"end","outcome":"do_not_contact_requested"},
            {"id":"safe","type":"end","outcome":"unsafe"},
        ],
        "global_routes":{"opt_out":"stop","refusal":"no","unsafe":"safe"},
        "utterances":[{"id":"hello","text":"Здравствуйте!"},
                      {"id":"question","text":"Подскажите площадь."},
                      {"id":"bye","text":"Спасибо!"}],
    }


def test_canonical_digest_independent_of_order_and_unicode():
    a = graph_for(str(uuid4()), str(uuid4()))
    a["utterances"][0]["text"] = "Cafe\u0301"
    b = deepcopy(a)
    b["utterances"][0]["text"] = "Café"
    b["utterances"].reverse()
    b["nodes"][1]["routes"].reverse()
    b["nodes"].reverse()
    ga, gb = Graph.model_validate(a), Graph.model_validate(b)
    assert not validate_graph(ga)
    assert canonical_graph(ga) == canonical_graph(gb)
    assert graph_digest(ga) == graph_digest(gb)
    b["revision"] += 1
    assert graph_digest(Graph.model_validate(b)) != graph_digest(ga)


@pytest.mark.parametrize("kind", ["unknown_field","bool_version","invalid_revision","control_text","bad_uuid","oversize"])
def test_strict_graph_schema(kind):
    data = graph_for(str(uuid4()), str(uuid4()))
    if kind == "unknown_field":
        data["nodes"][0]["exec"] = "not allowed"
    elif kind == "bool_version":
        data["schema_version"] = True
    elif kind == "invalid_revision":
        data["revision"] = "2"
    elif kind == "control_text":
        data["utterances"][0]["text"] = "hello\x00world"
    elif kind == "bad_uuid":
        data["scenario_id"] = "not-a-uuid"
    else:
        data["nodes"] *= 40
    with pytest.raises(ValidationError):
        Graph.model_validate(data)


@pytest.mark.parametrize("kind,code", [
    ("missing_target","unknown_target"), ("duplicate","duplicate_node"),
    ("loop","nonterminating_default"), ("unreachable","unreachable_node"),
    ("missing_utterance","missing_utterance"), ("override","overrides_global_event"),
    ("wrong_global","invalid_global_unsafe"), ("missing_profile","missing_voice_profile"),
    ("duplicate_intent","invalid_intent_routes"), ("capture","duplicate_capture")])
def test_graph_semantic_errors(kind, code):
    data = graph_for(str(uuid4()), str(uuid4()))
    if kind == "missing_target":
        data["nodes"][0]["next"] = "gone"
    elif kind == "duplicate":
        data["nodes"].append(deepcopy(data["nodes"][0]))
    elif kind == "loop":
        data["nodes"][1]["fallback"] = "ask"
    elif kind == "unreachable":
        data["nodes"].append({"id":"orphan","type":"end","outcome":"unsafe"})
    elif kind == "missing_utterance":
        data["utterances"].pop()
    elif kind == "override":
        data["nodes"][1]["routes"][0]["intent"] = "opt_out"
    elif kind == "wrong_global":
        data["global_routes"]["unsafe"] = "finish"
    elif kind == "missing_profile":
        data["voice_profile_id"] = None
    elif kind == "duplicate_intent":
        data["nodes"][1]["routes"].append({"intent":"yes","target":"ask"})
    else:
        data["nodes"][1]["captures"].append({"field":"area","type":"text"})
    assert code in {i["code"] for i in validate_graph(Graph.model_validate(data))}


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "studio"
    root.mkdir(mode=0o700)
    db = StudioDB(root / "state.db", protected=(tmp_path/"middleware.db", tmp_path/"staging.db"))
    db.initialize()
    org, owner = bootstrap(db, "Demo", "owner", PW)
    other, manager, dictor, foreign = [str(uuid4()) for _ in range(4)]
    encoded = password_hash(PW)
    with db.connection(write=True) as conn:
        conn.execute("INSERT INTO organizations VALUES(?,?)", (other,"Other"))
        for uid, name, oid, role in [(manager,"manager",org,"manager"),
                (dictor,"dictor",org,"dictor"), (foreign,"foreign",other,"owner")]:
            conn.execute("INSERT INTO users VALUES(?,?,?,1)", (uid,name,encoded))
            conn.execute("INSERT INTO memberships VALUES(?,?,?,1)", (oid,uid,role))
        profile = repo.create_voice_profile(conn, owner, org, "Demo voice", str(uuid4()))
        other_profile = repo.create_voice_profile(conn, foreign, other, "Other voice", str(uuid4()))
    yield db, org, owner, other, profile["id"], other_profile["id"]


def signin(client, login="owner"):
    assert client.post(P+"/auth/login",json={"login":login,"password":PW}).status_code == 200
    return {"x-csrf-token":client.cookies.get(CSRF_COOKIE)}


def create(client, org, headers):
    result = client.post(P+"/scenarios",json={"org_id":org,"name":"Test"},headers=headers)
    assert result.status_code == 201, result.text
    return result.json()


def patch(client, scenario, profile, headers, expected=1):
    return client.patch(P+f"/scenarios/{scenario}/draft",headers=headers,
                        json={"expected_revision":expected,
                              "graph":graph_for(scenario,profile,expected+1)})


def snapshot(client, draft, headers):
    return client.post(P+f"/scenarios/{draft['id']}/versions",headers=headers,
                       json={"expected_revision":draft["revision"],
                             "expected_digest":draft["graph_digest"]})


def test_create_edit_validate_snapshot_approve_and_immutability(env):
    db, org, owner, other, profile, _ = env
    with TestClient(create_app(db),base_url="https://localhost") as client:
        headers = signin(client)
        initial = create(client,org,headers)
        sid = initial["id"]
        assert initial["revision"] == 1
        assert not client.post(P+f"/scenarios/{sid}/validate",headers=headers).json()["valid"]
        assert snapshot(client,initial,headers).status_code == 422
        result = patch(client,sid,profile,headers)
        assert result.status_code == 200, result.text
        draft = result.json()
        assert client.get(P+f"/scenarios/{sid}").json() == draft
        assert client.post(P+f"/scenarios/{sid}/validate",headers=headers).json()["valid"]
        assert patch(client,sid,profile,headers).status_code == 409
        bad = client.post(P+f"/scenarios/{sid}/versions",headers=headers,
                          json={"expected_revision":2,"expected_digest":"0"*64})
        assert bad.status_code == 409
        res = snapshot(client,draft,headers)
        assert res.status_code == 201, res.text
        ver = res.json()
        assert snapshot(client,draft,headers).json() == ver
        url = P+f"/versions/{ver['id']}/approve"
        assert client.post(url,headers=headers,json={"expected_digest":"0"*64}).status_code == 409
        ok = client.post(url,headers=headers,json={"expected_digest":ver["graph_digest"]})
        assert ok.status_code == 200, ok.text
        assert ok.json()["state"] == "text_approved"
        assert client.post(url,headers=headers,json={"expected_digest":ver["graph_digest"]}).json() == ok.json()
        assert patch(client,sid,profile,headers,expected=2).status_code == 200
        assert client.get(P+"/scenarios",params={"org_id":org}).json()["items"][0]["revision"] == 3
        with db.connection() as conn:
            saved = conn.execute("SELECT * FROM scenario_versions WHERE id=?",(ver["id"],)).fetchone()
            assert saved["draft_revision"] == 2 and saved["state"] == "text_approved"
            assert saved["graph_digest"] == ver["graph_digest"]
            assert conn.execute("SELECT COUNT(*) FROM utterances WHERE version_id=?",(ver["id"],)).fetchone()[0] == 3
            assert len(repo.list_approvals(conn,owner,ver["id"])) == 1
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        with db.connection(write=True) as conn:
            conn.execute("UPDATE scenario_versions SET graph_json='{}' WHERE id=?",(ver["id"],))


def test_cross_org_and_roles_and_csrf(env):
    db, org, owner, other, profile, other_profile = env
    with TestClient(create_app(db),base_url="https://localhost") as a:
        ha = signin(a)
        sid = create(a,org,ha)["id"]
        assert a.post(P+"/scenarios",json={"org_id":org,"name":"No csrf"}).status_code == 403
        assert patch(a,sid,other_profile,ha).status_code == 404
        draft = patch(a,sid,profile,ha).json()
        ver = snapshot(a,draft,ha).json()
        publish_url=P+f"/versions/{ver['id']}/publish-offline"
        publish_body={"expected_digest":ver["graph_digest"],"expected_manifest_digest":"0"*64}
        assert a.get(P+"/scenarios",params={"org_id":other}).status_code == 404
        with TestClient(create_app(db),base_url="https://localhost") as b:
            hb = signin(b,"foreign")
            assert b.post(publish_url,headers=hb,json=publish_body).status_code == 404
            assert b.get(P+f"/scenarios/{sid}").status_code == 404
            assert patch(b,sid,profile,hb,expected=2).status_code == 404
            assert b.post(P+f"/versions/{ver['id']}/approve",headers=hb,
                          json={"expected_digest":ver["graph_digest"]}).status_code == 404
            assert b.post(P+"/scenarios",headers=hb,json={"org_id":org,"name":"Cross"}).status_code == 404
        with TestClient(create_app(db),base_url="https://localhost") as b:
            hb = signin(b,"dictor")
            assert b.post(publish_url,headers=hb,json=publish_body).status_code == 403
            assert b.get(P+f"/scenarios/{sid}").status_code == 200
            assert patch(b,sid,profile,hb,expected=2).status_code == 403
            assert b.post(P+"/scenarios",headers=hb,json={"org_id":org,"name":"No"}).status_code == 403
        with TestClient(create_app(db),base_url="https://localhost") as b:
            hb = signin(b,"manager")
            assert b.post(publish_url,headers=hb,json=publish_body).status_code == 403
            assert b.post(P+f"/versions/{ver['id']}/approve",headers=hb,
                          json={"expected_digest":ver["graph_digest"]}).status_code == 403
            assert patch(b,sid,profile,hb,expected=2).status_code == 200
        assert a.post(P+f"/versions/{ver['id']}/approve",headers=ha,
                      json={"expected_digest":ver["graph_digest"]}).status_code == 409
        assert a.post(publish_url,headers=ha).status_code == 422
        assert a.post(publish_url,headers=ha,json={}).status_code == 422
        assert a.post(publish_url,json=publish_body).status_code == 403
        assert a.post(publish_url,headers=ha,json=publish_body).status_code == 409
        assert a.get(P+f"/versions/{ver['id']}/publication").status_code == 409
        for route in ("/start-call","/resume","/originate"):
            assert a.post(P+route,headers=ha,json={}).status_code == 404
        with db.connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM offline_publications").fetchone()[0]==0
            assert conn.execute("SELECT COUNT(*) FROM simulation_runs").fetchone()[0]==0
            assert conn.execute("SELECT state FROM scenario_versions WHERE id=?",(ver["id"],)).fetchone()[0]=="draft"


def test_concurrent_cas_one_winner(env):
    db, org, owner, other, profile, _ = env
    with TestClient(create_app(db),base_url="https://localhost") as a, TestClient(create_app(db),base_url="https://localhost") as b:
        ha, hb = signin(a), signin(b,"manager")
        sid = create(a,org,ha)["id"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(patch,client,sid,profile,headers)
                    for client,headers in [(a,ha),(b,hb)]]
        assert sorted(job.result().status_code for job in jobs) == [200,409]
        assert a.get(P+f"/scenarios/{sid}").json()["revision"] == 2


def test_metadata_repositories_not_fake_completion(env):
    db, org, owner, other, profile, other_profile = env
    with TestClient(create_app(db),base_url="https://localhost") as client:
        h = signin(client)
        sid = create(client,org,h)["id"]
        version = snapshot(client,patch(client,sid,profile,h).json(),h).json()
    with db.connection(write=True) as conn:
        voice = repo.get_voice_profile(conn,owner,org,profile)
        assert voice["consent_state"] == "pending"
        asset = repo.register_pending_asset(conn,owner,org,profile,version["text_digest"],str(uuid4()))
        assert asset["qc_state"] == "pending" and asset["pcm_sha256"] is None
        run = repo.plan_simulation(conn,owner,version["id"],"fixture-v1",42,str(uuid4()))
        assert run["status"] == "planned" and run["results_json"] is None
        assert repo.get_simulation(conn,owner,org,run["id"]) == run
        with pytest.raises(HTTPException) as e:
            repo.get_voice_profile(conn,owner,org,other_profile)
        assert e.value.status_code == 404
        with pytest.raises(HTTPException) as e:
            repo.get_asset(conn,owner,other,asset["id"])
        assert e.value.status_code == 404


def test_migration_from_auth_schema(tmp_path):
    root = tmp_path/"studio"
    root.mkdir(mode=0o700)
    protected = (tmp_path/"middleware.db",tmp_path/"staging.db")
    old = StudioDB(root/"state.db",protected=protected,migrations=(BASE_SCHEMA,AUTH_SCHEMA))
    old.initialize()
    org, user = bootstrap(old,"Demo","owner",PW)
    new = StudioDB(old.path,protected=protected)
    new.initialize()
    with new.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert conn.execute("SELECT id FROM users").fetchone()[0] == user
        assert conn.execute("SELECT COUNT(*) FROM scenario_versions").fetchone()[0] == 0
    assert len(list(root.glob("*.backup"))) == 1


@pytest.mark.parametrize("damage", ["extra_utterance", "missing_approval"])
def test_snapshot_and_approval_fail_closed_on_inconsistent_projection(env, damage):
    db, org, owner, other, profile, _ = env
    with TestClient(create_app(db),base_url="https://localhost") as client:
        h = signin(client)
        sid = create(client,org,h)["id"]
        draft = patch(client,sid,profile,h).json()
        ver = snapshot(client,draft,h).json()
        with db.connection(write=True) as conn:
            if damage == "extra_utterance":
                conn.execute("INSERT INTO utterances VALUES(?,?,?,?,?,?)",
                             (org,ver["id"],"unexpected","Unexpected","ru-RU","0"*64))
            else:
                # A state bit alone is not evidence of an approval.
                conn.execute("UPDATE scenario_versions SET state='text_approved' WHERE id=?",
                             (ver["id"],))
        assert snapshot(client,draft,h).status_code == 503
        res = client.post(P+f"/versions/{ver['id']}/approve",headers=h,
                          json={"expected_digest":ver["graph_digest"]})
        assert res.status_code == 503
        assert res.json()["code"] == "storage_unavailable"
        with db.connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM scenario_approvals WHERE version_id=?",
                                (ver["id"],)).fetchone()[0] == 0


def test_all_scenario_mutations_require_csrf_and_share_rate_limit(env):
    import time
    db, org, owner, other, profile, _ = env
    with TestClient(create_app(db),base_url="https://localhost") as client:
        h = signin(client)
        sid = create(client,org,h)["id"]
        draft = patch(client,sid,profile,h).json()
        ver = snapshot(client,draft,h).json()
        requests = [
            ("POST", P+"/scenarios", {"org_id":org,"name":"Other"}),
            ("PATCH", P+f"/scenarios/{sid}/draft",
             {"expected_revision":2,"graph":graph_for(sid,profile,3)}),
            ("POST", P+f"/scenarios/{sid}/validate", None),
            ("POST", P+f"/scenarios/{sid}/versions",
             {"expected_revision":2,"expected_digest":draft["graph_digest"]}),
            ("POST", P+f"/versions/{ver['id']}/approve",
             {"expected_digest":ver["graph_digest"]}),
            ("POST", P+f"/versions/{ver['id']}/publish-offline",
             {"expected_digest":ver["graph_digest"],"expected_manifest_digest":"0"*64}),
        ]
        for method,url,payload in requests:
            kwargs = {"json":payload} if payload is not None else {"content":b""}
            assert client.request(method,url,**kwargs).status_code == 403
        with db.connection(write=True) as conn:
            conn.execute("UPDATE rate_limits SET attempts=60,window_start=? WHERE bucket=?",
                         (int(time.time()),"user:"+owner))
        for method,url,payload in requests:
            kwargs = {"json":payload} if payload is not None else {"content":b""}
            response = client.request(method,url,headers=h,**kwargs)
            assert response.status_code == 429
            assert response.json()["code"] == "rate_limited"
        assert client.get(P+f"/scenarios/{sid}").json()["revision"] == 2
        with db.connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM scenario_approvals").fetchone()[0] == 0
