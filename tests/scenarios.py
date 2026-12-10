"""Edge-case scenarios: python -m tests.scenarios"""
import asyncio
import json
import time
import uuid

import httpx

from app import compiler
from app.engine import leaf
from app.main import app

FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  -> " + str(info)))
    if not cond:
        FAILS.append(name)


CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
        "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Rajshahi"}
CUST2 = dict(CUST, id="C-2")


def ts(m, s=0):
    h = 22 + (30 + m) // 60
    return "2026-12-10T%02d:%02d:%02d+06:00" % (h, (30 + m) % 60, s)


def start(sid, rules, cap=5):
    return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
            "config": {"night_start": ts(0), "night_end": "2026-12-11T04:00:00+06:00",
                       "hold_capacity_per_hour": cap, "gap_timeout_ms": 1500,
                       "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                                    {"account_id": "A-2", "customer_id": "C-2", "balance": 500}],
                       "rules": {"version": "T", "default": {"decision": "APPROVE", "reason": "NONE"},
                                 "rules": rules}}}


def tr(sid, seq, m, amt, cp="X-9", rail="NPSB", first_seen=None, acct="A-1", cust=CUST, **kw):
    e = {"session_id": sid, "seq": seq, "type": "TRANSFER", "ts": ts(m), "received_at": ts(m),
         "customer": cust, "account_id": acct, "amount": amt, "rail": rail, "device_id": "D-1", "geo": "Dhaka",
         "counterparty": {"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen}}
    e.update(kw)
    return e


def simple(sid, seq, m, typ, **kw):
    e = {"session_id": sid, "seq": seq, "type": typ, "ts": ts(m), "received_at": ts(m)}
    e.update(kw)
    return e


def inject(text, body):
    compiler._CACHE[text] = body


async def post(c, ev):
    r = await c.post("/decide", content=json.dumps(ev).encode() if not isinstance(ev, bytes) else ev)
    return r.status_code, r.json()


async def main():
    # operator semantics
    check("bool is not number", leaf(True, "eq", 1) is False)
    check("neq missing false", leaf(None, "neq", "x") is False)
    check("not_in missing false", leaf(None, "not_in", []) is False)
    check("not_in present empty true", leaf("a", "not_in", []) is True)
    check("in type strict", leaf(1, "in", ["1", True]) is False)
    check("contains_any nfc/lower", leaf("Invest BONUS", "contains_any", ["bonus"]) is True)
    check("contains_any empty elem", leaf("x", "contains_any", [""]) is True)
    check("gte bigint", leaf(2 ** 40, "gte", 2 ** 33) is True)
    check("gt bool fact false", leaf(True, "gt", 0) is False)
    check("outcome parse", compiler.parse_outcome(
        "If X, hold it for the analysts as mule activity, and keep checking the rest.")
        == {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False, "stop": False})

    # rules injected into compile cache (no LLM needed)
    inject("HOLD big", {"when": {"fact": "event.amount", "op": "gte", "value": 1000}, "decision": "HOLD",
                        "reason": "MULE_ACTIVITY", "freeze": False, "stop": False})
    inject("DECLINE frz", {"when": {"fact": "event.amount", "op": "eq", "value": 777}, "decision": "DECLINE",
                           "reason": "ACCOUNT_TAKEOVER", "freeze": True, "stop": True})
    inject("feat", {"when": {"all": [{"fact": "f.card_30m", "op": "is_missing"},
                                     {"fact": "f.senders_to_cp_60m", "op": "gte", "value": 0},
                                     {"fact": "f.payers_60m", "op": "gte", "value": 0},
                                     {"fact": "f.last_memo", "op": "is_missing"},
                                     {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}]},
                    "decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False, "stop": False})
    R = lambda i, p, text, en=True: {"id": i, "priority": p, "enabled": en, "text": text}  # noqa: E731

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=20) as c:
        # ---------------- validation
        sid = "V-" + uuid.uuid4().hex[:6]
        check("malformed", await post(c, b"{bad") == (400, {"error": "MALFORMED_JSON"}))
        check("not object", await post(c, b"[1]") == (400, {"error": "MALFORMED_JSON"}))
        check("unknown session", (await post(c, simple(sid, 2, 1, "SIM_SWAP", customer=CUST)))[1]
              == {"error": "UNKNOWN_SESSION"})
        st, b = await post(c, start(sid, [R("H", 10, "HOLD big"), R("D", 5, "DECLINE frz")], cap=1))
        check("start ack", (st, b["decision"]) == (200, "ACK"), b)
        check("unknown type", (await post(c, simple(sid, 2, 1, "FOO")))[1] == {"error": "UNKNOWN_TYPE"})
        check("missing first_seen key", (await post(c, dict(tr(sid, 2, 1, 100), counterparty={
            "account_id": "X", "bank": "B", "name": "N"})))[1] == {"error": "MISSING_FIELD"})
        check("bool amount", (await post(c, tr(sid, 2, 1, True)))[1] == {"error": "INVALID_FIELD"})
        check("unknown account", (await post(c, tr(sid, 2, 1, 5, acct="A-404")))[1] == {"error": "UNKNOWN_ACCOUNT"})
        check("internal unknown cp", (await post(c, tr(sid, 2, 1, 5, cp="A-404", rail="INTERNAL")))[1]
              == {"error": "UNKNOWN_ACCOUNT"})
        check("bad ts", (await post(c, dict(simple(sid, 2, 1, "SIM_SWAP", customer=CUST),
                                            ts="2026-12-10 22:31:00")))[1] == {"error": "INVALID_FIELD"})
        # valid seq 2 after invalid ones (invalid did not take the turn)
        st, b = await post(c, tr(sid, 2, 1, 2000))
        check("hold", (b["decision"], b["balance_after"]) == ("HOLD", 8000), b)
        st, b = await post(c, tr(sid, 3, 2, 1500))
        check("capacity exceeded", (b["decision"], b["reason_codes"], b["matched_rules"], b["balance_after"])
              == ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["H"], 6500), b)
        st, b = await post(c, tr(sid, 4, 3, 777))
        check("freeze", (b["decision"], b["actions"]) == ("DECLINE", [{"type": "FREEZE", "account_id": "A-1"}]), b)
        st, b = await post(c, tr(sid, 5, 4, 50))
        check("frozen decline", (b["reason_codes"], b.get("facts")) == (["ACCOUNT_FROZEN"], None), b)
        st, b = await post(c, simple(sid, 6, 5, "SALARY_CREDIT", customer=CUST, account_id="A-1", amount=100,
                                     source="X"))
        check("credit into frozen", (b["decision"], b["balance_after"]) == ("APPROVE", 6600), b)
        st, b = await post(c, simple(sid, 7, 6, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
        st, b = await post(c, simple(sid, 8, 7, "SALARY_CREDIT", customer=CUST, account_id="A-1", amount=1,
                                     source="X"))
        check("FRAUD releases hold", b["balance_after"] == 8601, b)
        check("dup after rules", (await post(c, tr(sid, 2, 1, 2000)))[1]["decision"] == "HOLD")
        check("payload mismatch", (await post(c, tr(sid, 2, 1, 2001)))[1] == {"error": "PAYLOAD_MISMATCH"})
        check("dup w/ diff received_at", (await post(c, dict(tr(sid, 2, 1, 2000), received_at=ts(9))))[0] == 200)

        # ---------------- out of order + gap timeout + stale
        sid = "O-" + uuid.uuid4().hex[:6]
        await post(c, start(sid, []))
        t0 = time.monotonic()
        res = await asyncio.gather(post(c, simple(sid, 4, 4, "SIM_SWAP", customer=CUST)),
                                   post(c, simple(sid, 5, 5, "SIM_SWAP", customer=CUST)))
        dt = time.monotonic() - t0
        check("gap timeout ~1.5s (2 missing)", all(r[0] == 200 for r in res) and 1.4 < dt < 2.5, (res, dt))
        check("stale seq", (await post(c, simple(sid, 2, 2, "SIM_SWAP", customer=CUST)))[1]
              == {"error": "STALE_SEQ"})
        check("stale seq 3", (await post(c, simple(sid, 3, 3, "SIM_SWAP", customer=CUST)))[1]
              == {"error": "STALE_SEQ"})

        # ---------------- rush hour: 30 concurrent debits, balance 500 on A-2
        sid = "C-" + uuid.uuid4().hex[:6]
        await post(c, start(sid, []))
        evs = [tr(sid, 2 + k, 1 + k // 10, 100, acct="A-2", cust=CUST2) for k in range(30)]
        res = await asyncio.gather(*[post(c, e) for e in reversed(evs)])
        appr = sum(1 for st, b in res if b.get("decision") == "APPROVE")
        check("rush hour no overspend", appr == 5, appr)

        # ---------------- features + confirmed fraud + internal
        sid = "F-" + uuid.uuid4().hex[:6]
        await post(c, start(sid, [R("F", 1, "feat")]))
        st, b = await post(c, tr(sid, 2, 1, 100, cp="X-7", memo="hello"))
        check("facts present", b["facts"] == {"f.card_30m": None, "f.senders_to_cp_60m": 1, "f.payers_60m": 0,
                                              "f.last_memo": None, "counterparty.confirmed_fraud": False}, b)
        await post(c, simple(sid, 3, 2, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
        st, b = await post(c, tr(sid, 4, 3, 100, cp="X-7", acct="A-2", cust=CUST2))
        check("confirmed fraud after FRAUD on APPROVED", b["facts"]["counterparty.confirmed_fraud"] is True
              and b["facts"]["f.payers_60m"] == 1 and b["facts"]["f.senders_to_cp_60m"] == 2, b)
        st, b = await post(c, tr(sid, 5, 4, 100, cp="A-2", rail="INTERNAL"))
        st, b = await post(c, simple(sid, 6, 5, "SALARY_CREDIT", customer=CUST2, account_id="A-2", amount=1,
                                     source="X"))
        # seq 4 (A-2 -> X-7) was DECLINED by rule F, so A-2 = 500 + 100 internal credit + 1
        check("internal credit", b["balance_after"] == 500 + 100 + 1, b)

    print("\n%d failures: %s" % (len(FAILS), FAILS))


if __name__ == "__main__":
    asyncio.run(main())
