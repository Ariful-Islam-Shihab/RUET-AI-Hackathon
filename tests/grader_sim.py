"""Full 9-dimension hidden-night grader simulator (in-process OR against a live HTTPS URL).

Usage:
  python -m tests.grader_sim                       # in-process (real live Gemini compilation)
  python -m tests.grader_sim https://your-live-url # against deployed HTTPS service
"""
import asyncio
import json
import sys
import time
import uuid

import httpx

from tests.replay import compare, run_night

RESULTS = []  # (dim, name, ok, detail)


def rec(dim, name, cond, detail=""):
    RESULTS.append((dim, name, bool(cond), detail))
    tag = "PASS" if cond else "FAIL"
    print("[%s] %-14s | %-44s %s" % (tag, dim, name, "" if cond else "-> " + str(detail)))


CUST1 = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 400,
         "last_active_days": 5, "avg_monthly_out": 20000, "home_geo": "Dhaka"}
CUST2 = {"id": "C-2", "segment": "ELDERLY", "age_band": "60+", "account_age_days": 1200,
         "last_active_days": 200, "avg_monthly_out": 0, "home_geo": "Rajshahi"}


def mk_ts(h, m, s=0, day=10):
    return "2026-12-%02dT%02d:%02d:%02d+06:00" % (day, h, m, s)


def start_ev(sid, rules, accounts=None, cap=2, default=None):
    if accounts is None:
        accounts = [
            {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
            {"account_id": "A-2", "customer_id": "C-2", "balance": 50000},
        ]
    return {
        "session_id": sid, "seq": 1, "type": "SESSION_START",
        "ts": mk_ts(22, 0), "received_at": mk_ts(22, 0),
        "config": {
            "night_start": mk_ts(22, 0), "night_end": mk_ts(4, 0, day=11),
            "hold_capacity_per_hour": cap, "gap_timeout_ms": 1500,
            "accounts": accounts,
            "rules": {
                "version": "R-1",
                "default": default or {"decision": "APPROVE", "reason": "NONE"},
                "rules": rules,
            },
        },
    }


def tr_ev(sid, seq, h, m, amt, acct="A-1", cust=CUST1, cp="X-1", rail="NPSB",
          first_seen=None, memo="normal", geo="Dhaka", dev="D-1", day=10, s=0, extra=None):
    t = mk_ts(h, m, s, day)
    e = {
        "session_id": sid, "seq": seq, "type": "TRANSFER", "ts": t, "received_at": t,
        "customer": cust, "account_id": acct, "amount": amt, "rail": rail,
        "device_id": dev, "geo": geo,
        "counterparty": {"account_id": cp, "bank": "Bank", "name": "Payee", "first_seen": first_seen},
        "memo": memo,
    }
    if extra:
        e.update(extra)
    return e


def card_ev(sid, seq, h, m, amt, acct="A-1", cust=CUST1, card="CARD-1", country="BD",
            cat="GROCERY", mode="ONLINE", day=10, s=0, extra=None):
    t = mk_ts(h, m, s, day)
    e = {
        "session_id": sid, "seq": seq, "type": "CARD_TXN", "ts": t, "received_at": t,
        "customer": cust, "account_id": acct, "amount": amt, "card_id": card,
        "merchant": {"id": "M-1", "category": cat, "country": country},
        "entry_mode": mode,
    }
    if extra:
        e.update(extra)
    return e


async def post(c, ev):
    t0 = time.monotonic()
    raw = ev if isinstance(ev, bytes) else json.dumps(ev, ensure_ascii=False).encode("utf-8")
    r = await c.post("/decide", content=raw)
    dt = time.monotonic() - t0
    return r.status_code, r.json(), dt


# ------------------------------------------------------------------ 1. Night 0 live
async def sim_night_0(c):
    night = json.load(open("problem_set/Night_Watch_Night_0.json", encoding="utf-8"))
    ok, total = await run_night(c, night, fresh_session=True)
    rec("Night 0", "All 7 deliveries exact match (w/ OOO [4,3])", ok == total, "%d/%d" % (ok, total))


# ------------------------------------------------------------------ 2. Operators, types, Bangla, >32-bit, undefined, disabled
async def sim_operators_and_english(c):
    sid = "SIM-OP-" + uuid.uuid4().hex[:6]
    rules = [
        {
            "id": "R-TYPE-BOOL-INT", "priority": 10, "enabled": True,
            "text": "If whether the payee is new equals the number 1, decline it as mule activity, and keep checking the rest.",
        },
        {
            "id": "R-TYPE-STR-INT", "priority": 11, "enabled": True,
            "text": 'If the amount equals the string "7000", decline it as mule activity, and keep checking the rest.',
        },
        {
            "id": "R-NOT-IN-SINGLE", "priority": 12, "enabled": True,
            "text": 'If the merchant\'s country is none of these: "BD", hold it for the analysts as card testing, and keep checking the rest.',
        },
        {
            "id": "R-BANGLA-SCAM", "priority": 15, "enabled": True,
            "text": 'If the customer is aged 60 or more and the memo contains any of these, ignoring case: "বিকাশ জরুরি", "URGENT otp", hold it for the analysts as a social engineering scam, and keep checking the rest.',
        },
        {
            "id": "R-BIGINT", "priority": 20, "enabled": True,
            "text": "If the amount is 3000000000 Taka or more, decline it as a dormant reactivation, and don't check any further rules.",
        },
        {
            "id": "R-UNDEF", "priority": 25, "enabled": True,
            "text": "If the customer's credit risk score is 50 or more, decline it as an account takeover, and keep checking the rest.",
        },
        {
            "id": "R-DISABLED", "priority": 1, "enabled": False,
            "text": "If the number of earlier bill payments of the same account in the 20 minutes before this event (not counting this one) is 0 or more, decline it as card testing, and don't check any further rules.",
        },
        {
            "id": "R-EMPTY-ANY", "priority": 30, "enabled": True,
            "text": "If any of an empty list of conditions are met, which is never true, decline it as mule activity, and keep checking the rest.",
        },
    ]
    accounts = [
        {"account_id": "A-1", "customer_id": "C-1", "balance": 10000000000},
        {"account_id": "A-2", "customer_id": "C-2", "balance": 100000},
    ]
    st, b, dt = await post(c, start_ev(sid, rules, accounts=accounts, cap=5))
    rec("Rule engine", "Live compile 8 tricky English rules (<8s)", st == 200 and dt < 8.0, (st, b, round(dt, 2)))

    # seq 2: TRANSFER amount=7000, new payee -> R-TYPE-BOOL-INT & R-TYPE-STR-INT & R-NOT-IN-SINGLE (missing country!) & R-UNDEF & R-DISABLED & R-EMPTY-ANY must ALL be false!
    st, b, _ = await post(c, tr_ev(sid, 2, 22, 5, 7000, first_seen=None, memo="regular"))
    rec("Rule engine", "Strict types + missing not_in + undef + disabled",
        b["decision"] == "APPROVE" and b["matched_rules"] == []
        and "f.bills_20m" not in b["facts"]
        and b["facts"].get("counterparty.is_new") is True
        and all(not k.startswith("undefined.") for k in b["facts"]),
        b)

    # seq 3: CARD_TXN in US -> R-NOT-IN-SINGLE matches; counterparty.is_new is null in facts!
    st, b, _ = await post(c, card_ev(sid, 3, 22, 6, 500, country="US"))
    rec("Rule engine", "Single-element not_in matches foreign card",
        b["decision"] == "HOLD" and b["matched_rules"] == ["R-NOT-IN-SINGLE"]
        and b["facts"].get("counterparty.is_new") is None,
        b)

    # seq 4: TRANSFER from elderly C-2 with Bangla memo (case-insensitive / Unicode NFC)
    st, b, _ = await post(c, tr_ev(sid, 4, 22, 7, 1000, acct="A-2", cust=CUST2, memo="পাঠালাম বিকাশ জরুরি টাকা"))
    rec("Rule engine", "Bangla Unicode contains_any + age_band 60+",
        b["decision"] == "HOLD" and b["matched_rules"] == ["R-BANGLA-SCAM"]
        and b["reason_codes"] == ["SOCIAL_ENGINEERING_SCAM"],
        b)

    # seq 5: >32-bit integer (5,000,000,000 Taka)
    st, b, _ = await post(c, tr_ev(sid, 5, 22, 8, 5000000000, memo="giant"))
    rec("Rule engine", ">32-bit integer comparison + stop",
        b["decision"] == "DECLINE" and b["matched_rules"] == ["R-BIGINT"]
        and b["reason_codes"] == ["DORMANT_REACTIVATION"] and b["balance_after"] == 10000000000 - 7000 - 500,
        b)


# ------------------------------------------------------------------ 3. Multi-rule, tie-break, stop, freeze, capacity, midnight
async def sim_pipeline_and_ledger(c):
    sid = "SIM-PIPE-" + uuid.uuid4().hex[:6]
    rules = [
        {
            "id": "R-05-ALLOW", "priority": 5, "enabled": True,
            "text": 'If the memo is equal to "WHITELIST", approve it with no fraud reason, and don\'t check any further rules.',
        },
        {
            "id": "R-20-HOLD", "priority": 10, "enabled": True,
            "text": "If the amount is 5000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest.",
        },
        {
            "id": "R-10-DEC", "priority": 10, "enabled": True,
            "text": "If the amount is 20000 Taka or more, decline it as an account takeover, freeze the account, and keep checking the rest.",
        },
        {
            "id": "R-30-FRAUD-CP", "priority": 30, "enabled": True,
            "text": "If the bank's analysts have confirmed this payee as a fraudster, decline it as mule activity, and don't check any further rules.",
        },
    ]
    st, b, dt = await post(c, start_ev(sid, rules, cap=1))
    rec("Ledger", "Compile pipeline ruleset (<8s)", st == 200 and dt < 8.0, (st, b, round(dt, 2)))

    # seq 2: WHITELIST allowlist stops before R-10-DEC & R-20-HOLD, STILL echoes counterparty.confirmed_fraud!
    st, b, _ = await post(c, tr_ev(sid, 2, 23, 50, 25000, cp="A-2", rail="INTERNAL", memo="WHITELIST"))
    rec("Rule engine", "APPROVE stop=true overrides DECLINE + echoes facts",
        b["decision"] == "APPROVE" and b["matched_rules"] == ["R-05-ALLOW"]
        and b["reason_codes"] == ["NONE"] and b["balance_after"] == 75000
        and b["facts"] == {"counterparty.confirmed_fraud": False}, b)

    # seq 3: INTERNAL transfer HELD (uses hour 23's single hold slot)
    st, b, _ = await post(c, tr_ev(sid, 3, 23, 52, 6000, cp="A-2", rail="INTERNAL", memo="check"))
    rec("Ledger", "INTERNAL HOLD reserves sender, does not credit receiver",
        b["decision"] == "HOLD" and b["balance_after"] == 69000, b)

    # seq 4: ANALYST_VERDICT LEGIT on seq 3 -> captures & credits A-2 (50000 + 25000 + 6000 = 81000)
    await post(c, {"session_id": sid, "seq": 4, "type": "ANALYST_VERDICT",
                   "ts": mk_ts(23, 53), "received_at": mk_ts(23, 53), "ref_seq": 3, "verdict": "LEGIT"})
    st, b, _ = await post(c, {"session_id": sid, "seq": 5, "type": "SALARY_CREDIT",
                              "ts": mk_ts(23, 54), "received_at": mk_ts(23, 54),
                              "customer": CUST2, "account_id": "A-2", "amount": 100, "source": "HR"})
    rec("Ledger", "LEGIT verdict credits INTERNAL receiver", b["balance_after"] == 81100, b)

    # seq 6: Another HOLD in hour 23 -> capacity did NOT return -> APPROVE w/ HOLD_CAPACITY_EXCEEDED!
    st, b, _ = await post(c, tr_ev(sid, 6, 23, 55, 6000, cp="X-9", memo="second"))
    rec("Ledger", "HOLD_CAPACITY_EXCEEDED keeps matched_rules & facts",
        b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        and b["matched_rules"] == ["R-20-HOLD"] and b["balance_after"] == 63000
        and "counterparty.confirmed_fraud" in b["facts"], b)

    # seq 7: FRAUD verdict on seq 6 (which was APPROVED!) -> no money effect, STILL marks X-9 confirmed_fraud!
    await post(c, {"session_id": sid, "seq": 7, "type": "ANALYST_VERDICT",
                   "ts": mk_ts(23, 56), "received_at": mk_ts(23, 56), "ref_seq": 6, "verdict": "FRAUD"})
    # seq 8: DIFFERENT customer C-2 transfers to X-9 -> sees counterparty.confirmed_fraud == true!
    st, b, _ = await post(c, tr_ev(sid, 8, 23, 57, 100, acct="A-2", cust=CUST2, cp="X-9", memo="test"))
    rec("Facts", "FRAUD verdict on APPROVED sets session-wide confirmed_fraud",
        b["decision"] == "DECLINE" and b["matched_rules"] == ["R-30-FRAUD-CP"]
        and b["facts"]["counterparty.confirmed_fraud"] is True, b)

    # seq 9: After Dhaka midnight (00:05 day 11) -> fresh hold capacity -> HOLD succeeds!
    st, b, _ = await post(c, tr_ev(sid, 9, 0, 5, 6000, cp="X-5", memo="midnight", day=11))
    rec("Ledger", "Dhaka midnight resets hold capacity", b["decision"] == "HOLD" and b["balance_after"] == 57000, b)

    # seq 10: FRAUD verdict on open HOLD seq 9 -> releases 6000 back to A-1 (63000)
    await post(c, {"session_id": sid, "seq": 10, "type": "ANALYST_VERDICT",
                   "ts": mk_ts(0, 6, day=11), "received_at": mk_ts(0, 6, day=11), "ref_seq": 9, "verdict": "FRAUD"})
    # seq 11: Multi-rule priority tie-break (R-10-DEC before R-20-HOLD) + FREEZE
    st, b, _ = await post(c, tr_ev(sid, 11, 0, 7, 25000, cp="X-8", memo="big", day=11))
    rec("Rule engine", "Tie-break R-10-DEC before R-20-HOLD + FREEZE + release verified",
        b["decision"] == "DECLINE" and b["matched_rules"] == ["R-10-DEC", "R-20-HOLD"]
        and b["reason_codes"] == ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"]
        and b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        and b["balance_after"] == 63000, b)

    # seq 12: Frozen account declines at Step 2 (no facts!)
    st, b, _ = await post(c, tr_ev(sid, 12, 0, 8, 10, cp="X-8", memo="WHITELIST", day=11))
    rec("Ledger", "Frozen account declines at Step 2 (no rules/facts)",
        b["decision"] == "DECLINE" and b["reason_codes"] == ["ACCOUNT_FROZEN"]
        and b["matched_rules"] == [] and b.get("facts") in (None, {}), b)

    # seq 13: REMITTANCE_IN into frozen account still credits!
    st, b, _ = await post(c, {"session_id": sid, "seq": 13, "type": "REMITTANCE_IN",
                              "ts": mk_ts(0, 9, day=11), "received_at": mk_ts(0, 9, day=11),
                              "customer": CUST1, "account_id": "A-1", "amount": 7000, "source_country": "UAE"})
    rec("Ledger", "REMITTANCE_IN credits even into frozen account",
        b["decision"] == "APPROVE" and b["balance_after"] == 70000, b)


# ------------------------------------------------------------------ 4. OOO, gap timeout, stale, idempotency, mismatch
async def sim_ooo_and_idempotency(c):
    sid = "SIM-OOO-" + uuid.uuid4().hex[:6]
    await post(c, start_ev(sid, [{
        "id": "R-SIM", "priority": 10, "enabled": True,
        "text": "If the customer's SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and don't check any further rules.",
    }], cap=5))

    # 5-event OOO wave [6, 4, 2, 5, 3]: seq 2=LOGIN, 3=SIM_SWAP, 4=TRANSFER(held), 5=RULES_UPDATE(empty), 6=TRANSFER(approved)
    evs = {
        2: {"session_id": sid, "seq": 2, "type": "LOGIN", "ts": mk_ts(22, 1), "received_at": mk_ts(22, 1),
            "customer": CUST1, "device_id": "D-1", "geo": "Dhaka", "success": False},
        3: {"session_id": sid, "seq": 3, "type": "SIM_SWAP", "ts": mk_ts(22, 2), "received_at": mk_ts(22, 2),
            "customer": CUST1},
        4: tr_ev(sid, 4, 22, 5, 1000),
        5: {"session_id": sid, "seq": 5, "type": "RULES_UPDATE", "ts": mk_ts(22, 6), "received_at": mk_ts(22, 6),
            "rules": {"version": "R-2", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}},
        6: tr_ev(sid, 6, 22, 7, 1000),
    }

    async def send_delayed(sq, delay):
        await asyncio.sleep(delay)
        return sq, await post(c, evs[sq])

    t0 = time.monotonic()
    res = dict(await asyncio.gather(
        send_delayed(6, 0.00), send_delayed(4, 0.03), send_delayed(2, 0.06),
        send_delayed(5, 0.09), send_delayed(3, 0.12),
    ))
    dt = time.monotonic() - t0
    rec("Out-of-order", "5-event OOO wave w/ mid-wave RULES_UPDATE",
        res[4][1]["decision"] == "HOLD" and res[4][1]["facts"]["f.mins_since_sim_swap"] == 3
        and res[6][1]["decision"] == "APPROVE" and res[6][1]["balance_after"] == 98000 and dt < 5.0,
        (res[4][1], res[6][1], round(dt, 2)))

    # Idempotency AFTER rules changed (seq 4 must still return HOLD, not APPROVE!)
    st, b, _ = await post(c, evs[4])
    rec("Idempotency", "Duplicate seq 4 after RULES_UPDATE returns original HOLD",
        st == 200 and b == res[4][1], (st, b))

    # Payload mismatch on seq 4
    bad4 = dict(evs[4], amount=1001)
    st, b, _ = await post(c, bad4)
    rec("Idempotency", "409 PAYLOAD_MISMATCH on modified seq 4", (st, b) == (409, {"error": "PAYLOAD_MISMATCH"}), (st, b))

    # Multi-gap drop: seq 7, 8, 9 lost; seq 10 arrives -> should take ~1.5s (NOT 4.5s!)
    t0 = time.monotonic()
    st, b, _ = await post(c, tr_ev(sid, 10, 22, 20, 500))
    dt = time.monotonic() - t0
    rec("Out-of-order", "3 consecutive dropped seqs finish in ~1.5s (<2.6s)",
        st == 200 and b["balance_after"] == 97500 and 1.35 <= dt <= 2.8, (st, b, round(dt, 2)))

    # Late copy of dropped seq 8 -> 409 STALE_SEQ
    st, b, _ = await post(c, tr_ev(sid, 8, 22, 15, 500))
    rec("Out-of-order", "Late copy of dropped seq 8 -> 409 STALE_SEQ",
        (st, b) == (409, {"error": "STALE_SEQ"}), (st, b))


# ------------------------------------------------------------------ 5. Concurrency (30-burst) + 5-night isolation
async def sim_concurrency_and_isolation(c):
    sids = ["SIM-ISO-%d-%s" % (i, uuid.uuid4().hex[:5]) for i in range(5)]

    # Start 5 sessions simultaneously with identical A-1 / C-1 / X-1
    r_freeze = [{"id": "R-FRZ", "priority": 1, "enabled": True,
                 "text": "If the amount is 500 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules."}]
    await asyncio.gather(
        post(c, start_ev(sids[0], r_freeze, accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}])),
        *[post(c, start_ev(s, [], accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 700}])) for s in sids[1:]]
    )

    # Freeze A-1 in sids[0]
    st0, b0, _ = await post(c, tr_ev(sids[0], 2, 22, 5, 500))
    # Simultaneously fire 30 concurrent debits of 100 each (reversed order!) on sids[1], plus debits on sids[2..4]
    rush = [tr_ev(sids[1], 2 + k, 22, 1 + k // 10, 100, s=k % 10) for k in range(30)]
    res_rush = await asyncio.gather(*[post(c, e) for e in reversed(rush)])
    res_other = await asyncio.gather(*[post(c, tr_ev(s, 2, 22, 5, 700)) for s in sids[2:]])

    approved = sum(1 for st, b, _ in res_rush if st == 200 and b["decision"] == "APPROVE")
    insuff = sum(1 for st, b, _ in res_rush if st == 200 and b["reason_codes"] == ["INSUFFICIENT_FUNDS"])
    max_dt = max(dt for _, _, dt in res_rush)
    rec("Concurrency", "30-burst rush hour: exact 7 APPROVE, 23 INSUFFICIENT_FUNDS",
        approved == 7 and insuff == 23 and max_dt < 8.0, (approved, insuff, round(max_dt, 2)))
    rec("Isolation", "Freeze in session 0 does not affect sessions 1..4",
        b0["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        and all(st == 200 and b["decision"] == "APPROVE" and b["balance_after"] == 0 for st, b, _ in res_other),
        (b0, [(st, b.get("decision"), b.get("balance_after")) for st, b, _ in res_other]))


# ------------------------------------------------------------------ 6. Validation (all 6 400 codes + extra fields ignored)
async def sim_validation(c):
    sid = "SIM-VAL-" + uuid.uuid4().hex[:6]
    await post(c, start_ev(sid, []))
    cases = [
        ("MALFORMED_JSON syntax", b"{not json", "MALFORMED_JSON"),
        ("MALFORMED_JSON array", b"[1,2,3]", "MALFORMED_JSON"),
        ("MALFORMED_JSON NaN", b'{"a": NaN}', "MALFORMED_JSON"),
        ("UNKNOWN_SESSION", tr_ev("NO-SUCH-" + uuid.uuid4().hex[:4], 2, 22, 1, 100), "UNKNOWN_SESSION"),
        ("UNKNOWN_TYPE", {"session_id": sid, "seq": 2, "type": "WIRE", "ts": mk_ts(22, 1), "received_at": mk_ts(22, 1)}, "UNKNOWN_TYPE"),
        ("MISSING_FIELD first_seen key", dict(tr_ev(sid, 2, 22, 1, 100), counterparty={"account_id": "X-1", "bank": "B", "name": "N"}), "MISSING_FIELD"),
        ("MISSING_FIELD null amount", dict(tr_ev(sid, 2, 22, 1, 100), amount=None), "MISSING_FIELD"),
        ("INVALID_FIELD amount=0", tr_ev(sid, 2, 22, 1, 0), "INVALID_FIELD"),
        ("INVALID_FIELD amount=True", tr_ev(sid, 2, 22, 1, True), "INVALID_FIELD"),
        ("INVALID_FIELD amount=10.5", tr_ev(sid, 2, 22, 1, 10.5), "INVALID_FIELD"),
        ("INVALID_FIELD rail", tr_ev(sid, 2, 22, 1, 100, rail="SWIFT"), "INVALID_FIELD"),
        ("INVALID_FIELD bad first_seen date", tr_ev(sid, 2, 22, 1, 100, first_seen="2026-02-30"), "INVALID_FIELD"),
        ("INVALID_FIELD received_at < ts", dict(tr_ev(sid, 2, 22, 5, 100), received_at=mk_ts(22, 4)), "INVALID_FIELD"),
        ("INVALID_FIELD memo int", tr_ev(sid, 2, 22, 1, 100, memo=123), "INVALID_FIELD"),
        ("UNKNOWN_ACCOUNT sender", tr_ev(sid, 2, 22, 1, 100, acct="A-999"), "UNKNOWN_ACCOUNT"),
        ("UNKNOWN_ACCOUNT internal receiver", tr_ev(sid, 2, 22, 1, 100, cp="A-999", rail="INTERNAL"), "UNKNOWN_ACCOUNT"),
    ]
    all_ok = True
    bad_info = []
    for name, payload, code in cases:
        st, b, _ = await post(c, payload)
        if (st, b) != (400, {"error": code}):
            all_ok = False
            bad_info.append((name, st, b))
    rec("Validation", "All 16 invalid cases return exact 400 error code", all_ok, bad_info)

    # Extra unknown fields ignored + seq 2 still available after 400s!
    st, b, _ = await post(c, tr_ev(sid, 2, 22, 5, 100, extra={"unknown_extra_field": {"nested": [1, 2]}}))
    rec("Validation", "400s never consume seq; extra fields ignored", st == 200 and b["decision"] == "APPROVE", (st, b))


async def main():
    url = sys.argv[1] if len(sys.argv) > 1 else None
    if url:
        print("Running FULL 9-dimension grader simulation against LIVE URL:", url)
        client = httpx.AsyncClient(base_url=url, timeout=15)
    else:
        print("Running FULL 9-dimension grader simulation IN-PROCESS (real Gemini compilation)...")
        from app import compiler
        compiler.clear_cache()
        from app.main import app
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=15)

    t0 = time.monotonic()
    async with client:
        r = await client.get("/health")
        rec("Health", "GET /health -> 200 {'status':'ok'}", r.status_code == 200 and r.json() == {"status": "ok"},
            (r.status_code, r.text))
        await sim_night_0(client)
        await sim_operators_and_english(client)
        await sim_pipeline_and_ledger(client)
        await sim_ooo_and_idempotency(client)
        await sim_concurrency_and_isolation(client)
        await sim_validation(client)

    passed = sum(1 for _, _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("\n============================================================")
    print("GRADER SIMULATION RESULT: %d/%d PASSED in %.2fs" % (passed, total, time.monotonic() - t0))
    print("============================================================")
    if passed != total:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
