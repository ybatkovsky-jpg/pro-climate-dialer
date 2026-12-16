"""F16b offline failure/restart tests; real SQLite transactions, synthetic data."""
from contextlib import closing
import sqlite3

import pytest
from fastapi.testclient import TestClient

from voice_studio.app import create_app
from voice_studio.storage import StudioDB, MIGRATIONS
from voice_studio.operator import bootstrap
from tests.integration.test_f07_recording import env, signin, P
from tests.integration.test_f16_security import envelope


def test_busy_writer_returns_503_and_recovers(env):
    db,org,_,_,_=env
    body={"org_id":org,"name":"F16 busy recovery"}
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        # A separate SQLite connection is necessary: same-instance lifecycle
        # lock would serialize instead of exercising SQLite's busy timeout.
        with closing(sqlite3.connect(db.path, isolation_level=None)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            try:
                r=c.post(P+"/scenarios",headers=h,json=body)
                envelope(r,503,"storage_unavailable")
            finally:
                lock.rollback()
        with db.connection() as conn:
            assert conn.execute("SELECT count(*) FROM scenarios WHERE name=?",(body["name"],)).fetchone()[0]==0
        assert c.post(P+"/scenarios",headers=h,json=body).status_code==201
        with db.connection() as conn:
            assert conn.execute("SELECT count(*) FROM scenarios WHERE name=?",(body["name"],)).fetchone()[0]==1
            assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]


def test_storage_error_rolls_back_business_transaction(env,monkeypatch,caplog):
    from voice_studio import repositories as repo
    db,org,_,_,_=env
    original=repo.create_scenario
    marker="F16_PRIVATE_STORAGE_ERROR /private/state.db"
    body={"org_id":org,"name":"F16 rollback"}
    def fail_after_insert(*args,**kwargs):
        original(*args,**kwargs)
        raise sqlite3.OperationalError(marker)
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        with monkeypatch.context() as mp:
            mp.setattr(repo,"create_scenario",fail_after_insert)
            r=c.post(P+"/scenarios",headers=h,json=body)
            envelope(r,503,"storage_unavailable")
            assert marker not in r.text and marker not in caplog.text
            with db.connection() as conn:
                assert conn.execute("SELECT count(*) FROM scenarios WHERE name=?",(body["name"],)).fetchone()[0]==0
                assert conn.execute("SELECT count(*) FROM audit_log WHERE request_id=? AND action='scenario_create'",
                    (r.headers["x-request-id"],)).fetchone()[0]==0
        assert c.post(P+"/scenarios",headers=h,json=body).status_code==201


def test_failed_migration_rolls_back_and_restart_preserves_backup(tmp_path):
    root=tmp_path/"migration"
    root.mkdir(mode=0o700)
    path=root/"state.db"
    protected=(tmp_path/"middleware.db",tmp_path/"staging.db")
    old=StudioDB(path,protected=protected,migrations=MIGRATIONS[:-1])
    old.initialize()
    org,owner=bootstrap(old,"F16 recovery","owner","synthetic-password")
    with old.connection() as conn:
        baseline=[tuple(r) for r in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]
    # First execute real schema statements, then fail before migration commit.
    broken=StudioDB(path,protected=protected,migrations=MIGRATIONS[:-1]+(
        MIGRATIONS[-1]+("INVALID F16 SQL",),))
    with pytest.raises(sqlite3.OperationalError):
        broken.initialize()
    with old.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0]==len(MIGRATIONS)-1
        assert [tuple(r) for r in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]==baseline
        assert conn.execute("SELECT id FROM organizations").fetchone()[0]==org
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='offline_crm_bindings'").fetchone() is None
    backups=list(root.glob(f"state.db.v{len(MIGRATIONS)-1}.*.backup"))
    assert len(backups)==1
    with closing(sqlite3.connect(backups[0])) as backup:
        assert backup.execute("PRAGMA quick_check").fetchone()[0]=="ok"
        assert backup.execute("SELECT id FROM users").fetchone()[0]==owner
    restarted=StudioDB(path,protected=protected)
    restarted.initialize()
    restarted.initialize()
    with restarted.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0]==len(MIGRATIONS)
        assert [tuple(r) for r in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")][:-1]==baseline
        assert conn.execute("SELECT id FROM users").fetchone()[0]==owner
        assert conn.execute("SELECT count(*) FROM offline_crm_bindings").fetchone()[0]==0
        assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]
    assert all(not p.exists() for p in protected)


# Reuse real approved text and F08-generated assets, not fake DB rows.
from tests.integration.test_f09_duplex import ready
from tests.integration.test_f10_simulation import published


def test_corrupt_audio_blocks_prepare_and_publish_until_exact_restore(env,ready):
    from voice_studio.pcm_assets import PCMStore
    from tests.integration.test_f10_publication import url,body
    db,_,m,_=ready
    files=PCMStore(db)
    entry=m["entries"][0]
    version=m["version_id"]
    process=P+"/audio/assets/"+entry["original_id"]+"/process"
    prepare=P+"/recording/versions/"+version+"/prepare"
    publication=P+"/versions/"+version+"/publication"
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        # Corrupt each referenced file independently; restore only exact bytes.
        for path in (files.pcm_path(entry["pcm_id"]),files.path(entry["original_id"])):
            original=path.read_bytes()
            try:
                path.write_bytes(original[:len(original)//2])
                envelope(c.post(process,headers=h,json={}),409,"changed_clip")
                r=c.post(prepare,headers=h,json={})
                assert r.status_code==200,r.text
                bad=r.json()
                assert not bad["ready"] and not bad["published"]
                assert {"utterance_id":entry["utterance_id"],"code":"changed_clip"} in bad["errors"]
                envelope(c.post(url(version),headers=h,json=body(m)),409,"changed_clip")
                envelope(c.get(publication),404,"not_found")
                with db.connection() as conn:
                    assert conn.execute("SELECT count(*) FROM offline_publications").fetchone()[0]==0
            finally:
                path.write_bytes(original)
            assert c.post(process,headers=h,json={}).json()["id"]==entry["pcm_id"]
            assert c.post(prepare,headers=h,json={}).json()==m
        # Both failures leave the original immutable derivative and manifest intact.
        with db.connection() as conn:
            assert conn.execute("SELECT count(*) FROM pcm_derivatives WHERE original_id=?",
                (entry["original_id"],)).fetchone()[0]==1
        assert c.post(url(version),headers=h,json=body(m)).status_code==200
        assert c.get(publication).json()["manifest"]==m


def test_restart_removes_pcm_orphans_and_ignores_unreferenced_original(env,ready):
    from uuid import uuid4
    from voice_studio.pcm_assets import PCMStore
    from tests.integration.test_f08_pcm import wav
    db,_,m,_=ready
    files=PCMStore(db)
    pcm_id,temp_id,original_id=(str(uuid4()) for _ in range(3))
    # Use the same private-file writers used by the application.
    with db.connection(write=True) as conn:
        files.write_pcm(pcm_id,b"\x00\x00"*80)
        files.write(original_id,wav())
        # Simulate crash between temporary-file fsync and atomic replacement.
        from core.private_storage import private_fd
        import os
        temp=files.pcm_path(temp_id,suffix=".pcm.tmp")
        with os.fdopen(private_fd(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL),"wb") as f:
            f.write(b"\x00\x00")
    orphan=files.pcm_path(pcm_id)
    original=files.path(original_id)
    assert orphan.exists() and temp.exists() and original.exists()
    # Lifespan invokes recovery under the database writer lock on startup.
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        assert not orphan.exists() and not temp.exists()
        # Current contract intentionally retains original orphans for
        # operator investigation; they are quota-counted but not served.
        assert original.exists()
        envelope(c.get(P+"/audio/assets/"+original_id+"/original"),404,"not_found")
        assert c.post(P+"/recording/versions/"+m["version_id"]+"/prepare",
                      headers=h,json={}).json()==m
        with db.connection() as conn:
            assert conn.execute("SELECT count(*) FROM pcm_derivatives WHERE id=?",(pcm_id,)).fetchone()[0]==0
            assert conn.execute("SELECT count(*) FROM audio_assets WHERE id=?",(original_id,)).fetchone()[0]==0
            for entry in m["entries"]:
                assert files.pcm_path(entry["pcm_id"]).exists()


def test_experience_replay_conflict_and_atomic_gap_repair(env,published,monkeypatch):
    from voice_studio import experience
    from tests.integration.test_f13_experience import collect,event
    from tests.integration.test_f10_simulation import run,turn
    db,org,_,_,_=env
    _,_,m=published
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        x=event()
        first=collect((c,h),org,[x])
        again=collect((c,h),org,[x])
        assert first["created"]==1 and again["created"]==0 and again["duplicates"]==1
        assert again["items"]==first["items"]
        # A conflicting replay must roll back even earlier new batch rows.
        y=event()
        collect((c,h),org,[y,x|{"reason":"changed payload"}],409)
        with db.connection() as conn:
            assert conn.execute("SELECT count(*) FROM offline_experience_events").fetchone()[0]==1
        original=experience.collect_simulation
        def fail_after_collect(*args,**kwargs):
            result=original(*args,**kwargs)
            assert result["created"]>0
            raise sqlite3.OperationalError("synthetic collection interruption")
        with monkeypatch.context() as mp:
            mp.setattr(experience,"collect_simulation",fail_after_collect)
            sim=run(c,h,m,[turn("unknown")])
        # F13 records a collection gap without losing the source run, and
        # its savepoint prevents a half-written batch from being visible.
        with db.connection() as conn:
            assert conn.execute("SELECT count(*) FROM simulation_runs WHERE id=?",(sim["id"],)).fetchone()[0]==1
            assert conn.execute("SELECT count(*) FROM offline_experience_events WHERE source_id=?",(sim["id"],)).fetchone()[0]==0
            assert conn.execute("SELECT count(*) FROM audit_log WHERE action='experience_collect' AND outcome='failure'").fetchone()[0]==1
        body={"org_id":org,"source":"offline_simulation","simulation_id":sim["id"]}
        repaired=c.post(P+"/experience/events",headers=h,json=body)
        assert repaired.status_code==201,repaired.text
        assert repaired.json()["created"]>0
        replay=c.post(P+"/experience/events",headers=h,json=body)
        assert replay.status_code==201,replay.text
        assert replay.json()["created"]==0
        assert replay.json()["items"]==repaired.json()["items"]


def race_transactions(db, actions):
    """Independent DB instances contend for the real SQLite writer lock."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from fastapi import HTTPException
    gate=Barrier(len(actions))
    def worker(action):
        independent=StudioDB(db.path,protected=db.protected)
        gate.wait(timeout=15)
        try:
            with independent.connection(write=True) as conn:
                return 200,action(conn)
        except HTTPException as exc:
            return exc.status_code,exc.detail
    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        return list(pool.map(worker,actions))


def test_publish_transaction_rollback_race_and_replay(env,ready,monkeypatch):
    from uuid import uuid4
    from voice_studio import publication,auth
    from voice_studio.pcm_assets import PCMStore
    db,_,m,_=ready
    _,org,ids,_,version=env
    original_audit=auth.audit
    def fail_audit(conn,rid,action,*args,**kwargs):
        original_audit(conn,rid,action,*args,**kwargs)
        if action=="publish_offline":
            raise sqlite3.OperationalError("synthetic post-insert failure")
    def publish(conn,actor,digest=m["digest"]):
        return publication.publish(conn,actor,version,m["graph_digest"],digest,PCMStore(db),str(uuid4()))
    with monkeypatch.context() as mp:
        mp.setattr(auth,"audit",fail_audit)
        with pytest.raises(sqlite3.OperationalError):
            with db.connection(write=True) as conn:
                publish(conn,ids["owner"])
    with db.connection() as conn:
        assert conn.execute("SELECT count(*) FROM offline_publications").fetchone()[0]==0
        assert conn.execute("SELECT count(*) FROM audit_log WHERE action='publish_offline'").fetchone()[0]==0
    results=race_transactions(db,[
        lambda conn:publish(conn,ids["owner"]),
        lambda conn:publish(conn,ids["admin"]),
        lambda conn:publish(conn,ids["admin"],"0"*64)])
    # Exact same digest replays successfully; conflicting digest is rejected.
    assert sorted(code for code,_ in results)==[200,200,409]
    winners=[value for code,value in results if code==200]
    assert winners[0]==winners[1] and winners[0]["manifest"]==m
    assert [value for code,value in results if code==409]==["digest_conflict"]
    with db.connection(write=True) as conn:
        assert publish(conn,ids["owner"])==winners[0]
        assert conn.execute("SELECT count(*) FROM offline_publications").fetchone()[0]==1
        assert conn.execute("SELECT count(*) FROM audit_log WHERE action='publish_offline'").fetchone()[0]==1
        assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]


def test_concurrent_proposal_and_campaign_contracts(env,published):
    from uuid import uuid4
    from voice_studio import proposals as p,campaigns as ca
    from voice_studio.pcm_assets import PCMStore
    from tests.integration import test_f11_campaigns as f11,test_f14_proposals as f14
    from tests.integration.test_f13_experience import collect,event
    db,org,ids,_,version=env
    _,g,m=published
    # Proposal/campaign are independent entities; use real publication pins.
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        ev=collect((c,h),org,[event(kind="unknown_question",version_id=version,
            graph_digest=m["graph_digest"],manifest_digest=m["digest"])])["items"][0]
        base=f14.body(g,version,[ev["id"]],base_manifest_digest=m["digest"])
        proposal=f14.create(c,h,org,base)
        campaign=f11.create((c,h),env,published)
        f11.import_rows((c,h),campaign,[f11.basis()])
    def patch_proposal(conn,role,title):
        return p.edit(conn,ids[role],proposal["id"],proposal["revision"],proposal["digest"],
                      p.Proposal.model_validate(base|{"title":title}),str(uuid4()))
    results=race_transactions(db,[lambda c:patch_proposal(c,"owner","Race A"),
                                 lambda c:patch_proposal(c,"admin","Race B")])
    assert sorted(code for code,_ in results)==[200,409]
    assert [v for code,v in results if code==409]==["revision_conflict"]
    edited=next(v for code,v in results if code==200)
    assert edited["revision"]==proposal["revision"]+1
    def submit(conn,role):
        return p.submit(conn,ids[role],edited["id"],edited["revision"],edited["digest"],str(uuid4()))
    results=race_transactions(db,[lambda c:submit(c,"owner"),lambda c:submit(c,"admin")])
    assert results[0]==results[1] and results[0][0]==200
    submitted=results[0][1]
    assert submitted["status"]=="submitted"
    def decide(conn,role,approve):
        return p.decide(conn,ids[role],submitted["id"],submitted["digest"],str(uuid4()),
                        approve=approve,reason=None if approve else "Synthetic opposing decision")
    # Competing decisions (approve/reject) have exactly one winner.
    results=race_transactions(db,[lambda c:decide(c,"owner",True),lambda c:decide(c,"admin",False)])
    assert sorted(code for code,_ in results)==[200,409]
    terminal=next(v for code,v in results if code==200)
    assert terminal["status"] in ("approved","rejected")
    assert [v for code,v in results if code==409]==["invalid_state"]
    with db.connection() as conn:
        assert conn.execute("SELECT count(*) FROM scenario_versions").fetchone()[0]==1+int(terminal["status"]=="approved")
        assert conn.execute("SELECT count(*) FROM audit_log WHERE entity_id=? AND action IN ('proposal_approve','proposal_reject')",
                            (proposal["id"],)).fetchone()[0]==1
        assert conn.execute("SELECT count(*) FROM audit_log WHERE entity_id=? AND action='proposal_submit'",
                            (proposal["id"],)).fetchone()[0]==1
        assert conn.execute("SELECT count(*) FROM offline_publications").fetchone()[0]==1
    def patch_campaign(conn,role,name):
        return ca.patch(conn,ids[role],campaign["id"],campaign["revision"],campaign["draft_digest"],
                        ca.Draft.model_validate(f11.draft(name=name)),str(uuid4()))
    results=race_transactions(db,[lambda c:patch_campaign(c,"owner","Race A"),
                                 lambda c:patch_campaign(c,"admin","Race B")])
    assert sorted(code for code,_ in results)==[200,409]
    assert [v for code,v in results if code==409]==["revision_conflict"]
    updated=next(v for code,v in results if code==200)
    request=ca.RunRequest.model_validate(f11.request(updated,"assign"))
    def assign(conn,role):
        return ca.execute(conn,ids[role],updated["id"],request,PCMStore(db),str(uuid4()))
    results=race_transactions(db,[lambda c:assign(c,"owner"),lambda c:assign(c,"admin")])
    assert results[0]==results[1] and results[0][0]==200
    with db.connection() as conn:
        assert conn.execute("SELECT count(*) FROM offline_campaign_runs WHERE campaign_id=?",
                            (campaign["id"],)).fetchone()[0]==1
        assert conn.execute("SELECT count(*) FROM offline_campaign_assignments WHERE campaign_id=?",
                            (campaign["id"],)).fetchone()[0]==1
        assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]
    # Experiment enrollment has no revision/PATCH API: its CAS equivalent
    # is the immutable identity/stratum key. Covered in a separate slice.


def test_crm_unknown_restart_replay_and_confirmation_once(env,published,monkeypatch):
    from voice_studio import crm
    from tests.integration import test_f15_crm as f15
    db,org,_,_,_=env
    calls=[]
    def uncertain(self,conn,org,op):
        calls.append(op.operation_id)
        return "applied",{"operation_id":"wrong"}
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        b=f15.binding(c,h,org)
        campaign=f15.campaign_fixture(c,h,env,published)
        outcome=f15.outcome(b,campaign,source="fake")
        fields={k:outcome[k] for k in ("identity","deal_id","stage","amount_micro_rub")}
        operation=f15.op(b,"stage_result",fields,operation_id=outcome["operation_id"])
        with monkeypatch.context() as mp:
            mp.setattr(crm.FakeCrmAdapter,"execute",uncertain)
            pending=f15.post(c,h,org,operation)
            assert pending["status"]=="unknown"
    # New app instance, same durable DB. No second adapter mutation.
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        with monkeypatch.context() as mp:
            mp.setattr(crm.FakeCrmAdapter,"execute",uncertain)
            assert f15.post(c,h,org,operation)==pending
            f15.post(c,h,org,operation|{"fields":fields|{"amount_micro_rub":1}},409)
            assert f15.recover(c,h,org,operation,"retry")["status"]=="unknown"
            f15.import_result(c,h,org,outcome,409)
            assert calls==[operation["operation_id"]]
            mp.setattr(crm.FakeCrmAdapter,"readback",lambda self,conn,org,op:
                       {"operation_id":op.operation_id,"simulated":True,"fields":op.fields})
            applied=f15.recover(c,h,org,operation)
            assert applied["status"]=="applied"
            assert f15.post(c,h,org,operation)==applied
            assert calls==[operation["operation_id"]]
        imported=f15.import_result(c,h,org,outcome)
        assert f15.import_result(c,h,org,outcome)==imported
        confirmed=f15.confirm_result(c,h,org,imported)
        assert confirmed["status"]=="confirmed"
        assert f15.confirm_result(c,h,org,imported)==confirmed
        assert f15.import_result(c,h,org,outcome)==confirmed
        total=f15.report(c,org)["total"]
        assert total["revenue_micro_rub"]==500000 and total["cost_micro_rub"]==200000
    with db.connection() as conn:
        for table in ("offline_crm_operations","offline_crm_outcomes","offline_crm_confirmations","offline_financial_attribution"):
            assert conn.execute("SELECT count(*) FROM "+table).fetchone()[0]==1
        assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]
