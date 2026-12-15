"""Transactional Studio repositories. Callers authorize in the same transaction.

All identifiers and text digests come from validated domain objects. There are
no live operations, generated speech, or simulated success endpoints here.
"""
import json
import time
from uuid import uuid4

from fastapi import HTTPException

from . import auth
from .graph import (Graph, canonical_graph, graph_digest, text_digest,
                    utterance_digest, validate_graph, normalized_text,
                    canonical_uuid)


def _missing():
    raise HTTPException(404, "not_found")


def scoped_scenario(conn, actor_id, scenario_id, roles=None):
    row = conn.execute("SELECT * FROM scenarios WHERE id=?", (scenario_id,)).fetchone()
    if row is None:
        _missing()
    auth.membership(conn, actor_id, row["org_id"], roles=roles)
    return dict(row)


def scoped_version(conn, actor_id, version_id, roles=None):
    row = conn.execute("SELECT * FROM scenario_versions WHERE id=?", (version_id,)).fetchone()
    if row is None:
        _missing()
    auth.membership(conn, actor_id, row["org_id"], roles=roles)
    return dict(row)


def list_scenarios(conn, actor_id, org_id, limit, offset):
    auth.membership(conn, actor_id, org_id)
    return [dict(row) for row in conn.execute("""SELECT s.id,s.name,s.created_at,s.updated_at,
        d.revision,d.graph_digest FROM scenarios s JOIN scenario_drafts d
        ON s.org_id=d.org_id AND s.id=d.scenario_id
        WHERE s.org_id=? ORDER BY s.created_at,s.id LIMIT ? OFFSET ?""",
        (org_id, limit, offset))]


def get_draft(conn, scenario):
    row = conn.execute("SELECT * FROM scenario_drafts WHERE org_id=? AND scenario_id=?",
                       (scenario["org_id"], scenario["id"])).fetchone()
    if row is None:
        raise RuntimeError("missing scenario draft")
    graph = Graph.model_validate_json(row["graph_json"])
    if (graph.scenario_id != scenario["id"] or graph.revision != row["revision"]
            or graph_digest(graph) != row["graph_digest"]):
        raise RuntimeError("draft integrity failed")
    return graph


def draft_result(scenario, graph):
    return {"id": scenario["id"], "org_id": scenario["org_id"], "name": scenario["name"],
            "revision": graph.revision, "graph": json.loads(canonical_graph(graph)),
            "graph_digest": graph_digest(graph)}


def create_scenario(conn, actor_id, org_id, name, request_id):
    auth.membership(conn, actor_id, org_id, roles={"owner", "admin", "manager"})
    scenario_id, now = str(uuid4()), int(time.time())
    name = normalized_text(name).strip()
    graph = Graph(scenario_id=scenario_id, revision=1)
    conn.execute("INSERT INTO scenarios VALUES(?,?,?,?,?,?)",
                 (org_id, scenario_id, name, actor_id, now, now))
    conn.execute("INSERT INTO scenario_drafts VALUES(?,?,?,?,?)",
                 (org_id, scenario_id, 1, canonical_graph(graph), graph_digest(graph)))
    auth.audit(conn, request_id, "scenario_create", "success", org_id=org_id,
               actor_id=actor_id, entity_id=scenario_id)
    return draft_result({"id": scenario_id, "org_id": org_id, "name": name}, graph)


def _profile(conn, org_id, profile_id):
    row = conn.execute("SELECT * FROM voice_profiles WHERE org_id=? AND id=?",
                       (org_id, profile_id)).fetchone()
    if row is None:
        _missing()
    return dict(row)


def update_draft(conn, actor_id, scenario_id, expected_revision, graph, request_id):
    scenario = scoped_scenario(conn, actor_id, scenario_id, {"owner", "admin", "manager"})
    current = get_draft(conn, scenario)
    if current.revision != expected_revision:
        raise HTTPException(409, "revision_conflict")
    if graph.scenario_id != scenario_id or graph.revision != expected_revision + 1:
        raise HTTPException(422, "invalid_request")
    if graph.voice_profile_id is not None:
        _profile(conn, scenario["org_id"], graph.voice_profile_id)
    count = conn.execute("""UPDATE scenario_drafts SET revision=?,graph_json=?,graph_digest=?
        WHERE org_id=? AND scenario_id=? AND revision=?""",
        (graph.revision, canonical_graph(graph), graph_digest(graph), scenario["org_id"],
         scenario_id, expected_revision)).rowcount
    if count != 1:
        raise HTTPException(409, "revision_conflict")
    conn.execute("UPDATE scenarios SET updated_at=? WHERE org_id=? AND id=?",
                 (int(time.time()), scenario["org_id"], scenario_id))
    auth.audit(conn, request_id, "draft_update", "success", org_id=scenario["org_id"],
               actor_id=actor_id, entity_id=scenario_id)
    return draft_result(scenario, graph)


def verify_version(conn, row):
    """Check all persisted projections before treating a snapshot as approved."""
    graph = Graph.model_validate_json(row["graph_json"])
    if (graph.scenario_id != row["scenario_id"]
            or graph.revision != row["draft_revision"]
            or graph.voice_profile_id != row["voice_profile_id"]
            or canonical_graph(graph) != row["graph_json"]
            or graph_digest(graph) != row["graph_digest"]
            or text_digest(graph) != row["text_digest"]
            or validate_graph(graph)):
        raise RuntimeError("version integrity failed")
    expected = sorted((u.id, u.text, u.locale, utterance_digest(u))
                      for u in graph.utterances)
    actual = [tuple(item) for item in conn.execute(
        """SELECT id,text,locale,text_digest FROM utterances
           WHERE org_id=? AND version_id=? ORDER BY id""",
        (row["org_id"], row["id"]))]
    if actual != expected:
        raise RuntimeError("utterance projection integrity failed")
    approvals = conn.execute(
        """SELECT kind,digest,decision FROM scenario_approvals
           WHERE org_id=? AND version_id=?""", (row["org_id"], row["id"])).fetchall()
    required = [("text", row["graph_digest"], "approved")] if row["state"] == "text_approved" else []
    if [tuple(item) for item in approvals] != required:
        raise RuntimeError("approval integrity failed")
    return graph


def snapshot_version(conn, actor_id, scenario_id, expected_revision, expected_digest, request_id):
    scenario = scoped_scenario(conn, actor_id, scenario_id, {"owner", "admin", "manager"})
    org_id = scenario["org_id"]
    graph = get_draft(conn, scenario)
    digest = graph_digest(graph)
    if graph.revision != expected_revision:
        raise HTTPException(409, "revision_conflict")
    if digest != expected_digest:
        raise HTTPException(409, "digest_conflict")
    if validate_graph(graph):
        raise HTTPException(422, "invalid_request")
    _profile(conn, org_id, graph.voice_profile_id)
    existing = conn.execute("""SELECT * FROM scenario_versions
        WHERE org_id=? AND scenario_id=? AND draft_revision=?""",
        (org_id, scenario_id, graph.revision)).fetchone()
    if existing is not None:
        if existing["graph_digest"] != digest:
            raise RuntimeError("version integrity failed")
        verify_version(conn, existing)
        return version_result(existing)
    version = conn.execute("""SELECT COALESCE(MAX(version),0)+1 FROM scenario_versions
        WHERE org_id=? AND scenario_id=?""", (org_id, scenario_id)).fetchone()[0]
    version_id = str(uuid4())
    conn.execute("""INSERT INTO scenario_versions
        VALUES(?,?,?,?,?,?,?,?,?,'draft',?,?)""",
        (org_id, version_id, scenario_id, version, graph.revision,
         graph.voice_profile_id, canonical_graph(graph), digest, text_digest(graph),
         actor_id, int(time.time())))
    conn.executemany("INSERT INTO utterances VALUES(?,?,?,?,?,?)",
                     [(org_id, version_id, u.id, u.text, u.locale, utterance_digest(u))
                      for u in graph.utterances])
    auth.audit(conn, request_id, "version_snapshot", "success", org_id=org_id,
               actor_id=actor_id, entity_id=version_id)
    return version_result(scoped_version(conn, actor_id, version_id))


def version_result(row):
    return {key: row[key] for key in ("id", "org_id", "scenario_id", "version",
                                     "draft_revision", "graph_digest", "text_digest", "state")}


def approve_version(conn, actor_id, version_id, digest, request_id):
    row = scoped_version(conn, actor_id, version_id, {"owner", "admin"})
    if row["graph_digest"] != digest:
        raise HTTPException(409, "digest_conflict")
    graph = verify_version(conn, row)
    if conn.execute("SELECT 1 FROM offline_publications WHERE org_id=? AND version_id=?",
                    (row["org_id"],version_id)).fetchone():
        raise HTTPException(409,"invalid_state")
    # Reject approvals on stale drafts. Existing immutable approvals are
    # returned idempotently; later editing creates a new, unapproved snapshot.
    if row["state"] == "text_approved":
        return version_result(row)
    scenario = scoped_scenario(conn, actor_id, row["scenario_id"])
    current = get_draft(conn, scenario)
    if current.revision != row["draft_revision"]:
        raise HTTPException(409, "revision_conflict")
    if graph_digest(current) != digest:
        raise HTTPException(409, "digest_conflict")
    if validate_graph(graph):
        raise HTTPException(422, "invalid_request")
    conn.execute("INSERT INTO scenario_approvals VALUES(?,?,?,?,?,?,?,?,?)",
                 (str(uuid4()), row["org_id"], version_id, "text", digest, actor_id,
                  "approved", int(time.time()), request_id))
    conn.execute("UPDATE scenario_versions SET state='text_approved' WHERE org_id=? AND id=?",
                 (row["org_id"], version_id))
    auth.audit(conn, request_id, "version_approve", "success", org_id=row["org_id"],
               actor_id=actor_id, entity_id=version_id)
    return version_result(scoped_version(conn, actor_id, version_id))


# Internal repositories for later stages: real metadata writes, no fabricated
# recording, consent verification, simulation result or publishing success.
def create_voice_profile(conn, actor_id, org_id, label, request_id):
    auth.membership(conn, actor_id, org_id, roles={"owner", "admin", "manager"})
    label = normalized_text(label).strip()
    if len(label) > 200:
        raise ValueError("voice profile label too long")
    profile_id = str(uuid4())
    conn.execute("INSERT INTO voice_profiles VALUES(?,?,?,?,?,?,?)",
                 (org_id, profile_id, label, None, "pending", 1, int(time.time())))
    auth.audit(conn, request_id, "voice_profile_create", "success", org_id=org_id,
               actor_id=actor_id, entity_id=profile_id)
    return _profile(conn, org_id, profile_id)


def get_voice_profile(conn, actor_id, org_id, profile_id):
    auth.membership(conn, actor_id, org_id)
    return _profile(conn, org_id, profile_id)


def register_pending_asset(conn, actor_id, org_id, profile_id, digest, request_id):
    auth.membership(conn, actor_id, org_id, roles={"owner", "admin", "dictor"})
    _profile(conn, org_id, profile_id)
    if (not isinstance(digest, str) or len(digest) != 64
            or any(c not in "0123456789abcdef" for c in digest)):
        raise ValueError("invalid digest")
    asset_id = str(uuid4())
    storage_key = f"{org_id}/{asset_id}"
    conn.execute("""INSERT INTO audio_assets(org_id,id,voice_profile_id,text_digest,
        storage_key,qc_state,created_at) VALUES(?,?,?,?,?,'pending',?)""",
        (org_id, asset_id, profile_id, digest, storage_key, int(time.time())))
    auth.audit(conn, request_id, "asset_metadata_create", "success", org_id=org_id,
               actor_id=actor_id, entity_id=asset_id)
    return get_asset(conn, actor_id, org_id, asset_id)


def get_asset(conn, actor_id, org_id, asset_id):
    auth.membership(conn, actor_id, org_id)
    row = conn.execute("SELECT * FROM audio_assets WHERE org_id=? AND id=?",
                       (org_id, asset_id)).fetchone()
    if row is None:
        _missing()
    return dict(row)


def plan_simulation(conn, actor_id, version_id, fixture_set, seed, request_id):
    row = scoped_version(conn, actor_id, version_id, {"owner", "admin", "manager"})
    fixture_set = normalized_text(fixture_set)
    if len(fixture_set) > 128 or type(seed) is not int or not -(2**63) <= seed < 2**63:
        raise ValueError("invalid simulation plan")
    run_id = str(uuid4())
    conn.execute("""INSERT INTO simulation_runs(org_id,id,version_id,graph_digest,fixture_set,
        seed,status,created_at) VALUES(?,?,?,?,?,?,'planned',?)""",
        (row["org_id"], run_id, version_id, row["graph_digest"], fixture_set, seed, int(time.time())))
    auth.audit(conn, request_id, "simulation_plan", "success", org_id=row["org_id"],
               actor_id=actor_id, entity_id=run_id)
    return get_simulation(conn, actor_id, row["org_id"], run_id)


def get_simulation(conn, actor_id, org_id, run_id):
    auth.membership(conn, actor_id, org_id)
    row = conn.execute("SELECT * FROM simulation_runs WHERE org_id=? AND id=?",
                       (org_id, run_id)).fetchone()
    if row is None:
        _missing()
    return dict(row)


def list_approvals(conn, actor_id, version_id):
    row = scoped_version(conn, actor_id, version_id)
    return [dict(x) for x in conn.execute("""SELECT * FROM scenario_approvals
        WHERE org_id=? AND version_id=? ORDER BY created_at,id""",
        (row["org_id"], version_id))]


def profile_result(row):
    # Consent evidence reference is deliberately not exposed by this editor API.
    return {key: row[key] for key in ("id", "org_id", "label", "consent_state", "version")}


def list_voice_profiles(conn, actor_id, org_id, limit, offset):
    auth.membership(conn, actor_id, org_id)
    return [profile_result(row) for row in conn.execute(
        """SELECT id,org_id,label,consent_state,version FROM voice_profiles
           WHERE org_id=? ORDER BY label,id LIMIT ? OFFSET ?""", (org_id, limit, offset))]


def list_versions(conn, actor_id, scenario_id, limit, offset):
    scenario = scoped_scenario(conn, actor_id, scenario_id)
    rows = conn.execute("""SELECT * FROM scenario_versions
        WHERE org_id=? AND scenario_id=? ORDER BY version DESC LIMIT ? OFFSET ?""",
        (scenario["org_id"], scenario_id, limit, offset)).fetchall()
    for row in rows:
        verify_version(conn, row)
    return [version_result(row) for row in rows]
