"""F04 minimal profile and version reads; real auth, no media."""
from fastapi.testclient import TestClient
from voice_studio.app import create_app
import pytest
from uuid import uuid4
from voice_studio.auth import CSRF_COOKIE
from voice_studio.operator import bootstrap, password_hash
from voice_studio.storage import StudioDB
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





def test_profiles_and_versions_scoped_and_pending(env):
    db, org, owner, other, profile, other_profile = env
    with TestClient(create_app(db),base_url="https://localhost") as a:
        h = signin(a)
        assert [x["id"] for x in a.get(P+"/voice-profiles",params={"org_id":org}).json()["items"]] == [profile]
        assert a.get(P+"/voice-profiles",params={"org_id":other}).status_code == 404
        assert a.post(P+"/voice-profiles",json={"org_id":org,"label":"New"}).status_code == 403
        p = a.post(P+"/voice-profiles",headers=h,json={"org_id":org,"label":"New"})
        assert p.status_code == 201
        assert p.json()["consent_state"] == "pending"
        assert "consent_reference" not in p.json()
        assert a.post(P+"/voice-profiles",headers=h,json={"org_id":other,"label":"Cross"}).status_code == 404
        sid = create(a,org,h)["id"]
        draft = patch(a,sid,p.json()["id"],h).json()
        v = snapshot(a,draft,h).json()
        url = P+f"/scenarios/{sid}/versions"
        assert a.get(url).json()["items"] == [v]
        approved = a.post(P+f"/versions/{v['id']}/approve",headers=h,
                          json={"expected_digest":v["graph_digest"]})
        assert approved.status_code == 200
        assert a.get(url).json()["items"] == [approved.json()]
        with TestClient(create_app(db),base_url="https://localhost") as b:
            hb = signin(b,"foreign")
            assert b.get(url).status_code == 404
            assert b.get(P+"/voice-profiles",params={"org_id":org}).status_code == 404
        with TestClient(create_app(db),base_url="https://localhost") as b:
            hb = signin(b,"dictor")
            assert b.get(url).status_code == 200
            assert b.post(P+"/voice-profiles",headers=hb,json={"org_id":org,"label":"No"}).status_code == 403


def test_prompt_export_requires_an_approved_version(env):
    db, org, owner, other, profile, other_profile = env
    with TestClient(create_app(db), base_url="https://localhost") as a:
        headers = signin(a)
        sid = create(a, org, headers)["id"]
        draft = patch(a, sid, profile, headers).json()
        version = snapshot(a, draft, headers).json()

        url = P + f"/versions/{version['id']}/prompt"
        assert a.get(url).status_code == 409
        approved = a.post(
            P + f"/versions/{version['id']}/approve",
            headers=headers,
            json={"expected_digest": version["graph_digest"]},
        )
        assert approved.status_code == 200
        response = a.get(url)
        assert response.status_code == 200
        payload = response.json()
        assert payload["version_id"] == version["id"]
        assert payload["state"] == "text_approved"
        assert payload["prompt_sha256"]
        assert "Test" in payload["prompt"]
