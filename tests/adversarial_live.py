"""5 adversarial hidden-night scenarios testing all 5 fraud families, near-duplicate features,
edge-case English phrasings, chaotic network/concurrency, and live compilation.

Usage:
  python -m tests.adversarial_live https://your-url
  python -m tests.adversarial_live                    # defaults to localhost:8000
"""
import asyncio
import json
import sys
import time
import uuid

import httpx

FAILS = []


def check(night, name, cond, detail=""):
    tag = "PASS" if cond else "FAIL"
    print("[%s] %-10s | %-48s %s" % (tag, night, name, "" if cond else "-> " + str(detail)))
    if not cond:
        FAILS.append((night, name, detail))


def mk_ts(h, m, s=0, day=10):
    return "2026-12-%02dT%02d:%02d:%02d+06:00" % (day, h, m, s)


async def post(c, ev):
    t0 = time.monotonic()
    r = await c.post("/decide", content=json.dumps(ev, ensure_ascii=False).encode("utf-8"))
    dt = time.monotonic() - t0
    return r.status_code, r.json(), dt


def start(sid, rules, accounts, cap=5, default=None):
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


C1 = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 600,
      "last_active_days": 1, "avg_monthly_out": 20000, "home_geo": "Dhaka"}
C2 = {"id": "C-2", "segment": "BUSINESS", "age_band": "36-45", "account_age_days": 800,
      "last_active_days": 2, "avg_monthly_out": 50000, "home_geo": "Chittagong"}
C3 = {"id": "C-3", "segment": "ELDERLY", "age_band": "60+", "account_age_days": 1500,
      "last_active_days": 240, "avg_monthly_out": 10000, "home_geo": "Sylhet"}
CM = {"id": "C-M", "segment": "GENERAL", "age_band": "18-25", "account_age_days": 30,
      "last_active_days": 0, "avg_monthly_out": 5000, "home_geo": "Dhaka"}


# ================================================================== NIGHT 1: ATO + mid-night RULES_UPDATE reading prior history
async def night_1_ato(c):
    sid = "ADV1-" + uuid.uuid4().hex[:6]
    accts = [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}]
    st, b, dt = await post(c, start(sid, [], accts))
    check("Night-1", "SESSION_START empty rules (<8s)", st == 200 and dt < 8.0, (st, dt))

    # Prior events BEFORE rules update
    for seq, ev in [
        (2, {"session_id": sid, "seq": 2, "type": "LOGIN", "ts": mk_ts(22, 10), "received_at": mk_ts(22, 10),
             "customer": C1, "device_id": "D-bad", "geo": "Khulna", "success": False}),
        (3, {"session_id": sid, "seq": 3, "type": "LOGIN", "ts": mk_ts(22, 15), "received_at": mk_ts(22, 15),
             "customer": C1, "device_id": "D-bad", "geo": "Khulna", "success": False}),
        (4, {"session_id": sid, "seq": 4, "type": "DEVICE_CHANGE", "ts": mk_ts(22, 18), "received_at": mk_ts(22, 18),
             "customer": C1, "old_device_id": "D-old", "new_device_id": "D-new"}),
        (5, {"session_id": sid, "seq": 5, "type": "PASSWORD_RESET", "ts": mk_ts(22, 20, 30), "received_at": mk_ts(22, 20, 30),
             "customer": C1, "device_id": "D-new", "method": "CALL_CENTER"}),
        (6, {"session_id": sid, "seq": 6, "type": "BENEFICIARY_ADD", "ts": mk_ts(22, 22, 45), "received_at": mk_ts(22, 22, 45),
             "customer": C1, "beneficiary": {"account_id": "X-mule", "bank": "Other", "name": "Mule"}}),
    ]:
        await post(c, ev)

    # Mid-night RULES_UPDATE reading 6 features from history BEFORE this update
    ru = {
        "session_id": sid, "seq": 7, "type": "RULES_UPDATE", "ts": mk_ts(22, 25), "received_at": mk_ts(22, 25),
        "rules": {
            "version": "R-ATO-LIVE",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-RESET-BEN", "priority": 10, "enabled": True,
                    "text": (
                        'Decline it as an account takeover and freeze the account when all of these: '
                        'the reset method of the latest earlier password reset of the same customer is one of these: "CALL_CENTER", '
                        'the new device of the latest earlier device change of the same customer is equal to "D-new", '
                        'whole minutes since the latest earlier device change of the same customer is 15 or less, '
                        'whole minutes since the latest earlier password reset of the same customer is 10 or less, '
                        'and full minutes since this customer last added this payee as a beneficiary is 5 or less. '
                        "Don't check any further rules."
                    ),
                },
                {
                    "id": "R-DEV-FAIL", "priority": 20, "enabled": True,
                    "text": (
                        "If the number of earlier failed logins of the same device in the 30 minutes before this event "
                        "(not counting this one) is 2 or more, hold it for the analysts as an account takeover, and keep checking the rest."
                    ),
                },
            ],
        },
    }
    st, b, dt = await post(c, ru)
    check("Night-1", "Mid-night RULES_UPDATE compiles (<8s)", st == 200 and dt < 8.0, (st, b, round(dt, 2)))

    # seq 8 at 22:28:00: mins_since_device_change=10, mins_since_reset=7 (7m30s->7), mins_since_ben_add=5 (5m15s->5), dev_fail_30m=2 on D-bad!
    st, b, _ = await post(c, {
        "session_id": sid, "seq": 8, "type": "TRANSFER", "ts": mk_ts(22, 28, 0), "received_at": mk_ts(22, 28, 0),
        "customer": C1, "account_id": "A-1", "amount": 15000, "rail": "RTGS", "device_id": "D-bad", "geo": "Khulna",
        "counterparty": {"account_id": "X-mule", "bank": "Other", "name": "Mule", "first_seen": None},
    })
    expected_facts = {
        "f.last_reset_method": "CALL_CENTER",
        "f.new_device": "D-new",
        "f.mins_since_device_change": 10,
        "f.mins_since_reset": 7,
        "counterparty.mins_since_beneficiary_add": 5,
        "f.dev_fail_30m": 2,
    }
    check("Night-1", "ATO rule matches + freezes + echoes ALL 6 facts (incl R-DEV-FAIL)",
          b["decision"] == "DECLINE" and b["matched_rules"] == ["R-RESET-BEN"]
          and b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
          and b["facts"] == expected_facts, b)


# ================================================================== NIGHT 2: Mule chain + near-duplicate inc/excl features
async def night_2_mule(c):
    sid = "ADV2-" + uuid.uuid4().hex[:6]
    accts = [
        {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
        {"account_id": "A-2", "customer_id": "C-2", "balance": 100000},
        {"account_id": "A-3", "customer_id": "C-3", "balance": 100000},
        {"account_id": "A-M", "customer_id": "C-M", "balance": 0},
    ]
    rules = [
        {
            "id": "R-MULE-FANIN", "priority": 10, "enabled": True,
            "text": (
                "If all of these: "
                "the number of different sender accounts among earlier transfers to the same payee account in the 15 minutes before this event (including the current event if it qualifies) is 3 or more, "
                "the number of different sender accounts among earlier transfers to the same payee account in the 30 minutes before this event (including the current event if it qualifies) is 3 or more, "
                "the number of different sender accounts among earlier transfers to the same payee account in the 60 minutes before this event (including the current event if it qualifies) is 3 or more, "
                "and the number of different sender accounts among earlier transfers to the same payee account in the 60 minutes before this event (not counting the current event) is 2 or more, "
                "then hold it for the analysts as mule activity, and keep checking the rest."
            ),
        },
        {
            "id": "R-MULE-CASHOUT", "priority": 20, "enabled": True,
            "text": (
                "If both the number of different MFS agents among earlier MFS cash-outs of the same account in the 90 minutes before this event (including the current event if it qualifies) is 2 or more "
                "and the sum of amounts over earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before this event (including the current event if it qualifies) is 20000 Taka or more, "
                "then decline it as mule activity, and don't check any further rules."
            ),
        },
        {
            "id": "R-OUT-SUM-EXCL", "priority": 30, "enabled": True,
            "text": (
                "If the sum of amounts over earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before this event (not counting the current event) is 50000 Taka or more, "
                "hold it for the analysts as mule activity, and keep checking the rest."
            ),
        },
    ]
    st, b, dt = await post(c, start(sid, rules, accts, cap=5))
    check("Night-2", "Compile mule near-duplicate rules (<8s)", st == 200 and dt < 8.0, (st, b, round(dt, 2)))

    # A-1 -> A-M (INTERNAL 15000) & A-2 -> A-M (INTERNAL 15000): both approved -> A-M has 30000
    await post(c, {"session_id": sid, "seq": 2, "type": "TRANSFER", "ts": mk_ts(22, 5), "received_at": mk_ts(22, 5),
                   "customer": C1, "account_id": "A-1", "amount": 15000, "rail": "INTERNAL", "device_id": "D-1", "geo": "Dhaka",
                   "counterparty": {"account_id": "A-M", "bank": "Byte", "name": "M", "first_seen": None}})
    await post(c, {"session_id": sid, "seq": 3, "type": "TRANSFER", "ts": mk_ts(22, 8), "received_at": mk_ts(22, 8),
                   "customer": C2, "account_id": "A-2", "amount": 15000, "rail": "INTERNAL", "device_id": "D-2", "geo": "Dhaka",
                   "counterparty": {"account_id": "A-M", "bank": "Byte", "name": "M", "first_seen": None}})
    # A-3 -> A-M (3rd distinct sender within 15m -> R-MULE-FANIN triggers!)
    st, b, _ = await post(c, {"session_id": sid, "seq": 4, "type": "TRANSFER", "ts": mk_ts(22, 12), "received_at": mk_ts(22, 12),
                              "customer": C3, "account_id": "A-3", "amount": 5000, "rail": "INTERNAL", "device_id": "D-3", "geo": "Dhaka",
                              "counterparty": {"account_id": "A-M", "bank": "Byte", "name": "M", "first_seen": None}})
    check("Night-2", "Fan-in triggers: senders_15m=3, cp_senders_30m=3, senders_to_cp_60m=3, payers_60m=2",
          b["decision"] == "HOLD" and b["matched_rules"] == ["R-MULE-FANIN"]
          and b["facts"].get("f.senders_15m") == 3
          and b["facts"].get("f.cp_senders_30m") == 3
          and b["facts"].get("f.senders_to_cp_60m") == 3
          and b["facts"].get("f.payers_60m") == 2, b)

    # A-M cashes out 12000 at AG-1 (approved; agents_90m=1, out_sum_30m_inc=12000, out_sum_30m=0)
    st, b, _ = await post(c, {"session_id": sid, "seq": 5, "type": "MFS_CASHOUT", "ts": mk_ts(22, 15), "received_at": mk_ts(22, 15),
                              "customer": CM, "account_id": "A-M", "amount": 12000, "agent_id": "AG-1", "geo": "Dhaka"})
    check("Night-2", "Mule 1st cashout: agents_90m=1, out_sum_30m_inc=12000, out_sum_30m=0, balance=18000",
          b["decision"] == "APPROVE" and b["balance_after"] == 18000
          and b["facts"].get("f.agents_90m") == 1
          and b["facts"].get("f.out_sum_30m_inc") == 12000
          and b["facts"].get("f.out_sum_30m") == 0
          and b["facts"].get("f.payers_60m") is None, b)

    # A-M cashes out 10000 at AG-2 (agents_90m=2, out_sum_30m_inc=22000, out_sum_30m=12000 -> R-MULE-CASHOUT declines!)
    st, b, _ = await post(c, {"session_id": sid, "seq": 6, "type": "MFS_CASHOUT", "ts": mk_ts(22, 18), "received_at": mk_ts(22, 18),
                              "customer": CM, "account_id": "A-M", "amount": 10000, "agent_id": "AG-2", "geo": "Dhaka"})
    check("Night-2", "Mule 2nd cashout declined: agents_90m=2, out_sum_30m_inc=22000, out_sum_30m=12000",
          b["decision"] == "DECLINE" and b["matched_rules"] == ["R-MULE-CASHOUT"]
          and b["facts"].get("f.agents_90m") == 2
          and b["facts"].get("f.out_sum_30m_inc") == 22000
          and b["facts"].get("f.out_sum_30m") == 12000, b)


# ================================================================== NIGHT 3: Card testing + irregular names + empty all/in + is_missing
async def night_3_card(c):
    sid = "ADV3-" + uuid.uuid4().hex[:6]
    accts = [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}]
    rules = [
        {
            "id": "R-CARD-TEST", "priority": 10, "enabled": True,
            "text": (
                "Decline it as card testing and don't check any further rules when all of these: "
                "it is a card payment, "
                "the card was used online, "
                "the number of earlier card payments of the same card in the 5 minutes before this event (not counting this one) is 2 or more, "
                "the number of earlier card payments of the same card whose amount is 100 or less in the 10 minutes before this event (not counting this one) is 2 or more, "
                "the largest amount among earlier card payments of the same card in the 30 minutes before this event (not counting this one) is 100 or less, "
                "and the largest amount among earlier card payments of the same card in the 120 minutes before this event (including the current event if it qualifies) is 5000 or more."
            ),
        },
        {
            "id": "R-EMPTY-IN", "priority": 20, "enabled": True,
            "text": "If the merchant's category is one of an empty list of values, which is never true, decline it as card testing, and keep checking the rest.",
        },
        {
            "id": "R-MISSING-MEMO", "priority": 30, "enabled": True,
            "text": "If both the memo is missing or null and all of an empty list of conditions are met, which is always true, hold it for the analysts with no fraud reason, and keep checking the rest.",
        },
    ]
    st, b, dt = await post(c, start(sid, rules, accts, cap=5))
    check("Night-3", "Compile card testing + empty all/in + is_missing (<8s)", st == 200 and dt < 8.0, (st, b, round(dt, 2)))

    # 2 small probe charges (50, 100) -> memo is missing on CARD_TXN, so R-MISSING-MEMO holds them!
    for seq, m, amt in [(2, 1, 50), (3, 3, 100)]:
        st, b, _ = await post(c, {
            "session_id": sid, "seq": seq, "type": "CARD_TXN", "ts": mk_ts(22, m), "received_at": mk_ts(22, m),
            "customer": C1, "account_id": "A-1", "amount": amt, "card_id": "CRD-9",
            "merchant": {"id": "M1", "category": "ELECTRONICS", "country": "BD"}, "entry_mode": "ONLINE",
        })
        check("Night-3", "Small card charge seq=%d hits R-MISSING-MEMO (empty all=true)" % seq,
              b["decision"] == "HOLD" and b["matched_rules"] == ["R-MISSING-MEMO"] and b["reason_codes"] == ["NONE"], b)

    # 3rd charge: 8000 Taka at 22:05 (within 5m of 22:01 & 22:03!) -> R-CARD-TEST declines!
    st, b, _ = await post(c, {
        "session_id": sid, "seq": 4, "type": "CARD_TXN", "ts": mk_ts(22, 5), "received_at": mk_ts(22, 5),
        "customer": C1, "account_id": "A-1", "amount": 8000, "card_id": "CRD-9",
        "merchant": {"id": "M1", "category": "ELECTRONICS", "country": "BD"}, "entry_mode": "ONLINE",
    })
    check("Night-3", "Large card charge declines: card_cnt_5m=2, small_card_10m=2, max_30m=100, max_120m=8000",
          b["decision"] == "DECLINE" and b["matched_rules"] == ["R-CARD-TEST"]
          and b["facts"].get("f.card_cnt_5m") == 2
          and b["facts"].get("f.small_card_10m") == 2
          and b["facts"].get("f.card_max_30m") == 100
          and b["facts"].get("f.card_max_120m") == 8000, b)

    # Empty string memo "" on TRANSFER is PRESENT (NOT missing -> R-MISSING-MEMO must NOT match!)
    st, b, _ = await post(c, {
        "session_id": sid, "seq": 5, "type": "TRANSFER", "ts": mk_ts(22, 6), "received_at": mk_ts(22, 6),
        "customer": C1, "account_id": "A-1", "amount": 500, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": "2026-12-01"}, "memo": "",
    })
    check("Night-3", 'Empty string memo "" is present (not is_missing)',
          b["decision"] == "APPROVE" and b["matched_rules"] == [], b)


# ================================================================== NIGHT 4: Dormant + Bangla last_out_memo + first_seen_days + cust_amt_60m + out_new_sum_90m
async def night_4_dormant_scam(c):
    sid = "ADV4-" + uuid.uuid4().hex[:6]
    accts = [{"account_id": "A-3", "customer_id": "C-3", "balance": 80000}]
    rules = [
        {
            "id": "R-DORMANT", "priority": 10, "enabled": True,
            "text": (
                "If all of these: "
                "the customer was last active 180 or more days before tonight, "
                "the customer's available balance just before this event is 50000 Taka or more, "
                "the Dhaka clock hour is 3 or less, "
                "the amount as a percentage of the customer's average monthly outgoing is 200 or more, "
                "and how many days ago on a Dhaka calendar the customer first paid this payee is 2 or less, "
                "then hold it for the analysts as a dormant reactivation, and keep checking the rest."
            ),
        },
        {
            "id": "R-MEMO-SUM", "priority": 20, "enabled": True,
            "text": (
                'If both the memo of the latest earlier transfer or MFS cash-out of the same account contains any of these, ignoring case: "লটারি", "lottery" '
                'and the sum of amounts over earlier transfers to payees never paid before of the same account in the 90 minutes before this event (not counting this one) is 10000 Taka or more, '
                'and the sum of amounts over earlier transfers or logins of the same customer in the 60 minutes before this event (not counting this one) is 10000 Taka or more, '
                'then decline it as a social engineering scam, and don\'t check any further rules.'
            ),
        },
    ]
    st, b, dt = await post(c, start(sid, rules, accts, cap=5))
    check("Night-4", "Compile dormant + Bangla last_out_memo + cust_amt_60m (<8s)", st == 200 and dt < 8.0, (st, b, round(dt, 2)))

    # seq 2 (23:50 day 10): TRANSFER 12000 to new payee (first_seen=null), memo="first"
    await post(c, {"session_id": sid, "seq": 2, "type": "TRANSFER", "ts": mk_ts(23, 50), "received_at": mk_ts(23, 50),
                   "customer": C3, "account_id": "A-3", "amount": 12000, "rail": "NPSB", "device_id": "D-3", "geo": "Sylhet",
                   "counterparty": {"account_id": "X-NEW", "bank": "B", "name": "N", "first_seen": None}, "memo": "first"})
    # seq 3 (23:55 day 10): MFS_CASHOUT 5000 with Bangla memo "লটারি পুরস্কার"
    await post(c, {"session_id": sid, "seq": 3, "type": "MFS_CASHOUT", "ts": mk_ts(23, 55), "received_at": mk_ts(23, 55),
                   "customer": C3, "account_id": "A-3", "amount": 5000, "agent_id": "AG-1", "geo": "Sylhet", "memo": "লটারি পুরস্কার"})
    # seq 4 (00:10 day 11): TRANSFER 20000 (200% of avg 10000!), balance_before=63000, hour=0, first_seen=2026-12-09 (2 days ago in Dhaka!)
    # BOTH R-DORMANT (HOLD) and R-MEMO-SUM (DECLINE) match -> final DECLINE, reason_codes=["DORMANT_REACTIVATION", "SOCIAL_ENGINEERING_SCAM"]!
    st, b, _ = await post(c, {"session_id": sid, "seq": 4, "type": "TRANSFER", "ts": mk_ts(0, 10, day=11), "received_at": mk_ts(0, 10, day=11),
                              "customer": C3, "account_id": "A-3", "amount": 20000, "rail": "NPSB", "device_id": "D-3", "geo": "Sylhet",
                              "counterparty": {"account_id": "X-OLD", "bank": "B", "name": "N", "first_seen": "2026-12-09"}, "memo": "clean"})
    check("Night-4", "Both R-DORMANT + R-MEMO-SUM match across Dhaka midnight w/ exact facts",
          b["decision"] == "DECLINE"
          and b["matched_rules"] == ["R-DORMANT", "R-MEMO-SUM"]
          and b["reason_codes"] == ["DORMANT_REACTIVATION", "SOCIAL_ENGINEERING_SCAM"]
          and b["facts"].get("account.balance") == 63000
          and b["facts"].get("txn.hour") == 0
          and b["facts"].get("txn.amount_pct_of_monthly_avg") == 200
          and b["facts"].get("counterparty.first_seen_days") == 2
          and b["facts"].get("f.last_out_memo") == "লটারি পুরস্কার"
          and b["facts"].get("f.out_new_sum_90m") == 12000
          and b["facts"].get("f.cust_amt_60m") == 12000, b)


# ================================================================== NIGHT 5: Chaotic OOO + dropped SIM_SWAP + concurrent dup + 20-bill rush
async def night_5_chaos(c):
    sid = "ADV5-" + uuid.uuid4().hex[:6]
    accts = [{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}]
    rules = [
        {
            "id": "R-SIM", "priority": 10, "enabled": True,
            "text": "If the customer's SIM was swapped 60 minutes ago or less, decline it as an account takeover, and don't check any further rules.",
        },
        {
            "id": "R-BILLS", "priority": 20, "enabled": True,
            "text": "If the number of earlier bill payments of the same account in the 20 minutes before this event (not counting this one) is 3 or more, hold it for the analysts as mule activity, and keep checking the rest.",
        },
    ]
    st, b, dt = await post(c, start(sid, rules, accts, cap=2))
    check("Night-5", "Compile chaos ruleset (<8s)", st == 200 and dt < 8.0, (st, b, round(dt, 2)))

    # seq 2 (SIM_SWAP) is DROPPED! Send seq 3 (TRANSFER 100) AND an in-flight duplicate of seq 3 concurrently!
    ev3 = {"session_id": sid, "seq": 3, "type": "TRANSFER", "ts": mk_ts(22, 5), "received_at": mk_ts(22, 5),
           "customer": C1, "account_id": "A-1", "amount": 100, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
           "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None}}

    async def delayed_dup():
        await asyncio.sleep(0.3)
        return await post(c, ev3)

    t0 = time.monotonic()
    r3a, r3b = await asyncio.gather(post(c, ev3), delayed_dup())
    dt = time.monotonic() - t0
    check("Night-5", "Dropped SIM_SWAP: seq 3 + in-flight dup both get identical APPROVE (~1.5s)",
          r3a[0] == 200 and r3b[0] == 200 and r3a[1] == r3b[1]
          and r3a[1]["decision"] == "APPROVE"
          and r3a[1]["facts"].get("f.mins_since_sim_swap") is None
          and 1.3 <= dt <= 3.5, (r3a, r3b, round(dt, 2)))

    # Late arrival of dropped seq 2 -> 409 STALE_SEQ
    st, b, _ = await post(c, {"session_id": sid, "seq": 2, "type": "SIM_SWAP",
                              "ts": mk_ts(22, 1), "received_at": mk_ts(22, 10), "customer": C1})
    check("Night-5", "Late dropped SIM_SWAP returns 409 STALE_SEQ", (st, b) == (409, {"error": "STALE_SEQ"}), (st, b))

    # 20 concurrent BILL_PAY of 100 each (balance=900 -> 9 can succeed; first 3 APPROVE, next 2 HOLD, next 4 HOLD_CAPACITY_EXCEEDED->APPROVE, last 11 INSUFFICIENT_FUNDS!)
    bills = [{
        "session_id": sid, "seq": 4 + k, "type": "BILL_PAY",
        "ts": mk_ts(22, 6 + k // 10, k % 10), "received_at": mk_ts(22, 6 + k // 10, k % 10),
        "customer": C1, "account_id": "A-1", "amount": 100, "biller_category": "ELECTRICITY",
    } for k in range(20)]
    res = await asyncio.gather(*[post(c, e) for e in reversed(bills)])
    decs = [b["decision"] for _, b, _ in res]
    rcodes = [tuple(b["reason_codes"]) for _, b, _ in res]
    check("Night-5", "20 concurrent BILL_PAY: 3 plain APPROVE, 2 HOLD, 4 HOLD_CAP_EXCEEDED, 11 INSUFF_FUNDS",
          decs.count("HOLD") == 2
          and rcodes.count(("NONE",)) == 3
          and rcodes.count(("HOLD_CAPACITY_EXCEEDED",)) == 4
          and rcodes.count(("INSUFFICIENT_FUNDS",)) == 11,
          {"decs": {k: decs.count(k) for k in set(decs)}, "rcodes": {k: rcodes.count(k) for k in set(rcodes)}})


async def main():
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    print("Running 5 ADVERSARIAL LIVE NIGHTS against:", url)
    t0 = time.monotonic()
    async with httpx.AsyncClient(base_url=url, timeout=15) as c:
        await night_1_ato(c)
        await night_2_mule(c)
        await night_3_card(c)
        await night_4_dormant_scam(c)
        await night_5_chaos(c)
    print("\n============================================================")
    print("ADVERSARIAL LIVE RESULT: %d/%d PASSED in %.2fs" % (17 - len(FAILS), 17, time.monotonic() - t0))
    print("============================================================")
    if FAILS:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
