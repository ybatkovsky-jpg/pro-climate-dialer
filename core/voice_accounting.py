"""Versioned tariff and independently reconciled usage ledger (integer micro-RUB)."""
import json
import time
from dataclasses import asdict
from uuid import UUID
from .voice_cost import Rate, Tariff, Usage, MAX_COUNT, MAX_MICRORUB

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS voice_tariff (
        revision TEXT PRIMARY KEY, effective_from INTEGER NOT NULL,
        effective_until INTEGER NOT NULL CHECK(effective_until>effective_from),
        rates TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS voice_cost_session (
        session_id TEXT PRIMARY KEY REFERENCES voice_budget_call(session_id),
        tariff_revision TEXT NOT NULL REFERENCES voice_tariff(revision),
        admitted_at INTEGER NOT NULL, terminal INTEGER NOT NULL DEFAULT 0,
        duration_ms INTEGER, observed_json TEXT,
        estimate_micro INTEGER, confirmed_micro INTEGER,
        evidence_json TEXT, status TEXT NOT NULL DEFAULT 'unconfirmed',
        reason TEXT NOT NULL DEFAULT 'missing_cdr_or_charges')""",
)


def initialize(db):
    for sql in SCHEMA:
        db.execute(sql)


def register(db, revision, start, end, rates):
    if type(start) is not int or type(end) is not int or not 0<=start<end:
        raise ValueError("invalid UTC tariff interval")
    tariff=Tariff(revision,rates)
    encoded=json.dumps({k:asdict(v) for k,v in tariff.rates.items()},sort_keys=True)
    old=db.execute("SELECT effective_from,effective_until,rates FROM voice_tariff WHERE revision=?",(revision,)).fetchone()
    if old:
        if tuple(old)!=(start,end,encoded):
            raise ValueError("immutable tariff revision")
        return
    if db.execute("SELECT 1 FROM voice_tariff WHERE effective_from<? AND effective_until>?",(end,start)).fetchone():
        raise ValueError("overlapping tariff interval")
    db.execute("INSERT INTO voice_tariff VALUES(?,?,?,?)",(revision,start,end,encoded))


def active(db, at):
    rows=db.execute("SELECT revision,rates FROM voice_tariff WHERE effective_from<=? AND effective_until>?",(at,at)).fetchall()
    if len(rows)!=1:
        raise ValueError("no uniquely effective tariff")
    return Tariff(rows[0][0],{k:Rate(**v) for k,v in json.loads(rows[0][1]).items()})


def admit(db, uid, revision, at):
    tariff=active(db,at)
    if tariff.revision!=revision:
        raise ValueError("tariff revision not effective at admission")
    db.execute("INSERT INTO voice_cost_session(session_id,tariff_revision,admitted_at) VALUES(?,?,?)",
               (uid,revision,at))


def terminal(db, uid):
    db.execute("UPDATE voice_cost_session SET terminal=1 WHERE session_id=?",(uid,))


def observe(db, uid, duration_ms, provider_usage):
    if duration_ms is not None and (type(duration_ms) is not int or not 0<=duration_ms<=MAX_COUNT):
        raise ValueError("invalid duration")
    encoded=json.dumps(provider_usage,sort_keys=True,allow_nan=False)
    if len(encoded)>1024*1024:
        raise ValueError("usage snapshot too large")
    db.execute("""UPDATE voice_cost_session SET duration_ms=?,observed_json=?
        WHERE session_id=? AND confirmed_micro IS NULL""",(duration_ms,encoded,uid))


def reconcile(db, uid, duration_ms, meters, evidence):
    """Operator-imported terminal CDR and per-meter charge evidence, no invented zero."""
    uid=str(UUID(uid))
    row=db.execute("""SELECT tariff_revision,admitted_at,terminal,confirmed_micro,evidence_json
                      FROM voice_cost_session WHERE session_id=?""",(uid,)).fetchone()
    if row is None or not row[2]:
        raise ValueError("versioned terminal session required")
    if duration_ms is not None and (type(duration_ms) is not int or not 0<=duration_ms<=MAX_COUNT):
        raise ValueError("invalid CDR duration")
    tariff=active(db,row[1])
    if tariff.revision!=row[0]:
        raise ValueError("historical tariff mismatch")
    if not isinstance(meters,list) or not isinstance(evidence,str) or not evidence.strip() or len(evidence)>500:
        raise ValueError("explicit reconciliation evidence required")
    usage=[]
    charges={}
    for m in meters:
        if not isinstance(m,dict) or set(m)!={"meter","unit","count","charged_micro","source_id"}:
            raise ValueError("invalid meter evidence")
        if m["meter"] in charges:
            raise ValueError("duplicate meter")
        charge=m["charged_micro"]
        if charge is not None and (type(charge) is not int or not 0<=charge<=MAX_MICRORUB):
            raise ValueError("invalid charge")
        if charge is not None and (not isinstance(m["source_id"],str) or not m["source_id"].strip()):
            raise ValueError("charge source required")
        if m["count"] is not None and (type(m["count"]) is not int or not 0<=m["count"]<=MAX_COUNT):
            raise ValueError("invalid usage count")
        usage.append(Usage(m["meter"],m["unit"],m["count"]))
        charges[m["meter"]]=charge
    for item in usage:
        if item.meter=="telephony" and item.unit=="ms" and duration_ms is not None and item.count!=duration_ms:
            raise ValueError("CDR duration mismatch")
    estimate=tariff.estimate(usage)
    complete=duration_ms is not None and estimate["total_microrub"] is not None and all(
        charges.get(k) is not None for k in tariff.rates)
    final=sum(charges.values()) if complete else None
    if final is not None and final>MAX_MICRORUB:
        raise ValueError("charge exceeds accounting limit")
    encoded=json.dumps({"duration_ms":duration_ms,"meters":sorted(meters,key=lambda m:m["meter"]),
                        "evidence":evidence},sort_keys=True,allow_nan=False)
    if row[3] is not None:
        if row[4]!=encoded:
            raise ValueError("conflicting confirmed evidence")
        return status(db,uid)
    reason="missing_cdr_or_charges"
    if complete:
        hold=db.execute("SELECT period,reserved_micro,settled_micro FROM voice_budget_call WHERE session_id=?",(uid,)).fetchone()
        if hold is None or hold[2] is not None:
            raise ValueError("inconsistent budget settlement")
        limit=db.execute("SELECT limit_micro FROM voice_budget_period WHERE period=?",(hold[0],)).fetchone()[0]
        spent=sum(r[0] for r in db.execute("SELECT coalesce(settled_micro,reserved_micro) FROM voice_budget_call WHERE period=? AND session_id<>?",(hold[0],uid)))
        reason="budget_overrun" if spent+final>limit else "reserve_overrun" if final>hold[1] else "reconciled"
        db.execute("UPDATE voice_budget_call SET settled_micro=? WHERE session_id=?",(final,uid))
    db.execute("""UPDATE voice_cost_session SET duration_ms=?,estimate_micro=?,confirmed_micro=?,
        evidence_json=?,status=?,reason=? WHERE session_id=?""",
        (duration_ms,estimate["total_microrub"],final,encoded,"confirmed" if complete else "unconfirmed",reason,uid))
    return status(db,uid)


def status(db, uid):
    cur=db.execute("SELECT * FROM voice_cost_session WHERE session_id=?",(uid,))
    row=cur.fetchone()
    return dict(zip((x[0] for x in cur.description),row)) if row else None
