"""Immutable offline PCM assets. All filesystem mutations hold StudioDB's write transaction."""
import json
import os
import time
from hashlib import sha256
from uuid import UUID, uuid4

from fastapi import HTTPException
from core.private_storage import private_parent, private_fd
from . import recording as rec, auth
from .pcm import decode, quality, DecoderUnavailable, DecodeInvalid, DECODER_VERSION, MAX_SAMPLES

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)

def sync_dir(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

class PCMStore(rec.OriginalStore):
    def pcm_path(self, aid, *, create=False, suffix=".pcm"):
        if str(UUID(aid)) != aid:
            raise ValueError("invalid PCM id")
        return private_parent(self.check_root() / (aid + suffix), create=create)

    def write_pcm(self, aid, data):
        count, size = self.usage()
        if count >= rec.MAX_FILES or size + len(data) > rec.MAX_STORE_BYTES:
            raise HTTPException(429, "audio_quota")
        final = self.pcm_path(aid, create=True)
        temp = self.pcm_path(aid, suffix=".pcm.tmp")
        if final.exists():
            raise RuntimeError("immutable PCM already exists")
        try:
            with os.fdopen(private_fd(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, final)
            sync_dir(final.parent)
            sync_dir(final.parent.parent)
        finally:
            if temp.exists():
                temp.unlink()

    def verified(self, path, size, digest):
        try:
            with os.fdopen(private_fd(path, os.O_RDONLY), "rb") as file:
                data = file.read(size + 1)
        except FileNotFoundError as exc:
            raise HTTPException(409, "missing_clip") from exc
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "changed_clip") from exc
        if len(data) != size or sha256(data).hexdigest() != digest:
            raise HTTPException(409, "changed_clip")
        return data

    def original(self, a):
        try:
            path = self.path(a["id"])
        except FileNotFoundError as exc:
            raise HTTPException(409, "missing_clip") from exc
        return self.verified(path, a["original_size"], a["original_sha256"])

    def read_pcm(self, row):
        try:
            path = self.pcm_path(row["id"])
        except FileNotFoundError as exc:
            raise HTTPException(409, "missing_clip") from exc
        return self.verified(path, row["size"], row["sha256"])

    def recover(self, conn):
        """Remove only unreferenced UUID PCM/temp files under the DB writer lock."""
        root = self.check_root()
        if not root.exists():
            return 0
        self.path("quota")
        known = {r[0] for r in conn.execute("SELECT id FROM pcm_derivatives")}
        removed = 0
        for path in root.iterdir():
            suffix = next((s for s in (".pcm.tmp", ".pcm") if path.name.endswith(s)), None)
            if suffix is None:
                continue
            aid = path.name[:-len(suffix)]
            try:
                if str(UUID(aid)) != aid:
                    continue
            except ValueError:
                continue
            if suffix == ".pcm" and aid in known:
                continue
            safe = self.pcm_path(aid, suffix=suffix)
            os.close(private_fd(safe, os.O_RDONLY))
            safe.unlink()
            removed += 1
        if removed:
            sync_dir(root)
        return removed

def derivative(conn, a):
    row = conn.execute("SELECT * FROM pcm_derivatives WHERE org_id=? AND original_id=?",
                       (a["org_id"], a["id"])).fetchone()
    if row is None:
        return None
    view = dict(row)
    view["qc"] = json.loads(view.pop("qc_json"))
    return view

def process(conn, actor, asset_id, files, rid):
    a = rec.asset_view(conn, actor, asset_id)
    auth.membership(conn, actor, a["org_id"], roles=rec.LEADERS)
    source = files.original(a)
    old = derivative(conn, a)
    if old:
        files.read_pcm(old)
        return old
    try:
        pcm = decode(source, a["media_type"])
    except DecoderUnavailable as exc:
        raise HTTPException(503, "decoder_unavailable") from exc
    except DecodeInvalid as exc:
        raise HTTPException(422, "audio_invalid") from exc
    report = quality(pcm.data)
    aid = str(uuid4())
    files.recover(conn)
    files.write_pcm(aid, pcm.data)
    conn.execute("INSERT INTO pcm_derivatives VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (a["org_id"], aid, asset_id, sha256(pcm.data).hexdigest(), len(pcm.data),
                  pcm.duration_ms, report["qc_state"], canonical(report), "pyav-"+DECODER_VERSION, int(time.time())))
    auth.audit(conn, rid, "pcm_process", "success", org_id=a["org_id"], actor_id=actor, entity_id=aid)
    return derivative(conn, a)

def manifest(conn, actor, version_id, files):
    v = rec.approved_version(conn, actor, version_id)
    org = v["org_id"]
    profile = v["voice_profile_id"]
    consent = rec.consent_view(conn, org, profile)
    entries = []
    errors = []
    for u in conn.execute("SELECT id,text_digest FROM utterances WHERE org_id=? AND version_id=? ORDER BY id", (org,version_id)):
        candidates = conn.execute("""SELECT r.asset_id FROM recording_originals r
            JOIN recording_assignments a ON a.org_id=r.org_id AND a.id=r.assignment_id
            JOIN pcm_derivatives p ON p.org_id=r.org_id AND p.original_id=r.asset_id
            WHERE a.org_id=? AND a.version_id=? AND a.utterance_id=? AND p.qc_state='passed'
            ORDER BY p.created_at DESC,p.id DESC""", (org,version_id,u["id"])).fetchall()
        entry = {"utterance_id":u["id"], "text_digest":u["text_digest"]}
        if not candidates:
            errors.append({"utterance_id":u["id"],"code":"missing_clip"})
        else:
            a = rec.asset_view(conn,actor,candidates[0]["asset_id"])
            p = derivative(conn,a)
            entry.update(original_id=a["id"], original_sha256=a["original_sha256"], pcm_id=p["id"], pcm_sha256=p["sha256"])
            try:
                files.original(a)
                files.read_pcm(p)
            except HTTPException as exc:
                errors.append({"utterance_id":u["id"],"code":exc.detail})
        entries.append(entry)
    if consent["status"] != "active":
        errors.append({"code":"consent_required"})
    payload = {"version_id":version_id,"voice_profile_id":profile,"graph_digest":v["graph_digest"],"entries":entries}
    return {**payload,"digest":sha256(canonical(payload).encode()).hexdigest(),"ready":bool(entries) and not errors,"errors":errors,"published":False}
