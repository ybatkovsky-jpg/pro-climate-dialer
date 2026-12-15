"""Offline only: independent SQLite writers and failure recovery."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from voice_studio import campaigns
from voice_studio.pcm_assets import PCMStore
from voice_studio.storage import StudioDB
from tests.integration.test_f07_recording import env
from tests.integration.test_f09_duplex import ready
from tests.integration.test_f10_simulation import published
from tests.integration.test_f11_campaigns import (
    session, create, import_rows, basis, request, run, endpoint, expect,
)

def execute(db,actor,row,body):
    with db.connection(write=True) as conn:
        return campaigns.execute(conn,actor,row["id"],campaigns.RunRequest.model_validate(body),
                                 PCMStore(db),str(uuid4()))

def race(db,actor,row,bodies):
    barrier=Barrier(len(bodies))
    def worker(body):
        independent=StudioDB(db.path,protected=db.protected)
        barrier.wait(timeout=15)
        return execute(independent,actor,row,body)
    with ThreadPoolExecutor(max_workers=len(bodies)) as pool:
        return list(pool.map(worker,bodies))

def counts(db,row):
    with db.connection() as conn:
        runs=conn.execute("SELECT count(*) FROM offline_campaign_runs WHERE campaign_id=?",(row["id"],)).fetchone()[0]
        n,cost=conn.execute("SELECT count(*),coalesce(sum(planned_micro_rub),0) FROM offline_campaign_assignments WHERE campaign_id=?",(row["id"],)).fetchone()
        return runs,n,cost

def test_concurrent_same_key(session,env,published):
    db,_,_=published
    row=create(session,env,published)
    import_rows(session,row,[basis(1),basis(2)])
    body=request(row,"assign")
    a,b=race(db,env[2]["owner"],row,[body,body])
    assert a==b
    assert counts(db,row)==(1,2,200000)

def test_concurrent_different_keys_budget(session,env,published):
    db,_,_=published
    row=create(session,env,published,budget_micro_rub=100000)
    import_rows(session,row,[basis(1),basis(2)])
    a,b=race(db,env[2]["owner"],row,[request(row,"assign"),request(row,"assign")])
    assert a["id"]!=b["id"]
    assert sum(x["eligible"] for r in (a,b) for x in r["items"])==1
    assert counts(db,row)==(2,1,100000)

def test_failure_after_first_insert(session,env,published,monkeypatch):
    db,_,_=published
    row=create(session,env,published)
    import_rows(session,row,[basis(1),basis(2)])
    body=request(row,"assign")
    actor=env[2]["owner"]
    class FaultConnection:
        def __init__(self,conn):self.conn=conn
        def execute(self,sql,params=()):
            result=self.conn.execute(sql,params)
            if sql.startswith("INSERT INTO offline_campaign_assignments"):
                assert self.conn.execute("SELECT count(*) FROM offline_campaign_assignments WHERE campaign_id=?",(row["id"],)).fetchone()[0]==1
                raise RuntimeError("synthetic process failure after first insert")
            return result
    with pytest.raises(RuntimeError,match="synthetic process failure"):
        with db.connection(write=True) as conn:
            campaigns.execute(FaultConnection(conn),actor,row["id"],campaigns.RunRequest.model_validate(body),PCMStore(db),str(uuid4()))
    assert counts(db,row)==(0,0,0)
    reopened=StudioDB(db.path,protected=db.protected)
    committed=execute(reopened,actor,row,body)
    assert execute(reopened,actor,row,body)==committed
    assert counts(db,row)==(1,2,200000)

def test_late_suppression_does_not_authorize_replay(session,env,published):
    from tests.integration.test_f07_recording import P
    c,h=session
    db,_,_=published
    row=create(session,env,published)
    contact=basis()
    import_rows(session,row,[contact])
    body=request(row,"assign")
    result=run(session,row,body)
    expect(c.post(P+"/campaign-suppressions",headers=h,json={
        "org_id":row["org_id"],"identity":contact["identity"],
        "reason":"opt_out","evidence_ref":"synthetic revocation"}),200)
    assert run(session,row,body)==result
    current=expect(c.get(endpoint(row,"/assignments")),200)
    assert current["live_authorized"] is False
    assert current["items"][0]["suppressed_now"]==1
    assert run(session,row)["items"][0]["reason"]=="suppressed"
    assert counts(db,row)==(2,1,100000)
