"""Isolated Studio database and checked forward migrations.

No middleware imports. Windows is for offline tests only; POSIX private storage
is required for real deployment. Trusted private parent is the security boundary.
"""
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
from threading import RLock
import sqlite3
import stat
from uuid import uuid4

from core.private_storage import checked_path, private_parent, private_fd, private_database

BASE_SCHEMA = (
    "CREATE TABLE organizations (id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL)",
    """CREATE TABLE users (id TEXT PRIMARY KEY NOT NULL, login TEXT NOT NULL UNIQUE,
       password_hash TEXT NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))""",
    """CREATE TABLE memberships (org_id TEXT NOT NULL REFERENCES organizations(id),
       user_id TEXT NOT NULL REFERENCES users(id), role TEXT NOT NULL
       CHECK(role IN ('owner','admin','manager','dictor')), enabled INTEGER NOT NULL
       CHECK(enabled IN (0,1)), PRIMARY KEY(org_id,user_id))""",
    """CREATE TABLE audit_log (id TEXT PRIMARY KEY NOT NULL, org_id TEXT REFERENCES organizations(id),
       actor_id TEXT REFERENCES users(id), action TEXT NOT NULL, entity_id TEXT,
       outcome TEXT NOT NULL, occurred_at INTEGER NOT NULL, request_id TEXT NOT NULL)""",
)
AUTH_SCHEMA = (
    """CREATE TABLE sessions (token_hash TEXT PRIMARY KEY NOT NULL,
       user_id TEXT NOT NULL REFERENCES users(id), csrf_hash TEXT NOT NULL,
       created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
       revoked_at INTEGER, CHECK(expires_at > created_at))""",
    "CREATE INDEX sessions_user_idx ON sessions(user_id)",
    """CREATE TABLE rate_limits (bucket TEXT PRIMARY KEY NOT NULL,
       window_start INTEGER NOT NULL, attempts INTEGER NOT NULL CHECK(attempts > 0))""",
)
GRAPH_SCHEMA = (
    """CREATE TABLE voice_profiles (org_id TEXT NOT NULL REFERENCES organizations(id),
       id TEXT NOT NULL UNIQUE, label TEXT NOT NULL, consent_reference TEXT,
       consent_state TEXT NOT NULL CHECK(consent_state IN ('pending','active','revoked','expired')),
       version INTEGER NOT NULL CHECK(version>=1), created_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,id))""",
    """CREATE TABLE scenarios (org_id TEXT NOT NULL REFERENCES organizations(id),
       id TEXT NOT NULL UNIQUE, name TEXT NOT NULL, created_by TEXT NOT NULL REFERENCES users(id),
       created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, PRIMARY KEY(org_id,id))""",
    """CREATE TABLE scenario_drafts (org_id TEXT NOT NULL, scenario_id TEXT NOT NULL,
       revision INTEGER NOT NULL CHECK(revision>=1), graph_json TEXT NOT NULL,
       graph_digest TEXT NOT NULL CHECK(length(graph_digest)=64),
       PRIMARY KEY(org_id,scenario_id),
       FOREIGN KEY(org_id,scenario_id) REFERENCES scenarios(org_id,id))""",
    """CREATE TABLE scenario_versions (org_id TEXT NOT NULL, id TEXT NOT NULL UNIQUE,
       scenario_id TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>=1),
       draft_revision INTEGER NOT NULL CHECK(draft_revision>=1),
       voice_profile_id TEXT NOT NULL, graph_json TEXT NOT NULL,
       graph_digest TEXT NOT NULL CHECK(length(graph_digest)=64),
       text_digest TEXT NOT NULL CHECK(length(text_digest)=64),
       state TEXT NOT NULL CHECK(state IN ('draft','text_approved')),
       created_by TEXT NOT NULL REFERENCES users(id), created_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,id), UNIQUE(org_id,scenario_id,version),
       UNIQUE(org_id,scenario_id,draft_revision),
       FOREIGN KEY(org_id,scenario_id) REFERENCES scenarios(org_id,id),
       FOREIGN KEY(org_id,voice_profile_id) REFERENCES voice_profiles(org_id,id))""",
    """CREATE TABLE utterances (org_id TEXT NOT NULL, version_id TEXT NOT NULL,
       id TEXT NOT NULL, text TEXT NOT NULL, locale TEXT NOT NULL,
       text_digest TEXT NOT NULL CHECK(length(text_digest)=64), PRIMARY KEY(org_id,version_id,id),
       FOREIGN KEY(org_id,version_id) REFERENCES scenario_versions(org_id,id))""",
    """CREATE TABLE scenario_approvals (id TEXT PRIMARY KEY NOT NULL, org_id TEXT NOT NULL,
       version_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind='text'),
       digest TEXT NOT NULL CHECK(length(digest)=64), actor_id TEXT NOT NULL REFERENCES users(id),
       decision TEXT NOT NULL CHECK(decision='approved'), created_at INTEGER NOT NULL,
       request_id TEXT NOT NULL, UNIQUE(org_id,version_id,kind,digest),
       FOREIGN KEY(org_id,version_id) REFERENCES scenario_versions(org_id,id))""",
    """CREATE TABLE audio_assets (org_id TEXT NOT NULL, id TEXT NOT NULL UNIQUE,
       voice_profile_id TEXT NOT NULL, text_digest TEXT NOT NULL CHECK(length(text_digest)=64),
       storage_key TEXT NOT NULL UNIQUE, original_sha256 TEXT, pcm_sha256 TEXT,
       original_size INTEGER CHECK(original_size>0), pcm_size INTEGER CHECK(pcm_size>0),
       duration_ms INTEGER CHECK(duration_ms>0),
       qc_state TEXT NOT NULL CHECK(qc_state IN ('pending','accepted','rejected')),
       created_at INTEGER NOT NULL, PRIMARY KEY(org_id,id),
       FOREIGN KEY(org_id,voice_profile_id) REFERENCES voice_profiles(org_id,id),
       CHECK(qc_state!='accepted' OR (original_sha256 IS NOT NULL AND pcm_sha256 IS NOT NULL
          AND original_size IS NOT NULL AND pcm_size IS NOT NULL AND duration_ms IS NOT NULL)))""",
    """CREATE TABLE simulation_runs (org_id TEXT NOT NULL, id TEXT NOT NULL UNIQUE,
       version_id TEXT NOT NULL, graph_digest TEXT NOT NULL CHECK(length(graph_digest)=64),
       fixture_set TEXT NOT NULL, seed INTEGER NOT NULL, model_revision TEXT,
       status TEXT NOT NULL CHECK(status IN ('planned','running','complete','failed')),
       results_json TEXT, created_at INTEGER NOT NULL, PRIMARY KEY(org_id,id),
       FOREIGN KEY(org_id,version_id) REFERENCES scenario_versions(org_id,id),
       CHECK(status!='complete' OR results_json IS NOT NULL))""",
    """CREATE TRIGGER immutable_version_content BEFORE UPDATE OF org_id,id,scenario_id,version,
       draft_revision,voice_profile_id,graph_json,graph_digest,text_digest,created_by,created_at
       ON scenario_versions BEGIN SELECT RAISE(ABORT,'immutable version content'); END""",
    """CREATE TRIGGER immutable_version_delete BEFORE DELETE ON scenario_versions
       BEGIN SELECT RAISE(ABORT,'immutable version'); END""",
    """CREATE TRIGGER version_state_transition BEFORE UPDATE OF state ON scenario_versions
       WHEN NOT (OLD.state=NEW.state OR (OLD.state='draft' AND NEW.state='text_approved'))
       BEGIN SELECT RAISE(ABORT,'invalid version transition'); END""",
    """CREATE TRIGGER immutable_utterance_update BEFORE UPDATE ON utterances
       BEGIN SELECT RAISE(ABORT,'immutable utterance'); END""",
    """CREATE TRIGGER immutable_utterance_delete BEFORE DELETE ON utterances
       BEGIN SELECT RAISE(ABORT,'immutable utterance'); END""",
    """CREATE TRIGGER immutable_approval_update BEFORE UPDATE ON scenario_approvals
       BEGIN SELECT RAISE(ABORT,'immutable approval'); END""",
    """CREATE TRIGGER immutable_approval_delete BEFORE DELETE ON scenario_approvals
       BEGIN SELECT RAISE(ABORT,'immutable approval'); END""",
    """CREATE TRIGGER immutable_asset_identity BEFORE UPDATE OF org_id,id,voice_profile_id,
       text_digest,storage_key,created_at ON audio_assets
       BEGIN SELECT RAISE(ABORT,'immutable asset identity'); END""",
    """CREATE TRIGGER immutable_audit_update BEFORE UPDATE ON audit_log
       BEGIN SELECT RAISE(ABORT,'immutable audit'); END""",
    """CREATE TRIGGER immutable_audit_delete BEFORE DELETE ON audit_log
       BEGIN SELECT RAISE(ABORT,'immutable audit'); END""",
)
GENERATION_SCHEMA = (
    """CREATE TABLE generation_jobs (
       id TEXT PRIMARY KEY NOT NULL, org_id TEXT NOT NULL, scenario_id TEXT NOT NULL,
       actor_id TEXT NOT NULL REFERENCES users(id), request_key TEXT NOT NULL,
       request_digest TEXT NOT NULL CHECK(length(request_digest)=64),
       base_revision INTEGER NOT NULL, base_digest TEXT NOT NULL CHECK(length(base_digest)=64),
       base_graph TEXT NOT NULL, brief_json TEXT NOT NULL, profile_id TEXT NOT NULL,
       provider TEXT NOT NULL, status TEXT NOT NULL
       CHECK(status IN ('running','ready','failed','applied','rejected')),
       result_json TEXT, result_digest TEXT, error_code TEXT,
       created_at INTEGER NOT NULL, deadline INTEGER NOT NULL,
       applied_revision INTEGER, applied_digest TEXT, selected_alternative TEXT,
       UNIQUE(org_id,actor_id,request_key),
       FOREIGN KEY(org_id,scenario_id) REFERENCES scenarios(org_id,id),
       FOREIGN KEY(org_id,profile_id) REFERENCES voice_profiles(org_id,id),
       CHECK(status NOT IN ('ready','applied') OR (result_json IS NOT NULL AND result_digest IS NOT NULL)),
       CHECK(status!='failed' OR error_code IS NOT NULL),
       CHECK(status!='applied' OR (applied_revision IS NOT NULL AND applied_digest IS NOT NULL
                                  AND selected_alternative IS NOT NULL)))""",
    "CREATE INDEX generation_jobs_scope ON generation_jobs(org_id,scenario_id,created_at)",
    """CREATE TRIGGER generation_job_input_immutable BEFORE UPDATE OF id,org_id,scenario_id,
       actor_id,request_key,request_digest,base_revision,base_digest,base_graph,brief_json,
       profile_id,provider,created_at,deadline ON generation_jobs
       BEGIN SELECT RAISE(ABORT,'immutable generation input'); END""",
    """CREATE TRIGGER generation_job_result_immutable BEFORE UPDATE OF result_json,result_digest
       ON generation_jobs WHEN OLD.status!='running'
       BEGIN SELECT RAISE(ABORT,'immutable generation result'); END""",
    """CREATE TRIGGER generation_job_transition BEFORE UPDATE OF status ON generation_jobs
       WHEN NOT (OLD.status=NEW.status OR
          (OLD.status='running' AND NEW.status IN ('ready','failed')) OR
          (OLD.status='ready' AND NEW.status IN ('applied','rejected')))
       BEGIN SELECT RAISE(ABORT,'invalid generation transition'); END""",
)
KNOWLEDGE_SCHEMA = (
    """CREATE TABLE knowledge_items (
       org_id TEXT NOT NULL REFERENCES organizations(id), id TEXT NOT NULL UNIQUE,
       corpus TEXT NOT NULL CHECK(corpus IN ('sales','company')),
       kind TEXT NOT NULL CHECK(kind IN ('research','expert','hypothesis','fact')),
       created_by TEXT NOT NULL REFERENCES users(id), created_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,id),
       CHECK((corpus='company' AND kind='fact') OR
             (corpus='sales' AND kind IN ('research','expert','hypothesis'))))""",
    """CREATE TABLE knowledge_drafts (
       org_id TEXT NOT NULL, item_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>=1),
       card_json TEXT NOT NULL, digest TEXT NOT NULL CHECK(length(digest)=64),
       PRIMARY KEY(org_id,item_id),
       FOREIGN KEY(org_id,item_id) REFERENCES knowledge_items(org_id,id))""",
    """CREATE TABLE knowledge_versions (
       org_id TEXT NOT NULL, id TEXT NOT NULL UNIQUE, item_id TEXT NOT NULL,
       version INTEGER NOT NULL CHECK(version>=1), draft_revision INTEGER NOT NULL CHECK(draft_revision>=1),
       card_json TEXT NOT NULL, digest TEXT NOT NULL CHECK(length(digest)=64),
       submitted_by TEXT NOT NULL REFERENCES users(id), submitted_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,id), UNIQUE(org_id,item_id,version), UNIQUE(org_id,item_id,draft_revision),
       FOREIGN KEY(org_id,item_id) REFERENCES knowledge_items(org_id,id))""",
    """CREATE TABLE knowledge_approvals (
       org_id TEXT NOT NULL, version_id TEXT NOT NULL, digest TEXT NOT NULL CHECK(length(digest)=64),
       actor_id TEXT NOT NULL REFERENCES users(id), approved_at INTEGER NOT NULL, request_id TEXT NOT NULL,
       PRIMARY KEY(org_id,version_id),
       FOREIGN KEY(org_id,version_id) REFERENCES knowledge_versions(org_id,id))""",
    """CREATE TABLE generation_knowledge (
       org_id TEXT NOT NULL, job_id TEXT NOT NULL REFERENCES generation_jobs(id),
       version_id TEXT NOT NULL, digest TEXT NOT NULL CHECK(length(digest)=64),
       PRIMARY KEY(job_id,version_id),
       FOREIGN KEY(org_id,version_id) REFERENCES knowledge_versions(org_id,id))""",
    "CREATE INDEX knowledge_items_scope ON knowledge_items(org_id,corpus,kind)",
    """CREATE TRIGGER knowledge_item_immutable BEFORE UPDATE ON knowledge_items
       BEGIN SELECT RAISE(ABORT,'immutable knowledge identity'); END""",
    """CREATE TRIGGER knowledge_version_immutable BEFORE UPDATE ON knowledge_versions
       BEGIN SELECT RAISE(ABORT,'immutable knowledge version'); END""",
    """CREATE TRIGGER knowledge_version_delete BEFORE DELETE ON knowledge_versions
       BEGIN SELECT RAISE(ABORT,'immutable knowledge version'); END""",
    """CREATE TRIGGER knowledge_approval_immutable BEFORE UPDATE ON knowledge_approvals
       BEGIN SELECT RAISE(ABORT,'immutable knowledge approval'); END""",
    """CREATE TRIGGER knowledge_approval_delete BEFORE DELETE ON knowledge_approvals
       BEGIN SELECT RAISE(ABORT,'immutable knowledge approval'); END""",
    """CREATE TRIGGER knowledge_approval_digest BEFORE INSERT ON knowledge_approvals
       WHEN NOT EXISTS (SELECT 1 FROM knowledge_versions v WHERE v.org_id=NEW.org_id
                        AND v.id=NEW.version_id AND v.digest=NEW.digest)
       BEGIN SELECT RAISE(ABORT,'knowledge approval digest mismatch'); END""",
    """CREATE TRIGGER generation_knowledge_guard BEFORE INSERT ON generation_knowledge
       WHEN NOT EXISTS (SELECT 1 FROM generation_jobs j JOIN knowledge_approvals a
         ON a.org_id=j.org_id WHERE j.id=NEW.job_id AND j.org_id=NEW.org_id AND j.status='running'
         AND a.version_id=NEW.version_id AND a.digest=NEW.digest)
       BEGIN SELECT RAISE(ABORT,'invalid knowledge pin'); END""",
    """CREATE TRIGGER generation_knowledge_immutable BEFORE UPDATE ON generation_knowledge
       BEGIN SELECT RAISE(ABORT,'immutable knowledge pin'); END""",
    """CREATE TRIGGER generation_knowledge_delete BEFORE DELETE ON generation_knowledge
       BEGIN SELECT RAISE(ABORT,'immutable knowledge pin'); END""",
    """ALTER TABLE generation_jobs ADD COLUMN knowledge_digest TEXT NOT NULL DEFAULT 'legacy'""",
    """CREATE TRIGGER generation_knowledge_digest_immutable BEFORE UPDATE OF knowledge_digest ON generation_jobs
       BEGIN SELECT RAISE(ABORT,'immutable knowledge digest'); END""",
)
RECORDING_SCHEMA = (
    """CREATE TABLE voice_consents (
       org_id TEXT NOT NULL, profile_id TEXT NOT NULL, version INTEGER NOT NULL,
       dictor_id TEXT NOT NULL REFERENCES users(id), reference TEXT NOT NULL,
       signed_on TEXT NOT NULL, scope TEXT NOT NULL, expires_on TEXT NOT NULL,
       approved_by TEXT NOT NULL REFERENCES users(id), approved_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,profile_id,version),
       FOREIGN KEY(org_id,profile_id) REFERENCES voice_profiles(org_id,id))""",
    """CREATE TABLE recording_assignments (
       org_id TEXT NOT NULL, id TEXT NOT NULL UNIQUE, version_id TEXT NOT NULL,
       utterance_id TEXT NOT NULL, dictor_id TEXT NOT NULL REFERENCES users(id),
       assigned_by TEXT NOT NULL REFERENCES users(id), created_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,id), UNIQUE(org_id,version_id,utterance_id,dictor_id),
       FOREIGN KEY(org_id,version_id,utterance_id) REFERENCES utterances(org_id,version_id,id))""",
    """CREATE TABLE recording_originals (
       org_id TEXT NOT NULL, asset_id TEXT NOT NULL, assignment_id TEXT NOT NULL,
       profile_id TEXT NOT NULL, consent_version INTEGER NOT NULL,
       uploader_id TEXT NOT NULL REFERENCES users(id), request_key TEXT NOT NULL,
       media_type TEXT NOT NULL CHECK(media_type IN ('audio/wav','audio/webm')),
       PRIMARY KEY(org_id,asset_id), UNIQUE(org_id,uploader_id,request_key),
       FOREIGN KEY(org_id,asset_id) REFERENCES audio_assets(org_id,id),
       FOREIGN KEY(org_id,assignment_id) REFERENCES recording_assignments(org_id,id),
       FOREIGN KEY(org_id,profile_id,consent_version) REFERENCES voice_consents(org_id,profile_id,version))""",
    "CREATE INDEX recording_queue ON recording_assignments(org_id,dictor_id,created_at)",
    """CREATE TRIGGER consent_immutable BEFORE UPDATE ON voice_consents
       BEGIN SELECT RAISE(ABORT,'immutable consent'); END""",
    """CREATE TRIGGER consent_delete BEFORE DELETE ON voice_consents
       BEGIN SELECT RAISE(ABORT,'immutable consent'); END""",
    """CREATE TRIGGER assignment_immutable BEFORE UPDATE ON recording_assignments
       BEGIN SELECT RAISE(ABORT,'immutable assignment'); END""",
    """CREATE TRIGGER original_link_immutable BEFORE UPDATE ON recording_originals
       BEGIN SELECT RAISE(ABORT,'immutable original link'); END""",
    """CREATE TRIGGER original_link_delete BEFORE DELETE ON recording_originals
       BEGIN SELECT RAISE(ABORT,'immutable original link'); END""",
    """CREATE TRIGGER original_bytes_immutable BEFORE UPDATE OF original_sha256,original_size,duration_ms
       ON audio_assets WHEN EXISTS(SELECT 1 FROM recording_originals r WHERE r.asset_id=OLD.id)
       BEGIN SELECT RAISE(ABORT,'immutable original metadata'); END""",
)
PCM_SCHEMA = (
    """CREATE TABLE pcm_derivatives (
       org_id TEXT NOT NULL, id TEXT NOT NULL UNIQUE, original_id TEXT NOT NULL,
       sha256 TEXT NOT NULL CHECK(length(sha256)=64), size INTEGER NOT NULL CHECK(size>0 AND size<=960000 AND size%2=0),
       duration_ms INTEGER NOT NULL CHECK(duration_ms>=0 AND duration_ms<=60000),
       qc_state TEXT NOT NULL CHECK(qc_state IN ('passed','failed')),
       qc_json TEXT NOT NULL, decoder TEXT NOT NULL, created_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,id), UNIQUE(org_id,original_id),
       FOREIGN KEY(org_id,original_id) REFERENCES recording_originals(org_id,asset_id))""",
    """CREATE TRIGGER pcm_immutable_update BEFORE UPDATE ON pcm_derivatives
       BEGIN SELECT RAISE(ABORT,'immutable PCM'); END""",
    """CREATE TRIGGER pcm_immutable_delete BEFORE DELETE ON pcm_derivatives
       BEGIN SELECT RAISE(ABORT,'immutable PCM'); END""",
)
PUBLICATION_SCHEMA = (
    """CREATE TABLE offline_publications (
       org_id TEXT NOT NULL, version_id TEXT NOT NULL, graph_digest TEXT NOT NULL CHECK(length(graph_digest)=64),
       manifest_digest TEXT NOT NULL CHECK(length(manifest_digest)=64), manifest_json TEXT NOT NULL,
       published_by TEXT NOT NULL REFERENCES users(id), published_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,version_id),
       FOREIGN KEY(org_id,version_id) REFERENCES scenario_versions(org_id,id))""",
    """CREATE TRIGGER offline_publication_guard BEFORE INSERT ON offline_publications
       WHEN NOT EXISTS (SELECT 1 FROM scenario_versions v WHERE v.org_id=NEW.org_id
       AND v.id=NEW.version_id AND v.state='text_approved' AND v.graph_digest=NEW.graph_digest)
       BEGIN SELECT RAISE(ABORT,'invalid offline publication'); END""",
    """CREATE TRIGGER offline_publication_update BEFORE UPDATE ON offline_publications
       BEGIN SELECT RAISE(ABORT,'immutable offline publication'); END""",
    """CREATE TRIGGER offline_publication_delete BEFORE DELETE ON offline_publications
       BEGIN SELECT RAISE(ABORT,'immutable offline publication'); END""",
)
CAMPAIGN_SCHEMA = (
    """CREATE TABLE offline_campaigns (
       org_id TEXT NOT NULL, id TEXT NOT NULL UNIQUE, version_id TEXT NOT NULL,
       graph_digest TEXT NOT NULL CHECK(length(graph_digest)=64),
       manifest_digest TEXT NOT NULL CHECK(length(manifest_digest)=64),
       revision INTEGER NOT NULL CHECK(revision>=1), draft_json TEXT NOT NULL,
       draft_digest TEXT NOT NULL CHECK(length(draft_digest)=64),
       created_by TEXT NOT NULL REFERENCES users(id), created_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,id),
       FOREIGN KEY(org_id,version_id) REFERENCES offline_publications(org_id,version_id))""",
    """CREATE TABLE offline_campaign_contacts (
       org_id TEXT NOT NULL, campaign_id TEXT NOT NULL, identity TEXT NOT NULL,
       basis_json TEXT NOT NULL, basis_digest TEXT NOT NULL CHECK(length(basis_digest)=64),
       imported_by TEXT NOT NULL REFERENCES users(id), imported_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,campaign_id,identity),
       FOREIGN KEY(org_id,campaign_id) REFERENCES offline_campaigns(org_id,id))""",
    """CREATE TABLE offline_suppressions (
       org_id TEXT NOT NULL REFERENCES organizations(id), identity TEXT NOT NULL,
       reason TEXT NOT NULL CHECK(reason IN ('opt_out','refusal','do_not_contact')),
       evidence_ref TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES users(id),
       created_at INTEGER NOT NULL, PRIMARY KEY(org_id,identity))""",
    """CREATE TABLE offline_campaign_runs (
       org_id TEXT NOT NULL, id TEXT NOT NULL UNIQUE, campaign_id TEXT NOT NULL,
       request_key TEXT NOT NULL, input_digest TEXT NOT NULL CHECK(length(input_digest)=64),
       draft_revision INTEGER NOT NULL, evaluated_at INTEGER NOT NULL,
       result_json TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES users(id),
       created_at INTEGER NOT NULL, PRIMARY KEY(org_id,id),
       UNIQUE(org_id,campaign_id,request_key),
       FOREIGN KEY(org_id,campaign_id) REFERENCES offline_campaigns(org_id,id))""",
    """CREATE TABLE offline_campaign_assignments (
       org_id TEXT NOT NULL, campaign_id TEXT NOT NULL, identity TEXT NOT NULL,
       run_id TEXT NOT NULL, planned_seconds INTEGER NOT NULL CHECK(planned_seconds>0),
       planned_micro_rub INTEGER NOT NULL CHECK(planned_micro_rub>=0),
       PRIMARY KEY(org_id,campaign_id,identity),
       FOREIGN KEY(org_id,campaign_id,identity)
         REFERENCES offline_campaign_contacts(org_id,campaign_id,identity),
       FOREIGN KEY(org_id,run_id) REFERENCES offline_campaign_runs(org_id,id))""",
    """CREATE TRIGGER offline_campaign_pin_guard BEFORE INSERT ON offline_campaigns
       WHEN NOT EXISTS (SELECT 1 FROM offline_publications p WHERE p.org_id=NEW.org_id
       AND p.version_id=NEW.version_id AND p.graph_digest=NEW.graph_digest
       AND p.manifest_digest=NEW.manifest_digest)
       BEGIN SELECT RAISE(ABORT,'invalid campaign publication pin'); END""",
    """CREATE TRIGGER offline_campaign_identity_guard BEFORE UPDATE OF org_id,id,version_id,
       graph_digest,manifest_digest,created_by,created_at ON offline_campaigns
       BEGIN SELECT RAISE(ABORT,'immutable campaign identity'); END""",
    """CREATE TRIGGER offline_campaign_revision_guard BEFORE UPDATE ON offline_campaigns
       WHEN NEW.revision!=OLD.revision+1
       BEGIN SELECT RAISE(ABORT,'invalid campaign revision'); END""",
    """CREATE TRIGGER offline_campaign_assignment_guard BEFORE INSERT ON offline_campaign_assignments
       WHEN NOT EXISTS (SELECT 1 FROM offline_campaign_runs r WHERE r.org_id=NEW.org_id
       AND r.id=NEW.run_id AND r.campaign_id=NEW.campaign_id)
       OR EXISTS (SELECT 1 FROM offline_suppressions s WHERE s.org_id=NEW.org_id
       AND s.identity=NEW.identity)
       BEGIN SELECT RAISE(ABORT,'invalid offline assignment'); END""",
    """CREATE TRIGGER offline_campaign_run_update BEFORE UPDATE ON offline_campaign_runs
       BEGIN SELECT RAISE(ABORT,'immutable offline run'); END""",
    """CREATE TRIGGER offline_campaign_run_delete BEFORE DELETE ON offline_campaign_runs
       BEGIN SELECT RAISE(ABORT,'immutable offline run'); END""",
    """CREATE TRIGGER offline_campaign_assignment_update BEFORE UPDATE ON offline_campaign_assignments
       BEGIN SELECT RAISE(ABORT,'immutable offline assignment'); END""",
    """CREATE TRIGGER offline_campaign_assignment_delete BEFORE DELETE ON offline_campaign_assignments
       BEGIN SELECT RAISE(ABORT,'immutable offline assignment'); END""",
    """CREATE TRIGGER offline_suppression_update BEFORE UPDATE ON offline_suppressions
       BEGIN SELECT RAISE(ABORT,'immutable suppression'); END""",
    """CREATE TRIGGER offline_suppression_delete BEFORE DELETE ON offline_suppressions
       BEGIN SELECT RAISE(ABORT,'immutable suppression'); END""",
)
EXPERIMENT_SCHEMA = (
    """CREATE TABLE offline_experiments (
       org_id TEXT NOT NULL REFERENCES organizations(id), id TEXT NOT NULL UNIQUE,
       design_json TEXT NOT NULL, design_digest TEXT NOT NULL CHECK(length(design_digest)=64),
       created_by TEXT NOT NULL REFERENCES users(id), created_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,id))""",
    """CREATE TABLE offline_experiment_arms (
       org_id TEXT NOT NULL, experiment_id TEXT NOT NULL, arm TEXT NOT NULL,
       version_id TEXT NOT NULL, graph_digest TEXT NOT NULL CHECK(length(graph_digest)=64),
       manifest_digest TEXT NOT NULL CHECK(length(manifest_digest)=64),
       weight INTEGER NOT NULL CHECK(weight BETWEEN 1 AND 10000),
       is_control INTEGER NOT NULL CHECK(is_control IN (0,1)),
       PRIMARY KEY(org_id,experiment_id,arm),
       UNIQUE(org_id,experiment_id,version_id),
       FOREIGN KEY(org_id,experiment_id) REFERENCES offline_experiments(org_id,id),
       FOREIGN KEY(org_id,version_id) REFERENCES offline_publications(org_id,version_id))""",
    """CREATE UNIQUE INDEX offline_experiment_one_control
       ON offline_experiment_arms(org_id,experiment_id) WHERE is_control=1""",
    """CREATE TABLE offline_experiment_assignments (
       org_id TEXT NOT NULL, experiment_id TEXT NOT NULL, identity TEXT NOT NULL,
       arm TEXT NOT NULL, stratum TEXT NOT NULL, randomization_digest TEXT NOT NULL CHECK(length(randomization_digest)=64),
       assigned_at INTEGER NOT NULL, actor_id TEXT NOT NULL REFERENCES users(id),
       PRIMARY KEY(org_id,experiment_id,identity),
       FOREIGN KEY(org_id,experiment_id,arm) REFERENCES offline_experiment_arms(org_id,experiment_id,arm))""",
    """CREATE TABLE offline_experiment_observations (
       org_id TEXT NOT NULL, experiment_id TEXT NOT NULL, identity TEXT NOT NULL,
       request_key TEXT NOT NULL, input_digest TEXT NOT NULL CHECK(length(input_digest)=64),
       observed_at INTEGER NOT NULL, answered INTEGER NOT NULL CHECK(answered IN (0,1)),
       converted INTEGER NOT NULL CHECK(converted IN (0,1)),
       critical TEXT NOT NULL CHECK(critical IN ('none','opt_out_violation','unsafe','consent_violation','privacy_violation')),
       evidence_ref TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES users(id), created_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,experiment_id,identity),
       UNIQUE(org_id,experiment_id,request_key),
       FOREIGN KEY(org_id,experiment_id,identity) REFERENCES offline_experiment_assignments(org_id,experiment_id,identity),
       CHECK(converted=0 OR answered=1))""",
    """CREATE TABLE offline_experiment_stops (
       org_id TEXT NOT NULL, experiment_id TEXT NOT NULL, reason TEXT NOT NULL
       CHECK(reason IN ('critical_violation','manual','planned_end','sample_limit')),
       evidence_ref TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES users(id), stopped_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,experiment_id),
       FOREIGN KEY(org_id,experiment_id) REFERENCES offline_experiments(org_id,id))""",
    """CREATE TRIGGER offline_experiment_arm_pin BEFORE INSERT ON offline_experiment_arms
       WHEN NOT EXISTS (SELECT 1 FROM offline_publications p WHERE p.org_id=NEW.org_id
       AND p.version_id=NEW.version_id AND p.graph_digest=NEW.graph_digest AND p.manifest_digest=NEW.manifest_digest)
       OR EXISTS (SELECT 1 FROM offline_experiment_assignments a WHERE a.org_id=NEW.org_id AND a.experiment_id=NEW.experiment_id)
       BEGIN SELECT RAISE(ABORT,'invalid experiment arm pin'); END""",
    """CREATE TRIGGER offline_experiment_assignment_stop BEFORE INSERT ON offline_experiment_assignments
       WHEN EXISTS (SELECT 1 FROM offline_experiment_stops s WHERE s.org_id=NEW.org_id AND s.experiment_id=NEW.experiment_id)
       OR EXISTS (SELECT 1 FROM offline_suppressions s WHERE s.org_id=NEW.org_id AND s.identity=NEW.identity)
       BEGIN SELECT RAISE(ABORT,'offline experiment stopped or suppressed'); END""",
    """CREATE TRIGGER offline_experiment_observation_time BEFORE INSERT ON offline_experiment_observations
       WHEN NOT EXISTS (SELECT 1 FROM offline_experiment_assignments a WHERE a.org_id=NEW.org_id
       AND a.experiment_id=NEW.experiment_id AND a.identity=NEW.identity AND a.assigned_at<=NEW.observed_at)
       BEGIN SELECT RAISE(ABORT,'invalid observation time'); END""",
    *tuple(
        f"CREATE TRIGGER {table}_{action.lower()} BEFORE {action} ON {table} "
        "BEGIN SELECT RAISE(ABORT,'immutable offline experiment record'); END"
        for table in ("offline_experiments","offline_experiment_arms","offline_experiment_assignments",
                      "offline_experiment_observations","offline_experiment_stops")
        for action in ("UPDATE","DELETE")
    ),
)
EXPERIENCE_SCHEMA = (
    """CREATE TABLE offline_experience_events (
        org_id TEXT NOT NULL REFERENCES organizations(id), id TEXT NOT NULL,
        source TEXT NOT NULL CHECK(source IN ('offline_simulation','experiment_observation','manual_import')),
        source_id TEXT NOT NULL, evidence_key TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('unknown_question','routing_error','positive_moment','refusal','opt_out','crm_outcome','manual_note')),
        reason TEXT NOT NULL, segment TEXT NOT NULL,
        session_id TEXT, identity TEXT, experiment_id TEXT,
        version_id TEXT, graph_digest TEXT, manifest_digest TEXT,
        occurred_at INTEGER NOT NULL CHECK(occurred_at>=0),
        evidence_json TEXT NOT NULL, input_digest TEXT NOT NULL CHECK(length(input_digest)=64),
        actor_id TEXT NOT NULL REFERENCES users(id), created_at INTEGER NOT NULL,
        PRIMARY KEY(org_id,id), UNIQUE(org_id,source,source_id,evidence_key,kind),
        FOREIGN KEY(org_id,version_id) REFERENCES offline_publications(org_id,version_id),
        FOREIGN KEY(org_id,experiment_id,identity)
            REFERENCES offline_experiment_assignments(org_id,experiment_id,identity),
        CHECK((version_id IS NULL AND graph_digest IS NULL AND manifest_digest IS NULL)
           OR (version_id IS NOT NULL AND graph_digest IS NOT NULL AND manifest_digest IS NOT NULL)),
        CHECK(experiment_id IS NULL OR identity IS NOT NULL))""",
    """CREATE INDEX offline_experience_filter ON offline_experience_events
       (org_id,source,kind,segment,occurred_at,id)""",
    """CREATE INDEX offline_experience_experiment ON offline_experience_events
       (org_id,experiment_id,identity,kind)""",
    """CREATE TRIGGER offline_experience_pin BEFORE INSERT ON offline_experience_events
       WHEN NEW.version_id IS NOT NULL AND NOT EXISTS (
         SELECT 1 FROM offline_publications p WHERE p.org_id=NEW.org_id
         AND p.version_id=NEW.version_id AND p.graph_digest=NEW.graph_digest
         AND p.manifest_digest=NEW.manifest_digest)
       BEGIN SELECT RAISE(ABORT,'invalid experience publication pin'); END""",
    """CREATE TRIGGER offline_experience_update BEFORE UPDATE ON offline_experience_events
       BEGIN SELECT RAISE(ABORT,'immutable offline experience event'); END""",
    """CREATE TRIGGER offline_experience_delete BEFORE DELETE ON offline_experience_events
       BEGIN SELECT RAISE(ABORT,'immutable offline experience event'); END""",
)
PROPOSAL_SCHEMA = (
    """CREATE TABLE improvement_proposals (
       org_id TEXT NOT NULL, id TEXT NOT NULL UNIQUE, base_version_id TEXT NOT NULL,
       revision INTEGER NOT NULL CHECK(revision>=1), status TEXT NOT NULL
       CHECK(status IN ('draft','submitted','approved','rejected')),
       payload_json TEXT NOT NULL, digest TEXT NOT NULL CHECK(length(digest)=64),
       created_by TEXT NOT NULL REFERENCES users(id), created_at INTEGER NOT NULL,
       submitted_by TEXT REFERENCES users(id), submitted_at INTEGER,
       decided_by TEXT REFERENCES users(id), decided_at INTEGER, decision_reason TEXT,
       result_version_id TEXT, PRIMARY KEY(org_id,id), UNIQUE(org_id,result_version_id),
       FOREIGN KEY(org_id,base_version_id) REFERENCES scenario_versions(org_id,id),
       FOREIGN KEY(org_id,result_version_id) REFERENCES scenario_versions(org_id,id),
       CHECK((status='draft' AND submitted_by IS NULL AND submitted_at IS NULL)
          OR (status!='draft' AND submitted_by IS NOT NULL AND submitted_at IS NOT NULL)),
       CHECK((status IN ('draft','submitted') AND decided_by IS NULL AND decided_at IS NULL
          AND decision_reason IS NULL AND result_version_id IS NULL)
          OR (status='approved' AND decided_by IS NOT NULL AND decided_at IS NOT NULL
          AND decision_reason IS NULL AND result_version_id IS NOT NULL)
          OR (status='rejected' AND decided_by IS NOT NULL AND decided_at IS NOT NULL
          AND length(trim(decision_reason))>0 AND result_version_id IS NULL)))""",
    "CREATE INDEX improvement_proposal_scope ON improvement_proposals(org_id,status,created_at,id)",
    """CREATE TRIGGER improvement_proposal_identity BEFORE UPDATE OF org_id,id,base_version_id,created_by,created_at
       ON improvement_proposals BEGIN SELECT RAISE(ABORT,'immutable proposal identity'); END""",
    """CREATE TRIGGER improvement_proposal_content BEFORE UPDATE OF payload_json,digest,revision
       ON improvement_proposals WHEN OLD.status!='draft'
       BEGIN SELECT RAISE(ABORT,'immutable submitted proposal'); END""",
    """CREATE TRIGGER improvement_proposal_transition BEFORE UPDATE ON improvement_proposals
       WHEN NOT ((OLD.status='draft' AND NEW.status='draft' AND NEW.revision=OLD.revision+1)
              OR (OLD.status='draft' AND NEW.status='submitted' AND NEW.revision=OLD.revision)
              OR (OLD.status='submitted' AND NEW.status IN ('approved','rejected')
                  AND NEW.revision=OLD.revision AND NEW.submitted_by=OLD.submitted_by
                  AND NEW.submitted_at=OLD.submitted_at))
       BEGIN SELECT RAISE(ABORT,'invalid proposal transition'); END""",
    """CREATE TRIGGER improvement_proposal_delete BEFORE DELETE ON improvement_proposals
       BEGIN SELECT RAISE(ABORT,'immutable proposal history'); END""",
    """CREATE TRIGGER improvement_proposal_result BEFORE UPDATE OF result_version_id ON improvement_proposals
       WHEN NEW.result_version_id IS NOT NULL AND NOT EXISTS (
         SELECT 1 FROM scenario_versions n JOIN scenario_versions b ON b.org_id=n.org_id
         WHERE n.org_id=NEW.org_id AND n.id=NEW.result_version_id AND b.id=NEW.base_version_id
         AND n.scenario_id=b.scenario_id AND n.draft_revision>b.draft_revision AND n.state='draft'
         AND NOT EXISTS(SELECT 1 FROM offline_publications p WHERE p.org_id=n.org_id AND p.version_id=n.id))
       BEGIN SELECT RAISE(ABORT,'invalid proposal result'); END""",
)
CRM_SCHEMA = (
    """CREATE TABLE offline_crm_bindings (
       org_id TEXT NOT NULL REFERENCES organizations(id), id TEXT NOT NULL,
       portal TEXT NOT NULL, external_org TEXT NOT NULL, created_by TEXT NOT NULL REFERENCES users(id),
       created_at INTEGER NOT NULL, PRIMARY KEY(org_id,id), UNIQUE(org_id,portal,external_org))""",
    """CREATE TABLE offline_crm_operations (
       org_id TEXT NOT NULL, operation_id TEXT NOT NULL, binding_id TEXT NOT NULL,
       kind TEXT NOT NULL CHECK(kind IN ('read_contact','read_deal','stage_result','deliver_recording','reconcile')),
       input_json TEXT NOT NULL, input_digest TEXT NOT NULL CHECK(length(input_digest)=64),
       actor_id TEXT NOT NULL REFERENCES users(id), created_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,operation_id), FOREIGN KEY(org_id,binding_id) REFERENCES offline_crm_bindings(org_id,id))""",
    """CREATE TABLE offline_crm_attempts (
       org_id TEXT NOT NULL, operation_id TEXT NOT NULL, seq INTEGER NOT NULL CHECK(seq>=1),
       status TEXT NOT NULL CHECK(status IN ('pending','applied','unknown','failed')),
       readback_json TEXT, actor_id TEXT NOT NULL REFERENCES users(id), created_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,operation_id,seq),
       FOREIGN KEY(org_id,operation_id) REFERENCES offline_crm_operations(org_id,operation_id))""",
    """CREATE TABLE offline_crm_outcomes (
       org_id TEXT NOT NULL, operation_id TEXT NOT NULL, binding_id TEXT NOT NULL,
       deal_id TEXT NOT NULL, stage TEXT NOT NULL, amount_micro_rub INTEGER CHECK(amount_micro_rub>=0),
       identity TEXT NOT NULL, session_id TEXT, campaign_id TEXT, experiment_id TEXT,
       source TEXT NOT NULL CHECK(source IN ('fake','manual_import')),
       status TEXT NOT NULL CHECK(status IN ('pending','confirmed')),
       payload_json TEXT NOT NULL, digest TEXT NOT NULL CHECK(length(digest)=64),
       occurred_at INTEGER NOT NULL, actor_id TEXT NOT NULL REFERENCES users(id),
       created_at INTEGER NOT NULL, PRIMARY KEY(org_id,operation_id),
       FOREIGN KEY(org_id,operation_id) REFERENCES offline_crm_operations(org_id,operation_id),
       FOREIGN KEY(org_id,binding_id) REFERENCES offline_crm_bindings(org_id,id),
       FOREIGN KEY(org_id,campaign_id,identity) REFERENCES offline_campaign_assignments(org_id,campaign_id,identity),
       FOREIGN KEY(org_id,experiment_id,identity) REFERENCES offline_experiment_assignments(org_id,experiment_id,identity))""",
    """CREATE TABLE offline_crm_confirmations (
       org_id TEXT NOT NULL, operation_id TEXT NOT NULL, digest TEXT NOT NULL CHECK(length(digest)=64),
       actor_id TEXT NOT NULL REFERENCES users(id), confirmed_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,operation_id),
       FOREIGN KEY(org_id,operation_id) REFERENCES offline_crm_outcomes(org_id,operation_id))""",
    """CREATE TABLE offline_financial_attribution (
       org_id TEXT NOT NULL, operation_id TEXT NOT NULL, binding_id TEXT NOT NULL, deal_id TEXT NOT NULL,
       campaign_id TEXT, experiment_id TEXT, identity TEXT NOT NULL,
       planned_seconds INTEGER CHECK(planned_seconds>=0), cost_micro_rub INTEGER CHECK(cost_micro_rub>=0),
       revenue_micro_rub INTEGER CHECK(revenue_micro_rub>=0),
       margin_micro_rub INTEGER, created_at INTEGER NOT NULL,
       PRIMARY KEY(org_id,operation_id), UNIQUE(org_id,binding_id,deal_id),
       FOREIGN KEY(org_id,operation_id) REFERENCES offline_crm_confirmations(org_id,operation_id),
       FOREIGN KEY(org_id,campaign_id,identity) REFERENCES offline_campaign_assignments(org_id,campaign_id,identity),
       FOREIGN KEY(org_id,experiment_id,identity) REFERENCES offline_experiment_assignments(org_id,experiment_id,identity),
       CHECK((cost_micro_rub IS NULL OR revenue_micro_rub IS NULL) AND margin_micro_rub IS NULL
          OR cost_micro_rub IS NOT NULL AND revenue_micro_rub IS NOT NULL
             AND margin_micro_rub=revenue_micro_rub-cost_micro_rub))""",
    "CREATE INDEX offline_crm_operations_scope ON offline_crm_operations(org_id,created_at,operation_id)",
    "CREATE INDEX offline_crm_outcomes_scope ON offline_crm_outcomes(org_id,binding_id,deal_id,occurred_at)",
    "CREATE INDEX offline_finance_campaign ON offline_financial_attribution(org_id,campaign_id,identity)",
    "CREATE INDEX offline_finance_experiment ON offline_financial_attribution(org_id,experiment_id,identity)",
    *tuple(
        f"CREATE TRIGGER {table}_{action.lower()} BEFORE {action} ON {table} "
        "BEGIN SELECT RAISE(ABORT,'immutable offline CRM record'); END"
        for table in ("offline_crm_bindings","offline_crm_operations","offline_crm_attempts",
                      "offline_crm_outcomes","offline_crm_confirmations","offline_financial_attribution")
        for action in ("UPDATE","DELETE")
    ),
)
MIGRATIONS = (BASE_SCHEMA, AUTH_SCHEMA, GRAPH_SCHEMA, GENERATION_SCHEMA, KNOWLEDGE_SCHEMA, RECORDING_SCHEMA, PCM_SCHEMA, PUBLICATION_SCHEMA, CAMPAIGN_SCHEMA, EXPERIMENT_SCHEMA, EXPERIENCE_SCHEMA, PROPOSAL_SCHEMA, CRM_SCHEMA)
LEDGER = """CREATE TABLE studio_migrations (version INTEGER PRIMARY KEY,
    checksum TEXT NOT NULL, applied_at TEXT NOT NULL)"""
SIDECARS = ("", "-wal", "-shm", "-journal")


def migration_checksum(statements):
    return sha256("\n".join(statements).encode("utf-8")).hexdigest()


def _paths(path):
    return [checked_path(str(path) + suffix) for suffix in SIDECARS]


def _identity(path):
    try:
        info = path.stat()
        return info.st_dev, info.st_ino
    except FileNotFoundError:
        return None


def _assert_disjoint(path, protected):
    candidates = _paths(path)
    for other in protected:
        for a in candidates:
            for b in _paths(other):
                ai, bi = _identity(a), _identity(b)
                if (os.path.normcase(str(a)) == os.path.normcase(str(b))
                        or (ai is not None and ai == bi)):
                    raise PermissionError("studio and telephony state paths overlap")


def configured_paths(env=None):
    env = os.environ if env is None else env
    studio = env.get("STUDIO_DB_PATH")
    staging = env.get("STUDIO_STAGING_STATE_PATH") or env.get("STATE")
    middleware = env.get("DB_PATH") or str(Path(__file__).resolve().parents[1] / "db" / "dialer.db")
    if not studio or not staging:
        raise ValueError("STUDIO_DB_PATH and STUDIO_STAGING_STATE_PATH (or STATE) required")
    if not all(Path(p).is_absolute() for p in (studio, staging, middleware)):
        raise ValueError("absolute state paths required")
    # Include STATE even if the Studio-specific setting is present.
    protected = [middleware, staging]
    if env.get("STATE"):
        protected.append(env["STATE"])
    return studio, tuple(protected)


def _objects(db):
    return tuple(db.execute("""SELECT type,name,tbl_name,sql FROM sqlite_master
        WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name""").fetchall())


def _expected_schema(migrations, count, ledger=True):
    with closing(sqlite3.connect(":memory:")) as db:
        if ledger:
            db.execute(LEDGER)
        for statements in migrations[:count]:
            for sql in statements:
                db.execute(sql)
        return _objects(db)


def _check_sqlite_files(path):
    """Preserve POSIX SQLite locks: do not open/close live DB sidecars.

    The checked, trusted 0700 parent is the boundary. lstat verifies
    regular type, link count, ownership and mode without releasing
    process-associated fcntl locks. SQLite may remove optional sidecars.
    """
    for suffix in SIDECARS:
        candidate = checked_path(str(path) + suffix)
        try:
            info = candidate.lstat()
        except FileNotFoundError as exc:
            if not suffix:
                raise sqlite3.OperationalError("private database path unavailable") from exc
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError("private file must be regular and have one link")
        if os.name == "posix" and (info.st_uid != os.geteuid()
                                  or stat.S_IMODE(info.st_mode) != 0o600):
            raise PermissionError("private file must be owned and mode 0600")
    return path


class StudioDB:
    def __init__(self, path, *, protected, migrations=None):
        # SQLite may create/remove WAL sidecars at connection boundaries.
        # Do not let another thread in this standalone instance inspect or
        # open those paths while a connection is being used/closed.
        self._lifecycle = RLock()
        self.path = checked_path(path)
        self.protected = tuple(checked_path(p) for p in protected)
        if not self.protected:
            raise ValueError("protected telephony paths required")
        self.migrations = MIGRATIONS if migrations is None else tuple(migrations)
        if not self.migrations or any(not item for item in self.migrations):
            raise ValueError("empty migration set")
        _assert_disjoint(self.path, self.protected)

    @classmethod
    def from_env(cls, env=None):
        path, protected = configured_paths(env)
        return cls(path, protected=protected)

    def _checked(self, *, create=False):
        _assert_disjoint(self.path, self.protected)
        path = private_parent(self.path, create=create)
        if create:
            try:
                os.close(private_fd(path, os.O_CREAT | os.O_EXCL | os.O_RDWR))
            except FileExistsError:
                pass
        path = _check_sqlite_files(path)
        _assert_disjoint(path, self.protected)
        return path

    def _open(self):
        path = self._checked()
        db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5,
                             isolation_level=None)
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            if db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                raise RuntimeError("foreign keys unavailable")
            if db.execute("PRAGMA synchronous").fetchone()[0] != 2:
                raise RuntimeError("FULL durability unavailable")
            self._checked()
            return db
        except BaseException:
            db.close()
            raise

    def _validate(self, db):
        objects = _objects(db)
        if not objects:
            if db.execute("PRAGMA user_version").fetchone()[0] != 0:
                raise RuntimeError("unknown empty schema")
            return 0
        if not any(item[1] == "studio_migrations" for item in objects):
            raise RuntimeError("unknown studio schema")
        rows = db.execute("SELECT version,checksum FROM studio_migrations ORDER BY version").fetchall()
        expected = [(i+1, migration_checksum(m)) for i,m in enumerate(self.migrations)]
        if len(rows) > len(expected) or rows != expected[:len(rows)]:
            raise RuntimeError("unknown or modified studio migration")
        if not rows or objects != _expected_schema(self.migrations, len(rows)):
            raise RuntimeError("partial or modified studio schema")
        if db.execute("PRAGMA user_version").fetchone()[0] != len(rows):
            raise RuntimeError("schema version mismatch")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise RuntimeError("database integrity failed")
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise RuntimeError("database foreign key violation")
        return len(rows)

    def _backup(self, version):
        # Caller holds BEGIN IMMEDIATE on a separate connection, preventing
        # concurrent writers while this read connection snapshots committed data.
        path = self.path.with_name(self.path.name + f".v{version}.{uuid4().hex}.backup")
        _assert_disjoint(path, self.protected)
        os.close(private_fd(path, os.O_CREAT | os.O_EXCL | os.O_RDWR))
        try:
            with closing(self._open()) as source, closing(sqlite3.connect(path)) as dest:
                source.backup(dest)
                if self._validate(dest) != version:
                    raise RuntimeError("backup verification failed")
            private_database(path)
            fd = private_fd(path, os.O_RDWR)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            if os.name == "posix":
                fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            return path
        except BaseException:
            # Keep a failed private backup for operator investigation; never
            # report it as verified and never start the migration.
            raise

    def initialize(self):
        with self._lifecycle:
            self._initialize()

    def _initialize(self):
        self._checked(create=True)
        with closing(self._open()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                count = self._validate(db)
                if count < len(self.migrations):
                    if count:
                        self._backup(count)
                    else:
                        db.execute(LEDGER)
                    for index, statements in enumerate(self.migrations[count:], count + 1):
                        for sql in statements:
                            db.execute(sql)
                        db.execute("INSERT INTO studio_migrations VALUES(?,?,?)",
                                   (index, migration_checksum(statements),
                                    datetime.now(timezone.utc).isoformat()))
                        db.execute(f"PRAGMA user_version={index}")
                    if self._validate(db) != len(self.migrations):
                        raise RuntimeError("migration did not reach target")
                db.commit()
            except BaseException:
                db.rollback()
                raise
            if db.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                raise RuntimeError("WAL unavailable")
        self._checked()

    @contextmanager
    def connection(self, *, write=False):
        # Keep the guard through close, including rollback on failure. No
        # await is permitted inside these synchronous transaction contexts.
        with self._lifecycle, closing(self._open()) as db:
            if db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                raise RuntimeError("studio database is not initialized in WAL mode")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                if self._validate(db) != len(self.migrations):
                    raise RuntimeError("studio migration required")
                db.row_factory = sqlite3.Row
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
