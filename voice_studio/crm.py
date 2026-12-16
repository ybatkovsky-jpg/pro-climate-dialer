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
