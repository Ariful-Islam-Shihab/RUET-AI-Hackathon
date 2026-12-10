"""Comprehensive 9-dimension verification suite: python -m tests.test_comprehensive"""
import asyncio
import json
import uuid

import httpx

from app import compiler
from app.features import BUILTINS, EVENT_FIELDS, FEATURES, compute_builtin, compute_feature
from app.main import app
from app.validate import parse_ts

FAILS = []


def check(name, cond, info=""):
    if not cond:
        print("FAIL %-42s -> %s" % (name, info))
        FAILS.append(name)
    else:
        print("PASS " + name)


CUST1 = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 500,
         "last_active_days": 2, "avg_monthly_out": 20000, "home_geo": "Dhaka"}
CUST2 = {"id": "C-2", "segment": "ELDERLY", "age_band": "60+", "account_age_days": 900,
         "last_active_days": 120, "avg_monthly_out": 0, "home_geo": "Rajshahi"}


def mk_ts(h, m, s=0, day=10):
    return "2026-12-%02dT%02d:%02d:%02d+06:00" % (day, h, m, s)


def inject(text, body):
    compiler._CACHE[text] = body


async def post(c, ev):
    r = await c.post("/decide", content=json.dumps(ev).encode())
    return r.status_code, r.json()


def test_all_features_and_builtins():
    check("keyword counts 49/8/36", (len(FEATURES), len(BUILTINS), len(EVENT_FIELDS)) == (49, 8, 36))

    # Build a rich synthetic history ending before t_now = 2026-12-11T00:10:00+06:00
    t_now_s = mk_ts(0, 10, 0, day=11)
    t_now = parse_ts(t_now_s)

    def add(h, ev):
        h.append((parse_ts(ev["ts"]), ev))

    hist = []
    # 1. Exact window boundary test: 2026-12-10T23:55:00 = 15m before 00:10:00 (INCLUDED in 15m)
    #    2026-12-10T23:54:59 = 15m01s before 00:10:00 (EXCLUDED from 15m)
    add(hist, {"type": "LOGIN", "ts": mk_ts(23, 54, 59), "customer": CUST1, "device_id": "D-1", "geo": "Dhaka", "success": False})
    add(hist, {"type": "LOGIN", "ts": mk_ts(23, 55, 0), "customer": CUST1, "device_id": "D-2", "geo": "Dhaka", "success": False})
    add(hist, {"type": "LOGIN", "ts": mk_ts(0, 0, 1, day=11), "customer": CUST1, "device_id": "D-1", "geo": "Dhaka", "success": True})
    add(hist, {"type": "DEVICE_CHANGE", "ts": mk_ts(23, 50, 0), "customer": CUST1, "old_device_id": "D-0", "new_device_id": "D-2"})
    add(hist, {"type": "PASSWORD_RESET", "ts": mk_ts(23, 58, 30), "customer": CUST1, "device_id": "D-2", "method": "CALL_CENTER"})
    add(hist, {"type": "SIM_SWAP", "ts": mk_ts(0, 5, 1, day=11), "customer": CUST1})
    add(hist, {"type": "BENEFICIARY_ADD", "ts": mk_ts(0, 2, 30, day=11), "customer": CUST1,
               "beneficiary": {"account_id": "X-99", "bank": "B", "name": "N"}})
    # Earlier transfers for memo & sums & payers
    add(hist, {"type": "TRANSFER", "ts": mk_ts(23, 40, 0), "customer": CUST1, "account_id": "A-1", "amount": 10000,
               "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
               "counterparty": {"account_id": "X-99", "bank": "B", "name": "N", "first_seen": None}, "memo": "old memo"})
    add(hist, {"type": "TRANSFER", "ts": mk_ts(23, 59, 0), "customer": CUST1, "account_id": "A-1", "amount": 5000,
               "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
               "counterparty": {"account_id": "X-99", "bank": "B", "name": "N", "first_seen": "2026-12-01"}, "memo": None})
    # MFS cashouts
    add(hist, {"type": "MFS_CASHOUT", "ts": mk_ts(0, 1, 0, day=11), "customer": CUST1, "account_id": "A-1",
               "amount": 2500, "agent_id": "AG-1", "geo": "Dhaka", "memo": ""})
    # Card txns
    add(hist, {"type": "CARD_TXN", "ts": mk_ts(0, 5, 0, day=11), "customer": CUST1, "account_id": "A-1",
               "amount": 100, "card_id": "CARD-1", "merchant": {"id": "M1", "category": "G", "country": "BD"}, "entry_mode": "ONLINE"})
    add(hist, {"type": "CARD_TXN", "ts": mk_ts(0, 6, 0, day=11), "customer": CUST1, "account_id": "A-1",
               "amount": 101, "card_id": "CARD-1", "merchant": {"id": "M1", "category": "G", "country": "BD"}, "entry_mode": "ONLINE"})
    # Bill pay
    add(hist, {"type": "BILL_PAY", "ts": mk_ts(0, 0, 0, day=11), "customer": CUST1, "account_id": "A-1",
               "amount": 300, "biller_category": "ELECTRICITY"})
    hist.sort(key=lambda x: x[0])  # real sessions always have strictly increasing ts with seq

    cur_tr = {"type": "TRANSFER", "ts": t_now_s, "customer": CUST1, "account_id": "A-1", "amount": 4000,
              "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
              "counterparty": {"account_id": "X-99", "bank": "B", "name": "N", "first_seen": "2026-12-10"}, "memo": "now"}
    cur_card = {"type": "CARD_TXN", "ts": t_now_s, "customer": CUST2, "account_id": "A-2", "amount": 500,
                "card_id": "CARD-1", "merchant": {"id": "M1", "category": "G", "country": "BD"},
                "entry_mode": "POS", "geo": "Rajshahi"}  # extra unlisted geo field on CARD_TXN!
    cur_mfs = {"type": "MFS_CASHOUT", "ts": t_now_s, "customer": CUST1, "account_id": "A-1",
               "amount": 1000, "agent_id": "AG-2", "geo": "Chittagong"}

    ctx = {"history": hist, "balance_before": 50000, "fraud_payees": {"X-99"}}

    # Built-ins
    check("builtin account.balance", compute_builtin("account.balance", cur_tr, t_now, ctx) == 50000)
    check("builtin txn.hour midnight", compute_builtin("txn.hour", cur_tr, t_now, ctx) == 0)
    check("builtin txn.geo_is_home true", compute_builtin("txn.geo_is_home", cur_tr, t_now, ctx) is True)
    check("builtin txn.geo_is_home false", compute_builtin("txn.geo_is_home", cur_mfs, t_now, ctx) is False)
    check("builtin txn.geo_is_home None on CARD_TXN w/ extra geo",
          compute_builtin("txn.geo_is_home", cur_card, t_now, ctx) is None)
    check("builtin amount_pct avg=20000", compute_builtin("txn.amount_pct_of_monthly_avg", cur_tr, t_now, ctx) == 20)
    check("builtin amount_pct avg=0", compute_builtin("txn.amount_pct_of_monthly_avg", cur_card, t_now, ctx) == 50000)
    check("builtin first_seen_days Dhaka midnight",
          compute_builtin("counterparty.first_seen_days", cur_tr, t_now, ctx) == 1)
    check("builtin mins_since_beneficiary_add floor",
          compute_builtin("counterparty.mins_since_beneficiary_add", cur_tr, t_now, ctx) == 7)  # 7m30s -> 7
    check("builtin confirmed_fraud on CARD_TXN None",
          compute_builtin("counterparty.confirmed_fraud", cur_card, t_now, ctx) is None)

    # Feature subtle traps
    check("f.last_memo latest null doesn't look back", compute_feature("f.last_memo", cur_tr, t_now, hist) is None)
    check("f.last_out_memo latest empty str present", compute_feature("f.last_out_memo", cur_tr, t_now, hist) == "")
    check("f.last_reset_method", compute_feature("f.last_reset_method", cur_tr, t_now, hist) == "CALL_CENTER")
    check("f.new_device", compute_feature("f.new_device", cur_tr, t_now, hist) == "D-2")
    check("f.mins_since_sim_swap 4m59s->4", compute_feature("f.mins_since_sim_swap", cur_tr, t_now, hist) == 4)
    check("f.mins_since_reset 11m30s->11", compute_feature("f.mins_since_reset", cur_tr, t_now, hist) == 11)
    check("f.mins_since_login 9m59s->9", compute_feature("f.mins_since_login", cur_tr, t_now, hist) == 9)
    check("f.mins_since_fail 15m00s->15", compute_feature("f.mins_since_fail", cur_tr, t_now, hist) == 15)
    check("f.mins_since_device_change 20", compute_feature("f.mins_since_device_change", cur_tr, t_now, hist) == 20)
    check("f.mins_since_out 4", compute_feature("f.mins_since_out", cur_tr, t_now, hist) == 4)
    check("f.failed_logins_20m both ends incl", compute_feature("f.failed_logins_20m", cur_tr, t_now, hist) == 2)
    check("f.devices_60m distinct", compute_feature("f.devices_60m", cur_tr, t_now, hist) == 2)
    check("f.dev_big_60m >=10000", compute_feature("f.dev_big_60m", cur_tr, t_now, hist) == 1)
    check("f.dev_fail_30m", compute_feature("f.dev_fail_30m", cur_tr, t_now, hist) == 1)
    check("f.dev_people_60m", compute_feature("f.dev_people_60m", cur_tr, t_now, hist) == 1)
    check("f.out_new_sum_90m", compute_feature("f.out_new_sum_90m", cur_tr, t_now, hist) == 10000)
    check("f.out_sum_30m excl current", compute_feature("f.out_sum_30m", cur_tr, t_now, hist) == 18001)
    check("f.out_sum_30m_inc incl current", compute_feature("f.out_sum_30m_inc", cur_tr, t_now, hist) == 22001)
    check("f.agents_90m inc current on MFS", compute_feature("f.agents_90m", cur_mfs, t_now, hist) == 2)
    check("f.agents_90m non-qualifying TRANSFER", compute_feature("f.agents_90m", cur_tr, t_now, hist) == 1)
    check("f.small_card_10m <=100 boundary", compute_feature("f.small_card_10m", cur_card, t_now, hist) == 1)
    check("f.card_max_30m excl current", compute_feature("f.card_max_30m", cur_card, t_now, hist) == 101)
    check("f.card_max_120m incl current", compute_feature("f.card_max_120m", cur_card, t_now, hist) == 500)
    check("f.card_cnt_5m boundary 00:05 incl", compute_feature("f.card_cnt_5m", cur_card, t_now, hist) == 2)
    check("f.bills_20m", compute_feature("f.bills_20m", cur_tr, t_now, hist) == 1)
    check("f.tr_max_60m", compute_feature("f.tr_max_60m", cur_tr, t_now, hist) == 10000)
    check("f.cash_max_45m", compute_feature("f.cash_max_45m", cur_tr, t_now, hist) == 2500)
    check("f.cashouts_10m", compute_feature("f.cashouts_10m", cur_tr, t_now, hist) == 1)
    check("f.cash_count_60m", compute_feature("f.cash_count_60m", cur_tr, t_now, hist) == 1)
    check("f.cust_amt_60m", compute_feature("f.cust_amt_60m", cur_tr, t_now, hist) == 15000)
    check("f.senders_15m inc current", compute_feature("f.senders_15m", cur_tr, t_now, hist) == 1)
    check("f.cp_senders_30m inc current", compute_feature("f.cp_senders_30m", cur_tr, t_now, hist) == 1)
    check("f.card_30m missing key on TRANSFER", compute_feature("f.card_30m", cur_tr, t_now, hist) is None)


async def test_integration():
    # Priority tie-break, stop=true still echoes all enabled facts, disabled excluded,
    # multi-rule merge, INTERNAL hold capture via LEGIT, midnight hold capacity reset,
    # cross-session isolation, and 422 COMPILATION_FAILED semantics.
    inject("R_STOP_HOLD", {"when": {"fact": "event.amount", "op": "gte", "value": 100},
                           "decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False, "stop": True})
    inject("R_AFTER_STOP", {"when": {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                            "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True, "stop": False})
    inject("R_DISABLED", {"when": {"fact": "f.bills_20m", "op": "gte", "value": 0},
                          "decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False, "stop": False})
    inject("R_TIE_B", {"when": {"fact": "event.amount", "op": "gte", "value": 10},
                       "decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False, "stop": False})
    inject("R_TIE_A", {"when": {"fact": "event.amount", "op": "gte", "value": 10},
                       "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": False})
    inject("R_UNDEF", {"when": {"fact": "undefined.risk_score", "op": "gte", "value": 10},
                       "decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False, "stop": False})

    def start(sid, rules, cap=1):
        return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": mk_ts(23, 50), "received_at": mk_ts(23, 50),
                "config": {"night_start": mk_ts(23, 50), "night_end": mk_ts(4, 0, day=11),
                           "hold_capacity_per_hour": cap, "gap_timeout_ms": 1500,
                           "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                                        {"account_id": "A-2", "customer_id": "C-2", "balance": 500}],
                           "rules": {"version": "V1", "default": {"decision": "APPROVE", "reason": "NONE"},
                                     "rules": rules}}}

    def tr(sid, seq, h, m, amt, cp="A-2", rail="INTERNAL", day=10):
        t = mk_ts(h, m, day=day)
        return {"session_id": sid, "seq": seq, "type": "TRANSFER", "ts": t, "received_at": t,
                "customer": CUST1, "account_id": "A-1", "amount": amt, "rail": rail, "device_id": "D-1", "geo": "Dhaka",
                "counterparty": {"account_id": cp, "bank": "Byte", "name": "C2", "first_seen": None}}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=15) as c:
        # 1. stop=true still echoes facts of unreached enabled rule; disabled rule NOT echoed; undefined omitted
        s1 = "ISO1-" + uuid.uuid4().hex[:6]
        s2 = "ISO2-" + uuid.uuid4().hex[:6]
        await post(c, start(s1, [
            {"id": "R1", "priority": 1, "enabled": True, "text": "R_STOP_HOLD"},
            {"id": "R2", "priority": 2, "enabled": True, "text": "R_AFTER_STOP"},
            {"id": "R3", "priority": 3, "enabled": False, "text": "R_DISABLED"},
            {"id": "R4", "priority": 4, "enabled": True, "text": "R_UNDEF"},
        ], cap=1))
        st, b = await post(c, tr(s1, 2, 23, 55, 1000))
        check("stop echoes unreached enabled fact only",
              b["decision"] == "HOLD" and b["matched_rules"] == ["R1"]
              and b["facts"] == {"f.mins_since_sim_swap": None}, b)

        # INTERNAL held transfer: LEGIT verdict captures AND credits A-2; capacity still used for hour 23!
        await post(c, {"session_id": s1, "seq": 3, "type": "ANALYST_VERDICT",
                       "ts": mk_ts(23, 56), "received_at": mk_ts(23, 56), "ref_seq": 2, "verdict": "LEGIT"})
        st, b = await post(c, {"session_id": s1, "seq": 4, "type": "SALARY_CREDIT",
                               "ts": mk_ts(23, 57), "received_at": mk_ts(23, 57),
                               "customer": CUST2, "account_id": "A-2", "amount": 1, "source": "S"})
        check("LEGIT verdict credits INTERNAL receiver", b["balance_after"] == 500 + 1000 + 1, b)

        # Still hour 23: capacity never returns after verdict -> HOLD becomes APPROVE w/ HOLD_CAPACITY_EXCEEDED
        st, b = await post(c, tr(s1, 5, 23, 58, 200))
        check("capacity never returns in same hour",
              b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
              and b["matched_rules"] == ["R1"] and "f.mins_since_sim_swap" in b["facts"], b)

        # Hour 00 (next day Dhaka): fresh capacity -> HOLD succeeds!
        st, b = await post(c, tr(s1, 6, 0, 1, 200, day=11))
        check("midnight Dhaka hour resets hold capacity", b["decision"] == "HOLD", b)

        # 2. Priority tie-break by id code-point + multi-rule aggregation + session isolation
        await post(c, start(s2, [
            {"id": "R-B", "priority": 10, "enabled": True, "text": "R_TIE_B"},
            {"id": "R-A", "priority": 10, "enabled": True, "text": "R_TIE_A"},
        ], cap=5))
        st, b = await post(c, tr(s2, 2, 23, 55, 500, cp="X-1", rail="NPSB"))
        check("tie-break by id + multi-rule order + isolation",
              b["decision"] == "DECLINE" and b["matched_rules"] == ["R-A", "R-B"]
              and b["reason_codes"] == ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"]
              and b["balance_after"] == 10000, b)

        # 3. 422 COMPILATION_FAILED when uncompilable (no LLM key) on RULES_UPDATE preserves prior ruleset
        st, b = await post(c, {"session_id": s2, "seq": 3, "type": "RULES_UPDATE",
                               "ts": mk_ts(23, 56), "received_at": mk_ts(23, 56),
                               "rules": {"version": "V2", "default": {"decision": "APPROVE", "reason": "NONE"},
                                         "rules": [{"id": "NEW", "priority": 1, "enabled": True,
                                                    "text": "UNCACHED_RULE_TEST_" + uuid.uuid4().hex}]}})
        if not compiler._resolve_provider()[1]:
            check("422 on uncompilable RULES_UPDATE", (st, b) == (422, {"error": "COMPILATION_FAILED"}), (st, b))
            # Duplicate gets same 422, and previous ruleset still active on seq 4!
            st2, b2 = await post(c, tr(s2, 4, 23, 57, 500, cp="X-1", rail="NPSB"))
            check("previous ruleset stays active after 422",
                  st2 == 200 and b2["matched_rules"] == ["R-A", "R-B"], (st2, b2))


async def main():
    test_all_features_and_builtins()
    await test_integration()
    print("\nComprehensive test result: %d failures %s" % (len(FAILS), FAILS))
    if FAILS:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
