"""Provenance-first knowledge; source references are inert data, never fetched."""
from datetime import date
import time
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field, field_validator, model_validator

from . import auth
from .graph import Strict, UUIDText, Digest, canonical_uuid, normalized_text, canonical_json, hash_json

EDIT = {"owner", "admin", "manager"}
APPROVE = {"owner", "admin"}
Corpus = Literal["sales", "company"]
Kind = Literal["research", "expert", "hypothesis", "fact"]
Category = Literal["methodology","product","price_terms","geography","warranty","lead_time","restriction","faq","responsibility"]
Evidence = Literal["unverified","hypothesis","expert_opinion","observational","controlled","internal_document"]
MAX_PINS = 8
MAX_CONTEXT = 48 * 1024


class Source(Strict):
    title: str = Field(default="", max_length=300)
    url: str = Field(default="", max_length=1000)
    year: int | None = Field(default=None, ge=1900, le=2100)

    @field_validator("title", "url")
    @classmethod
    def clean(cls, v):
        return normalized_text(v.strip()) if v.strip() else ""

    @field_validator("url")
    @classmethod
    def url_format(cls, v):
        if not v:
            return v
        u = urlsplit(v)
        if u.scheme not in {"https","http"} or not u.hostname or u.username or u.password or any(c.isspace() for c in v):
            raise ValueError("invalid source reference")
        return v


class Card(Strict):
    corpus: Corpus
    kind: Kind
    category: Category
    title: str = Field(max_length=200)
    statement: str = Field(default="", max_length=2000)
    source: Source = Field(default_factory=Source)
    method: str = Field(default="", max_length=500)
    audience: str = Field(default="", max_length=500)
    evidence: Evidence = "unverified"
    applicability: str = Field(default="", max_length=500)
    limitations: str = Field(default="", max_length=500)
    checked_on: str = Field(default="", max_length=10)
    owner_id: UUIDText
    own_result: str = Field(default="", max_length=500)

    @field_validator("title","statement","method","audience","applicability","limitations","own_result")
    @classmethod
    def clean(cls, v):
        v = " ".join(v.split())
        return normalized_text(v) if v else ""

    @field_validator("owner_id")
    @classmethod
    def owner(cls, v):
        return canonical_uuid(v)

    @field_validator("checked_on")
    @classmethod
    def check_date(cls, v):
        if v:
            d = date.fromisoformat(v)
            if d.isoformat() != v or d > date.today():
                raise ValueError("invalid verification date")
        return v

    @model_validator(mode="after")
    def corpus_kind(self):
        if not self.title:
            raise ValueError("title required")
        if self.corpus == "company":
            if self.kind != "fact" or self.category == "methodology":
                raise ValueError("company facts only")
        elif self.kind == "fact" or self.category != "methodology":
            raise ValueError("sales methodologies only")
        return self


class Pin(Strict):
    version_id: UUIDText
    digest: Digest

    @field_validator("version_id")
    @classmethod
    def version(cls, v):
        return canonical_uuid(v)


def validate_card(card):
    issues = [name for name in ("statement","method","audience","applicability","limitations","checked_on")
              if not getattr(card,name)]
    if not card.source.title or card.source.year is None:
        issues.append("source")
    if card.source.year is not None and card.source.year > date.today().year:
        issues.append("source_year")
    evidence = {"fact":{"internal_document"}, "research":{"observational","controlled"},
                "expert":{"expert_opinion"}, "hypothesis":{"hypothesis"}}
    if card.evidence not in evidence[card.kind]:
        issues.append("evidence")
    return issues


def _digest(item, revision, card):
    return hash_json({"schema_version":1,"item_id":item,"revision":revision,"card":card.model_dump(mode="json")})


def _card(row, *, revision_key):
    card = Card.model_validate_json(row["card_json"])
    if _digest(row["item_id"], row[revision_key], card) != row["digest"]:
        raise RuntimeError("knowledge integrity failed")
    return card


def scoped(conn, actor, item, roles=EDIT):
    row = conn.execute("SELECT * FROM knowledge_items WHERE id=?", (item,)).fetchone()
    if row is None:
        raise HTTPException(404,"not_found")
    auth.membership(conn,actor,row["org_id"],roles=roles)
    return dict(row)


def _owner(conn, org, card):
    auth.membership(conn,card.owner_id,org,roles=EDIT)


def _draft(conn,item):
    row=conn.execute("SELECT * FROM knowledge_drafts WHERE org_id=? AND item_id=?",
                     (item["org_id"],item["id"])).fetchone()
    if row is None:
        raise RuntimeError("missing knowledge draft")
    card=_card(row,revision_key="revision")
    if card.corpus!=item["corpus"] or card.kind!=item["kind"]:
        raise RuntimeError("knowledge identity mismatch")
    return row,card


def _version(conn,row):
    card=_card(row,revision_key="draft_revision")
    identity=conn.execute("SELECT corpus,kind FROM knowledge_items WHERE org_id=? AND id=?",
                          (row["org_id"],row["item_id"])).fetchone()
    if identity is None or card.corpus!=identity["corpus"] or card.kind!=identity["kind"] or validate_card(card):
        raise RuntimeError("invalid submitted knowledge")
    approval=conn.execute("SELECT * FROM knowledge_approvals WHERE org_id=? AND version_id=?",
                          (row["org_id"],row["id"])).fetchone()
    if approval is not None and approval["digest"]!=row["digest"]:
        raise RuntimeError("knowledge approval integrity failed")
    return {**{k:row[k] for k in ("id","org_id","item_id","version","draft_revision","digest","submitted_by","submitted_at")},
            "card":card.model_dump(mode="json"),"status":"approved" if approval else "submitted",
            "approval":dict(approval) if approval else None}


def detail(conn,item):
    row,card=_draft(conn,item)
    version=conn.execute("SELECT * FROM knowledge_versions WHERE org_id=? AND item_id=? AND draft_revision=?",
                         (item["org_id"],item["id"],row["revision"])).fetchone()
    current=_version(conn,version) if version else None
    if current and current["digest"]!=row["digest"]:
        raise RuntimeError("knowledge draft snapshot mismatch")
    return {"id":item["id"],"org_id":item["org_id"],"revision":row["revision"],"digest":row["digest"],
            "card":card.model_dump(mode="json"),"status":current["status"] if current else "draft",
            "current_version":current}


def create(conn,actor,org,card,rid):
    auth.membership(conn,actor,org,roles=EDIT)
    _owner(conn,org,card)
    item=str(uuid4())
    conn.execute("INSERT INTO knowledge_items VALUES(?,?,?,?,?,?)",
                 (org,item,card.corpus,card.kind,actor,int(time.time())))
    conn.execute("INSERT INTO knowledge_drafts VALUES(?,?,?,?,?)",
                 (org,item,1,canonical_json(card.model_dump(mode="json")),_digest(item,1,card)))
    auth.audit(conn,rid,"knowledge_create","success",org_id=org,actor_id=actor,entity_id=item)
    return detail(conn,scoped(conn,actor,item))


def patch(conn,actor,item_id,revision,card,rid):
    item=scoped(conn,actor,item_id)
    row,old=_draft(conn,item)
    if row["revision"]!=revision:
        raise HTTPException(409,"revision_conflict")
    if card.corpus!=old.corpus or card.kind!=old.kind or revision>=2**31-1:
        raise HTTPException(422,"invalid_request")
    _owner(conn,item["org_id"],card)
    if conn.execute("""UPDATE knowledge_drafts SET revision=?,card_json=?,digest=?
        WHERE org_id=? AND item_id=? AND revision=?""",
        (revision+1,canonical_json(card.model_dump(mode="json")),_digest(item_id,revision+1,card),
         item["org_id"],item_id,revision)).rowcount!=1:
        raise HTTPException(409,"revision_conflict")
    auth.audit(conn,rid,"knowledge_edit","success",org_id=item["org_id"],actor_id=actor,entity_id=item_id)
    return detail(conn,item)


def submit(conn,actor,item_id,revision,digest,rid):
    item=scoped(conn,actor,item_id)
    row,card=_draft(conn,item)
    if row["revision"]!=revision:
        raise HTTPException(409,"revision_conflict")
    if row["digest"]!=digest:
        raise HTTPException(409,"digest_conflict")
    if validate_card(card):
        raise HTTPException(422,"knowledge_invalid")
    _owner(conn,item["org_id"],card)
    existing=conn.execute("SELECT * FROM knowledge_versions WHERE org_id=? AND item_id=? AND draft_revision=?",
                          (item["org_id"],item_id,revision)).fetchone()
    if existing is not None:
        return _version(conn,existing)
    number=conn.execute("SELECT COALESCE(MAX(version),0)+1 FROM knowledge_versions WHERE org_id=? AND item_id=?",
                        (item["org_id"],item_id)).fetchone()[0]
    vid=str(uuid4())
    conn.execute("INSERT INTO knowledge_versions VALUES(?,?,?,?,?,?,?,?,?)",
                 (item["org_id"],vid,item_id,number,revision,row["card_json"],digest,actor,int(time.time())))
    auth.audit(conn,rid,"knowledge_submit","success",org_id=item["org_id"],actor_id=actor,entity_id=vid)
    return version(conn,actor,vid)


def version(conn,actor,vid,roles=EDIT):
    row=conn.execute("SELECT * FROM knowledge_versions WHERE id=?",(vid,)).fetchone()
    if row is None:
        raise HTTPException(404,"not_found")
    auth.membership(conn,actor,row["org_id"],roles=roles)
    return _version(conn,row)


def approve(conn,actor,vid,digest,rid):
    v=version(conn,actor,vid,APPROVE)
    if v["digest"]!=digest:
        raise HTTPException(409,"digest_conflict")
    if v["status"]=="approved":
        return v
    item=scoped(conn,actor,v["item_id"],APPROVE)
    row,card=_draft(conn,item)
    if row["revision"]!=v["draft_revision"] or row["digest"]!=digest:
        raise HTTPException(409,"revision_conflict")
    _owner(conn,item["org_id"],card)
    conn.execute("INSERT INTO knowledge_approvals VALUES(?,?,?,?,?,?)",
                 (item["org_id"],vid,digest,actor,int(time.time()),rid))
    auth.audit(conn,rid,"knowledge_approve","success",org_id=item["org_id"],actor_id=actor,entity_id=vid)
    return version(conn,actor,vid)


def list_items(conn,actor,org,corpus,kind,status,limit,offset):
    auth.membership(conn,actor,org,roles=EDIT)
    query="""SELECT i.* FROM knowledge_items i JOIN knowledge_drafts d ON d.org_id=i.org_id AND d.item_id=i.id
        LEFT JOIN knowledge_versions v ON v.org_id=i.org_id AND v.item_id=i.id AND v.draft_revision=d.revision
        LEFT JOIN knowledge_approvals a ON a.org_id=v.org_id AND a.version_id=v.id WHERE i.org_id=?"""
    args=[org]
    for field,value in (("corpus",corpus),("kind",kind)):
        if value is not None:
            query+=" AND i."+field+"=?"
            args.append(value)
    if status:
        query+=" AND CASE WHEN a.version_id IS NOT NULL THEN 'approved' WHEN v.id IS NOT NULL THEN 'submitted' ELSE 'draft' END=?"
        args.append(status)
    rows=conn.execute(query+" ORDER BY i.created_at DESC,i.id LIMIT ? OFFSET ?",(*args,limit,offset)).fetchall()
    return [detail(conn,dict(r)) for r in rows]


def approved_versions(conn,actor,org,limit,offset):
    auth.membership(conn,actor,org,roles=EDIT)
    rows=conn.execute("""SELECT v.* FROM knowledge_versions v JOIN knowledge_approvals a
        ON a.org_id=v.org_id AND a.version_id=v.id WHERE v.org_id=? AND NOT EXISTS
        (SELECT 1 FROM knowledge_versions newer JOIN knowledge_approvals ap
        ON ap.org_id=newer.org_id AND ap.version_id=newer.id WHERE newer.org_id=v.org_id
        AND newer.item_id=v.item_id AND newer.version>v.version)
        ORDER BY a.approved_at DESC,v.id LIMIT ? OFFSET ?""",(org,limit,offset)).fetchall()
    return [_version(conn,r) for r in rows]


def resolve_pins(conn,actor,org,pins):
    if len({p.version_id for p in pins})!=len(pins):
        raise HTTPException(422,"knowledge_invalid")
    results=[]
    for p in sorted(pins,key=lambda x:x.version_id):
        v=version(conn,actor,p.version_id)
        if v["org_id"]!=org:
            raise HTTPException(404,"not_found")
        if v["status"]!="approved":
            raise HTTPException(422,"knowledge_not_approved")
        if v["digest"]!=p.digest:
            raise HTTPException(409,"digest_conflict")
        newer=conn.execute("""SELECT 1 FROM knowledge_versions n JOIN knowledge_approvals a
            ON a.org_id=n.org_id AND a.version_id=n.id WHERE n.org_id=? AND n.item_id=? AND n.version>?""",
            (org,v["item_id"],v["version"])).fetchone()
        if newer:
            raise HTTPException(409,"knowledge_superseded")
        results.append(v)
    if len(canonical_json(results).encode("utf-8"))>MAX_CONTEXT:
        raise HTTPException(422,"knowledge_invalid")
    return results


def job_knowledge(conn,row):
    pins=conn.execute("""SELECT v.*,p.digest AS pinned_digest FROM generation_knowledge p
        JOIN knowledge_versions v ON v.org_id=p.org_id AND v.id=p.version_id
        WHERE p.job_id=? AND p.org_id=? ORDER BY v.id""",(row["id"],row["org_id"])).fetchall()
    results=[]
    for p in pins:
        v=_version(conn,p)
        if v["status"]!="approved" or v["digest"]!=p["pinned_digest"]:
            raise RuntimeError("knowledge pin integrity failed")
        results.append(v)
    expected=hash_json([{"version_id":v["id"],"digest":v["digest"]} for v in results])
    if row["knowledge_digest"] != expected and not (row["knowledge_digest"]=="legacy" and not results):
        raise RuntimeError("knowledge manifest integrity failed")
    return results


def provider_context(versions):
    return [{"version_id":v["id"],"version":v["version"],"digest":v["digest"],
             **{k:value for k,value in v["card"].items() if k!="owner_id"}}
            for v in versions]
