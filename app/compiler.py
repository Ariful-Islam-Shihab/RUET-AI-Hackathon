"""English rule text -> compiled rule (Rule Language §1.7, §1.8).

- Translates spoken English conditions via a fast LLM (Gemini / OpenAI / Anthropic / OpenRouter / Groq)
  with the full 93-keyword table, §1.7 conventions, and near-duplicate disambiguation in the prompt.
- Auto-loads `.env` if present and auto-detects standard API key environment variables.
- Strictly validates compiled ASTs (valid keywords, strict operator/value types, verbatim quoted strings)
  and performs a targeted repair retry if the LLM hallucinates an invalid keyword or alters a literal.
- Cross-checks fixed outcome words (§1.7) deterministically.
- Caches compiled rule ASTs globally by rule text and parallelizes large rulesets in chunks.
"""
import asyncio
import difflib
import json
import logging
import os
import pathlib
import re
import time

import httpx

from .engine import collect_facts
from .features import EVENT_FIELDS, KNOWN, describe_features

log = logging.getLogger("compiler")

DECISIONS = ("APPROVE", "HOLD", "DECLINE")
REASONS = ("ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE")
OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}

DEFAULT_MODELS = {
    "gemini": "gemini-3-flash-preview",
    "openai": "gpt-4.1-mini",
    "anthropic": "claude-haiku-4-5",
    "openrouter": "google/gemini-3-flash-preview",
    "groq": "llama-3.3-70b-versatile",
}
GEMINI_FALLBACK_MODELS = ("gemini-3-flash-preview", "gemini-3.5-flash-lite", "gemini-flash-lite-latest")
OPENAI_BASES = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
}


def _load_dotenv():
    for base in (pathlib.Path.cwd(), pathlib.Path(__file__).resolve().parent.parent):
        p = base / ".env"
        if p.is_file():
            for raw in p.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
            break


_load_dotenv()


def _resolve_provider():
    p = os.environ.get("LLM_PROVIDER", "").strip().lower()
    k = os.environ.get("LLM_API_KEY", "").strip()
    m = os.environ.get("LLM_MODEL", "").strip()
    u = os.environ.get("LLM_BASE_URL", "").strip()
    if p and k:
        return p, k, m or DEFAULT_MODELS.get(p, ""), u
    for env_key, prov in (
        ("GEMINI_API_KEY", "gemini"),
        ("GOOGLE_API_KEY", "gemini"),
        ("OPENAI_API_KEY", "openai"),
        ("ANTHROPIC_API_KEY", "anthropic"),
        ("OPENROUTER_API_KEY", "openrouter"),
        ("GROQ_API_KEY", "groq"),
    ):
        val = os.environ.get(env_key, "").strip()
        if val:
            return prov, val, m or DEFAULT_MODELS[prov], u
    return "", "", "", ""


def _resolve_fallback():
    p = os.environ.get("FALLBACK_LLM_PROVIDER", "").strip().lower()
    k = os.environ.get("FALLBACK_LLM_API_KEY", "").strip()
    m = os.environ.get("FALLBACK_LLM_MODEL", "").strip()
    u = os.environ.get("FALLBACK_LLM_BASE_URL", "").strip()
    if p and k:
        return p, k, m or DEFAULT_MODELS.get(p, ""), u
    return "", "", "", ""


BUDGET_S = float(os.environ.get("COMPILE_BUDGET_S", "6.8"))
CHUNK_SIZE = int(os.environ.get("COMPILE_CHUNK_SIZE", "12"))

EVENT_FIELD_DOC = """event.type (event type keyword), event.amount (whole Taka), event.account_id (customer's own account),
event.customer.id, event.customer.segment (STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL),
event.customer.age_band ("18-25","26-35","36-45","46-59","60+"), event.customer.account_age_days,
event.customer.last_active_days (days since last active before tonight), event.customer.avg_monthly_out,
event.customer.home_geo (usual city/district), event.geo (where this event was made), event.device_id,
event.rail (NPSB, BEFTN, RTGS, INTERNAL), event.memo (free text on transfer / MFS cash-out),
event.counterparty.account_id, event.counterparty.bank, event.counterparty.name,
event.counterparty.first_seen (date this customer first paid this payee, or null),
event.agent_id (MFS agent), event.card_id, event.merchant.id, event.merchant.category (e.g. GROCERY),
event.merchant.country (e.g. BD), event.entry_mode (ONLINE, POS), event.biller_category (e.g. ELECTRICITY),
event.source (who paid the salary), event.source_country (where a remittance came from),
event.success (login worked, boolean), event.old_device_id, event.new_device_id,
event.method (password reset method, e.g. SMS_OTP, CALL_CENTER), event.beneficiary.account_id,
event.beneficiary.bank, event.beneficiary.name, event.ref_seq, event.verdict (FRAUD, LEGIT)"""

BUILTIN_DOC = """account.balance : available balance the customer could still spend from the account just before this event (integer)
txn.hour : hour on a Dhaka clock when the event happened, 0-23 (integer)
txn.geo_is_home : whether the event's geo/location is exactly the customer's home geo/usual city (boolean)
txn.amount_pct_of_monthly_avg : floor(amount x 100 / max(1, avg_monthly_out)) (integer) = amount as a percentage of average monthly outgoing
counterparty.is_new : whether this is a transfer to a payee this customer has never paid before (boolean)
counterparty.first_seen_days : how many calendar days ago (Dhaka) the customer first paid this payee (integer)
counterparty.confirmed_fraud : whether the bank's analysts have confirmed this payee as a fraudster (boolean)
counterparty.mins_since_beneficiary_add : full minutes since this customer last added this payee as a beneficiary (integer)"""

SYSTEM_PROMPT = """You compile a bank risk desk's spoken English fraud rules into an exact JSON rule language.
Return ONLY a JSON object:
{"rules": [{"id": "...", "when": <condition>, "decision": "...", "reason": "...", "freeze": bool, "stop": bool}, ...]}
with one entry per input rule, exact same ids.

CONDITION LANGUAGE
condition = {"fact": <keyword>, "op": <operator>, "value": <value>}
          | {"all": [condition, ...]}
          | {"any": [condition, ...]}
          | {"not": condition}
operators:
- eq, neq: same JSON type as the fact (exact case-sensitive string comparison)
- gt, gte, lt, lte: integer numeric comparison
- in, not_in: array (preserve exact element order; use array even for a single-element list!)
- contains_any: array of strings (case-insensitive substring match)
- is_missing: value is null (true when fact is missing or null)
decision: APPROVE | HOLD | DECLINE
reason: ACCOUNT_TAKEOVER | MULE_ACTIVITY | SOCIAL_ENGINEERING_SCAM | CARD_TESTING | DORMANT_REACTIVATION | NONE

HOW THE DESK SPEAKS (strict conventions)
1. EXACT KEYWORD MATCHING: Every fact/feature is named by meaning. Match ALL 5 dimensions:
   (a) aggregation (count / sum / max / distinct / latest / minutes since),
   (b) event types, (c) filter, (d) shared key (same account / customer / card / device / payee account),
   (e) window in minutes AND whether the current event ALSO counts!
   WATCH IRREGULAR NAMES & NEAR-DUPLICATES:
   - f.payers_60m (60m, current does NOT count) vs f.senders_to_cp_60m (60m, current ALSO counts) vs f.cp_senders_30m (30m, current ALSO counts) vs f.senders_15m (15m, current ALSO counts).
   - f.out_sum_30m (30m, current does NOT count) vs f.out_sum_30m_inc (30m, current ALSO counts).
   - f.card_max_30m (30m, current does NOT count) vs f.card_max_120m (120m, current ALSO counts).
   - Card counts: f.card_cnt_5m (5m), f.card_count_10m (10m), f.card_txn_15m (15m), f.card_30m (30m).
   - Failed logins (same customer): f.failed_logins_20m (20m), f.failed_25m (25m), f.failed_logins_30m (30m), f.failed_logins_45m (45m), f.failed_logins_60m (60m).
   - Outgoing counts (same account): f.out_count_10m/15m/20m/25m/30m, f.out_cnt_60m (60m).
   - MFS cash-out counts: f.cashouts_10m (10m, same account) vs f.cash_count_60m (60m, same customer).
   - Last memo: f.last_memo (TRANSFER only) vs f.last_out_memo (TRANSFER or MFS_CASHOUT).
   - "Outgoing payments (transfers, MFS cash-outs, card payments or bill payments)" = TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY.
2. UNDEFINED / UNLISTED FACTS: If the text mentions ANY metric, field, or window NOT in the keyword tables below (e.g. a risk score, failed logins in 10 minutes, card payments in 45 minutes), emit "fact": "undefined.<short_snake_name>". NEVER approximate or pick a nearby window/keyword!
3. NUMBERS & QUOTED STRINGS: Numbers are exact JSON integers (negative allowed). Double-quoted strings ("Cash", "GROCERY", Bangla text) MUST be copied character-for-character with exact case, spacing, and Unicode.
4. ENUMS IN PLAIN WORDS:
   - rails: "NPSB", "BEFTN", "RTGS", "INTERNAL"
   - segments: "STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"
   - age_band (ALWAYS string, never numeric): "18-25", "26-35", "36-45", "46-59", "60+" ("aged 60 or more" -> event.customer.age_band eq "60+")
   - entry_mode: "ONLINE", "POS"
   - verdict: "FRAUD", "LEGIT"
5. STRICT TYPE MISMATCHES: When the text explicitly states a mismatched type ("equals the number 1", "equals the string \\"7000\\""), KEEP that exact type (1 as int, "7000" as string). Never "fix" intentional type mismatches.
6. BOUNDARIES: "X or more"/"at least X" -> gte; "X or less"/"no more than X" -> lte; "more than X" -> gt; "less than X" -> lt.
   "SIM was swapped 60 minutes ago or less" -> {"fact":"f.mins_since_sim_swap","op":"lte","value":60}.
7. NEGATION & MISSING (CRITICAL DISTINCTION!):
   - "is not equal to X" / "is something other than X" -> op "neq", value X (NEVER {"not": {"op": "eq"}}!).
   - "is none of these: ..." (even 1 element like "is none of these: \\"BD\\"") -> op "not_in", value [...] (NEVER neq and NEVER {"not": {"op": "in"}}!).
   - "is one of ..." (even 1 element) -> op "in", value [...].
   - "it is not the case that ..." -> {"not": <entire negated condition/group>}.
   - "is missing or null" -> op "is_missing", value null.
   - "contains any of these, ignoring case: ..." -> op "contains_any", value [...].
8. EMPTY LISTS & GROUPS:
   - "one of an empty list of values, which is never true" -> op "in", value []
   - "none of an empty list of values" -> op "not_in", value []
   - "all of an empty list of conditions are met, which is always true" -> {"all": []}
   - "any of an empty list of conditions ..., which is never true" -> {"any": []}
9. GROUPING: "both A and B" / "all of these:" / "three things:" -> {"all": [...]}. "either A or B" / "any one of these:" -> {"any": [...]}.
10. IMPLICIT TRANSFER FACTS: "it's a transfer to a payee they have never paid before" -> {"fact":"counterparty.is_new","op":"eq","value":true} (do NOT add an extra event.type leaf unless the text separately checks the event type). "it is a card payment" -> {"fact":"event.type","op":"eq","value":"CARD_TXN"}. "the amount" -> event.amount.
11. OUTCOME WORDS: "approve"->APPROVE, "hold"->HOLD, "decline"->DECLINE. Reasons: "account takeover"->ACCOUNT_TAKEOVER, "mule activity"->MULE_ACTIVITY, "social engineering scam"->SOCIAL_ENGINEERING_SCAM, "card testing"->CARD_TESTING, "dormant reactivation"->DORMANT_REACTIVATION, "no fraud reason"->NONE. "freeze the account"->freeze:true (else false). "don't check any further rules"->stop:true; "keep checking the rest"->stop:false.

KEYWORDS — event fields (read from current event):
""" + EVENT_FIELD_DOC + """

KEYWORDS — built-in facts:
""" + BUILTIN_DOC + """

KEYWORDS — features (history of tonight; "earlier" = before this event; windows include both ends):
""" + describe_features() + """

Event type keywords: LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT.

EXAMPLES
1) R-ATO-02: "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules."
-> {"id":"R-ATO-02","when":{"all":[{"fact":"f.mins_since_sim_swap","op":"lte","value":60},{"fact":"counterparty.is_new","op":"eq","value":true},{"any":[{"fact":"event.amount","op":"gte","value":50000},{"fact":"f.out_count_10m","op":"gte","value":1}]}]},"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":true,"stop":true}

2) R-ATO-03: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
-> {"id":"R-ATO-03","when":{"all":[{"fact":"f.failed_logins_45m","op":"gte","value":2},{"fact":"f.mins_since_sim_swap","op":"lte","value":60}]},"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false,"stop":false}

3) R-TYPE-NOT: "If it is not the case that both whether the payee is new equals the number 1 and the merchant's country is none of these: \\"BD\\", then approve it with no fraud reason, and keep checking the rest."
-> {"id":"R-TYPE-NOT","when":{"not":{"all":[{"fact":"counterparty.is_new","op":"eq","value":1},{"fact":"event.merchant.country","op":"not_in","value":["BD"]}]}},"decision":"APPROVE","reason":"NONE","freeze":false,"stop":false}

4) R-UNDEF: "If the customer's risk score is 80 or more, hold it for the analysts as mule activity, and keep checking the rest."
-> {"id":"R-UNDEF","when":{"fact":"undefined.risk_score","op":"gte","value":80},"decision":"HOLD","reason":"MULE_ACTIVITY","freeze":false,"stop":false}
"""

# ---------------------------------------------------------------- deterministic outcome cross-check
_REASON_PHRASES = [
    ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("account takeover", "ACCOUNT_TAKEOVER"),
    ("mule activity", "MULE_ACTIVITY"),
    ("card testing", "CARD_TESTING"),
    ("dormant reactivation", "DORMANT_REACTIVATION"),
    ("no fraud reason", "NONE"),
]


def parse_outcome(text):
    t = re.sub(r'"[^"]*"', " ", text)
    t = re.sub(r"\u201c[^\u201d]*\u201d", " ", t)
    t = t.replace("\u2019", "'").replace("\u2018", "'").lower()
    out = {}
    decs = set()
    if re.search(r"\bapprove\s+(it|the)\b|\bapprove\b", t):
        decs.add("APPROVE")
    if re.search(r"\bhold\s+(it|the)\b", t):
        decs.add("HOLD")
    if re.search(r"\bdecline\s+(it|the)\b|\bdecline\b", t):
        decs.add("DECLINE")
    if len(decs) == 1:
        out["decision"] = decs.pop()
    reasons = {code for phrase, code in _REASON_PHRASES if phrase in t}
    if len(reasons) == 1:
        out["reason"] = reasons.pop()
    out["freeze"] = bool(re.search(r"\bfreeze\s+the\s+account\b", t))
    keep = bool(re.search(r"\bkeep\s+checking\b", t))
    stop = bool(re.search(r"\b(don't|do not)\s+check\s+any\s+further\s+rules\b", t))
    if keep != stop:
        out["stop"] = stop
    return out


# ---------------------------------------------------------------- validation & normalisation
def _collect_str_values(cond, out):
    if type(cond) is not dict:
        return
    for k in ("all", "any"):
        if type(cond.get(k)) is list:
            for c in cond[k]:
                _collect_str_values(c, out)
    if "not" in cond:
        _collect_str_values(cond["not"], out)
    if "fact" in cond:
        v = cond.get("value")
        if type(v) is str:
            out.add(v)
        elif type(v) is list:
            for e in v:
                if type(e) is str:
                    out.add(e)


def _fix_and_validate_cond(c, errors, depth=0):
    if type(c) is not dict or depth > 10:
        errors.append("Condition node must be an object with nesting <= 10")
        return {"any": []}
    if "all" in c:
        ch = c["all"]
        if type(ch) is not list:
            errors.append("'all' must be a list")
            return {"all": []}
        return {"all": [_fix_and_validate_cond(x, errors, depth + 1) for x in ch]}
    if "any" in c:
        ch = c["any"]
        if type(ch) is not list:
            errors.append("'any' must be a list")
            return {"any": []}
        return {"any": [_fix_and_validate_cond(x, errors, depth + 1) for x in ch]}
    if "not" in c:
        return {"not": _fix_and_validate_cond(c["not"], errors, depth + 1)}

    fact, op = c.get("fact"), c.get("op")
    if type(fact) is not str:
        errors.append("Leaf missing string 'fact'")
        return {"any": []}
    if op not in OPS:
        errors.append("Invalid operator %r on fact %r" % (op, fact))
        return {"any": []}

    # Auto-fix missing "event." prefix (e.g. "customer.segment" -> "event.customer.segment")
    if fact not in KNOWN and not fact.startswith("undefined."):
        if ("event." + fact) in EVENT_FIELDS:
            fact = "event." + fact
        else:
            suggestions = difflib.get_close_matches(fact, sorted(KNOWN), n=5, cutoff=0.45)
            errors.append(
                "Fact %r is NOT in the keyword table! Did you mean one of %s? "
                "If this metric/window is genuinely not in the table, use 'undefined.<name>'."
                % (fact, suggestions)
            )

    v = c.get("value")
    if type(v) is float and v.is_integer():
        v = int(v)
    if type(v) is list:
        v = [int(e) if (type(e) is float and e.is_integer()) else e for e in v]

    if op in ("gt", "gte", "lt", "lte") and type(v) is not int:
        errors.append("Operator %r on %r requires integer value, got %r" % (op, fact, v))
    elif op in ("in", "not_in") and type(v) is not list:
        errors.append("Operator %r on %r requires array value, got %r" % (op, fact, v))
    elif op == "contains_any":
        if type(v) is not list or any(type(e) is not str for e in v):
            errors.append("Operator 'contains_any' on %r requires array of strings, got %r" % (fact, v))

    return {"fact": fact, "op": op, "value": v}


def _validate_rule_item(rule_json, llm):
    errors = []
    if not isinstance(llm, dict) or not isinstance(llm.get("when"), dict):
        return None, ["Missing 'when' condition object"]
    when = _fix_and_validate_cond(llm["when"], errors)
    # Check verbatim double-quoted strings in the English text appear in AST string values
    quoted = re.findall(r'"([^"]*)"', rule_json.get("text", ""))
    if quoted:
        str_vals = set()
        _collect_str_values(when, str_vals)
        for q in quoted:
            if q not in str_vals:
                errors.append("Quoted literal %r from rule text is missing verbatim in AST string values %r"
                              % (q, sorted(str_vals)))
    det = parse_outcome(rule_json.get("text", ""))
    decision = det.get("decision") or (llm.get("decision") if llm.get("decision") in DECISIONS else "APPROVE")
    reason = det.get("reason") or (llm.get("reason") if llm.get("reason") in REASONS else "NONE")
    stop = det["stop"] if "stop" in det else bool(llm.get("stop", False))
    freeze = (det["freeze"] if "freeze" in det else bool(llm.get("freeze", False))) and decision == "DECLINE"
    compiled = {"when": when, "decision": decision, "reason": reason, "freeze": freeze, "stop": stop}
    return compiled, errors


# ---------------------------------------------------------------- cache (text -> compiled body)
_CACHE = {}
_INFLIGHT = {}
_COOLDOWN = {}  # "provider:model" -> monotonic timestamp until which to prefer other models


def clear_cache():
    _CACHE.clear()


def _seed():
    r1a = ("If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid "
           "before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent "
           "1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes "
           "before this one, then decline it as an account takeover, freeze the account, and don't check any further rules.")
    r2a = ("Decline it as an account takeover and freeze the account when three things come together: the customer's "
           "latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, "
           "and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a "
           "transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, "
           "don't check any further rules.")
    r2b = ("If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was "
           "swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.")
    ato = {"when": {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                            {"fact": "counterparty.is_new", "op": "eq", "value": True},
                            {"any": [{"fact": "event.amount", "op": "gte", "value": 50000},
                                     {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]},
           "decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True, "stop": True}
    _CACHE[r1a] = ato
    _CACHE[r2a] = ato
    _CACHE[r2b] = {"when": {"all": [{"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                                    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
                   "decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False, "stop": False}


_seed()

_client = None


def _http():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=3.0),
                                    limits=httpx.Limits(max_connections=60))
    return _client


def _extract_json(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).rstrip("`").strip()
    try:
        return json.loads(text)
    except ValueError:
        i, j = text.find("{"), text.rfind("}")
        if i >= 0 and j > i:
            return json.loads(text[i:j + 1])
        raise


async def _call_provider(provider, api_key, model, base_url, user, timeout):
    c = _http()
    if provider == "gemini":
        url = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % model
        gen = {"temperature": 0, "responseMimeType": "application/json"}
        tl = os.environ.get("LLM_THINKING_LEVEL", "low" if ("gemini-3" in model or "flash-lite-latest" in model) else "")
        tb = os.environ.get("LLM_THINKING_BUDGET", "")
        if tl and not model.startswith("gemma"):
            gen["thinkingConfig"] = {"thinkingLevel": tl}
        elif tb != "" and not model.startswith("gemma"):
            gen["thinkingConfig"] = {"thinkingBudget": int(tb)}
        body = {"systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": gen}
        r = await c.post(url, headers={"x-goog-api-key": api_key}, json=body, timeout=timeout)
        r.raise_for_status()
        parts = r.json()["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if provider == "anthropic":
        r = await c.post(base_url or "https://api.anthropic.com/v1/messages",
                         headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
                         json={"model": model, "max_tokens": 4096, "temperature": 0, "system": SYSTEM_PROMPT,
                               "messages": [{"role": "user", "content": user}]}, timeout=timeout)
        r.raise_for_status()
        return "".join(b.get("text", "") for b in r.json()["content"] if b.get("type") == "text")
    base = base_url or OPENAI_BASES.get(provider, "https://api.openai.com/v1")
    body = {"model": model, "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                                         {"role": "user", "content": user}],
            "response_format": {"type": "json_object"}}
    if os.environ.get("LLM_NO_TEMPERATURE") != "1":
        body["temperature"] = 0
    r = await c.post(base.rstrip("/") + "/chat/completions", headers={"Authorization": "Bearer " + api_key},
                     json=body, timeout=timeout)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


async def _call_llm(user, timeout):
    """Hedged failover across configured models:
    starts the primary model immediately; if it errors OR hasn't returned within 2.5s,
    launches the next fallback concurrently and returns the first success."""
    t_end = time.monotonic() + timeout
    candidates = []
    p, k, m, u = _resolve_provider()
    if p and k:
        candidates.append((p, k, m, u))
        if p == "gemini":
            for gm in GEMINI_FALLBACK_MODELS:
                if gm != m:
                    candidates.append(("gemini", k, gm, u))
    fb = _resolve_fallback()
    if fb[0] and fb[1]:
        candidates.append(fb)
    if not candidates:
        raise RuntimeError("No LLM API key configured (set GEMINI_API_KEY / OPENAI_API_KEY / LLM_PROVIDER+LLM_API_KEY)")

    now = time.monotonic()
    candidates.sort(key=lambda c: (1 if _COOLDOWN.get(c[0] + ":" + c[2], 0.0) > now else 0))

    hedge_delay = 3.8
    active = {}   # task -> (prov, model)
    next_idx = 0
    last_err = None

    def launch():
        nonlocal next_idx
        if next_idx >= len(candidates):
            return False
        rem = t_end - time.monotonic()
        if rem < 0.6:
            return False
        prov, key, model, base_url = candidates[next_idx]
        next_idx += 1
        task = asyncio.ensure_future(_call_provider(prov, key, model, base_url, user, rem))
        active[task] = (prov, model)
        return True

    try:
        launch()
        while active:
            rem = t_end - time.monotonic()
            if rem <= 0:
                break
            wait_t = min(rem, hedge_delay) if next_idx < len(candidates) else rem
            done, _ = await asyncio.wait(active.keys(), timeout=wait_t, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                # Primary still running past hedge_delay -> launch hedged backup concurrently
                if not launch():
                    break
                continue
            for task in done:
                prov, model = active.pop(task)
                try:
                    res = task.result()
                    _COOLDOWN.pop(prov + ":" + model, None)
                    return res
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    code = getattr(getattr(e, "response", None), "status_code", "")
                    if code in (429, 503) or isinstance(e, (asyncio.TimeoutError, httpx.TimeoutException)):
                        _COOLDOWN[prov + ":" + model] = time.monotonic() + 20.0
                    log.warning("LLM provider %s/%s failed: %s %s", prov, model, type(e).__name__, code)
                    if not active:
                        launch()
    finally:
        for task in active:
            task.cancel()
    raise last_err or RuntimeError("LLM timeout")


async def _compile_chunk(rules, deadline):
    """Compile a chunk of uncached rules with AST validation + targeted repair retry."""
    pending = list(rules)
    accepted = {}     # text -> compiled dict
    best_effort = {}  # text -> compiled dict (even if minor warnings)
    feedback = {}     # id -> list[str] errors

    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if not pending or remaining < 1.0:
            break
        payload = [{"id": r.get("id"), "text": r.get("text", "")} for r in pending]
        if attempt == 0:
            user = "Compile these rules:\n" + json.dumps(payload, ensure_ascii=False, indent=1)
        else:
            user = ("Fix the validation errors from your previous compilation and return the corrected JSON:\n"
                    "Errors:\n" + json.dumps(feedback, ensure_ascii=False, indent=1)
                    + "\nRules:\n" + json.dumps(payload, ensure_ascii=False, indent=1))
        try:
            raw = await _call_llm(user, remaining)
            data = _extract_json(raw)
            items = data.get("rules") if isinstance(data, dict) else data
            if isinstance(items, dict):
                items = [items]
            if not isinstance(items, list):
                raise ValueError("LLM did not return a rules list")
            by_id = {it.get("id"): it for it in items if isinstance(it, dict)}
        except Exception as e:  # noqa: BLE001
            log.warning("compile chunk attempt %d error: %r", attempt + 1, e)
            if attempt == 1:
                break
            continue

        next_pending = []
        feedback = {}
        for idx, r in enumerate(pending):
            it = by_id.get(r.get("id"))
            if it is None and idx < len(items) and isinstance(items[idx], dict):
                it = items[idx]
            compiled, errs = _validate_rule_item(r, it)
            txt = r.get("text", "")
            if compiled is not None:
                best_effort[txt] = compiled
            if not errs and compiled is not None:
                accepted[txt] = compiled
            else:
                log.warning("rule %s attempt %d validation issues: %s", r.get("id"), attempt + 1, errs)
                next_pending.append(r)
                feedback[r.get("id")] = errs
        pending = next_pending

    # Accept best-effort for any rule that parsed structurally on final attempt
    for txt, comp in best_effort.items():
        if txt not in accepted:
            accepted[txt] = comp
    return accepted


def provider_summary():
    p, k, m, _ = _resolve_provider()
    if not p or not k:
        return "NONE (no API key configured)"
    fb_p, fb_k, fb_m, _ = _resolve_fallback()
    s = "%s/%s" % (p, m)
    if fb_p and fb_k:
        s += " (fallback: %s/%s)" % (fb_p, fb_m)
    return s


async def compile_ruleset(ruleset, deadline=None):
    """Return compiled ruleset dict with 'complete' and 'compiled_new' flags."""
    if deadline is None:
        deadline = time.monotonic() + BUDGET_S
    default = ruleset.get("default") if isinstance(ruleset.get("default"), dict) else {}
    default = {"decision": default.get("decision", "APPROVE"), "reason": default.get("reason", "NONE")}
    raw_rules = [r for r in (ruleset.get("rules") or []) if isinstance(r, dict) and r.get("enabled") is True]

    # Deduplicate uncached rule texts
    mine, waits, seen_mine = [], [], set()
    for r in raw_rules:
        t = r.get("text", "")
        if t in _CACHE:
            continue
        if t in _INFLIGHT:
            waits.append(_INFLIGHT[t])
        elif t not in seen_mine:
            seen_mine.add(t)
            mine.append(r)

    compiled_new = 0
    if mine:
        fut = asyncio.get_event_loop().create_future()
        for r in mine:
            _INFLIGHT[r.get("text", "")] = fut
        try:
            chunks = [mine[i:i + CHUNK_SIZE] for i in range(0, len(mine), CHUNK_SIZE)]
            results = await asyncio.gather(*[_compile_chunk(ch, deadline) for ch in chunks], return_exceptions=True)
            for res in results:
                if isinstance(res, dict):
                    for txt, comp in res.items():
                        _CACHE[txt] = comp
                        compiled_new += 1
                else:
                    log.error("chunk compilation exception: %r", res)
        finally:
            for r in mine:
                _INFLIGHT.pop(r.get("text", ""), None)
            if not fut.done():
                fut.set_result(True)

    for w in waits:
        try:
            await asyncio.wait_for(asyncio.shield(w), timeout=max(0.1, deadline - time.monotonic()))
        except Exception:  # noqa: BLE001
            pass

    compiled = []
    missing = 0
    for r in raw_rules:
        body = _CACHE.get(r.get("text", ""))
        if body is None:
            missing += 1
            det = parse_outcome(r.get("text", ""))
            body = {"when": {"any": []}, "decision": det.get("decision", "APPROVE"),
                    "reason": det.get("reason", "NONE"), "freeze": False, "stop": det.get("stop", False)}
        compiled.append(dict(body, id=r.get("id"), priority=r.get("priority", 0)))
    compiled.sort(key=lambda x: (x["priority"] if type(x["priority"]) is int else 0, str(x["id"])))
    names = set()
    for r in compiled:
        collect_facts(r["when"], names)
    failed_all = bool(raw_rules) and (missing == len(raw_rules))
    return {"default": default, "rules": compiled, "fact_names": names,
            "complete": missing == 0, "failed_all": failed_all}
