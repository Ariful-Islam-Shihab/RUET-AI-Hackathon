"""Live LLM rule compiler benchmark & accuracy test (clears compile cache first!).

Usage:
  python -m tests.test_compiler_live
"""
import asyncio
import json
import time

from app import compiler

# 12 diverse test rules covering Night 0 + every tricky §1.7 convention
TEST_CASES = [
    (
        "R-ATO-02-V1",
        "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid "
        "before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent "
        "1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes "
        "before this one, then decline it as an account takeover, freeze the account, and don't check any further rules.",
        {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True, "stop": True},
        {"f.mins_since_sim_swap", "counterparty.is_new", "event.amount", "f.out_count_10m"},
    ),
    (
        "R-ATO-03",
        "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was "
        "swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.",
        {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": False},
        {"f.failed_logins_45m", "f.mins_since_sim_swap"},
    ),
    (
        "R-MULE-INC-VS-EXCL",
        "Hold it for the analysts as mule activity when both of these are true: the number of different sender accounts "
        "among earlier transfers to the same payee account in the 60 minutes before this event (including the current "
        "event if it qualifies) is 3 or more, and the number of different sender accounts among earlier transfers to "
        "the same payee account in the 60 minutes before this event (not counting the current event) is at least 2. "
        "Keep checking the rest.",
        {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False, "stop": False},
        {"f.senders_to_cp_60m", "f.payers_60m"},
    ),
    (
        "R-CARD-IRREGULAR",
        "Decline it as card testing and don't check any further rules if all of these: it is a card payment, the number "
        "of earlier card payments of the same card in the 15 minutes before this event (not counting this one) is more "
        "than 3, and the number of earlier card payments of the same card whose amount is 100 or less in the 10 minutes "
        "before this event (not counting this one) is 2 or more.",
        {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False, "stop": True},
        {"event.type", "f.card_txn_15m", "f.small_card_10m"},
    ),
    (
        "R-SCAM-BANGLA",
        'If the customer is aged 60 or more and belongs to elderly customers, and the memo contains any of these, '
        'ignoring case: "বিকাশ জরুরি", "urgent otp", "Cash", hold it for the analysts as a social engineering scam, '
        'and keep checking the rest.',
        {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False, "stop": False},
        {"event.customer.age_band", "event.customer.segment", "event.memo"},
    ),
    (
        "R-TYPE-MISMATCH-NOT",
        'If it is not the case that whether the payee is new equals the number 1, and the merchant\'s country is none '
        'of these: "BD", approve it with no fraud reason, and don\'t check any further rules.',
        {"decision": "APPROVE", "reason": "NONE", "freeze": False, "stop": True},
        {"counterparty.is_new", "event.merchant.country"},
    ),
    (
        "R-UNDEF-WINDOW",
        "If the customer has failed to log in 3 or more times in the 12 minutes before this event, decline it as an "
        "account takeover, and keep checking the rest.",
        {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": False},
        None,  # MUST use undefined.*, NOT f.failed_logins_20m!
    ),
    (
        "R-DORMANT",
        "If the customer was last active 180 or more days before tonight, the amount as a percentage of their average "
        "monthly outgoing is more than 300, and the event was not made from the customer's usual city, decline it as "
        "a dormant reactivation, freeze the account, and don't check any further rules.",
        {"decision": "DECLINE", "reason": "DORMANT_REACTIVATION", "freeze": True, "stop": True},
        {"event.customer.last_active_days", "txn.amount_pct_of_monthly_avg", "txn.geo_is_home"},
    ),
]


def _all_facts(cond, out):
    if type(cond) is not dict:
        return
    for k in ("all", "any"):
        for c in (cond.get(k) or []):
            _all_facts(c, out)
    if "not" in cond:
        _all_facts(cond["not"], out)
    if "fact" in cond:
        out.add(cond["fact"])


async def main():
    print("Active LLM:", compiler.provider_summary())
    compiler.clear_cache()
    rs_in = {
        "version": "BENCH-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": rid, "priority": i * 10, "enabled": True, "text": txt}
                  for i, (rid, txt, _, _) in enumerate(TEST_CASES)],
    }
    t0 = time.monotonic()
    rs = await compiler.compile_ruleset(rs_in, deadline=t0 + 15.0)
    dt = time.monotonic() - t0
    print("Compiled %d rules in %.2fs (complete=%s)\n" % (len(TEST_CASES), dt, rs["complete"]))
    by_id = {r["id"]: r for r in rs["rules"]}
    fails = 0
    for rid, _, exp_out, exp_facts in TEST_CASES:
        r = by_id[rid]
        got_facts = set()
        _all_facts(r["when"], got_facts)
        out_ok = all(r[k] == v for k, v in exp_out.items())
        if exp_facts is None:
            facts_ok = any(f.startswith("undefined.") for f in got_facts) and not any(f.startswith("f.") for f in got_facts)
        else:
            facts_ok = got_facts == exp_facts
        ok = out_ok and facts_ok
        if not ok:
            fails += 1
        print("%s %-20s facts=%s" % ("PASS" if ok else "FAIL", rid, sorted(got_facts)))
        if not ok:
            print("   GOT :", json.dumps(r, ensure_ascii=False))
            print("   WANT: outcome=%s facts=%s" % (exp_out, exp_facts))
    print("\nSummary: %d/%d passed in %.2fs" % (len(TEST_CASES) - fails, len(TEST_CASES), dt))


if __name__ == "__main__":
    asyncio.run(main())
