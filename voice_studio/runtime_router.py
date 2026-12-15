"""Pure F09 router. No I/O, providers, actions or telephony."""
from dataclasses import dataclass, replace
from enum import Enum
import math
from uuid import UUID
from .graph import Graph, Ask, Say, End, graph_digest, validate_graph, hash_json, utterance_digest

class Intent(str, Enum):
    INTERESTED="interested"
    PRICE="price"
    BUSY="busy"
    DETAILS="details"
    CONDITIONING="conditioning"
    VENTILATION="ventilation"
    OPT_OUT="opt_out"
    REFUSAL="refusal"
    UNSAFE="unsafe"
    UNKNOWN="unknown"

CRITICAL={Intent.OPT_OUT,Intent.REFUSAL,Intent.UNSAFE}
OUTCOMES={Intent.OPT_OUT:"do_not_contact_requested",Intent.REFUSAL:"declined",Intent.UNSAFE:"unsafe"}
MIN_CONFIDENCE=.70

@dataclass(frozen=True)
class Evidence:
    start:int
    end:int

@dataclass(frozen=True)
class Classification:
    intent:Intent
    confidence:float
    evidence:tuple[Evidence,...]
    facts:tuple=()

@dataclass(frozen=True)
class Asset:
    id:str
    sha256:str
    original_id:str
    original_sha256:str

@dataclass(frozen=True)
class Session:
    session_id:str
    version_digest:str
    manifest_digest:str
    node:str|None=None
    turns:int=0
    visited:tuple=()
    facts:tuple=()
    ended:bool=False

@dataclass(frozen=True)
class Decision:
    state:Session
    next_node:str|None
    utterance_id:str|None
    asset:Asset|None
    reason:str
    outcome:str|None=None
    critical:bool=False
    fact_updates:tuple=()

def uuid_ok(s):
    try:return isinstance(s,str) and str(UUID(s))==s
    except (ValueError,TypeError,AttributeError):return False

def digest_ok(s):
    return isinstance(s,str) and len(s)==64 and all(c in "0123456789abcdef" for c in s)

def stop(s,reason,outcome="technical_failure",critical=False):
    return Decision(replace(s,ended=True),None,None,None,reason,outcome,critical)

def validate_pin(graph,manifest,s):
    if not isinstance(graph,Graph) or validate_graph(graph):
        raise ValueError("invalid graph")
    if graph_digest(graph)!=s.version_digest or manifest.get("graph_digest")!=s.version_digest:
        raise ValueError("graph digest mismatch")
    keys=("version_id","voice_profile_id","graph_digest","entries")
    if hash_json({k:manifest[k] for k in keys})!=s.manifest_digest or manifest.get("digest")!=s.manifest_digest:
        raise ValueError("manifest digest mismatch")
    if manifest.get("ready") is not True or manifest.get("published") is not False or manifest.get("errors")!=[]:
        raise ValueError("manifest not ready")
    if manifest["voice_profile_id"]!=graph.voice_profile_id or not uuid_ok(manifest["version_id"]):
        raise ValueError("manifest identity mismatch")
    expected={u.id:utterance_digest(u) for u in graph.utterances}
    assets={}
    for e in manifest["entries"]:
        uid=e["utterance_id"]
        if uid in assets or uid not in expected or e["text_digest"]!=expected[uid]:
            raise ValueError("utterance mismatch")
        if not all(uuid_ok(e[k]) for k in ("pcm_id","original_id")) or not all(digest_ok(e[k]) for k in ("pcm_sha256","original_sha256")):
            raise ValueError("asset identity invalid")
        assets[uid]=Asset(e["pcm_id"],e["pcm_sha256"],e["original_id"],e["original_sha256"])
    if set(assets)!=set(expected):
        raise ValueError("incomplete manifest")
    for n in graph.nodes:
        if isinstance(n,Ask) and any(r.intent not in {i.value for i in Intent if i not in CRITICAL and i!=Intent.UNKNOWN} for r in n.routes):
            raise ValueError("unsupported route intent")
    return assets

def classify_valid(c,transcript):
    return (isinstance(c,Classification) and isinstance(c.intent,Intent)
            and type(c.confidence) in (float,int) and math.isfinite(c.confidence)
            and MIN_CONFIDENCE<=c.confidence<=1
            and isinstance(c.evidence,tuple) and 0<len(c.evidence)<=16
            and all(isinstance(e,Evidence) and type(e.start) is int and type(e.end) is int
                    and 0<=e.start<e.end<=len(transcript) and transcript[e.start:e.end].strip() for e in c.evidence))

def route(graph,manifest,s,classification=None,*,transcript="",final=True):
    """One pure transition. Caller owns delivery and deduplication."""
    if s.ended:return stop(s,"already_ended","needs_review")
    try:
        assets=validate_pin(graph,manifest,s)
        nodes={n.id:n for n in graph.nodes}
        visits=dict(s.visited)
        if (not uuid_ok(s.session_id) or type(s.turns) is not int or not 0<=s.turns<=graph.limits.max_turns
            or len(visits)!=len(s.visited) or any(k not in nodes or type(v) is not int or not 1<=v<=graph.limits.max_node_visits for k,v in visits.items())
            or (s.node is not None and (s.node not in nodes or s.node not in visits))
            or len(s.facts)>16 or len(transcript)>4000):
            return stop(s,"invalid_state")
    except (ValueError,TypeError,KeyError,AttributeError):
        return stop(s,"invalid_pin")
    if not final:return Decision(s,s.node,None,None,"partial_ignored")
    c=classification
    valid=classify_valid(c,transcript)
    critical=isinstance(c,Classification) and isinstance(c.intent,Intent) and c.intent in CRITICAL
    if critical:
        # Critical signals never permit a normal sales transition, even at low confidence.
        target=getattr(graph.global_routes,c.intent.value)
        outcome=OUTCOMES[c.intent]
        if not valid:return stop(s,"uncertain_critical","needs_review",True)
    elif s.turns>=graph.limits.max_turns:
        return stop(s,"turn_limit","needs_review")
    elif s.node is None:
        target=graph.entry;outcome=None
    else:
        n=nodes[s.node];outcome=None
        if isinstance(n,End):return stop(s,"already_ended",n.outcome)
        if isinstance(n,Say):target=n.next
        else:target=next((r.target for r in n.routes if valid and r.intent==c.intent.value),n.fallback)
    if visits.get(target,0)>=graph.limits.max_node_visits:
        return stop(s,"visit_limit",outcome or "needs_review",critical)
    n=nodes[target]
    visits[target]=visits.get(target,0)+1
    updated=replace(s,node=target,turns=min(s.turns+1,graph.limits.max_turns),visited=tuple(sorted(visits.items())),ended=isinstance(n,End))
    return Decision(updated,target,n.utterance_id,assets.get(n.utterance_id),
                    "critical" if critical else "fallback" if s.node and isinstance(nodes[s.node],Ask) and not any(valid and r.intent==c.intent.value for r in nodes[s.node].routes) else "route",
                    n.outcome if isinstance(n,End) else None,critical)
