"""Immutable offline publication; no call admission or external effects."""
import json
import time
from uuid import uuid4
from fastapi import HTTPException
from . import auth, recording, repositories
from .pcm_assets import manifest as build_manifest
from .graph import canonical_json
from .runtime_router import Session, validate_pin

def read_publication(conn, actor, version_id):
    v=recording.approved_version(conn,actor,version_id)
    row=conn.execute("SELECT * FROM offline_publications WHERE org_id=? AND version_id=?",
                     (v["org_id"],version_id)).fetchone()
    if row is None:raise HTTPException(404,"not_found")
    m=json.loads(row["manifest_json"])
    graph=repositories.verify_version(conn,v)
    validate_pin(graph,m,Session(str(uuid4()),row["graph_digest"],row["manifest_digest"]))
    if m["version_id"]!=version_id:
        raise RuntimeError("publication identity mismatch")
    return {"org_id":row["org_id"],"version_id":version_id,"graph_digest":row["graph_digest"],
            "manifest_digest":row["manifest_digest"],"manifest":m,
            "published_by":row["published_by"],"published_at":row["published_at"],
            "published":True,"offline_only":True}

def publish(conn,actor,version_id,expected_digest,expected_manifest_digest,files,rid):
    v=recording.approved_version(conn,actor,version_id)
    if v["graph_digest"]!=expected_digest:
        raise HTTPException(409,"digest_conflict")
    if conn.execute("SELECT 1 FROM offline_publications WHERE org_id=? AND version_id=?",
                    (v["org_id"],version_id)).fetchone():
        old=read_publication(conn,actor,version_id)
        if old["manifest_digest"]!=expected_manifest_digest:
            raise HTTPException(409,"digest_conflict")
        return old
    m=build_manifest(conn,actor,version_id,files)
    if not m["ready"]:
        code=next((x["code"] for x in m["errors"] if x["code"] in
                   ("changed_clip","missing_clip","consent_required")),"invalid_state")
        raise HTTPException(409,code)
    if m["digest"]!=expected_manifest_digest:
        raise HTTPException(409,"digest_conflict")
    try:
        validate_pin(repositories.verify_version(conn,v),m,
                     Session(str(uuid4()),expected_digest,expected_manifest_digest))
    except (ValueError,TypeError,KeyError) as exc:
        raise HTTPException(409,"invalid_state") from exc
    conn.execute("INSERT INTO offline_publications VALUES(?,?,?,?,?,?,?)",
                 (v["org_id"],version_id,expected_digest,m["digest"],canonical_json(m),actor,int(time.time())))
    auth.audit(conn,rid,"publish_offline","success",org_id=v["org_id"],actor_id=actor,entity_id=version_id)
    return read_publication(conn,actor,version_id)
