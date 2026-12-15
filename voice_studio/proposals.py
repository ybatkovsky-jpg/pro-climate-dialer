"""F14 manually reviewed, evidence-pinned improvements. No live operations."""
import json
import time
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field, TypeAdapter, ValidationError, field_validator, model_validator

from . import auth, experience, repositories as repo
from .api import StrictModel
from .campaigns import READERS, LEADERS, audit, clean
from .graph import (Graph, Node, Route, Capture, Utterance, Ask, Key, UUIDText, Digest, Revision, canonical_json,
                    canonical_graph, graph_digest, hash_json, utterance_digest, validate_graph)
from .runtime_router import Session, validate_pin, Intent, CRITICAL

MAX_PROPOSALS = 1000


class Operation(StrictModel):
    action: Literal["add","remove","change"]
    entity: Literal["node","route","capture","text"]
    key: Key
    node_id: Key | None = None
    value: dict | None = None

    @model_validator(mode="after")
    def shape(self):
        if (self.entity in {"route","capture"}) != (self.node_id is not None):
            raise ValueError("parent node required for route/capture")
        if (self.action=="remove") != (self.value is None):
            raise ValueError("value required for add/change only")
        if self.value is not None:
            model={"node":Node,"route":Route,"capture":Capture,"text":Utterance}[self.entity]
            value=TypeAdapter(model).validate_python(self.value,strict=True).model_dump(mode="json")
            id_key={"node":"id","text":"id","route":"intent","capture":"field"}[self.entity]
            if value[id_key]!=self.key:
                raise ValueError("operation key mismatch")
            self.value=value
        return self


class TestPlan(StrictModel):
    simulations: list[str] = Field(min_length=1,max_length=20)
    experiment: str = Field(min_length=1,max_length=1000)
    success_metric: str = Field(min_length=1,max_length=500)
    stop_rule: str = Field(min_length=1,max_length=500)

    @field_validator("simulations")
    @classmethod
    def cases(cls,values):
        if any(not 1<=len(x)<=500 for x in values):
            raise ValueError("invalid simulation plan")
        return [clean(x) for x in values]

    @field_validator("experiment","success_metric","stop_rule")
    @classmethod
    def normalize(cls,value):
        return clean(value)


class Proposal(StrictModel):
    base_version_id: UUIDText
    base_graph_digest: Digest
    base_manifest_digest: Digest | None = None
    evidence_ids: list[UUIDText] = Field(min_length=1,max_length=16)
    segment: str = Field(min_length=1,max_length=80)
    experiment_id: UUIDText | None = None
    metric_kind: experience.Kind
    from_at: int | None = Field(default=None,ge=0,le=4102444800)
    to_at: int = Field(ge=0,le=4102444800)
    title: str = Field(min_length=1,max_length=160)
    problem: str = Field(min_length=1,max_length=2000)
    hypothesis: str = Field(min_length=1,max_length=1000)
    alternatives: list[str] = Field(min_length=2,max_length=8)
    diff: list[Operation] = Field(min_length=1,max_length=200)
    test_plan: TestPlan

    @field_validator("segment","title","problem","hypothesis")
    @classmethod
    def normalize(cls,value):
        return clean(value)

    @field_validator("alternatives")
    @classmethod
    def alternatives_valid(cls,values):
        if any(not 1<=len(x)<=1000 for x in values):
            raise ValueError("invalid alternative")
        values=[clean(x) for x in values]
        if len(set(values))!=len(values):
            raise ValueError("duplicate alternative")
        return values

    @model_validator(mode="after")
    def valid(self):
        if len(set(self.evidence_ids))!=len(self.evidence_ids):
            raise ValueError("duplicate evidence")
        if self.from_at is not None and self.from_at>self.to_at:
            raise ValueError("invalid period")
        keys=[(x.entity,x.node_id,x.key) for x in self.diff]
        if len(set(keys))!=len(keys):
            raise ValueError("duplicate operation")
        return self


def invalid():
    raise HTTPException(422,"invalid_request")


def base(conn,actor,org,version_id):
    auth.membership(conn,actor,org,roles=READERS)
    v=repo.scoped_version(conn,actor,version_id,READERS)
    if v["org_id"]!=org:
        raise HTTPException(404,"not_found")
    g=repo.verify_version(conn,v)
    if v["state"]!="text_approved":
        raise HTTPException(409,"invalid_state")
    p=conn.execute("SELECT * FROM offline_publications WHERE org_id=? AND version_id=?",(org,version_id)).fetchone()
    if p:
        manifest=json.loads(p["manifest_json"])
        try:
            validate_pin(g,manifest,Session(str(uuid4()),p["graph_digest"],p["manifest_digest"]))
        except (ValueError,TypeError,KeyError) as exc:
            raise RuntimeError("proposal base publication integrity failed") from exc
        if manifest["version_id"]!=version_id:
            raise RuntimeError("proposal publication identity mismatch")
    return v,g,p


def apply_diff(graph,operations):
    data=json.loads(canonical_graph(graph))
    for op in operations:
        if op.entity in {"node","text"}:
            items=data["nodes" if op.entity=="node" else "utterances"]
            id_key="id"
        else:
            node=next((x for x in data["nodes"] if x["id"]==op.node_id),None)
            if not node or node["type"]!="ask":
                invalid()
            items=node["routes" if op.entity=="route" else "captures"]
            id_key="intent" if op.entity=="route" else "field"
        idx=next((i for i,x in enumerate(items) if x[id_key]==op.key),None)
        if op.action=="add":
            if idx is not None or op.value.get(id_key)!=op.key:
                invalid()
            items.append(op.value.copy())
        elif op.action=="remove":
            if idx is None:
                invalid()
            items.pop(idx)
        else:
            if idx is None or op.value.get(id_key)!=op.key or op.value==items[idx]:
                invalid()
            items[idx]=op.value.copy()
    if graph.revision>=2**31-1:
        raise HTTPException(409,"revision_conflict")
    data["revision"]=graph.revision+1
    try:
        candidate=Graph.model_validate(data)
    except ValidationError:
        invalid()
    if validate_graph(candidate):
        invalid()
    if any(isinstance(n,Ask) and any(r.intent not in {i.value for i in Intent if i not in CRITICAL and i!=Intent.UNKNOWN} for r in n.routes) for n in candidate.nodes):
        invalid()
    if canonical_graph(candidate)==canonical_graph(graph.model_copy(update={"revision":candidate.revision})):
        invalid()
    return candidate


def evidence_snapshot(conn,actor,org,body,p):
    selected=[]
    for eid in sorted(body.evidence_ids):
        row=conn.execute("SELECT * FROM offline_experience_events WHERE org_id=? AND id=?",(org,eid)).fetchone()
        if row is None:
            raise HTTPException(404,"not_found")
        if (row["segment"]!=body.segment or row["occurred_at"]>body.to_at
                or (body.from_at is not None and row["occurred_at"]<body.from_at)):
            invalid()
        if p:
            if (row["version_id"],row["graph_digest"],row["manifest_digest"])!=(body.base_version_id,body.base_graph_digest,body.base_manifest_digest):
                raise HTTPException(409,"digest_conflict")
        elif row["version_id"] is not None or row["source"]!="manual_import" or body.experiment_id:
            invalid()
        if body.experiment_id and row["experiment_id"]!=body.experiment_id:
            invalid()
        item=experience.row_event(row)
        selected.append({k:item[k] for k in ("id","source","source_id","kind","reason","segment",
                        "version_id","graph_digest","manifest_digest","occurred_at","input_digest","evidence")})
    if not any(x["kind"]==body.metric_kind for x in selected):
        invalid()
    # Rates use the entire matching experiment cohort, not the selected
    # evidence sample. No call/conversion denominator for manual or simulated counts.
    metric={"kind":body.metric_kind,"selected_events":len(selected),"experiment_assigned":None,
            "experiment_answered":None,"assigned_units_with_event":None,
            "answered_units_with_event":None,"rate_assigned":None,"rate_answered":None,
            "basis":"selected_evidence_counts_only","observed_at":int(time.time())}
    if body.experiment_id:
        f=experience.Filters(experiment_id=body.experiment_id,version_id=body.base_version_id,
                segment=body.segment,kind=body.metric_kind,source="experiment_observation",
                from_at=body.from_at,to_at=body.to_at)
        report=experience.analytics(conn,actor,org,f)
        rate=next(x for x in report["rates"] if x["kind"]==body.metric_kind)
        metric.update({k:report["denominators"][k] for k in ("experiment_assigned","experiment_answered")})
        metric.update({k:rate[k] for k in ("assigned_units_with_event","answered_units_with_event","rate_assigned","rate_answered")})
        metric.update(basis="f13_experiment_cohort",event_count=rate["events"])
        if not metric["experiment_assigned"]:
            invalid()
    return selected,metric


def materialize(conn,actor,org,body):
    v,g,p=base(conn,actor,org,body.base_version_id)
    if (v["graph_digest"]!=body.base_graph_digest
            or (p["manifest_digest"] if p else None)!=body.base_manifest_digest):
        raise HTTPException(409,"digest_conflict")
    if body.to_at>int(time.time()):
        invalid()
    candidate=apply_diff(g,body.diff)
    evidence,metric=evidence_snapshot(conn,actor,org,body,p)
    old={u.id:utterance_digest(u) for u in g.utterances}
    clips=[{"utterance_id":u.id,"text":u.text,"text_digest":utterance_digest(u),
            "reason":"new" if u.id not in old else "changed"}
           for u in candidate.utterances if old.get(u.id)!=utterance_digest(u)]
    result={"input":body.model_dump(mode="json"),"scenario_id":v["scenario_id"],
            "base_revision":g.revision,"base_text_digest":v["text_digest"],
            "base_published":bool(p),"evidence":evidence,"denominator":metric,
            "candidate_graph_digest":graph_digest(candidate),"new_clips":sorted(clips,key=lambda x:x["utterance_id"]),
            "required_clip_count":len(candidate.utterances),"offline_only":True}
    if len(canonical_json(result).encode("utf-8"))>512*1024:
        invalid()
    return result


def view(row):
    payload=json.loads(row["payload_json"])
    if hash_json(payload)!=row["digest"] or payload["input"]["base_version_id"]!=row["base_version_id"]:
        raise RuntimeError("proposal integrity failed")
    return {**{k:row[k] for k in ("id","org_id","base_version_id","revision","status","digest",
            "created_by","created_at","submitted_by","submitted_at","decided_by","decided_at",
            "decision_reason","result_version_id")},**payload}


def scoped(conn,actor,pid):
    row=conn.execute("SELECT * FROM improvement_proposals WHERE id=?",(pid,)).fetchone()
    if row is None:
        raise HTTPException(404,"not_found")
    auth.membership(conn,actor,row["org_id"],roles=READERS)
    return row


def get(conn,actor,pid):
    return view(scoped(conn,actor,pid))


def list_items(conn,actor,org,status,limit,offset):
    auth.membership(conn,actor,org,roles=READERS)
    sql="SELECT * FROM improvement_proposals WHERE org_id=?"
    args=[org]
    if status:
        sql+=" AND status=?";args.append(status)
    return [view(r) for r in conn.execute(sql+" ORDER BY created_at DESC,id LIMIT ? OFFSET ?",(*args,limit,offset))]


def bases(conn,actor,org,limit,offset):
    auth.membership(conn,actor,org,roles=READERS)
    return [dict(r) for r in conn.execute("""SELECT v.id,v.scenario_id,v.version,v.draft_revision,
        v.graph_digest,p.manifest_digest,s.name FROM scenario_versions v
        JOIN scenarios s ON s.org_id=v.org_id AND s.id=v.scenario_id
        LEFT JOIN offline_publications p ON p.org_id=v.org_id AND p.version_id=v.id
        WHERE v.org_id=? AND v.state='text_approved' ORDER BY v.created_at DESC,v.id LIMIT ? OFFSET ?""",
        (org,limit,offset))]


def create(conn,actor,org,body,rid):
    auth.membership(conn,actor,org,roles=READERS)
    if conn.execute("SELECT count(*) FROM improvement_proposals WHERE org_id=?",(org,)).fetchone()[0]>=MAX_PROPOSALS:
        raise HTTPException(429,"rate_limited")
    payload=materialize(conn,actor,org,body)
    pid=str(uuid4())
    conn.execute("""INSERT INTO improvement_proposals
        (org_id,id,base_version_id,revision,status,payload_json,digest,created_by,created_at)
        VALUES(?,?,?,1,'draft',?,?,?,?)""",
        (org,pid,body.base_version_id,canonical_json(payload),hash_json(payload),actor,int(time.time())))
    audit(conn,rid,actor,org,"proposal_create",pid)
    return get(conn,actor,pid)


def edit(conn,actor,pid,revision,expected_digest,body,rid):
    row=scoped(conn,actor,pid)
    if row["status"]!="draft":
        raise HTTPException(409,"invalid_state")
    if row["revision"]!=revision:
        raise HTTPException(409,"revision_conflict")
    if row["digest"]!=expected_digest:
        raise HTTPException(409,"digest_conflict")
    if body.base_version_id!=row["base_version_id"]:
        invalid()
    payload=materialize(conn,actor,row["org_id"],body)
    conn.execute("""UPDATE improvement_proposals SET revision=revision+1,payload_json=?,digest=? WHERE org_id=? AND id=?""",
        (canonical_json(payload),hash_json(payload),row["org_id"],pid))
    audit(conn,rid,actor,row["org_id"],"proposal_edit",pid)
    return get(conn,actor,pid)


def submit(conn,actor,pid,revision,digest,rid):
    row=scoped(conn,actor,pid)
    payload=view(row)
    if row["revision"]!=revision:
        raise HTTPException(409,"revision_conflict")
    if row["digest"]!=digest:
        raise HTTPException(409,"digest_conflict")
    if row["status"]=="submitted":
        return payload
    if row["status"]!="draft":
        raise HTTPException(409,"invalid_state")
    # Freeze exactly what the reviewer saw; never silently refresh cohort counts.
    body=Proposal.model_validate(payload["input"])
    v,g,p=base(conn,actor,row["org_id"],body.base_version_id)
    scenario=repo.scoped_scenario(conn,actor,v["scenario_id"],READERS)
    if graph_digest(repo.get_draft(conn,scenario))!=body.base_graph_digest:
        raise HTTPException(409,"revision_conflict")
    if v["graph_digest"]!=body.base_graph_digest or (p["manifest_digest"] if p else None)!=body.base_manifest_digest:
        raise HTTPException(409,"digest_conflict")
    conn.execute("""UPDATE improvement_proposals SET status='submitted',submitted_by=?,submitted_at=?
                    WHERE org_id=? AND id=?""",(actor,int(time.time()),row["org_id"],pid))
    audit(conn,rid,actor,row["org_id"],"proposal_submit",pid)
    return get(conn,actor,pid)


def decide(conn,actor,pid,expected_digest,rid,*,approve,reason=None):
    row=scoped(conn,actor,pid)
    org=row["org_id"]
    auth.membership(conn,actor,org,roles=LEADERS)
    payload=view(row)
    if row["digest"]!=expected_digest:
        raise HTTPException(409,"digest_conflict")
    target="approved" if approve else "rejected"
    if row["status"]==target:
        if not approve and row["decision_reason"]!=reason:
            raise HTTPException(409,"invalid_state")
        if approve:
            result=repo.scoped_version(conn,actor,row["result_version_id"],LEADERS)
            if result["org_id"]!=org or result["scenario_id"]!=payload["scenario_id"] or result["graph_digest"]!=payload["candidate_graph_digest"]:
                raise RuntimeError("proposal result integrity failed")
            repo.verify_version(conn,result)
        return payload
    if row["status"]!="submitted":
        raise HTTPException(409,"invalid_state")
    result_id=None
    if approve:
        body=Proposal.model_validate(payload["input"])
        v,g,pub=base(conn,actor,org,body.base_version_id)
        if (v["graph_digest"]!=body.base_graph_digest or v["text_digest"]!=payload["base_text_digest"]
                or (pub["manifest_digest"] if pub else None)!=body.base_manifest_digest):
            raise HTTPException(409,"digest_conflict")
        scenario=repo.scoped_scenario(conn,actor,v["scenario_id"],LEADERS)
        current=repo.get_draft(conn,scenario)
        if current.revision!=payload["base_revision"]:
            raise HTTPException(409,"revision_conflict")
        if graph_digest(current)!=body.base_graph_digest:
            raise HTTPException(409,"digest_conflict")
        candidate=apply_diff(g,body.diff)
        if graph_digest(candidate)!=payload["candidate_graph_digest"]:
            raise RuntimeError("proposal candidate integrity failed")
        saved=repo.update_draft(conn,actor,v["scenario_id"],current.revision,candidate,rid)
        result=repo.snapshot_version(conn,actor,v["scenario_id"],candidate.revision,saved["graph_digest"],rid)
        if result["state"]!="draft" or result["graph_digest"]!=payload["candidate_graph_digest"] or result["id"]==v["id"]:
            raise RuntimeError("proposal must create a new unapproved version")
        result_id=result["id"]
    conn.execute("""UPDATE improvement_proposals SET status=?,decided_by=?,decided_at=?,
        decision_reason=?,result_version_id=? WHERE org_id=? AND id=?""",
        (target,actor,int(time.time()),reason,result_id,org,pid))
    audit(conn,rid,actor,org,"proposal_approve" if approve else "proposal_reject",pid)
    return get(conn,actor,pid)
