"""Facts and features (Rule Language §1.5, §1.6, §2). History-based, deterministic."""
import datetime

OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")


def get_path(ev, path):
    cur = ev
    for part in path.split("."):
        if type(cur) is not dict or part not in cur:
            return None
        cur = cur[part]
    return cur


def _fail(ev):
    return ev.get("success") is False


def _succ(ev):
    return ev.get("success") is True


def _amt_ge_10000(ev):
    a = ev.get("amount")
    return type(a) is int and a >= 10000


def _amt_le_100(ev):
    a = ev.get("amount")
    return type(a) is int and a <= 100


def _first_seen_missing(ev):
    return get_path(ev, "counterparty.first_seen") is None


FILTER_TEXT = {
    _fail: "whose event.success equals false",
    _succ: "whose event.success equals true",
    _amt_ge_10000: "whose event.amount is at least 10000",
    _amt_le_100: "whose event.amount is at most 100",
    _first_seen_missing: "whose event.counterparty.first_seen is missing or null (payee never paid before)",
}


def F(agg, types, key, window=None, inc=False, target=None, filt=None):
    return {"agg": agg, "types": tuple(types), "key": key, "window": window, "inc": inc,
            "target": target, "filt": filt}


CARD = ("CARD_TXN",)
MFS = ("MFS_CASHOUT",)
TR = ("TRANSFER",)
LOGIN = ("LOGIN",)

FEATURES = {
    "f.agents_90m": F("distinct", MFS, "account_id", 90, True, "agent_id"),
    "f.bills_20m": F("count", ("BILL_PAY",), "account_id", 20),
    "f.card_30m": F("count", CARD, "card_id", 30),
    "f.card_cnt_5m": F("count", CARD, "card_id", 5),
    "f.card_count_10m": F("count", CARD, "card_id", 10),
    "f.card_max_120m": F("max", CARD, "card_id", 120, True, "amount"),
    "f.card_max_30m": F("max", CARD, "card_id", 30, False, "amount"),
    "f.card_txn_15m": F("count", CARD, "card_id", 15),
    "f.cash_count_60m": F("count", MFS, "customer.id", 60),
    "f.cash_max_45m": F("max", MFS, "account_id", 45, False, "amount"),
    "f.cashouts_10m": F("count", MFS, "account_id", 10),
    "f.cp_senders_30m": F("distinct", TR, "counterparty.account_id", 30, True, "account_id"),
    "f.cust_amt_60m": F("sum", ("TRANSFER", "LOGIN"), "customer.id", 60, False, "amount"),
    "f.dev_big_60m": F("count", ("TRANSFER", "MFS_CASHOUT"), "device_id", 60, filt=_amt_ge_10000),
    "f.dev_fail_30m": F("count", LOGIN, "device_id", 30, filt=_fail),
    "f.dev_people_60m": F("distinct", ("LOGIN", "TRANSFER"), "device_id", 60, False, "customer.id"),
    "f.devices_60m": F("distinct", LOGIN, "customer.id", 60, False, "device_id"),
    "f.failed_25m": F("count", LOGIN, "customer.id", 25, filt=_fail),
    "f.last_memo": F("last", TR, "account_id", target="memo"),
    "f.last_out_memo": F("last", ("TRANSFER", "MFS_CASHOUT"), "account_id", target="memo"),
    "f.last_reset_method": F("last", ("PASSWORD_RESET",), "customer.id", target="method"),
    "f.mins_since_device_change": F("since", ("DEVICE_CHANGE",), "customer.id"),
    "f.mins_since_fail": F("since", LOGIN, "customer.id", filt=_fail),
    "f.mins_since_login": F("since", LOGIN, "customer.id", filt=_succ),
    "f.mins_since_out": F("since", OUT, "account_id"),
    "f.mins_since_reset": F("since", ("PASSWORD_RESET",), "customer.id"),
    "f.mins_since_sim_swap": F("since", ("SIM_SWAP",), "customer.id"),
    "f.new_device": F("last", ("DEVICE_CHANGE",), "customer.id", target="new_device_id"),
    "f.out_cnt_60m": F("count", OUT, "account_id", 60),
    "f.out_new_sum_90m": F("sum", TR, "account_id", 90, False, "amount", filt=_first_seen_missing),
    "f.out_sum_30m_inc": F("sum", OUT, "account_id", 30, True, "amount"),
    "f.payers_60m": F("distinct", TR, "counterparty.account_id", 60, False, "account_id"),
    "f.senders_15m": F("distinct", TR, "counterparty.account_id", 15, True, "account_id"),
    "f.senders_to_cp_60m": F("distinct", TR, "counterparty.account_id", 60, True, "account_id"),
    "f.small_card_10m": F("count", CARD, "card_id", 10, filt=_amt_le_100),
    "f.tr_max_60m": F("max", TR, "account_id", 60, False, "amount"),
}
for _n in (20, 30, 45, 60):
    FEATURES["f.failed_logins_%dm" % _n] = F("count", LOGIN, "customer.id", _n, filt=_fail)
for _n in (10, 15, 20, 25, 30):
    FEATURES["f.out_count_%dm" % _n] = F("count", OUT, "account_id", _n)
for _n in (15, 30, 60, 90):
    FEATURES["f.out_sum_%dm" % _n] = F("sum", OUT, "account_id", _n, False, "amount")

BUILTINS = (
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
)

EVENT_FIELDS = {
    "event.type", "event.amount", "event.account_id", "event.customer.id", "event.customer.segment",
    "event.customer.age_band", "event.customer.account_age_days", "event.customer.last_active_days",
    "event.customer.avg_monthly_out", "event.customer.home_geo", "event.geo", "event.device_id",
    "event.rail", "event.memo", "event.counterparty.account_id", "event.counterparty.bank",
    "event.counterparty.name", "event.counterparty.first_seen", "event.agent_id", "event.card_id",
    "event.merchant.id", "event.merchant.category", "event.merchant.country", "event.entry_mode",
    "event.biller_category", "event.source", "event.source_country", "event.success",
    "event.old_device_id", "event.new_device_id", "event.method", "event.beneficiary.account_id",
    "event.beneficiary.bank", "event.beneficiary.name", "event.ref_seq", "event.verdict",
}

ECHOED = set(FEATURES) | set(BUILTINS)
KNOWN = ECHOED | EVENT_FIELDS


def _vkey(v):
    """Distinct-value key: values of different types differ."""
    return (type(v).__name__, v)


def compute_feature(name, ev, t, history):
    spec = FEATURES[name]
    keyval = get_path(ev, spec["key"])
    if keyval is None:
        return None
    types, filt, target, agg = spec["types"], spec["filt"], spec["target"], spec["agg"]
    lo = t - spec["window"] * 60 if spec["window"] is not None else None

    def qualifies(e):
        if e.get("type") not in types:
            return False
        k = get_path(e, spec["key"])
        if k is None or _vkey(k) != _vkey(keyval):
            return False
        return filt is None or filt(e)

    if agg in ("last", "since"):
        latest = None
        latest_t = None
        for et, e in reversed(history):
            if qualifies(e):
                latest, latest_t = e, et
                break
        if latest is None:
            return None
        if agg == "since":
            return (t - latest_t) // 60
        return get_path(latest, target)

    items = [e for et, e in history if lo <= et <= t and qualifies(e)]
    if spec["inc"] and qualifies(ev):
        items.append(ev)
    if agg == "count":
        return len(items)
    if agg == "sum":
        return sum(e["amount"] for e in items if type(e.get("amount")) is int)
    if agg == "max":
        vals = [e["amount"] for e in items if type(e.get("amount")) is int]
        return max(vals) if vals else None
    if agg == "distinct":
        return len({_vkey(get_path(e, target)) for e in items if get_path(e, target) is not None})
    return None


def compute_builtin(name, ev, t, ctx):
    typ = ev.get("type")
    is_out = typ in OUT
    is_tr = typ == "TRANSFER"
    if name == "account.balance":
        return ctx["balance_before"] if is_out else None
    if name == "txn.hour":
        return int(ev["ts"][11:13]) if is_out else None
    if name == "txn.geo_is_home":
        if typ not in ("TRANSFER", "MFS_CASHOUT") or ev.get("geo") is None:
            return None
        return ev["geo"] == get_path(ev, "customer.home_geo")
    if name == "txn.amount_pct_of_monthly_avg":
        if not is_out:
            return None
        avg = get_path(ev, "customer.avg_monthly_out") or 0
        return (ev["amount"] * 100) // max(1, avg)
    if not is_tr:
        return None
    cp = ev.get("counterparty") or {}
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if fs is None:
            return None
        d0 = datetime.date.fromisoformat(fs)
        d1 = datetime.date.fromisoformat(ev["ts"][:10])
        return (d1 - d0).days
    if name == "counterparty.confirmed_fraud":
        return cp.get("account_id") in ctx["fraud_payees"]
    if name == "counterparty.mins_since_beneficiary_add":
        cust = get_path(ev, "customer.id")
        for et, e in reversed(ctx["history"]):
            if (e.get("type") == "BENEFICIARY_ADD" and get_path(e, "customer.id") == cust
                    and get_path(e, "beneficiary.account_id") == cp.get("account_id")):
                return (t - et) // 60
        return None
    return None


def resolve(name, ev, t, ctx):
    if name in FEATURES:
        return compute_feature(name, ev, t, ctx["history"])
    if name in BUILTINS:
        return compute_builtin(name, ev, t, ctx)
    if name in EVENT_FIELDS:
        v = get_path(ev, name[len("event."):])
        if type(v) in (dict, list):
            return None
        return v
    return None


def describe_features():
    """Human-readable feature table, generated from FEATURES (used in the LLM prompt)."""
    lines = []
    for name in sorted(FEATURES):
        s = FEATURES[name]
        types = ", ".join(s["types"])
        filt = (" " + FILTER_TEXT[s["filt"]]) if s["filt"] else ""
        key = "same %s" % s["key"]
        win = (" in the %d minutes before this event" % s["window"]) if s["window"] else ""
        inc = " (current event ALSO counts)" if s["inc"] else (" (current event does NOT count)" if s["window"] else "")
        agg = s["agg"]
        if agg == "count":
            what = "number of earlier [%s]" % types
        elif agg == "sum":
            what = "sum of event.amount over earlier [%s]" % types
        elif agg == "max":
            what = "largest event.amount among earlier [%s]" % types
        elif agg == "distinct":
            what = "number of DIFFERENT event.%s among earlier [%s]" % (s["target"], types)
        elif agg == "last":
            what = "event.%s of the latest earlier [%s]" % (s["target"], types)
        else:
            what = "whole minutes since the latest earlier [%s]" % types
        lines.append("%s : %s%s of the %s%s%s" % (name, what, filt, key, win, inc))
    return "\n".join(lines)
