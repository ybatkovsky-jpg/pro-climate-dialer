"""Private originals and recording assignments. No telephony or audio processing."""
from datetime import date
from hashlib import sha256
import os
import time
from uuid import uuid4

from fastapi import HTTPException
from core.private_storage import checked_path, private_parent, private_fd
from . import auth, repositories as repo
from .audio_formats import MAX_BYTES, inspect_audio, InvalidAudio

LEADERS={"owner","admin"}
RECORDERS={"owner","admin","dictor"}
MAX_STORE_BYTES=512*1024*1024
MAX_FILES=5000
SCOPE="studio_offline_recording"


def consent(conn,org,profile):
    row=conn.execute("SELECT * FROM voice_profiles WHERE org_id=? AND id=?",(org,profile)).fetchone()
    if row is None:
        raise HTTPException(404,"not_found")
    evidence=conn.execute("SELECT * FROM voice_consents WHERE org_id=? AND profile_id=? AND version=?",
                          (org,profile,row["version"])).fetchone()
    state=row["consent_state"]
    if state=="active":
        if evidence is None or evidence["reference"]!=row["consent_reference"] or evidence["scope"]!=SCOPE:
            raise RuntimeError("consent integrity failed")
        if evidence["expires_on"]<date.today().isoformat():
            state="expired"
        else:
            member=conn.execute("""SELECT 1 FROM memberships m JOIN users u ON u.id=m.user_id
                WHERE m.org_id=? AND m.user_id=? AND m.enabled=1 AND u.enabled=1
                AND m.role IN ('owner','admin','dictor')""",(org,evidence["dictor_id"])).fetchone()
            if member is None:
                state="revoked"
    return row,evidence,state


def consent_view(conn,org,profile,*,leader=False):
    row,evidence,state=consent(conn,org,profile)
    out={"profile_id":profile,"label":row["label"],"version":row["version"],"status":state,
         "dictor_id":evidence["dictor_id"] if evidence else None,
         "expires_on":evidence["expires_on"] if evidence else None}
    if leader and evidence:
        out["reference"]=evidence["reference"]
        out["signed_on"]=evidence["signed_on"]
        out["scope"]=evidence["scope"]
        out["approved_by"]=evidence["approved_by"]
    return out


def approve_consent(conn,actor,org,profile,body,rid):
    auth.membership(conn,actor,org,roles=LEADERS)
    auth.membership(conn,body.dictor_id,org,roles=RECORDERS)
    row,_,_=consent(conn,org,profile)
    if row["version"]!=body.expected_version:
        raise HTTPException(409,"revision_conflict")
    bound=conn.execute("SELECT dictor_id FROM voice_consents WHERE org_id=? AND profile_id=? ORDER BY version LIMIT 1",
                       (org,profile)).fetchone()
    if bound is not None and bound["dictor_id"]!=body.dictor_id:
        raise HTTPException(409,"invalid_state")
    number=row["version"]+1
    conn.execute("INSERT INTO voice_consents VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (org,profile,number,body.dictor_id,body.reference,body.signed_on,SCOPE,body.expires_on,actor,int(time.time())))
    conn.execute("UPDATE voice_profiles SET consent_reference=?,consent_state='active',version=? WHERE org_id=? AND id=?",
                 (body.reference,number,org,profile))
    auth.audit(conn,rid,"voice_consent_approve","success",org_id=org,actor_id=actor,entity_id=profile)
    return consent_view(conn,org,profile,leader=True)


def revoke_consent(conn,actor,org,profile,expected,rid):
    auth.membership(conn,actor,org,roles=LEADERS)
    row,_,_=consent(conn,org,profile)
    if row["version"]!=expected:
        raise HTTPException(409,"revision_conflict")
    conn.execute("UPDATE voice_profiles SET consent_state='revoked',version=version+1 WHERE org_id=? AND id=?",(org,profile))
    auth.audit(conn,rid,"voice_consent_revoke","success",org_id=org,actor_id=actor,entity_id=profile)
    return consent_view(conn,org,profile,leader=True)


def approved_version(conn,actor,vid):
    v=repo.scoped_version(conn,actor,vid,LEADERS)
    repo.verify_version(conn,v)
    if v["state"]!="text_approved":
        raise HTTPException(409,"invalid_state")
    return v


def create_assignment(conn,actor,body,rid):
    v=approved_version(conn,actor,body.version_id)
    org=v["org_id"]
    auth.membership(conn,body.dictor_id,org,roles=RECORDERS)
    if conn.execute("SELECT 1 FROM utterances WHERE org_id=? AND version_id=? AND id=?",
                    (org,v["id"],body.utterance_id)).fetchone() is None:
        raise HTTPException(404,"not_found")
    old=conn.execute("""SELECT id FROM recording_assignments WHERE org_id=? AND version_id=?
        AND utterance_id=? AND dictor_id=?""",(org,v["id"],body.utterance_id,body.dictor_id)).fetchone()
    if old:
        return assignment(conn,actor,old["id"])
    aid=str(uuid4())
    conn.execute("INSERT INTO recording_assignments VALUES(?,?,?,?,?,?,?)",
                 (org,aid,v["id"],body.utterance_id,body.dictor_id,actor,int(time.time())))
    auth.audit(conn,rid,"recording_assign","success",org_id=org,actor_id=actor,entity_id=aid)
    return assignment(conn,actor,aid)


def assignment(conn,actor,aid,*,write=False):
    r=conn.execute("""SELECT a.*,v.voice_profile_id,v.version,v.state,v.graph_digest,
        u.text,u.text_digest,s.name AS scenario_name FROM recording_assignments a
        JOIN scenario_versions v ON v.org_id=a.org_id AND v.id=a.version_id
        JOIN utterances u ON u.org_id=a.org_id AND u.version_id=a.version_id AND u.id=a.utterance_id
        JOIN scenarios s ON s.org_id=v.org_id AND s.id=v.scenario_id WHERE a.id=?""",(aid,)).fetchone()
    if r is None:
        raise HTTPException(404,"not_found")
    role=auth.membership(conn,actor,r["org_id"],roles=RECORDERS)
    if (role=="dictor" or write) and r["dictor_id"]!=actor:
        raise HTTPException(404,"not_found")
    v=conn.execute("SELECT * FROM scenario_versions WHERE org_id=? AND id=?",(r["org_id"],r["version_id"])).fetchone()
    repo.verify_version(conn,v)
    if r["state"]!="text_approved":
        raise RuntimeError("assignment without approved text")
    c=consent_view(conn,r["org_id"],r["voice_profile_id"],leader=False)
    count=conn.execute("SELECT COUNT(*) FROM recording_originals WHERE org_id=? AND assignment_id=?",
                       (r["org_id"],aid)).fetchone()[0]
    return {**{k:r[k] for k in ("id","org_id","version_id","utterance_id","dictor_id","voice_profile_id",
             "version","text","text_digest","scenario_name","created_at")},
            "consent":c,"can_record":r["dictor_id"]==actor and c["status"]=="active" and c["dictor_id"]==actor,
            "original_count":count}


def queue(conn,actor,org,limit,offset):
    role=auth.membership(conn,actor,org,roles=RECORDERS)
    sql="SELECT id FROM recording_assignments WHERE org_id=?"
    params=[org]
    if role=="dictor":
        sql+=" AND dictor_id=?";params.append(actor)
    rows=conn.execute(sql+" ORDER BY created_at,id LIMIT ? OFFSET ?",(*params,limit,offset)).fetchall()
    return [assignment(conn,actor,r["id"]) for r in rows]


def asset_view(conn,actor,asset_id):
    row=conn.execute("""SELECT a.*,r.assignment_id,r.profile_id,r.consent_version,r.uploader_id,r.media_type
        FROM audio_assets a JOIN recording_originals r ON r.org_id=a.org_id AND r.asset_id=a.id WHERE a.id=?""",
        (asset_id,)).fetchone()
    if row is None:
        raise HTTPException(404,"not_found")
    a=assignment(conn,actor,row["assignment_id"])
    if (a["org_id"]!=row["org_id"] or a["voice_profile_id"]!=row["profile_id"] or
            row["voice_profile_id"]!=row["profile_id"] or a["text_digest"]!=row["text_digest"] or
            a["dictor_id"]!=row["uploader_id"] or row["storage_key"]!=f'{row["org_id"]}/{asset_id}' or
            row["original_size"] is None or not 1<=row["original_size"]<=MAX_BYTES or
            not row["original_sha256"] or len(row["original_sha256"])!=64):
        raise RuntimeError("original integrity failed")
    return {k:row[k] for k in ("id","org_id","assignment_id","voice_profile_id","consent_version","uploader_id",
            "media_type","original_sha256","original_size","duration_ms","qc_state","created_at","text_digest")}


class OriginalStore:
    """Dedicated sibling directory, no user supplied filenames; private local host."""
    def __init__(self,db):
        self.db=db
        self.root=checked_path(str(db.path)+".audio")
        self.check_root()

    def check_root(self):
        root=checked_path(self.root)
        for protected in self.db.protected:
            p=checked_path(protected)
            if p==root or p.is_relative_to(root) or root.is_relative_to(p):
                raise PermissionError("audio storage overlaps protected state")
        return root

    def path(self,aid,*,create=False):
        root=self.check_root()
        # UUID-only flat files. No directory tree controlled by clients.
        return private_parent(root/(aid+".original"),create=create)

    def usage(self):
        if not self.root.exists():
            return 0,0
        self.path("quota")
        size=count=0
        for p in self.root.iterdir():
            count+=1
            if count>MAX_FILES:
                raise HTTPException(429,"audio_quota")
            with os.fdopen(private_fd(checked_path(p),os.O_RDONLY),"rb") as f:
                size+=os.fstat(f.fileno()).st_size
            if size>MAX_STORE_BYTES:
                raise HTTPException(429,"audio_quota")
        return count,size

    def write(self,aid,data):
        n,size=self.usage()
        if n>=MAX_FILES or size+len(data)>MAX_STORE_BYTES:
            raise HTTPException(429,"audio_quota")
        p=self.path(aid,create=True)
        # Exclusive, fsync before DB commit. If process dies before commit,
        # orphan is never served; quota counts it. F08 recovery is separate.
        with os.fdopen(private_fd(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL),"wb") as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        if os.name=="posix":
            fd=os.open(p.parent,os.O_RDONLY|getattr(os,"O_DIRECTORY",0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            # Persist the new directory entry as well as the file entry.
            parent=os.open(p.parent.parent,os.O_RDONLY|getattr(os,"O_DIRECTORY",0))
            try:
                os.fsync(parent)
            finally:
                os.close(parent)

    def read(self,asset):
        try:
            p=self.path(asset["id"])
            with os.fdopen(private_fd(p,os.O_RDONLY),"rb") as f:
                data=f.read(MAX_BYTES+1)
        except (OSError,ValueError) as exc:
            raise RuntimeError("original unavailable") from exc
        if len(data)!=asset["original_size"] or sha256(data).hexdigest()!=asset["original_sha256"]:
            raise RuntimeError("original bytes integrity failed")
        return data


def upload(conn,actor,aid,key,data,files,rid):
    a=assignment(conn,actor,aid,write=True)
    if not a["can_record"]:
        raise HTTPException(403,"consent_required")
    org=a["org_id"]
    digest=sha256(data).hexdigest()
    old=conn.execute("""SELECT asset_id,assignment_id FROM recording_originals WHERE org_id=? AND uploader_id=? AND request_key=?""",
                     (org,actor,key)).fetchone()
    if old:
        asset=asset_view(conn,actor,old["asset_id"])
        if old["assignment_id"]!=aid or asset["original_sha256"]!=digest:
            raise HTTPException(409,"idempotency_conflict")
        files.read(asset)
        return asset
    try:
        media,duration=inspect_audio(data)
    except InvalidAudio:
        raise HTTPException(422,"audio_invalid") from None
    asset_id=str(uuid4())
    files.write(asset_id,data)
    conn.execute("""INSERT INTO audio_assets(org_id,id,voice_profile_id,text_digest,storage_key,
        original_sha256,original_size,duration_ms,qc_state,created_at) VALUES(?,?,?,?,?,?,?,?,'pending',?)""",
        (org,asset_id,a["voice_profile_id"],a["text_digest"],f"{org}/{asset_id}",digest,len(data),duration,int(time.time())))
    conn.execute("INSERT INTO recording_originals VALUES(?,?,?,?,?,?,?,?)",
                 (org,asset_id,aid,a["voice_profile_id"],a["consent"]["version"],actor,key,media))
    auth.audit(conn,rid,"original_upload","success",org_id=org,actor_id=actor,entity_id=asset_id)
    return asset_view(conn,actor,asset_id)
