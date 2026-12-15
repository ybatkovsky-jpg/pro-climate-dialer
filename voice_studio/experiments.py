"""F12 fixed-design, offline-only randomization and binary outcome statistics."""
import json
import math
import time
from hashlib import sha256
from statistics import NormalDist
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field, field_validator, model_validator
from .api import StrictModel
from .graph import UUIDText, Digest
from .campaigns import digest, clean, identity, LEADERS, READERS, audit
from . import auth, publication

class Arm(StrictModel):
    key: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,32}$")
    version_id: UUIDText
    graph_digest: Digest
    manifest_digest: Digest
    weight: int = Field(ge=1,le=10000)
    control: bool = False

class Design(StrictModel):
    name: str = Field(min_length=1,max_length=160)
    hypothesis: str = Field(min_length=1,max_length=1000)
    seed: str = Field(min_length=1,max_length=128)
    arms: list[Arm] = Field(min_length=2,max_length=10)
    strata: list[str] = Field(min_length=1,max_length=32)
    primary_metric: Literal["conversion_assigned"] = "conversion_assigned"
    window_seconds: int = Field(ge=60,le=90*86400)
    baseline: float = Field(gt=0,lt=1)
    mde: float = Field(gt=0,lt=1)
    alpha: float = Field(ge=.001,le=.1)
    power: float = Field(ge=.5,le=.99)
    max_assignments: int = Field(ge=2,le=100000)
    end_at: int = Field(ge=1,le=4102444800)
    stopping_rule: Literal["fixed_horizon"] = "fixed_horizon"

    @field_validator("name","hypothesis","seed")
    @classmethod
    def text(cls,v):
        return clean(v)

    @model_validator(mode="after")
    def valid(self):
        if sum(a.control for a in self.arms)!=1:
            raise ValueError("one control required")
        if len({a.key for a in self.arms})!=len(self.arms) or len({a.version_id for a in self.arms})!=len(self.arms):
            raise ValueError("unique arm and version required")
        self.strata=sorted(clean(x) for x in self.strata)
        if any(len(s)>80 for s in self.strata) or len(set(self.strata))!=len(self.strata):
            raise ValueError("invalid strata")
        if self.baseline+self.mde>=1:
            raise ValueError("baseline plus MDE must be below one")
        self.arms=sorted(self.arms,key=lambda a:a.key)
        return self

class Assign(StrictModel):
    identity: str = Field(min_length=3,max_length=40)
    stratum: str = Field(min_length=1,max_length=80)

    @field_validator("identity")
    @classmethod
    def phone(cls,v):
        return identity(v)

    @field_validator("stratum")
    @classmethod
    def text(cls,v):
        return clean(v)

class Observation(StrictModel):
    identity: str = Field(min_length=3,max_length=40)
    request_key: UUIDText
    observed_at: int = Field(ge=0,le=4102444800)
    answered: bool
    converted: bool
    critical: Literal["none","opt_out_violation","unsafe","consent_violation","privacy_violation"]="none"
    evidence_ref: str = Field(min_length=1,max_length=256)

    @field_validator("identity")
    @classmethod
    def phone(cls,v):
        return identity(v)

    @field_validator("evidence_ref")
    @classmethod
    def evidence(cls,v):
        return clean(v)

    @model_validator(mode="after")
    def valid(self):
        if self.converted and not self.answered:
            raise ValueError("conversion requires answer")
        return self

def sample_size(baseline,mde,alpha=.05,power=.8):
    """Two-sided normal approximation, independent equal-sized groups."""
    p,q=baseline,baseline+mde
    if not (0<p<q<1 and 0<alpha<1 and .5<=power<1):
        raise ValueError("invalid statistical design")
    z=NormalDist().inv_cdf(1-alpha/2)
    beta=NormalDist().inv_cdf(power)
    mean=(p+q)/2
    return math.ceil((z*math.sqrt(2*mean*(1-mean))+beta*math.sqrt(p*(1-p)+q*(1-q)))**2/(q-p)**2)

def randomize(eid,design,contact):
    # The complete immutable variant set is included, not a mutable live version.
    pin=[(a.key,a.version_id,a.graph_digest,a.manifest_digest,a.weight) for a in design.arms]
    raw=digest([eid,contact.identity,design.seed,contact.stratum,pin])
    total=sum(a.weight for a in design.arms)
    bucket=int(raw,16)*total//(1<<256)
    for arm in design.arms:
        if bucket<arm.weight:
            return arm,raw
        bucket-=arm.weight
    raise AssertionError("unreachable bucket")

def scoped(conn,actor,eid,roles=READERS):
    row=conn.execute("SELECT * FROM offline_experiments WHERE id=?",(eid,)).fetchone()
    if row is None:
        raise HTTPException(404,"not_found")
    auth.membership(conn,actor,row["org_id"],roles=roles)
    return row

def design_of(row):
    raw=json.loads(row["design_json"])
    if digest(raw)!=row["design_digest"]:
        raise RuntimeError("experiment design digest mismatch")
    return Design.model_validate(raw)

def view(row):
    data=dict(row)
    data["design"]=design_of(row).model_dump(mode="json")
    del data["design_json"]
    return {**data,"offline_only":True,"live_authorized":False}

def create(conn,actor,org,design,rid,*,now=None):
    auth.membership(conn,actor,org,roles=LEADERS)
    now=int(time.time()) if now is None else now
    if design.end_at<=now:
        raise HTTPException(422,"invalid_request")
    if conn.execute("SELECT count(*) FROM offline_experiments WHERE org_id=?",(org,)).fetchone()[0]>=200:
        raise HTTPException(429,"rate_limited")
    for a in design.arms:
        p=publication.read_publication(conn,actor,a.version_id)
        if p["org_id"]!=org:
            raise HTTPException(404,"not_found")
        if (p["graph_digest"],p["manifest_digest"])!=(a.graph_digest,a.manifest_digest):
            raise HTTPException(409,"digest_conflict")
    eid=str(uuid4())
    data=design.model_dump(mode="json")
    from .graph import canonical_json
    conn.execute("INSERT INTO offline_experiments VALUES(?,?,?,?,?,?)",
                 (org,eid,canonical_json(data),digest(data),actor,now))
    for a in design.arms:
        conn.execute("INSERT INTO offline_experiment_arms VALUES(?,?,?,?,?,?,?,?)",
                     (org,eid,a.key,a.version_id,a.graph_digest,a.manifest_digest,a.weight,int(a.control)))
    audit(conn,rid,actor,org,"experiment_create",eid)
    return view(scoped(conn,actor,eid))

def stopped(conn,row):
    s=conn.execute("SELECT * FROM offline_experiment_stops WHERE org_id=? AND experiment_id=?",
                   (row["org_id"],row["id"])).fetchone()
    return dict(s) if s else None

def stop(conn,actor,row,reason,evidence,rid,now):
    if stopped(conn,row):
        return stopped(conn,row)
    conn.execute("INSERT INTO offline_experiment_stops VALUES(?,?,?,?,?,?)",
                 (row["org_id"],row["id"],reason,evidence,actor,now))
    audit(conn,rid,actor,row["org_id"],"experiment_stop",row["id"])
    return stopped(conn,row)

def assign(conn,actor,eid,body,rid,*,now=None):
    row=scoped(conn,actor,eid,LEADERS)
    d=design_of(row)
    org=row["org_id"]
    now=int(time.time()) if now is None else now
    old=conn.execute("SELECT * FROM offline_experiment_assignments WHERE org_id=? AND experiment_id=? AND identity=?",
                     (org,eid,body.identity)).fetchone()
    if old:
        if old["stratum"]!=body.stratum:
            raise HTTPException(409,"idempotency_conflict")
        return {**dict(old),"offline_only":True,"live_authorized":False}
    if body.stratum not in d.strata:
        raise HTTPException(422,"invalid_request")
    n=conn.execute("SELECT count(*) FROM offline_experiment_assignments WHERE org_id=? AND experiment_id=?",(org,eid)).fetchone()[0]
    if stopped(conn,row) or now>=d.end_at or n>=d.max_assignments:
        raise HTTPException(409,"invalid_state")
    if conn.execute("SELECT 1 FROM offline_suppressions WHERE org_id=? AND identity=?",(org,body.identity)).fetchone():
        raise HTTPException(409,"invalid_state")
    arm,h=randomize(eid,d,body)
    conn.execute("INSERT INTO offline_experiment_assignments VALUES(?,?,?,?,?,?,?,?)",
                 (org,eid,body.identity,arm.key,body.stratum,h,now,actor))
    audit(conn,rid,actor,org,"experiment_assign",eid)
    if n+1==d.max_assignments:
        stop(conn,actor,row,"sample_limit","fixed sample limit",rid,now)
    return {**dict(conn.execute("SELECT * FROM offline_experiment_assignments WHERE org_id=? AND experiment_id=? AND identity=?",
            (org,eid,body.identity)).fetchone()),"offline_only":True,"live_authorized":False}

def observe(conn,actor,eid,body,rid,*,now=None):
    row=scoped(conn,actor,eid,LEADERS)
    org=row["org_id"]
    now=int(time.time()) if now is None else now
    h=digest(body.model_dump(mode="json"))
    old=conn.execute("SELECT * FROM offline_experiment_observations WHERE org_id=? AND experiment_id=? AND request_key=?",
                     (org,eid,body.request_key)).fetchone()
    if old:
        if old["input_digest"]!=h:
            raise HTTPException(409,"idempotency_conflict")
        return dict(old)
    a=conn.execute("SELECT * FROM offline_experiment_assignments WHERE org_id=? AND experiment_id=? AND identity=?",
                   (org,eid,body.identity)).fetchone()
    if a is None:
        raise HTTPException(404,"not_found")
    if not a["assigned_at"]<=body.observed_at<=now:
        raise HTTPException(422,"invalid_request")
    # A critical/manual stop freezes ordinary outcome intake. Fixed-horizon
    # enrollment limits still permit follow-up of already assigned contacts.
    halt=stopped(conn,row)
    if halt and halt["reason"] in ("critical_violation","manual") and body.critical=="none":
        raise HTTPException(409,"invalid_state")
    if conn.execute("SELECT 1 FROM offline_experiment_observations WHERE org_id=? AND experiment_id=? AND critical!='none'",
                    (org,eid)).fetchone() and body.critical=="none":
        raise HTTPException(409,"invalid_state")

    if conn.execute("SELECT 1 FROM offline_experiment_observations WHERE org_id=? AND experiment_id=? AND identity=?",
                    (org,eid,body.identity)).fetchone():
        raise HTTPException(409,"idempotency_conflict")
    conn.execute("INSERT INTO offline_experiment_observations VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                 (org,eid,body.identity,body.request_key,h,body.observed_at,int(body.answered),int(body.converted),
                  body.critical,body.evidence_ref,actor,now))
    if body.critical!="none":
        stop(conn,actor,row,"critical_violation",body.evidence_ref,rid,now)
    audit(conn,rid,actor,org,"experiment_observe",eid)
    return dict(conn.execute("SELECT * FROM offline_experiment_observations WHERE org_id=? AND experiment_id=? AND identity=?",
                             (org,eid,body.identity)).fetchone())

def report(conn,actor,eid,*,now=None):
    row=scoped(conn,actor,eid)
    d=design_of(row)
    now=int(time.time()) if now is None else now
    org=row["org_id"]
    data=conn.execute("""SELECT a.arm,a.assigned_at,o.observed_at,o.answered,o.converted,o.critical
        FROM offline_experiment_assignments a LEFT JOIN offline_experiment_observations o
        ON o.org_id=a.org_id AND o.experiment_id=a.experiment_id AND o.identity=a.identity
        WHERE a.org_id=? AND a.experiment_id=?""",(org,eid)).fetchall()
    required=sample_size(d.baseline,d.mde,d.alpha,d.power)
    arms=[]
    for arm in d.arms:
        items=[x for x in data if x["arm"]==arm.key]
        inside=[x for x in items if x["observed_at"] is not None and x["observed_at"]<=min(now,x["assigned_at"]+d.window_seconds)]
        n=len(items)
        answered=sum(x["answered"] for x in inside)
        converted=sum(x["converted"] for x in inside)
        mature=sum(now>=x["assigned_at"]+d.window_seconds for x in items)
        arms.append({"arm":arm.key,"control":arm.control,"assigned":n,"answered":answered,
                     "converted_in_window":converted,"mature":mature,
                     "conversion_assigned":converted/n if n else None,
                     "conversion_answered":converted/answered if answered else None,
                     "critical":sum(x["critical"] not in (None,"none") for x in items)})
    s=stopped(conn,row)
    critical=any(a["critical"] for a in arms)
    status="critical_stop" if critical else "stopped" if s else "planned_end" if now>=d.end_at else "open"
    adequate=all(a["mature"]>=required for a in arms)
    return {"experiment_id":eid,"offline_only":True,"live_authorized":False,"arms":arms,
            "status":status,"stop":s,"sample_size_equal_groups":required,
            "baseline":d.baseline,"mde":d.mde,"alpha":d.alpha,"target_power":d.power,
            "window_seconds":d.window_seconds,"sample_adequate":adequate,
            "screening_only":True,"winner":None,
            "limitations":["offline observations are not live evidence","equal-sized two-group approximation",
                           "no multiplicity or repeated-look correction","no automatic winner"]}
