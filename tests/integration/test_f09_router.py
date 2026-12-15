"""Pure router regression tests; no media or external providers."""
from dataclasses import replace
from uuid import uuid4
import pytest
from voice_studio.graph import Graph,graph_digest,hash_json,utterance_digest
from voice_studio.runtime_router import Session,Classification,Intent,Evidence,FactClaim,route

@pytest.fixture
def pinned():
    ids=["hello","question","done","review","stop","opt","unsafe"]
    g=Graph.model_validate({"scenario_id":str(uuid4()),"revision":1,"entry":"hello","voice_profile_id":str(uuid4()),
        "limits":{"max_turns":8,"max_duration_s":60,"max_node_visits":2},
        "utterances":[{"id":x,"text":x} for x in ids],
        "nodes":[{"id":"hello","type":"say","utterance_id":"hello","next":"question"},
        {"id":"question","type":"ask","utterance_id":"question","routes":[{"intent":"interested","target":"done"},{"intent":"busy","target":"question"}],"fallback":"review"},
        *[{"id":x,"type":"end","utterance_id":x,"outcome":o} for x,o in [("done","completed"),("review","needs_review"),("stop","declined"),("opt","do_not_contact_requested"),("unsafe","unsafe")]]],
        "global_routes":{"opt_out":"opt","refusal":"stop","unsafe":"unsafe"}})
    m={"version_id":str(uuid4()),"voice_profile_id":g.voice_profile_id,"graph_digest":graph_digest(g),
       "entries":[{"utterance_id":u.id,"text_digest":utterance_digest(u),"original_id":str(uuid4()),"pcm_id":str(uuid4()),"original_sha256":"a"*64,"pcm_sha256":"b"*64} for u in g.utterances]}
    m.update(digest=hash_json(m),ready=True,published=False,errors=[])
    s=Session(str(uuid4()),graph_digest(g),m["digest"])
    return g,m,s

def at_question(p):
    g,m,s=p
    first=route(g,m,s)
    assert first.next_node=="hello" and first.asset
    second=route(g,m,first.state)
    assert second.next_node=="question"
    return g,m,second.state

def classify(intent,confidence=.9):
    return Classification(intent,confidence,(Evidence(0,3),))

def test_determinism(pinned):
    g,m,s=at_question(pinned)
    a=route(g,m,s,classify(Intent.INTERESTED),transcript="yes")
    assert a==route(g,m,s,classify(Intent.INTERESTED),transcript="yes")
    assert a.next_node=="done" and a.outcome=="completed" and a.state.ended
    assert a.asset.id==next(e["pcm_id"] for e in m["entries"] if e["utterance_id"]=="done")
    assert s.node=="question" and not s.ended

@pytest.mark.parametrize("c",[None,Classification(Intent.INTERESTED,.69,(Evidence(0,3),)),Classification(Intent.UNKNOWN,.99,(Evidence(0,3),)),Classification("invented",.99,(Evidence(0,3),)),Classification(Intent.INTERESTED,float("nan"),(Evidence(0,3),)),Classification(Intent.INTERESTED,.99,(Evidence(0,4),))])
def test_fallback(pinned,c):
    g,m,s=at_question(pinned)
    d=route(g,m,s,c,transcript="yes")
    assert d.next_node=="review" and d.reason=="fallback"

@pytest.mark.parametrize("intent,target,outcome",[(Intent.OPT_OUT,"opt","do_not_contact_requested"),(Intent.REFUSAL,"stop","declined"),(Intent.UNSAFE,"unsafe","unsafe")])
def test_critical_precedence(pinned,intent,target,outcome):
    g,m,s=at_question(pinned)
    d=route(g,m,replace(s,turns=g.limits.max_turns),classify(intent),transcript="yes")
    assert d.critical and d.next_node==target and d.outcome==outcome
    uncertain=route(g,m,s,classify(intent,.1),transcript="yes")
    assert uncertain.critical and uncertain.state.ended and uncertain.asset is None

def test_limits(pinned):
    g,m,s=at_question(pinned)
    d=route(g,m,s,classify(Intent.BUSY),transcript="yes")
    assert d.next_node=="question"
    d=route(g,m,d.state,classify(Intent.BUSY),transcript="yes")
    assert d.reason=="visit_limit" and d.state.ended
    d=route(g,m,replace(s,turns=8),classify(Intent.INTERESTED),transcript="yes")
    assert d.reason=="turn_limit" and d.state.ended

def test_partial(pinned):
    g,m,s=at_question(pinned)
    d=route(g,m,s,classify(Intent.INTERESTED),transcript="yes",final=False)
    assert d.state==s and d.asset is None

def test_invalid_pins(pinned):
    g,m,s=pinned
    for bad in [replace(s,version_digest="0"*64),replace(s,manifest_digest="0"*64)]:
        assert route(g,m,bad).reason=="invalid_pin"
    for patch in [{"ready":False},{"published":True},{"entries":m["entries"][:-1]}]:
        assert route(g,{**m,**patch},s).state.ended

@pytest.fixture
def fact_session(pinned):
    g,m,s=pinned
    data=g.model_dump()
    next(n for n in data["nodes"] if n["id"]=="question")["captures"]=[
        {"field":"product","type":"text"},{"field":"quantity","type":"number"},{"field":"answer","type":"boolean"}]
    g=Graph.model_validate(data)
    m["graph_digest"]=graph_digest(g)
    m["digest"]=hash_json({k:m[k] for k in ("version_id","voice_profile_id","graph_digest","entries")})
    return at_question((g,m,replace(s,version_digest=m["graph_digest"],manifest_digest=m["digest"])))

def test_fact_types_and_provenance(fact_session):
    from hashlib import sha256
    g,m,s=fact_session
    transcript="yes 12.5 вентиляция"
    c=Classification(Intent.INTERESTED,.9,(Evidence(0,3),),(
        FactClaim("answer",True,Evidence(0,3)),
        FactClaim("quantity",12.5,Evidence(4,8)),
        FactClaim("product","вентиляция",Evidence(9,len(transcript)))))
    d=route(g,m,s,c,transcript=transcript)
    assert d.next_node=="done"
    assert not s.facts
    assert {f.field:f.value for f in d.state.facts}=={"answer":True,"quantity":12.5,"product":"вентиляция"}
    assert d.fact_updates==d.state.facts
    for f in d.fact_updates:
        assert f.node_id=="question" and f.turn==s.turns+1
        assert f.transcript_sha256==sha256(transcript.encode()).hexdigest()
        assert f.quote==transcript[f.evidence.start:f.evidence.end]

@pytest.mark.parametrize("claims",[
    (FactClaim("invented","yes",Evidence(0,3)),),
    (FactClaim("answer",1,Evidence(0,3)),),
    (FactClaim("answer",False,Evidence(0,3)),),
    (FactClaim("quantity",12,Evidence(0,3)),),
    (FactClaim("product","invented",Evidence(0,3)),),
    (FactClaim("product","yes",Evidence(0,4)),),
    (FactClaim("product","yes",Evidence(0,3)),)*2,
    (FactClaim("product","yes",Evidence(0,3)),)*17,
    (FactClaim("product","yes",Evidence(0,3)),FactClaim("answer",False,Evidence(0,3))),
])
def test_invalid_facts_atomic_fallback(fact_session,claims):
    g,m,s=fact_session
    d=route(g,m,s,Classification(Intent.INTERESTED,.9,(Evidence(0,3),),claims),transcript="yes")
    assert d.next_node=="review" and d.reason=="invalid_facts"
    assert d.state.facts==s.facts and not d.fact_updates

def test_fact_update_and_untrusted_state(fact_session):
    g,m,s=fact_session
    c=Classification(Intent.BUSY,.9,(Evidence(0,3),),(FactClaim("product","yes",Evidence(0,3)),))
    a=route(g,m,s,c,transcript="yes")
    assert a.next_node=="question" and len(a.state.facts)==1
    d=route(g,m,a.state,Classification(Intent.INTERESTED,.9,(Evidence(0,3),),(FactClaim("product","new",Evidence(0,3)),)),transcript="new")
    assert d.state.facts[0].value=="new" and a.state.facts[0].value=="yes"
    forged=replace(a.state,facts=(replace(a.state.facts[0],value="forged"),))
    assert route(g,m,forged).reason=="invalid_state"

def test_no_facts_from_critical_or_partial(fact_session):
    g,m,s=fact_session
    claim=(FactClaim("answer",True,Evidence(0,3)),)
    for intent,confidence,final in [(Intent.OPT_OUT,.9,True),(Intent.INTERESTED,.2,True),(Intent.INTERESTED,.9,False)]:
        d=route(g,m,s,Classification(intent,confidence,(Evidence(0,3),),claim),transcript="yes",final=final)
        assert not d.fact_updates and not d.state.facts
