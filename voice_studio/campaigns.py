"""F11 offline campaign plans. No transport, live admission or financial writes."""
import csv
import io
import json
import re
import time
from datetime import datetime, timezone
from hashlib import sha256
from typing import Literal
from uuid import uuid4

import pytz
from fastapi import HTTPException
from pydantic import Field, field_validator, model_validator, ValidationError
from .api import StrictModel
from .graph import UUIDText, Digest, Revision, canonical_json, normalized_text
from . import auth, publication
from .pcm_assets import manifest as build_manifest

LEADERS = {"owner", "admin"}
READERS = LEADERS | {"manager"}
MAX_CONTACTS = 1000
MAX_CSV_BYTES = 256 * 1024
MAX_CAMPAIGNS = 200
MAX_RUNS = 1000

def digest(value):
    return sha256(canonical_json(value).encode("utf-8")).hexdigest()

def clean(value):
    return normalized_text(value).strip()

def identity(value):
    # Explicit E.164 only; no guessing a country or changing a local number.
    if not isinstance(value, str) or not re.fullmatch(r"[+0-9 ()-]{3,40}", value):
        raise ValueError("invalid contact identity")
    value = re.sub(r"[ ()-]", "", value)
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", value):
        raise ValueError("E.164 identity required")
    return value

class Window(StrictModel):
    weekday: int = Field(ge=0, le=6)
    start_minute: int = Field(ge=0, le=1439)
    end_minute: int = Field(ge=1, le=1440)

    @model_validator(mode="after")
    def ordered(self):
        if self.start_minute >= self.end_minute:
            raise ValueError("invalid window; split overnight windows")
        return self

class Draft(StrictModel):
    name: str = Field(min_length=1, max_length=160)
    purpose: str = Field(min_length=1, max_length=160)
    scope: str = Field(min_length=1, max_length=160)
    timezone: str = Field(min_length=1, max_length=80)
    windows: list[Window] = Field(min_length=1, max_length=28)
    max_contacts: int = Field(ge=1, le=MAX_CONTACTS)
    max_attempts: int = Field(ge=1, le=MAX_CONTACTS)
    max_total_seconds: int = Field(ge=1, le=300000)
    seconds_per_contact: int = Field(ge=1, le=300)
    budget_micro_rub: int = Field(ge=1, le=10**14)
    planned_micro_rub_per_contact: int = Field(ge=1, le=10**12)

    @field_validator("name", "purpose", "scope")
    @classmethod
    def text(cls, value):
        return clean(value)

    @field_validator("timezone")
    @classmethod
    def zone(cls, value):
        if value not in pytz.all_timezones_set:
            raise ValueError("unknown IANA timezone")
        return value

    @model_validator(mode="after")
    def valid_windows(self):
        ordered = sorted(self.windows, key=lambda w:(w.weekday,w.start_minute,w.end_minute))
        for a,b in zip(ordered,ordered[1:]):
            if a.weekday==b.weekday and a.end_minute>b.start_minute:
                raise ValueError("overlapping windows")
        self.windows=ordered
        return self

class Basis(StrictModel):
    identity: str = Field(min_length=3, max_length=40)
    basis: Literal["explicit_consent", "requested_contact"]
    evidence_ref: str = Field(min_length=1, max_length=256)
    granted_at: int = Field(ge=0, le=4102444800)
    expires_at: int = Field(ge=1, le=4102444800)
    purpose: str = Field(min_length=1, max_length=160)
    scope: str = Field(min_length=1, max_length=160)

    @field_validator("identity")
    @classmethod
    def phone(cls,value):
        return identity(value)

    @field_validator("evidence_ref","purpose","scope")
    @classmethod
    def text(cls,value):
        return clean(value)

    @model_validator(mode="after")
    def dates(self):
        if self.expires_at<=self.granted_at:
            raise ValueError("invalid basis interval")
        return self

class Suppression(StrictModel):
    identity: str = Field(min_length=3,max_length=40)
    reason: Literal["opt_out","refusal","do_not_contact"]
    evidence_ref: str = Field(min_length=1,max_length=256)

    @field_validator("identity")
    @classmethod
    def phone(cls,value):
        return identity(value)

    @field_validator("evidence_ref")
    @classmethod
    def evidence(cls,value):
        return clean(value)

class RunRequest(StrictModel):
    request_key: UUIDText
    expected_revision: Revision
    expected_digest: Digest
    mode: Literal["dry_run","assign"] = "dry_run"

def parse_csv(value):
    if len(value.encode("utf-8"))>MAX_CSV_BYTES:
        raise HTTPException(422,"invalid_request")
    fields=list(Basis.model_fields)
    try:
        reader=csv.DictReader(io.StringIO(value.lstrip("\ufeff"),newline=""),strict=True)
        if reader.fieldnames!=fields:
            raise ValueError("invalid CSV header")
        rows=[]
        for row in reader:
            if len(rows)>=MAX_CONTACTS or None in row or any(v is None for v in row.values()):
                raise ValueError("invalid CSV row")
            for key in ("granted_at","expires_at"):
                if not re.fullmatch(r"[0-9]{1,10}",row[key]):
                    raise ValueError("invalid timestamp")
                row[key]=int(row[key])
            rows.append(Basis.model_validate(row))
        if not rows:
            raise ValueError("empty CSV")
        return rows
    except (ValueError,csv.Error) as exc:
        raise HTTPException(422,"invalid_request") from exc

def scoped(conn,actor,cid,roles=READERS):
    row=conn.execute("SELECT * FROM offline_campaigns WHERE id=?",(cid,)).fetchone()
    if row is None:
        raise HTTPException(404,"not_found")
    auth.membership(conn,actor,row["org_id"],roles=roles)
    return row

def view(row):
    d=dict(row)
    d["draft"]=json.loads(d.pop("draft_json"))
    return {**d,"offline_only":True}

def check_cas(row,revision,expected_digest):
    if row["revision"]!=revision:
        raise HTTPException(409,"revision_conflict")
    if row["draft_digest"]!=expected_digest:
        raise HTTPException(409,"digest_conflict")

def audit(conn,rid,actor,org,action,cid):
    auth.audit(conn,rid,action,"success",org_id=org,actor_id=actor,entity_id=cid)

def create(conn,actor,org,version,graph_digest,manifest_digest,draft,rid):
    auth.membership(conn,actor,org,roles=LEADERS)
    p=publication.read_publication(conn,actor,version)
    if p["org_id"]!=org:
        raise HTTPException(404,"not_found")
    if (p["graph_digest"],p["manifest_digest"])!=(graph_digest,manifest_digest):
        raise HTTPException(409,"digest_conflict")
    if conn.execute("SELECT count(*) FROM offline_campaigns WHERE org_id=?",(org,)).fetchone()[0]>=MAX_CAMPAIGNS:
        raise HTTPException(429,"rate_limited")
    cid=str(uuid4())
    data=draft.model_dump(mode="json")
    conn.execute("INSERT INTO offline_campaigns VALUES(?,?,?,?,?,?,?,?,?,?)",
        (org,cid,version,graph_digest,manifest_digest,1,canonical_json(data),digest(data),actor,int(time.time())))
    audit(conn,rid,actor,org,"campaign_create",cid)
    return view(scoped(conn,actor,cid))

def patch(conn,actor,cid,revision,expected_digest,draft,rid):
    row=scoped(conn,actor,cid,LEADERS)
    check_cas(row,revision,expected_digest)
    # Once assigned, keep the financial/eligibility plan immutable.
    if conn.execute("SELECT 1 FROM offline_campaign_assignments WHERE org_id=? AND campaign_id=?",
                    (row["org_id"],cid)).fetchone():
        raise HTTPException(409,"invalid_state")
    data=draft.model_dump(mode="json")
    conn.execute("UPDATE offline_campaigns SET revision=revision+1,draft_json=?,draft_digest=? WHERE org_id=? AND id=?",
                 (canonical_json(data),digest(data),row["org_id"],cid))
    audit(conn,rid,actor,row["org_id"],"campaign_patch",cid)
    return view(scoped(conn,actor,cid))

def import_contacts(conn,actor,cid,rows,rid):
    c=scoped(conn,actor,cid,LEADERS)
    org=c["org_id"]
    if not 1<=len(rows)<=MAX_CONTACTS:
        raise HTTPException(422,"invalid_request")
    existing={r["identity"]:r["basis_digest"] for r in conn.execute(
        "SELECT identity,basis_digest FROM offline_campaign_contacts WHERE org_id=? AND campaign_id=?",(org,cid))}
    incoming={}
    duplicates=0
    for basis in rows:
        data=basis.model_dump(mode="json")
        h=digest(data)
        key=basis.identity
        if key in incoming or key in existing:
            prior=incoming[key][1] if key in incoming else existing[key]
            if prior!=h:
                raise HTTPException(409,"idempotency_conflict")
            duplicates+=1
            continue
        incoming[key]=(data,h)
    if len(existing)+len(incoming)>MAX_CONTACTS:
        raise HTTPException(422,"invalid_request")
    for key,(data,h) in sorted(incoming.items()):
        conn.execute("INSERT INTO offline_campaign_contacts VALUES(?,?,?,?,?,?,?)",
                     (org,cid,key,canonical_json(data),h,actor,int(time.time())))
    audit(conn,rid,actor,org,"campaign_import",cid)
    return {"imported":len(incoming),"duplicates":duplicates,"offline_only":True}

def suppress(conn,actor,org,body,rid):
    auth.membership(conn,actor,org,roles=LEADERS)
    old=conn.execute("SELECT * FROM offline_suppressions WHERE org_id=? AND identity=?",(org,body.identity)).fetchone()
    if old:
        return dict(old)
    conn.execute("INSERT INTO offline_suppressions VALUES(?,?,?,?,?,?)",
                 (org,body.identity,body.reason,body.evidence_ref,actor,int(time.time())))
    audit(conn,rid,actor,org,"campaign_suppress",None)
    return dict(conn.execute("SELECT * FROM offline_suppressions WHERE org_id=? AND identity=?",(org,body.identity)).fetchone())

def in_window(d,now):
    local=datetime.fromtimestamp(now,timezone.utc).astimezone(pytz.timezone(d.timezone))
    minute=local.hour*60+local.minute
    # Reserve the full worst-case duration within the same local window.
    end=datetime.fromtimestamp(now+d.seconds_per_contact,timezone.utc).astimezone(pytz.timezone(d.timezone))
    # DST transitions are conservatively excluded from a single assignment.
    if local.utcoffset()!=end.utcoffset():
        return False
    end_minute=(end.date()-local.date()).days*1440+end.hour*60+end.minute+(end.second/60)
    return any(w.weekday==local.weekday() and w.start_minute<=minute<w.end_minute
               and end_minute<=w.end_minute for w in d.windows)

def publication_reason(conn,actor,c,files):
    try:
        p=publication.read_publication(conn,actor,c["version_id"])
        if (p["graph_digest"],p["manifest_digest"])!=(c["graph_digest"],c["manifest_digest"]):
            return "publication_changed"
        m=build_manifest(conn,actor,c["version_id"],files)
        if not m["ready"]:
            return "manifest_not_ready"
        if m["digest"]!=p["manifest_digest"]:
            return "manifest_changed"
    except (HTTPException,ValueError,TypeError,KeyError):
        return "publication_unavailable"
    return None

def evaluate(conn,actor,c,files,now):
    d=Draft.model_validate(json.loads(c["draft_json"]))
    org,cid=c["org_id"],c["id"]
    blocked=publication_reason(conn,actor,c,files)
    suppressed={r[0] for r in conn.execute("SELECT identity FROM offline_suppressions WHERE org_id=?",(org,))}
    assigned={r["identity"]:r for r in conn.execute("SELECT * FROM offline_campaign_assignments WHERE org_id=? AND campaign_id=?",(org,cid))}
    count=len(assigned)
    seconds=sum(r["planned_seconds"] for r in assigned.values())
    cost=sum(r["planned_micro_rub"] for r in assigned.values())
    results=[]
    for row in conn.execute("SELECT * FROM offline_campaign_contacts WHERE org_id=? AND campaign_id=? ORDER BY identity",(org,cid)):
        key=row["identity"]
        reason=blocked
        try:
            raw=json.loads(row["basis_json"])
            b=Basis.model_validate(raw)
            valid=b.identity==key and digest(raw)==row["basis_digest"]
        except (ValueError,TypeError):
            b=None
            valid=False
        if not reason:
            if not valid: reason="basis_invalid"
            elif b.granted_at>now: reason="basis_not_yet_valid"
            elif b.expires_at<=now or b.expires_at<now+d.seconds_per_contact: reason="basis_expired"
            elif b.purpose!=d.purpose or b.scope!=d.scope: reason="basis_scope_mismatch"
            elif key in suppressed: reason="suppressed"
            elif not in_window(d,now): reason="outside_window"
            elif count>=d.max_contacts: reason="contact_limit"
            elif count>=d.max_attempts: reason="attempt_limit"
            elif seconds+d.seconds_per_contact>d.max_total_seconds: reason="duration_limit"
            elif cost+d.planned_micro_rub_per_contact>d.budget_micro_rub: reason="budget_limit"
            elif key in assigned: reason="duplicate_assignment"
        if not reason:
            count+=1
            seconds+=d.seconds_per_contact
            cost+=d.planned_micro_rub_per_contact
        results.append({"identity":key,"eligible":reason is None,"reason":reason or "eligible"})
    return {"items":results,"planned_contacts":count,"planned_seconds":seconds,
            "planned_micro_rub":cost,"offline_only":True,"live_authorized":False}

def execute(conn,actor,cid,body,files,rid,*,now=None):
    c=scoped(conn,actor,cid,LEADERS)
    org=c["org_id"]
    key_digest=digest(body.model_dump(mode="json"))
    old=conn.execute("SELECT * FROM offline_campaign_runs WHERE org_id=? AND campaign_id=? AND request_key=?",
                     (org,cid,body.request_key)).fetchone()
    if old:
        if old["input_digest"]!=key_digest:
            raise HTTPException(409,"idempotency_conflict")
        return json.loads(old["result_json"])
    check_cas(c,body.expected_revision,body.expected_digest)
    if conn.execute("SELECT count(*) FROM offline_campaign_runs WHERE org_id=? AND campaign_id=?",(org,cid)).fetchone()[0]>=MAX_RUNS:
        raise HTTPException(429,"rate_limited")
    now=int(time.time()) if now is None else now
    result=evaluate(conn,actor,c,files,now)
    run_id=str(uuid4())
    result.update(id=run_id,campaign_id=cid,mode=body.mode,evaluated_at=now,
                  revision=c["revision"],draft_digest=c["draft_digest"])
    conn.execute("INSERT INTO offline_campaign_runs VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (org,run_id,cid,body.request_key,key_digest,c["revision"],now,canonical_json(result),actor,now))
    if body.mode=="assign":
        d=Draft.model_validate(json.loads(c["draft_json"]))
        for item in result["items"]:
            if item["eligible"]:
                conn.execute("INSERT INTO offline_campaign_assignments VALUES(?,?,?,?,?,?)",
                    (org,cid,item["identity"],run_id,d.seconds_per_contact,d.planned_micro_rub_per_contact))
    audit(conn,rid,actor,org,"campaign_"+body.mode,cid)
    return result
