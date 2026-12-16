"""F11 offline campaign API gates using real F10 publication fixtures."""
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from voice_studio.app import create_app
from voice_studio import campaigns
from tests.integration.test_f07_recording import env, signin, P
from tests.integration.test_f09_duplex import ready
from tests.integration.test_f10_simulation import published

def draft(**changes):
    return dict(name="Synthetic campaign",purpose="requested consultation",scope="ventilation",
        timezone="Asia/Vladivostok",windows=[dict(weekday=i,start_minute=0,end_minute=1440) for i in range(7)],
        max_contacts=10,max_attempts=10,max_total_seconds=600,seconds_per_contact=30,
        budget_micro_rub=10000000,planned_micro_rub_per_contact=100000,**{}) | changes

def basis(i=1,**changes):
    now=int(time.time())
    return dict(identity=f"+12025550{i:03d}",basis="explicit_consent",
        evidence_ref="synthetic evidence",granted_at=now-86400,expires_at=now+86400,
        purpose="requested consultation",scope="ventilation") | changes

def create_payload(env,published,**changes):
    _,org,_,_,_=env
    _,_,m=published
    return dict(org_id=org,version_id=m["version_id"],graph_digest=m["graph_digest"],
                manifest_digest=m["digest"],draft=draft(**changes))

def expect(response,status):
    assert response.status_code==status,response.text
    return response.json()

@pytest.fixture
def session(env,published):
    db,_,_=published
    with TestClient(create_app(db),base_url="https://localhost") as client:
        h=signin(client,"owner")
        yield client,h

def create(session,env,published,**changes):
    c,h=session
    return expect(c.post(P+"/campaigns",headers=h,json=create_payload(env,published,**changes)),201)

def endpoint(row,suffix=""):
    return P+"/campaigns/"+row["id"]+suffix

def import_rows(session,row,rows,status=200):
    c,h=session
    return expect(c.post(endpoint(row,"/contacts/import"),headers=h,json={"contacts":rows}),status)

def request(row,mode="dry_run"):
    return dict(request_key=str(uuid4()),expected_revision=row["revision"],
                expected_digest=row["draft_digest"],mode=mode)

def run(session,row,body=None,status=201):
    c,h=session
    return expect(c.post(endpoint(row,"/runs"),headers=h,json=body or request(row)),status)

def test_create_and_pin(session,env,published):
    c,h=session
    row=create(session,env,published)
    assert row["offline_only"] and row["revision"]==1
    assert row["version_id"]==published[2]["version_id"]
    assert row["manifest_digest"]==published[2]["digest"]
    assert expect(c.get(endpoint(row)),200)==row
    assert expect(c.get(P+"/campaigns",params={"org_id":row["org_id"]}),200)["items"]==[row]
    body=create_payload(env,published)
    body["manifest_digest"]="0"*64
    expect(c.post(P+"/campaigns",headers=h,json=body),409)

def test_draft_cas(session,env,published):
    c,h=session
    row=create(session,env,published)
    body=dict(expected_revision=row["revision"],expected_digest=row["draft_digest"],draft=draft(name="Revised"))
    updated=expect(c.patch(endpoint(row,"/draft"),headers=h,json=body),200)
    assert updated["revision"]==2 and updated["draft"]["name"]=="Revised"
    assert updated["draft_digest"]!=row["draft_digest"]
    expect(c.patch(endpoint(row,"/draft"),headers=h,json=body),409)
    expect(c.patch(endpoint(row,"/draft"),headers=h,json=body|{"expected_revision":2}),409)

def test_import_normalizes_and_deduplicates(session,env,published):
    c,h=session
    row=create(session,env,published)
    a=basis()
    b=a|{"identity":"+1 (202) 555-0001"}
    result=import_rows(session,row,[a,b])
    assert result["imported"]==1 and result["duplicates"]==1
    assert import_rows(session,row,[a])["duplicates"]==1
    import_rows(session,row,[a|{"evidence_ref":"conflicting evidence"}],409)
    assert expect(c.get(endpoint(row,"/contacts")),200)["items"]==[a]

def test_invalid_basis_rejects_batch(session,env,published):
    c,h=session
    row=create(session,env,published)
    bad=basis(2)
    del bad["evidence_ref"]
    import_rows(session,row,[basis(),bad],422)
    import_rows(session,row,[basis(identity="2025550001")],422)
    assert expect(c.get(endpoint(row,"/contacts")),200)["items"]==[]

def test_dry_run_idempotent_and_assignment(session,env,published):
    c,h=session
    row=create(session,env,published)
    import_rows(session,row,[basis(2),basis(1,basis="requested_contact")])
    body=request(row)
    result=run(session,row,body)
    assert result["offline_only"] and not result["live_authorized"]
    assert [x["identity"] for x in result["items"]]==[basis(1)["identity"],basis(2)["identity"]]
    assert all(x["eligible"] for x in result["items"])
    assert run(session,row,body)==result
    run(session,row,body|{"mode":"assign"},409)
    assert expect(c.get(endpoint(row,"/assignments")),200)["items"]==[]
    plan=request(row,"assign")
    assigned=run(session,row,plan)
    assert run(session,row,plan)==assigned
    assert len(expect(c.get(endpoint(row,"/assignments")),200)["items"])==2
    assert all(x["reason"]=="duplicate_assignment" for x in run(session,row)["items"])
    assert len(expect(c.get(endpoint(row,"/runs")),200)["items"])==3

@pytest.mark.parametrize("reason",["opt_out","refusal","do_not_contact"])
def test_suppression(session,env,published,reason):
    c,h=session
    row=create(session,env,published)
    contact=basis()
    import_rows(session,row,[contact])
    body=dict(org_id=row["org_id"],identity=contact["identity"],reason=reason,evidence_ref="synthetic refusal")
    old=expect(c.post(P+"/campaign-suppressions",headers=h,json=body),200)
    assert expect(c.post(P+"/campaign-suppressions",headers=h,json=body),200)==old
    assert run(session,row,request(row,"assign"))["items"]==[
        dict(identity=contact["identity"],eligible=False,reason="suppressed")]
    assert expect(c.get(endpoint(row,"/assignments")),200)["items"]==[]
    assert expect(c.get(P+"/campaign-suppressions",params={"org_id":row["org_id"]}),200)["items"]==[old]

def test_expiry_scope_and_budget(session,env,published):
    now=int(time.time())
    row=create(session,env,published,budget_micro_rub=100000)
    import_rows(session,row,[basis(1,granted_at=now-100,expires_at=now-1),
        basis(2,scope="other"),basis(3),basis(4)])
    assert [x["reason"] for x in run(session,row)["items"]]==[
        "basis_expired","basis_scope_mismatch","eligible","budget_limit"]

def test_no_live_routes(session,env,published):
    c,h=session
    row=create(session,env,published)
    for path in ("/originate","/start-call","/resume","/esl","/campaigns/"+row["id"]+"/start"):
        expect(c.post(P+path,headers=h,json={}),404)


def test_unpublished_version(env):
    db,org,_,_,version=env
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        expect(c.post(P+"/campaigns",headers=h,json=dict(org_id=org,version_id=version,
            graph_digest="0"*64,manifest_digest="0"*64,draft=draft())),404)

def test_csv_import(session,env,published):
    import csv
    import io
    c,h=session
    row=create(session,env,published)
    out=io.StringIO()
    writer=csv.DictWriter(out,fieldnames=list(campaigns.Basis.model_fields))
    writer.writeheader()
    writer.writerow(basis())
    url=endpoint(row,"/contacts/import")
    assert expect(c.post(url,headers=h,json={"csv":out.getvalue()}),200)["imported"]==1
    assert expect(c.post(url,headers=h,json={"csv":out.getvalue()}),200)["duplicates"]==1
    for invalid in ("identity,basis\n+12025550001,explicit_consent", "x"*(campaigns.MAX_CSV_BYTES+1)):
        expect(c.post(url,headers=h,json={"csv":invalid}),422)
    import_rows(session,row,[basis()]*1001,422)
    expect(c.post(url,headers=h,json={"contacts":[basis()],"csv":out.getvalue()}),422)
    assert len(expect(c.get(endpoint(row,"/contacts")),200)["items"])==1

@pytest.mark.parametrize("changes,reason",[
    ({"max_contacts":1},"contact_limit"),
    ({"max_attempts":1},"attempt_limit"),
    ({"max_total_seconds":30},"duration_limit"),
    ({"budget_micro_rub":100000},"budget_limit"),
])
def test_limits(session,env,published,changes,reason):
    row=create(session,env,published,**changes)
    import_rows(session,row,[basis(2),basis(1)])
    result=run(session,row)
    assert [x["reason"] for x in result["items"]]==["eligible",reason]
    assert result["planned_contacts"]==1
    assert result["planned_seconds"]==30
    assert result["planned_micro_rub"]==100000

def test_timezone_boundaries():
    from datetime import datetime, timezone
    d=campaigns.Draft.model_validate(draft(windows=[dict(weekday=0,start_minute=540,end_minute=600)],
                                         seconds_per_contact=60))
    def stamp(hour,minute,second=0):
        return int(datetime(2026,12,13,hour,minute,second,tzinfo=timezone.utc).timestamp())
    # Monday 09:00 Vladivostok equals Sunday 23:00 UTC.
    assert campaigns.in_window(d,stamp(23,0))
    assert campaigns.in_window(d,int(datetime(2026,12,14,0,0,tzinfo=timezone.utc).timestamp())-60)
    assert not campaigns.in_window(d,stamp(23,59,1))
    assert not campaigns.in_window(d,stamp(22,59,59))
    berlin=campaigns.Draft.model_validate(draft(timezone="Europe/Berlin",
        windows=[dict(weekday=6,start_minute=0,end_minute=360)],seconds_per_contact=120))
    assert not campaigns.in_window(berlin,int(datetime(2026,3,29,0,59,tzinfo=timezone.utc).timestamp()))

def test_outside_window_and_future_basis(session,env,published,monkeypatch):
    from datetime import datetime, timezone
    now=int(time.time())
    row=create(session,env,published,timezone="UTC",
        windows=[dict(weekday=(datetime.now(timezone.utc).weekday()+3)%7,start_minute=0,end_minute=1440)])
    import_rows(session,row,[basis(1,granted_at=now+3600,expires_at=now+7200),basis(2)])
    assert [x["reason"] for x in run(session,row)["items"]]==["basis_not_yet_valid","outside_window"]

def test_corrupt_basis_fails_closed(session,env,published):
    db,_,_=published
    row=create(session,env,published)
    import_rows(session,row,[basis()])
    with db.connection(write=True) as conn:
        conn.execute("UPDATE offline_campaign_contacts SET basis_json='{}' WHERE campaign_id=?",(row["id"],))
    assert run(session,row)["items"][0]["reason"]=="basis_invalid"

def test_missing_pinned_asset(session,env,published):
    from voice_studio.pcm_assets import PCMStore
    db,_,m=published
    row=create(session,env,published)
    import_rows(session,row,[basis()])
    PCMStore(db).pcm_path(m["entries"][0]["pcm_id"]).unlink()
    result=run(session,row,request(row,"assign"))
    assert result["items"][0]["reason"]=="manifest_not_ready"
    assert result["planned_contacts"]==0

@pytest.mark.parametrize("role,read,write",[
    ("owner",200,201),("admin",200,201),("manager",200,403),
    ("dictor",403,403),("foreign",404,404),
])
def test_rbac(session,env,published,role,read,write):
    db,_,_=published
    row=create(session,env,published)
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,role)
        for suffix in ("","/contacts","/runs","/assignments"):
            expect(c.get(endpoint(row,suffix)),read)
        expect(c.get(P+"/campaigns",params={"org_id":row["org_id"]}),read)
        expect(c.get(P+"/campaign-suppressions",params={"org_id":row["org_id"]}),read)
        expect(c.post(endpoint(row,"/runs"),headers=h,json=request(row)),write)
        if role not in ("owner","admin"):
            expect(c.post(P+"/campaigns",headers=h,json=create_payload(env,published)),write)
            expect(c.post(endpoint(row,"/contacts/import"),headers=h,json={"contacts":[basis()]}),write)
            expect(c.patch(endpoint(row,"/draft"),headers=h,json=dict(expected_revision=row["revision"],
                expected_digest=row["draft_digest"],draft=draft())),write)

def test_csrf_and_audit(session,env,published):
    db,_,_=published
    c,h=session
    row=create(session,env,published)
    expect(c.post(endpoint(row,"/runs"),json=request(row)),403)
    expect(c.post(endpoint(row,"/contacts/import"),json={"contacts":[basis()]}),403)
    expect(c.patch(endpoint(row,"/draft"),json=dict(expected_revision=1,expected_digest=row["draft_digest"],draft=draft())),403)
    expect(c.post(P+"/campaigns",json=create_payload(env,published)),403)
    expect(c.post(P+"/campaign-suppressions",json=dict(org_id=row["org_id"],identity=basis()["identity"],
        reason="refusal",evidence_ref="synthetic")),403)
    import_rows(session,row,[basis()])
    body=request(row,"assign")
    result=run(session,row,body)
    assert run(session,row,body)==result
    with db.connection() as conn:
        actions=[r[0] for r in conn.execute("SELECT action FROM audit_log WHERE entity_id=? AND outcome='success'",(row["id"],))]
    assert actions.count("campaign_create")==1
    assert actions.count("campaign_import")==1
    assert actions.count("campaign_assign")==1

def test_assignment_rollback_and_retry(session,env,published,monkeypatch):
    db,_,_=published
    c,h=session
    row=create(session,env,published)
    import_rows(session,row,[basis(1),basis(2)])
    original=campaigns.audit
    def fail(conn,rid,actor,org,action,cid):
        if action=="campaign_assign":
            # Both rows and run must be present in the uncommitted transaction.
            assert conn.execute("SELECT count(*) FROM offline_campaign_assignments WHERE campaign_id=?",(cid,)).fetchone()[0]==2
            assert conn.execute("SELECT count(*) FROM offline_campaign_runs WHERE campaign_id=?",(cid,)).fetchone()[0]==1
            raise RuntimeError("synthetic transaction failure")
        return original(conn,rid,actor,org,action,cid)
    body=request(row,"assign")
    with monkeypatch.context() as mp:
        mp.setattr(campaigns,"audit",fail)
        expect(c.post(endpoint(row,"/runs"),headers=h,json=body),503)
    assert expect(c.get(endpoint(row,"/assignments")),200)["items"]==[]
    assert expect(c.get(endpoint(row,"/runs")),200)["items"]==[]
    # A fresh app/store instance observes only committed state.
    from voice_studio.storage import StudioDB
    reopened=StudioDB(db.path,protected=db.protected)
    with TestClient(create_app(reopened),base_url="https://localhost") as other:
        oh=signin(other,"owner")
        committed=run((other,oh),row,body)
        assert run((other,oh),row,body)==committed
        assert len(expect(other.get(endpoint(row,"/assignments")),200)["items"])==2

def test_v8_v9_migration(tmp_path):
    import sqlite3
    from voice_studio.storage import StudioDB,MIGRATIONS
    from voice_studio.operator import bootstrap
    root=tmp_path/"migration"
    root.mkdir(mode=0o700)
    path=root/"state.db"
    protected=(tmp_path/"middleware.db",tmp_path/"staging.db")
    old=StudioDB(path,protected=protected,migrations=MIGRATIONS[:8])
    old.initialize()
    org,owner=bootstrap(old,"Migration fixture","owner","synthetic-password")
    with old.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0]==8
        baseline=[tuple(x) for x in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]
    upgraded=StudioDB(path,protected=protected,migrations=MIGRATIONS[:9])
    upgraded.initialize()
    upgraded.initialize()
    with upgraded.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0]==9
        assert [tuple(x) for x in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")][:8]==baseline
        assert conn.execute("SELECT id FROM organizations").fetchone()[0]==org
        assert conn.execute("SELECT id FROM users").fetchone()[0]==owner
        assert conn.execute("SELECT count(*) FROM offline_campaigns").fetchone()[0]==0
        assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]
    backups=list(root.glob("state.db.v8.*.backup"))
    assert len(backups)==1
    with sqlite3.connect(backups[0]) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0]==8
    with upgraded.connection() as conn:
        baseline9=[tuple(x) for x in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]
        assert len(baseline9)==9
    latest=StudioDB(path,protected=protected,migrations=MIGRATIONS[:10])
    latest.initialize()
    latest.initialize()
    with latest.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0]==10
        checksums=[tuple(x) for x in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]
        assert len(checksums)==10 and checksums[:9]==baseline9
        assert conn.execute("SELECT id FROM organizations").fetchone()[0]==org
        assert conn.execute("SELECT id FROM users").fetchone()[0]==owner
        assert conn.execute("SELECT count(*) FROM offline_campaigns").fetchone()[0]==0
        for table in ("offline_experiments","offline_experiment_arms","offline_experiment_assignments",
                      "offline_experiment_observations","offline_experiment_stops"):
            assert conn.execute("SELECT count(*) FROM "+table).fetchone()[0]==0
        assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]
    backups9=list(root.glob("state.db.v9.*.backup"))
    assert len(backups9)==1
    with sqlite3.connect(backups9[0]) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0]==9
        assert [tuple(x) for x in backup.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]==baseline9
    with latest.connection() as conn:
        baseline10=[tuple(x) for x in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]
    current=StudioDB(path,protected=protected,migrations=MIGRATIONS[:11])
    current.initialize()
    current.initialize()
    with current.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0]==11
        checksums=[tuple(x) for x in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]
        assert len(checksums)==11 and checksums[:10]==baseline10
        assert conn.execute("SELECT id FROM organizations").fetchone()[0]==org
        assert conn.execute("SELECT id FROM users").fetchone()[0]==owner
        assert conn.execute("SELECT count(*) FROM offline_experience_events").fetchone()[0]==0
        assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]
    backups10=list(root.glob("state.db.v10.*.backup"))
    assert len(backups10)==1
    with sqlite3.connect(backups10[0]) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0]==10
        assert [tuple(x) for x in backup.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]==baseline10
    with current.connection() as conn:
        baseline11=[tuple(x) for x in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]
    newest=StudioDB(path,protected=protected,migrations=MIGRATIONS[:12])
    newest.initialize()
    newest.initialize()
    with newest.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0]==12
        checksums=[tuple(x) for x in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]
        assert len(checksums)==12 and checksums[:11]==baseline11
        assert conn.execute("SELECT id FROM organizations").fetchone()[0]==org
        assert conn.execute("SELECT id FROM users").fetchone()[0]==owner
        assert conn.execute("SELECT count(*) FROM offline_experience_events").fetchone()[0]==0
        assert conn.execute("SELECT count(*) FROM improvement_proposals").fetchone()[0]==0
        assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]
    backups11=list(root.glob("state.db.v11.*.backup"))
    assert len(backups11)==1
    with sqlite3.connect(backups11[0]) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0]==11
        assert [tuple(x) for x in backup.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]==baseline11
    with newest.connection() as conn:
        baseline12=[tuple(x) for x in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]
    crm=StudioDB(path,protected=protected)
    crm.initialize()
    crm.initialize()
    with crm.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0]==13
        checksums=[tuple(x) for x in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]
        assert len(checksums)==13 and checksums[:12]==baseline12
        assert conn.execute("SELECT id FROM organizations").fetchone()[0]==org
        assert conn.execute("SELECT id FROM users").fetchone()[0]==owner
        for table in ("offline_crm_bindings","offline_crm_operations","offline_crm_attempts",
                      "offline_crm_outcomes","offline_crm_confirmations","offline_financial_attribution"):
            assert conn.execute("SELECT count(*) FROM "+table).fetchone()[0]==0
        assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]
    backups12=list(root.glob("state.db.v12.*.backup"))
    assert len(backups12)==1
    with sqlite3.connect(backups12[0]) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0]==12
        assert [tuple(x) for x in backup.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]==baseline12
    assert all(not p.exists() for p in protected)
