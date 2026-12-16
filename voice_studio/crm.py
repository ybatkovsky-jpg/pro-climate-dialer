"""F15 offline-only typed CRM adapter; no network clients or credentials."""
import json
import time
from typing import Annotated, Literal
from pydantic import Field, field_validator, model_validator
from fastapi import HTTPException
from .api import StrictModel
from .graph import UUIDText, Digest, canonical_json
from .campaigns import identity, digest, LEADERS, READERS, audit
from . import auth

Token = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")]
Money = Annotated[int, Field(ge=0,le=10**14)]

class Binding(StrictModel):
    id: UUIDText
    portal: Token
    external_org: Token

class Contact(StrictModel):
    identity: str = Field(max_length=40)
    @field_validator("identity")
    @classmethod
    def normalize(cls,v):
        return identity(v)

class Deal(StrictModel):
    deal_id: Token

class Stage(Contact, Deal):
    stage: Literal["open","won","lost"]
    amount_micro_rub: Money | None = None

class Recording(Contact):
    session_id: UUIDText
    asset_id: UUIDText
    asset_digest: Digest

class Reconcile(Deal):
    read_only: Literal[True] = True

class Operation(StrictModel):
    operation_id: UUIDText
    binding_id: UUIDText
    portal: Token
    external_org: Token
    kind: Literal["read_contact","read_deal","stage_result","deliver_recording","reconcile"]
    fields: dict
    @model_validator(mode="after")
    def typed(self):
        model={"read_contact":Contact,"read_deal":Deal,"stage_result":Stage,
               "deliver_recording":Recording,"reconcile":Reconcile}[self.kind]
        self.fields=model.model_validate(self.fields).model_dump(mode="json")
        return self

class Outcome(Stage):
    operation_id: UUIDText
    binding_id: UUIDText
    session_id: UUIDText | None = None
    campaign_id: UUIDText | None = None
    experiment_id: UUIDText | None = None
    source: Literal["fake","manual_import"]
    occurred_at: int = Field(ge=0,le=4102444800)

def fail(code=422,detail="invalid_request"):
    raise HTTPException(code,detail)

def bind(conn,actor,org,b,rid):
    auth.membership(conn,actor,org,roles=LEADERS)
    existing=conn.execute("SELECT * FROM offline_crm_bindings WHERE org_id=? AND id=?",(org,b.id)).fetchone()
    if existing:
        if (existing["portal"],existing["external_org"])!=(b.portal,b.external_org):
            fail(409,"idempotency_conflict")
        return dict(existing)
    if conn.execute("SELECT 1 FROM offline_crm_bindings WHERE org_id=? AND portal=? AND external_org=?",
                    (org,b.portal,b.external_org)).fetchone():
        fail(409,"idempotency_conflict")
    conn.execute("INSERT INTO offline_crm_bindings VALUES(?,?,?,?,?,?)",
                 (org,b.id,b.portal,b.external_org,actor,int(time.time())))
    audit(conn,rid,actor,org,"crm_bind",b.id)
    return dict(binding(conn,org,b.id))

def binding(conn,org,bid):
    row=conn.execute("SELECT * FROM offline_crm_bindings WHERE org_id=? AND id=?",(org,bid)).fetchone()
    if not row:
        fail(404,"not_found")
    return row

def operation(conn,org,oid):
    row=conn.execute("SELECT * FROM offline_crm_operations WHERE org_id=? AND operation_id=?",(org,oid)).fetchone()
    if not row:
        fail(404,"not_found")
    return row

def latest(conn,org,oid):
    return conn.execute("SELECT * FROM offline_crm_attempts WHERE org_id=? AND operation_id=? ORDER BY seq DESC LIMIT 1",(org,oid)).fetchone()

def view(conn,row):
    result=dict(row)
    result["input"]=json.loads(result.pop("input_json"))
    a=latest(conn,row["org_id"],row["operation_id"])
    result.update(status=a["status"],attempt=a["seq"],readback=json.loads(a["readback_json"]) if a["readback_json"] else None,
                  updated_at=a["created_at"],adapter="fake",offline_only=True)
    return result

def append(conn,actor,org,oid,status,readback=None):
    a=latest(conn,org,oid)
    conn.execute("INSERT INTO offline_crm_attempts VALUES(?,?,?,?,?,?,?)",
                 (org,oid,1 if a is None else a["seq"]+1,status,
                  canonical_json(readback) if readback is not None else None,actor,int(time.time())))

class FakeCrmAdapter:
    """A deterministic local adapter. Confirmed operation history is its readback store."""
    def readback(self,conn,org,op):
        # Never assert an unknown write succeeded. Only persisted applied evidence counts.
        row=conn.execute("""SELECT readback_json FROM offline_crm_attempts
            WHERE org_id=? AND operation_id=? AND status='applied' ORDER BY seq DESC LIMIT 1""",
            (org,op.operation_id)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def execute(self,conn,org,op):
        f=op.fields
        if op.kind in {"read_deal","reconcile","read_contact"}:
            key="identity" if op.kind=="read_contact" else "deal_id"
            # Exact binding and scoped confirmed records only; missing data is not success.
            rows=conn.execute("""SELECT o.payload_json FROM offline_crm_outcomes o
                JOIN offline_crm_confirmations c ON c.org_id=o.org_id AND c.operation_id=o.operation_id
                WHERE o.org_id=? AND o.binding_id=? AND o."""+key+"=? ORDER BY o.occurred_at DESC,o.operation_id LIMIT 1",
                (org,op.binding_id,f[key])).fetchone()
            return ("applied",{"found":bool(rows),"record":json.loads(rows[0]) if rows else None,"operation_id":op.operation_id})
        # A fake mutation is explicitly simulated, never an external CRM write.
        return ("applied",{"operation_id":op.operation_id,"simulated":True,"fields":f})

class LiveCrmAdapter:
    """Deliberately unavailable in F15. No HTTP implementation or credentials."""
    def execute(self,*args,**kwargs):
        fail(409,"invalid_state")
    def readback(self,*args,**kwargs):
        fail(409,"invalid_state")

def validate_binding(conn,org,op):
    b=binding(conn,org,op.binding_id)
    if (b["portal"],b["external_org"])!=(op.portal,op.external_org):
        fail(422)

def execute(conn,actor,org,op,rid,adapter=None):
    auth.membership(conn,actor,org,roles=LEADERS)
    validate_binding(conn,org,op)
    payload=op.model_dump(mode="json")
    d=digest(payload)
    row=conn.execute("SELECT * FROM offline_crm_operations WHERE org_id=? AND operation_id=?",(org,op.operation_id)).fetchone()
    if row:
        if row["input_digest"]!=d:
            fail(409,"idempotency_conflict")
        return view(conn,row)
    if conn.execute("SELECT count(*) FROM offline_crm_operations WHERE org_id=?",(org,)).fetchone()[0]>=10000:
        fail(429,"rate_limited")
    if op.kind=="deliver_recording":
        # Only a synthetic receipt, pinned to an actual local asset and session.
        if not conn.execute("SELECT 1 FROM simulation_runs WHERE org_id=? AND id=?",(org,op.fields["session_id"])).fetchone():
            fail(404,"not_found")
        # No binary is transferred by F15.
        fail(409,"invalid_state")
    conn.execute("INSERT INTO offline_crm_operations VALUES(?,?,?,?,?,?,?,?)",
        (org,op.operation_id,op.binding_id,op.kind,canonical_json(payload),d,actor,int(time.time())))
    append(conn,actor,org,op.operation_id,"pending")
    perform(conn,actor,org,op,rid,adapter or FakeCrmAdapter())
    return view(conn,operation(conn,org,op.operation_id))

def perform(conn,actor,org,op,rid,adapter):
    try:
        status,back=adapter.execute(conn,org,op)
        if status not in {"applied","unknown","failed"}:
            raise ValueError("invalid adapter status")
        if status=="applied" and (not isinstance(back,dict) or back.get("operation_id")!=op.operation_id):
            status,back="unknown",None
    except Exception:
        status,back="unknown",None
    append(conn,actor,org,op.operation_id,status,back)
    audit(conn,rid,actor,org,"crm_"+status,op.operation_id)

def recover(conn,actor,org,oid,rid,retry=False,adapter=None):
    auth.membership(conn,actor,org,roles=LEADERS)
    row=operation(conn,org,oid)
    op=Operation.model_validate(json.loads(row["input_json"]))
    validate_binding(conn,org,op)
    adapter=adapter or FakeCrmAdapter()
    state=latest(conn,org,oid)["status"]
    if state=="applied":
        return view(conn,row)
    if latest(conn,org,oid)["seq"]>=40:
        fail(429,"rate_limited")
    try:
        back=adapter.readback(conn,org,op)
    except Exception:
        back=None
    if isinstance(back,dict) and back.get("operation_id")==oid:
        append(conn,actor,org,oid,"applied",back)
        audit(conn,rid,actor,org,"crm_readback",oid)
    elif retry and (state=="failed" or op.kind in {"read_contact","read_deal","reconcile"}):
        append(conn,actor,org,oid,"pending")
        perform(conn,actor,org,op,rid,adapter)
    else:
        # Unknown mutations cannot be blindly retried.
        append(conn,actor,org,oid,"unknown")
        audit(conn,rid,actor,org,"crm_unknown",oid)
    return view(conn,row)


def assignment_links(conn,org,o):
    """Derive attribution from immutable existing assignments, not client amounts."""
    if not o.campaign_id and not o.experiment_id:
        fail(422)
    ca=ea=None
    if o.campaign_id:
        ca=conn.execute("""SELECT a.*,c.version_id,r.evaluated_at FROM offline_campaign_assignments a
            JOIN offline_campaigns c ON c.org_id=a.org_id AND c.id=a.campaign_id
            JOIN offline_campaign_runs r ON r.org_id=a.org_id AND r.id=a.run_id
            WHERE a.org_id=? AND a.campaign_id=? AND a.identity=?""",
            (org,o.campaign_id,o.identity)).fetchone()
        if ca is None:fail(404,"not_found")
        if ca["evaluated_at"]>o.occurred_at:fail()
    if o.experiment_id:
        ea=conn.execute("""SELECT a.*,v.version_id FROM offline_experiment_assignments a
            JOIN offline_experiment_arms v ON v.org_id=a.org_id AND v.experiment_id=a.experiment_id AND v.arm=a.arm
            WHERE a.org_id=? AND a.experiment_id=? AND a.identity=?""",
            (org,o.experiment_id,o.identity)).fetchone()
        if ea is None:fail(404,"not_found")
        if ea["assigned_at"]>o.occurred_at:fail()
    if ca and ea and ca["version_id"]!=ea["version_id"]:fail()
    if o.session_id:
        # A simulation alone cannot establish contact identity; require an F13
        # event linking the exact session, identity and corresponding version.
        pin=(ca or ea)["version_id"]
        if not conn.execute("""SELECT 1 FROM offline_experience_events
            WHERE org_id=? AND session_id=? AND identity=? AND version_id=?
            AND occurred_at<=?""",(org,o.session_id,o.identity,pin,o.occurred_at)).fetchone():
            fail(404,"not_found")
    return ca,ea

def outcome_view(conn,row):
    r=dict(row)
    r["payload"]=json.loads(r.pop("payload_json"))
    c=conn.execute("SELECT * FROM offline_crm_confirmations WHERE org_id=? AND operation_id=?",
                   (r["org_id"],r["operation_id"])).fetchone()
    r["status"]="confirmed" if c else "pending"
    r["confirmation"]=dict(c) if c else None
    r["offline_only"]=True
    return r

def outcome_row(conn,org,oid):
    r=conn.execute("SELECT * FROM offline_crm_outcomes WHERE org_id=? AND operation_id=?",(org,oid)).fetchone()
    if not r:fail(404,"not_found")
    return r

def import_outcome(conn,actor,org,o,rid):
    auth.membership(conn,actor,org,roles=LEADERS)
    b=binding(conn,org,o.binding_id)
    payload=o.model_dump(mode="json")
    d=digest(payload)
    previous=conn.execute("SELECT * FROM offline_crm_outcomes WHERE org_id=? AND operation_id=?",(org,o.operation_id)).fetchone()
    if previous:
        if previous["digest"]!=d:fail(409,"idempotency_conflict")
        return outcome_view(conn,previous)
    if o.occurred_at>int(time.time()):fail()
    assignment_links(conn,org,o)
    # A CRM outcome must be bound to the exact typed stage-result operation.
    # Manual imports create a local receipt; fake results require a previously
    # applied matching operation. Neither is proof of external CRM settlement.
    op=Operation(operation_id=o.operation_id,binding_id=o.binding_id,portal=b["portal"],
                 external_org=b["external_org"],kind="stage_result",
                 fields=Stage(identity=o.identity,deal_id=o.deal_id,stage=o.stage,
                              amount_micro_rub=o.amount_micro_rub).model_dump(mode="json"))
    if o.source=="fake":
        existing=operation(conn,org,o.operation_id)
        if existing["input_digest"]!=digest(op.model_dump(mode="json")):fail(409,"idempotency_conflict")
        if latest(conn,org,o.operation_id)["status"]!="applied":fail(409,"invalid_state")
    else:
        existing=execute(conn,actor,org,op,rid)
        if existing["status"]!="applied":fail(409,"invalid_state")
    conn.execute("""INSERT INTO offline_crm_outcomes
        (org_id,operation_id,binding_id,deal_id,stage,amount_micro_rub,identity,session_id,
         campaign_id,experiment_id,source,status,payload_json,digest,occurred_at,actor_id,created_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,'pending',?,?,?,?,?)""",
        (org,o.operation_id,o.binding_id,o.deal_id,o.stage,o.amount_micro_rub,o.identity,o.session_id,
         o.campaign_id,o.experiment_id,o.source,canonical_json(payload),d,o.occurred_at,actor,int(time.time())))
    audit(conn,rid,actor,org,"crm_outcome_import",o.operation_id)
    return outcome_view(conn,outcome_row(conn,org,o.operation_id))

def confirm(conn,actor,org,oid,expected_digest,rid):
    auth.membership(conn,actor,org,roles=LEADERS)
    row=outcome_row(conn,org,oid)
    if row["digest"]!=expected_digest:fail(409,"digest_conflict")
    if conn.execute("SELECT 1 FROM offline_crm_confirmations WHERE org_id=? AND operation_id=?",(org,oid)).fetchone():
        return outcome_view(conn,row)
    o=Outcome.model_validate(json.loads(row["payload_json"]))
    ca,ea=assignment_links(conn,org,o)
    if latest(conn,org,oid)["status"]!="applied":fail(409,"invalid_state")
    # One recognized terminal won revenue per binding/deal; no duplicate
    # recognition under fresh operation IDs. Open/lost stage confirmations
    # remain in the journal and do not reserve the revenue key.
    if o.stage=="won" and conn.execute("""SELECT 1 FROM offline_financial_attribution
        WHERE org_id=? AND binding_id=? AND deal_id=?""",(org,o.binding_id,o.deal_id)).fetchone():
        fail(409,"idempotency_conflict")
    now=int(time.time())
    conn.execute("INSERT INTO offline_crm_confirmations VALUES(?,?,?,?,?)",(org,oid,expected_digest,actor,now))
    if o.stage=="won":
        cost=ca["planned_micro_rub"] if ca else None
        seconds=ca["planned_seconds"] if ca else None
        revenue=o.amount_micro_rub
        # Multiple deals may belong to one assignment; per-deal cost/margin
        # are not additive. Reports aggregate each assignment cost once.
        conn.execute("""INSERT INTO offline_financial_attribution
            (org_id,operation_id,binding_id,deal_id,campaign_id,experiment_id,identity,
             planned_seconds,cost_micro_rub,revenue_micro_rub,margin_micro_rub,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (org,oid,o.binding_id,o.deal_id,o.campaign_id,o.experiment_id,o.identity,
             seconds,cost,revenue,revenue-cost if revenue is not None and cost is not None else None,now))
    audit(conn,rid,actor,org,"crm_outcome_confirm",oid)
    return outcome_view(conn,row)
