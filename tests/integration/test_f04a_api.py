"""F04 minimal profile and version reads; real auth, no media."""
from fastapi.testclient import TestClient
from voice_studio.app import create_app
from test_f02c_graph import env, signin, create, patch, snapshot, P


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
