"""Rule evaluation (Rule Language §1.2–§1.4) and decision combining."""
import unicodedata

from .features import ECHOED, resolve

DEC_RANK = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _jt(v):
    if v is None:
        return "null"
    t = type(v)
    if t is bool:
        return "bool"
    if t is int:
        return "num"
    if t is str:
        return "str"
    return "other"


def _nfc_lower(s):
    return unicodedata.normalize("NFC", s).lower()


def leaf(fv, op, val):
    if op == "is_missing":
        return fv is None
    if fv is None:
        return False
    ft = _jt(fv)
    if ft == "other":
        return False
    if op in ("eq", "neq"):
        if _jt(val) != ft:
            return False
        return fv == val if op == "eq" else fv != val
    if op in ("gt", "gte", "lt", "lte"):
        if ft != "num" or _jt(val) != "num":
            return False
        if op == "gt":
            return fv > val
        if op == "gte":
            return fv >= val
        if op == "lt":
            return fv < val
        return fv <= val
    if op in ("in", "not_in"):
        if type(val) is not list:
            return False
        hit = any(_jt(e) == ft and e == fv for e in val)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if ft != "str" or type(val) is not list:
            return False
        hay = _nfc_lower(fv)
        return any(type(e) is str and _nfc_lower(e) in hay for e in val)
    return False


def evaluate(cond, get):
    if type(cond) is not dict:
        return False
    if "all" in cond:
        ch = cond["all"]
        return type(ch) is list and all(evaluate(c, get) for c in ch)
    if "any" in cond:
        ch = cond["any"]
        return type(ch) is list and any(evaluate(c, get) for c in ch)
    if "not" in cond:
        return not evaluate(cond["not"], get)
    if "fact" in cond and "op" in cond:
        return leaf(get(cond["fact"]), cond["op"], cond.get("value"))
    return False


def collect_facts(cond, out):
    if type(cond) is not dict:
        return
    for k in ("all", "any"):
        if type(cond.get(k)) is list:
            for c in cond[k]:
                collect_facts(c, out)
    if "not" in cond:
        collect_facts(cond["not"], out)
    f = cond.get("fact")
    if type(f) is str and f in ECHOED:
        out.add(f)


def run(ruleset, ev, t, ctx):
    """Return (decision, reason_codes, matched_ids, matched_rules, facts)."""
    cache = {}

    def get(name):
        if name not in cache:
            cache[name] = resolve(name, ev, t, ctx)
        return cache[name]

    facts = {n: get(n) for n in sorted(ruleset["fact_names"])}
    matched = []
    for r in ruleset["rules"]:
        if evaluate(r["when"], get):
            matched.append(r)
            if r["stop"]:
                break
    if not matched:
        d = ruleset["default"]
        return d.get("decision", "APPROVE"), [d.get("reason", "NONE")], [], [], facts
    decision = max((r["decision"] for r in matched), key=lambda d: DEC_RANK.get(d, 0))
    reasons = []
    for r in matched:
        if r["reason"] != "NONE" and r["reason"] not in reasons:
            reasons.append(r["reason"])
    return decision, reasons or ["NONE"], [r["id"] for r in matched], matched, facts
