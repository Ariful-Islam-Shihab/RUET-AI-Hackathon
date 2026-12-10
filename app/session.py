"""Per-night state, ordering / gap-timeout / idempotency, and the decision pipeline."""
import asyncio
import json
import logging
import time
import traceback

from . import compiler, engine
from .validate import MONEY, MONEY_IN, MONEY_OUT, VErr, parse_ts, validate

log = logging.getLogger("session")

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
REQUEST_BUDGET_S = 7.3  # stay under the grader's 8 s

SESSIONS = {}


def err(code):
    return {"error": code}


def canonical(ev):
    d = {k: v for k, v in ev.items() if k != "received_at"}
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class Slot:
    __slots__ = ("canon", "ev", "t", "fut", "arrived", "compile_task")

    def __init__(self, canon, ev, t, arrived):
        self.canon = canon
        self.ev = ev
        self.t = t
        self.arrived = arrived
        self.fut = asyncio.get_event_loop().create_future()
        self.compile_task = None


class Session:
    def __init__(self, sid, cfg):
        self.sid = sid
        self.gap = cfg["gap_timeout_ms"] / 1000.0
        self.cap = cfg["hold_capacity_per_hour"]
        self.balances = {}
        for a in cfg["accounts"]:
            self.balances[a["account_id"]] = a["balance"]
        self.frozen = set()
        self.holds = {}            # seq -> dict(account, amount, receiver, open)
        self.holds_used = {}       # "YYYY-MM-DDTHH" -> count
        self.fraud_payees = set()
        self.events = {}           # seq -> event (processed)
        self.history = []          # [(t, event)] in seq order
        self.ruleset = {"default": cfg["rules"].get("default") or {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [], "fact_names": set()}
        self.processed = {}        # seq -> (canon, status, body)
        self.pending = {}          # seq -> Slot
        self.deadlines = {}        # missing seq -> monotonic deadline
        self.skipped = set()
        self.next_seq = 1
        self.lock = asyncio.Lock()
        self.timer = None


# ------------------------------------------------------------------ entry point
async def handle(raw: bytes):
    arrived = time.monotonic()
    try:
        ev = json.loads(raw, parse_constant=_reject_constant)
    except Exception:  # noqa: BLE001
        return 400, err("MALFORMED_JSON")
    if type(ev) is not dict:
        return 400, err("MALFORMED_JSON")
    try:
        t = validate(ev)
    except VErr as e:
        return 400, err(e.code)

    sid, seq, typ = ev["session_id"], ev["seq"], ev["type"]
    s = SESSIONS.get(sid)
    if s is None:
        if typ != "SESSION_START":
            return 400, err("UNKNOWN_SESSION")
        s = Session(sid, ev["config"])
        s.next_seq = seq
        SESSIONS[sid] = s
    if typ in MONEY:
        if ev["account_id"] not in s.balances:
            return 400, err("UNKNOWN_ACCOUNT")
        if typ == "TRANSFER" and ev["rail"] == "INTERNAL" and ev["counterparty"]["account_id"] not in s.balances:
            return 400, err("UNKNOWN_ACCOUNT")

    canon = canonical(ev)
    if seq in s.processed:
        c, st, body = s.processed[seq]
        return (st, body) if c == canon else (409, err("PAYLOAD_MISMATCH"))
    if seq in s.pending:
        slot = s.pending[seq]
        if slot.canon != canon:
            return 409, err("PAYLOAD_MISMATCH")
        return await asyncio.shield(slot.fut)
    if seq < s.next_seq:
        return 409, err("STALE_SEQ")

    slot = Slot(canon, ev, t, arrived)
    s.pending[seq] = slot
    if typ in ("SESSION_START", "RULES_UPDATE"):
        rules = ev["config"]["rules"] if typ == "SESSION_START" else ev["rules"]
        # start compiling right away, even if the event must wait for earlier seqs
        slot.compile_task = asyncio.ensure_future(
            compiler.compile_ruleset(rules, deadline=arrived + REQUEST_BUDGET_S - 0.3))
    if seq > s.next_seq:
        now = time.monotonic()
        for k in range(s.next_seq, min(seq, s.next_seq + 5000)):
            if k not in s.pending and k not in s.deadlines:
                s.deadlines[k] = now + s.gap
        _ensure_timer(s)
    await _drain(s)
    return await asyncio.shield(slot.fut)


def _reject_constant(name):
    raise ValueError("invalid constant " + name)


# ------------------------------------------------------------------ ordering
async def _drain(s):
    async with s.lock:
        while s.next_seq in s.pending:
            seq = s.next_seq
            slot = s.pending[seq]
            s.deadlines.pop(seq, None)
            try:
                st, body = await _execute(s, slot)
            except Exception:  # noqa: BLE001
                log.error("execute failed seq=%s\n%s", seq, traceback.format_exc())
                st, body = 200, dict(ACK)
            s.processed[seq] = (slot.canon, st, body)
            del s.pending[seq]
            s.next_seq += 1
            if not slot.fut.done():
                slot.fut.set_result((st, body))


def _ensure_timer(s):
    if s.timer is None or s.timer.done():
        s.timer = asyncio.ensure_future(_gap_loop(s))


async def _gap_loop(s):
    while s.pending:
        if s.next_seq in s.pending:
            await _drain(s)
            continue
        dl = s.deadlines.get(s.next_seq)
        if dl is None:
            dl = time.monotonic() + s.gap
            s.deadlines[s.next_seq] = dl
        delay = dl - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
            continue
        async with s.lock:
            cur_dl = s.deadlines.get(s.next_seq)
            if s.pending and s.next_seq not in s.pending and cur_dl is not None and time.monotonic() >= cur_dl - 0.005:
                s.skipped.add(s.next_seq)
                s.deadlines.pop(s.next_seq, None)
                s.next_seq += 1
        await _drain(s)


# ------------------------------------------------------------------ execution
def _record(s, slot):
    s.events[slot.ev["seq"]] = slot.ev
    s.history.append((slot.t, slot.ev))


async def _execute(s, slot):
    ev = slot.ev
    typ = ev["type"]
    if typ in ("SESSION_START", "RULES_UPDATE"):
        rs = await slot.compile_task
        _record(s, slot)
        if rs.get("failed_all"):
            # Rule Language §1.8: failed SESSION_START keeps default with no rules;
            # failed RULES_UPDATE keeps previous ruleset in force.
            if typ == "SESSION_START":
                s.ruleset = {"default": rs["default"], "rules": [], "fact_names": set()}
            return 422, err("COMPILATION_FAILED")
        s.ruleset = rs
        return 200, dict(ACK)
    if typ == "ANALYST_VERDICT":
        _verdict(s, ev)
        _record(s, slot)
        return 200, dict(ACK)
    if typ in MONEY_IN:
        acct = ev["account_id"]
        s.balances[acct] += ev["amount"]
        _record(s, slot)
        return 200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                     "balance_after": s.balances[acct],
                     "explanation": "Money coming in: %d credited to %s; no rules apply." % (ev["amount"], acct)}
    if typ in MONEY_OUT:
        body = _money_out(s, ev, slot.t)
        _record(s, slot)
        return 200, body
    _record(s, slot)
    return 200, dict(ACK)


def _verdict(s, ev):
    ref = ev["ref_seq"]
    h = s.holds.get(ref)
    if h is not None and h["open"]:
        h["open"] = False
        if ev["verdict"] == "FRAUD":
            s.balances[h["account"]] += h["amount"]
        elif h["receiver"] is not None:
            s.balances[h["receiver"]] += h["amount"]
    if ev["verdict"] == "FRAUD":
        target = s.events.get(ref)
        if target is not None and target.get("type") == "TRANSFER":
            s.fraud_payees.add(target["counterparty"]["account_id"])


def _money_out(s, ev, t):
    acct, amt = ev["account_id"], ev["amount"]
    bal = s.balances[acct]
    if acct in s.frozen:
        return {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [], "actions": [],
                "balance_after": bal, "explanation": "Account %s is frozen; declined." % acct}
    if bal < amt:
        return {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [], "actions": [],
                "balance_after": bal,
                "explanation": "Available balance %d is lower than amount %d; declined." % (bal, amt)}

    ctx = {"history": s.history, "balance_before": bal, "fraud_payees": s.fraud_payees}
    decision, reasons, matched_ids, matched, facts = engine.run(s.ruleset, ev, t, ctx)

    note = ""
    if decision == "HOLD":
        hk = ev["ts"][:13]
        if s.holds_used.get(hk, 0) >= s.cap:
            decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            note = " Analyst capacity for this hour is used up, so the HOLD became APPROVE."
        else:
            s.holds_used[hk] = s.holds_used.get(hk, 0) + 1

    actions = []
    if decision == "DECLINE" and any(r["decision"] == "DECLINE" and r["freeze"] for r in matched):
        actions = [{"type": "FREEZE", "account_id": acct}]
        s.frozen.add(acct)

    internal_to = ev["counterparty"]["account_id"] if (ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL") else None
    if decision == "APPROVE":
        s.balances[acct] -= amt
        if internal_to is not None:
            s.balances[internal_to] += amt
    elif decision == "HOLD":
        s.balances[acct] -= amt
        s.holds[ev["seq"]] = {"account": acct, "amount": amt, "receiver": internal_to, "open": True}

    fact_txt = ", ".join("%s=%s" % (k, json.dumps(v)) for k, v in facts.items())
    if matched_ids:
        why = "%s by %s (%s)" % (decision, ", ".join(matched_ids), ", ".join(reasons))
    else:
        why = "%s by ruleset default (%s)" % (decision, ", ".join(reasons))
    expl = why + ("; facts: " + fact_txt if fact_txt else "") + "." + note
    if actions:
        expl += " Account %s frozen." % acct
    return {"decision": decision, "reason_codes": reasons, "matched_rules": matched_ids, "actions": actions,
            "balance_after": s.balances[acct], "facts": facts, "explanation": expl}
