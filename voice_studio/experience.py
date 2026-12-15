"""F13 immutable offline evidence journal. No runtime, graph or CRM writes."""
import json
import time
from typing import Literal
from uuid import UUID, uuid5

from fastapi import HTTPException
from pydantic import Field, field_validator, model_validator
from .api import StrictModel
from .graph import UUIDText, Digest, canonical_json
from .campaigns import LEADERS, READERS, audit, clean, digest, identity
from . import auth

Kind = Literal["unknown_question","routing_error","positive_moment","refusal","opt_out","crm_outcome","manual_note"]
Source = Literal["offline_simulation","experiment_observation","manual_import"]
KINDS = ("unknown_question","routing_error","positive_moment","refusal","opt_out","crm_outcome","manual_note")
NS = UUID("bade3fd1-1f91-45d7-b5ea-d7ef25a68e13")
MAX_EVENTS = 100000

class Evidence(StrictModel):
    evidence_id: str = Field(min_length=1,max_length=256)
    text: str = Field(default="",max_length=2000)
    start_ms: int|None = Field(default=None,ge=0,le=86400000)
    end_ms: int|None = Field(default=None,ge=0,le=86400000)
    asset_id: UUIDText|None = None
    asset_digest: Digest|None = None
    turn: int|None = Field(default=None,ge=0,le=1000)
    node: str|None = Field(default=None,max_length=128)

    @field_validator("evidence_id","text","node")
    @classmethod
    def normalized(cls,v):
        return clean(v) if v is not None else None

    @model_validator(mode="after")
    def valid(self):
        if not self.evidence_id:
            raise ValueError("evidence reference required")
        if (self.start_ms is None)!=(self.end_ms is None) or (self.start_ms is not None and self.end_ms<self.start_ms):
            raise ValueError("invalid evidence interval")
        if (self.asset_id is None)!=(self.asset_digest is None):
            raise ValueError("asset digest required")
        return self

class Event(StrictModel):
    source: Source
    source_id: str = Field(min_length=1,max_length=256)
    evidence_key: str = Field(min_length=1,max_length=256)
    kind: Kind
    reason: str = Field(min_length=1,max_length=256)
    segment: str = Field(default="all",min_length=1,max_length=80)
    session_id: UUIDText|None = None
    identity: str|None = Field(default=None,max_length=40)
    experiment_id: UUIDText|None = None
    version_id: UUIDText|None = None
    graph_digest: Digest|None = None
    manifest_digest: Digest|None = None
    occurred_at: int = Field(ge=0,le=4102444800)
    evidence: list[Evidence] = Field(min_length=1,max_length=16)

    @field_validator("source_id","evidence_key","reason","segment")
    @classmethod
    def normalized(cls,v):
        v=clean(v)
        if not v: raise ValueError("empty event field")
        return v

    @field_validator("identity")
    @classmethod
    def phone(cls,v):
        return identity(v) if v is not None else None

    @model_validator(mode="after")
    def valid(self):
        if any(v is not None for v in (self.version_id,self.graph_digest,self.manifest_digest)) and not all((self.version_id,self.graph_digest,self.manifest_digest)):
            raise ValueError("complete publication pin required")
        if self.experiment_id and not self.identity:
            raise ValueError("experiment requires identity")
        if len({x.evidence_id for x in self.evidence})!=len(self.evidence):
            raise ValueError("duplicate evidence reference")
        return self

class Filters(StrictModel):
    kind: Kind|None = None
    source: Source|None = None
    reason: str|None = Field(default=None,max_length=256)
    segment: str|None = Field(default=None,max_length=80)
    identity: str|None = Field(default=None,max_length=40)
    experiment_id: UUIDText|None = None
    version_id: UUIDText|None = None
    from_at: int|None = Field(default=None,ge=0,le=4102444800)
    to_at: int|None = Field(default=None,ge=0,le=4102444800)

    @field_validator("identity")
    @classmethod
    def phone(cls,v):
        return identity(v) if v is not None else None

    @model_validator(mode="after")
    def dates(self):
        if self.from_at is not None and self.to_at is not None and self.from_at>self.to_at:
            raise ValueError("invalid period")
        return self

def row_event(row):
    d=dict(row)
    d["evidence"]=json.loads(d.pop("evidence_json"))
    return {**d,"offline_only":True}

def publication_pin(conn,org,version):
    p=conn.execute("SELECT * FROM offline_publications WHERE org_id=? AND version_id=?",(org,version)).fetchone()
    if not p: raise HTTPException(404,"not_found")
    return {k:p[k] for k in ("version_id","graph_digest","manifest_digest")}

def assignment_pin(conn,org,eid,phone):
    a=conn.execute("""SELECT a.*,v.version_id,v.graph_digest,v.manifest_digest
       FROM offline_experiment_assignments a JOIN offline_experiment_arms v
       ON v.org_id=a.org_id AND v.experiment_id=a.experiment_id AND v.arm=a.arm
       WHERE a.org_id=? AND a.experiment_id=? AND a.identity=?""",(org,eid,phone)).fetchone()
    if not a: raise HTTPException(404,"not_found")
    return a

def insert(conn,actor,org,event,rid,*,now=None):
    auth.membership(conn,actor,org,roles=LEADERS)
    now=int(time.time()) if now is None else now
    if event.occurred_at>now:
        raise HTTPException(422,"invalid_request")
    if event.experiment_id:
        a=assignment_pin(conn,org,event.experiment_id,event.identity)
        if event.segment!=a["stratum"] or event.occurred_at<a["assigned_at"]:
            raise HTTPException(422,"invalid_request")
        if any(getattr(event,k)!=a[k] for k in ("version_id","graph_digest","manifest_digest")):
            raise HTTPException(409,"digest_conflict")
    if event.version_id:
        pin=publication_pin(conn,org,event.version_id)
        if any(getattr(event,k)!=v for k,v in pin.items()):
            raise HTTPException(409,"digest_conflict")
        manifest=json.loads(conn.execute("SELECT manifest_json FROM offline_publications WHERE org_id=? AND version_id=?",(org,event.version_id)).fetchone()[0])
        assets={(x["pcm_id"],x["pcm_sha256"]) for x in manifest["entries"]}
    else:
        assets=set()
    if any(x.asset_id and (x.asset_id,x.asset_digest) not in assets for x in event.evidence):
        raise HTTPException(422,"invalid_request")
    data=event.model_dump(mode="json")
    h=digest(data)
    event_id=str(uuid5(NS,canonical_json([org,event.source,event.source_id,event.evidence_key,event.kind])))
    old=conn.execute("SELECT * FROM offline_experience_events WHERE org_id=? AND id=?",(org,event_id)).fetchone()
    if old:
        if old["input_digest"]!=h: raise HTTPException(409,"idempotency_conflict")
        return row_event(old),False
    if conn.execute("SELECT count(*) FROM offline_experience_events WHERE org_id=?",(org,)).fetchone()[0]>=MAX_EVENTS:
        raise HTTPException(429,"rate_limited")
    conn.execute("""INSERT INTO offline_experience_events
       (org_id,id,source,source_id,evidence_key,kind,reason,segment,session_id,identity,experiment_id,
        version_id,graph_digest,manifest_digest,occurred_at,evidence_json,input_digest,actor_id,created_at)
       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
       (org,event_id,event.source,event.source_id,event.evidence_key,event.kind,event.reason,event.segment,
        event.session_id,event.identity,event.experiment_id,event.version_id,event.graph_digest,event.manifest_digest,
        event.occurred_at,canonical_json(data["evidence"]),h,actor,now))
    audit(conn,rid,actor,org,"experience_insert",event_id)
    return row_event(conn.execute("SELECT * FROM offline_experience_events WHERE org_id=? AND id=?",(org,event_id)).fetchone()),True

def collect_simulation(conn,actor,org,run_id,rid):
    auth.membership(conn,actor,org,roles=LEADERS)
    row=conn.execute("SELECT * FROM simulation_runs WHERE org_id=? AND id=? AND fixture_set='f10-script-v1'",(org,run_id)).fetchone()
    if not row: raise HTTPException(404,"not_found")
    pin=publication_pin(conn,org,row["version_id"])
    result=json.loads(row["results_json"])
    if row["graph_digest"]!=pin["graph_digest"] or not result.get("offline_only"):
        raise HTTPException(409,"digest_conflict")
    if row["status"]=="complete" and any(result.get(k)!=pin[k] for k in ("graph_digest","manifest_digest")):
        raise HTTPException(409,"digest_conflict")
    entries=[]
    def add(kind,key,reason,evidence):
        entries.append(Event(source="offline_simulation",source_id=run_id,evidence_key=key,
            kind=kind,reason=reason,segment="simulation",session_id=run_id,
            occurred_at=row["created_at"],evidence=[evidence],**pin))
    for i,c in enumerate(result.get("classifications",[])):
        intent=c["intent"]
        kind={"unknown":"unknown_question","interested":"positive_moment","refusal":"refusal","opt_out":"opt_out"}.get(intent)
        if kind:
            # F10 stores intent and span, not the original transcript.
            # Do not invent text or millisecond timestamps from character offsets.
            add(kind,"classification:"+str(i),intent,Evidence(evidence_id=run_id+":classification:"+str(i),
                turn=c["turn"],text="Scripted classification: "+intent))
    for i,x in enumerate(result.get("events",[])):
        reason=x.get("reason")
        if reason in ("invalid_pin","invalid_state","invalid_facts","visit_limit","turn_limit","uncertain_critical"):
            add("routing_error","event:"+str(i),reason,Evidence(evidence_id=run_id+":event:"+str(i),
                node=x.get("node"),asset_id=x.get("asset"),asset_digest=x.get("sha256")))
        elif reason=="fallback":
            add("manual_note","event:"+str(i),"fallback_review",Evidence(evidence_id=run_id+":event:"+str(i),
                node=x.get("node"),asset_id=x.get("asset"),asset_digest=x.get("sha256")))
    if row["status"]=="failed":
        add("manual_note","failure",result.get("error","simulation_failed"),Evidence(evidence_id=run_id+":failure"))
    return save_batch(conn,actor,org,entries,rid)

def collect_observation(conn,actor,org,eid,phone,rid):
    auth.membership(conn,actor,org,roles=LEADERS)
    phone=identity(phone)
    a=assignment_pin(conn,org,eid,phone)
    o=conn.execute("SELECT * FROM offline_experiment_observations WHERE org_id=? AND experiment_id=? AND identity=?",(org,eid,phone)).fetchone()
    if not o: raise HTTPException(404,"not_found")
    pin={k:a[k] for k in ("version_id","graph_digest","manifest_digest")}
    entries=[]
    def add(kind,reason):
        entries.append(Event(source="experiment_observation",source_id=o["request_key"],evidence_key=kind,
            kind=kind,reason=reason,segment=a["stratum"],identity=phone,experiment_id=eid,
            occurred_at=o["observed_at"],evidence=[Evidence(evidence_id=o["evidence_ref"])],**pin))
    add("crm_outcome","offline_conversion" if o["converted"] else "offline_answered" if o["answered"] else "offline_unanswered")
    if o["critical"]!="none":
        add("manual_note",o["critical"])
    return save_batch(conn,actor,org,entries,rid)

def save_batch(conn,actor,org,entries,rid):
    auth.membership(conn,actor,org,roles=LEADERS)
    items=[];created=0
    for event in entries:
        item,new=insert(conn,actor,org,event,rid)
        items.append(item);created+=int(new)
    return {"items":items,"created":created,"duplicates":len(items)-created,"offline_only":True}

def manual_import(conn,actor,org,entries,rid):
    if not 1<=len(entries)<=200 or any(x.source!="manual_import" for x in entries):
        raise HTTPException(422,"invalid_request")
    return save_batch(conn,actor,org,entries,rid)


def filtered(conn,org,f):
    where=["org_id=?"];args=[org]
    for key,value in f.model_dump().items():
        if value is None:continue
        column,op=("occurred_at",">=") if key=="from_at" else ("occurred_at","<=") if key=="to_at" else (key,"=")
        where.append(column+op+"?");args.append(value)
    return conn.execute("SELECT * FROM offline_experience_events WHERE "+" AND ".join(where)+" ORDER BY occurred_at DESC,id",args)

def list_events(conn,actor,org,f,limit=50,offset=0):
    auth.membership(conn,actor,org,roles=READERS)
    from itertools import islice
    return {"items":[row_event(x) for x in islice(filtered(conn,org,f),offset,offset+limit)],
            "limit":limit,"offset":offset,"offline_only":True}

def analytics(conn,actor,org,f):
    auth.membership(conn,actor,org,roles=READERS)
    from collections import Counter,defaultdict
    events=list(filtered(conn,org,f))
    # Cohort = assigned units, not event rows. A campaign assignment and an
    # experiment assignment are different units and must not be pooled.
    cohort={}
    for a in conn.execute("""SELECT a.experiment_id,a.identity,a.stratum,a.assigned_at,v.version_id,
        o.answered,o.observed_at,e.design_json FROM offline_experiment_assignments a
        JOIN offline_experiment_arms v ON v.org_id=a.org_id AND v.experiment_id=a.experiment_id AND v.arm=a.arm
        JOIN offline_experiments e ON e.org_id=a.org_id AND e.id=a.experiment_id
        LEFT JOIN offline_experiment_observations o ON o.org_id=a.org_id AND o.experiment_id=a.experiment_id AND o.identity=a.identity
        WHERE a.org_id=?""",(org,)):
        if any(value is not None and a[key]!=value for key,value in
               (("experiment_id",f.experiment_id),("identity",f.identity),("stratum",f.segment),("version_id",f.version_id))):continue
        if f.from_at is not None and a["assigned_at"]<f.from_at:continue
        if f.to_at is not None and a["assigned_at"]>f.to_at:continue
        window=json.loads(a["design_json"])["window_seconds"]
        answered=bool(a["answered"] and a["observed_at"]<=a["assigned_at"]+window
                      and (f.to_at is None or a["observed_at"]<=f.to_at))
        cohort[(a["experiment_id"],a["identity"])]=answered
    campaigns=0
    if f.experiment_id is None and f.segment is None:
        for a in conn.execute("""SELECT a.identity,c.version_id,r.evaluated_at FROM offline_campaign_assignments a
            JOIN offline_campaigns c ON c.org_id=a.org_id AND c.id=a.campaign_id
            JOIN offline_campaign_runs r ON r.org_id=a.org_id AND r.id=a.run_id WHERE a.org_id=?""",(org,)):
            if f.identity is not None and a["identity"]!=f.identity:continue
            if f.version_id is not None and a["version_id"]!=f.version_id:continue
            if f.from_at is not None and a["evaluated_at"]<f.from_at:continue
            if f.to_at is not None and a["evaluated_at"]>f.to_at:continue
            campaigns+=1
    assigned=len(cohort);answered=sum(cohort.values())
    groups={key:dict(sorted(Counter(x[key] for x in events).items())) for key in ("kind","source","reason","segment")}
    rates=[]
    for kind in KINDS:
        units={(x["experiment_id"],x["identity"]) for x in events if x["kind"]==kind and (x["experiment_id"],x["identity"]) in cohort}
        yes=sum(cohort[u] for u in units)
        rates.append({"kind":kind,"events":groups["kind"].get(kind,0),"assigned_units_with_event":len(units),
                      "answered_units_with_event":yes,"rate_assigned":len(units)/assigned if assigned else None,
                      "rate_answered":yes/answered if answered else None})
    return {"offline_only":True,"event_count":len(events),"groups":groups,"rates":rates,
            "denominators":{"experiment_assigned":assigned,"experiment_answered":answered,
                            "campaign_assigned":campaigns,"campaign_answered":None},
            "filters":f.model_dump(mode="json"),
            "limitations":["event filters restrict numerators; cohort filters restrict denominators",
                           "period filters assignment time for cohort and occurrence time for events",
                           "campaign plans have no observed answer denominator",
                           "simulation events without assigned identity are counts only"]}

def sample(conn,actor,org,f,seed,limit,rid):
    auth.membership(conn,actor,org,roles=LEADERS)
    if not 1<=limit<=200 or not 1<=len(seed)<=128 or not seed.strip():
        raise HTTPException(422,"invalid_request")
    from collections import defaultdict
    rows=list(filtered(conn,org,f))
    # Proportional stratification by kind/source/segment, largest remainder.
    strata=defaultdict(list)
    for row in rows:
        strata[(row["kind"],row["source"],row["segment"])].append(row)
    n=min(limit,len(rows));chosen=[]
    if rows:
        quotas={k:n*len(v)//len(rows) for k,v in strata.items()}
        remainder=n-sum(quotas.values())
        order=sorted(strata,key=lambda k:(-(n*len(strata[k])%len(rows)),digest([seed,k])))
        for k in order[:remainder]:quotas[k]+=1
        for k,v in sorted(strata.items()):
            chosen.extend(sorted(v,key=lambda x:(digest([seed,x["id"]]),x["id"]))[:quotas[k]])
    chosen.sort(key=lambda x:x["id"])
    snapshot=digest(sorted((x["id"],x["input_digest"]) for x in rows))
    result={"seed":seed,"limit":limit,"size":len(chosen),"population":len(rows),
            "population_digest":snapshot,"filters":f.model_dump(mode="json"),
            "items":[row_event(x) for x in chosen],"offline_only":True,
            "method":"proportional_kind_source_segment_v1"}
    result["digest"]=digest({k:v for k,v in result.items() if k!="items"}|{"ids":[x["id"] for x in chosen]})
    audit(conn,rid,actor,org,"experience_sample",None)
    return result


def collect_safely(conn,actor,org,rid,collector,*args):
    """Isolate journal writes from the already persisted source transaction."""
    conn.execute("SAVEPOINT experience_collect")
    try:
        result=collector(conn,actor,org,*args,rid)
    except Exception:
        conn.execute("ROLLBACK TO experience_collect")
        conn.execute("RELEASE experience_collect")
        auth.audit(conn,rid,"experience_collect","failure",org_id=org,actor_id=actor)
        return None
    conn.execute("RELEASE experience_collect")
    return result
