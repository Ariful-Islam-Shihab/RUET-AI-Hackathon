"""Strict request validation (Problem Statement §7, §8.4)."""
import datetime
import re

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EPOCH = datetime.datetime(1970, 1, 1)

MONEY_IN = ("SALARY_CREDIT", "REMITTANCE_IN")
MONEY_OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
MONEY = MONEY_IN + MONEY_OUT

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}

# type -> list of (field, kind). memo is optional and handled separately.
TYPE_FIELDS = {
    "SESSION_START": [("config", "config")],
    "SESSION_END": [],
    "RULES_UPDATE": [("rules", "ruleset")],
    "ANALYST_VERDICT": [("ref_seq", "int_ge1"), ("verdict", "verdict")],
    "LOGIN": [("customer", "customer"), ("device_id", "str"), ("geo", "str"), ("success", "bool")],
    "DEVICE_CHANGE": [("customer", "customer"), ("old_device_id", "str"), ("new_device_id", "str")],
    "SIM_SWAP": [("customer", "customer")],
    "PASSWORD_RESET": [("customer", "customer"), ("device_id", "str"), ("method", "str")],
    "BENEFICIARY_ADD": [("customer", "customer"), ("beneficiary", "beneficiary")],
    "SALARY_CREDIT": [("customer", "customer"), ("account_id", "str"), ("amount", "amount"), ("source", "str")],
    "REMITTANCE_IN": [("customer", "customer"), ("account_id", "str"), ("amount", "amount"),
                      ("source_country", "str")],
    "TRANSFER": [("customer", "customer"), ("account_id", "str"), ("amount", "amount"), ("rail", "rail"),
                 ("device_id", "str"), ("geo", "str"), ("counterparty", "counterparty")],
    "MFS_CASHOUT": [("customer", "customer"), ("account_id", "str"), ("amount", "amount"),
                    ("agent_id", "str"), ("geo", "str")],
    "CARD_TXN": [("customer", "customer"), ("account_id", "str"), ("amount", "amount"), ("card_id", "str"),
                 ("merchant", "merchant"), ("entry_mode", "entry_mode")],
    "BILL_PAY": [("customer", "customer"), ("account_id", "str"), ("amount", "amount"),
                 ("biller_category", "str")],
}
HAS_MEMO = ("TRANSFER", "MFS_CASHOUT")


class VErr(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def is_int(x):
    return type(x) is int


def is_str(x):
    return type(x) is str


def parse_ts(s):
    """Return local (Dhaka) epoch seconds, or None if malformed."""
    if not is_str(s) or not TS_RE.match(s):
        return None
    try:
        dt = datetime.datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    return int((dt - _EPOCH).total_seconds())


def valid_date(s):
    if not is_str(s) or not DATE_RE.match(s):
        return False
    try:
        datetime.datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _require(obj, keys):
    for k in keys:
        if k not in obj or obj[k] is None:
            raise VErr("MISSING_FIELD")


def _str_fields(obj, keys):
    _require(obj, keys)
    for k in keys:
        if not is_str(obj[k]):
            raise VErr("INVALID_FIELD")


def _check(kind, v):
    if kind == "str":
        if not is_str(v):
            raise VErr("INVALID_FIELD")
    elif kind == "amount":
        if not is_int(v) or v <= 0:
            raise VErr("INVALID_FIELD")
    elif kind == "int_ge1":
        if not is_int(v) or v < 1:
            raise VErr("INVALID_FIELD")
    elif kind == "bool":
        if type(v) is not bool:
            raise VErr("INVALID_FIELD")
    elif kind == "rail":
        if not is_str(v) or v not in RAILS:
            raise VErr("INVALID_FIELD")
    elif kind == "entry_mode":
        if not is_str(v) or v not in ENTRY_MODES:
            raise VErr("INVALID_FIELD")
    elif kind == "verdict":
        if not is_str(v) or v not in VERDICTS:
            raise VErr("INVALID_FIELD")
    elif kind == "customer":
        if type(v) is not dict:
            raise VErr("INVALID_FIELD")
        _require(v, ("id", "segment", "age_band", "account_age_days", "last_active_days",
                     "avg_monthly_out", "home_geo"))
        if not is_str(v["id"]) or not is_str(v["home_geo"]):
            raise VErr("INVALID_FIELD")
        if not is_str(v["segment"]) or v["segment"] not in SEGMENTS:
            raise VErr("INVALID_FIELD")
        if not is_str(v["age_band"]) or v["age_band"] not in AGE_BANDS:
            raise VErr("INVALID_FIELD")
        for k in ("account_age_days", "last_active_days", "avg_monthly_out"):
            if not is_int(v[k]) or v[k] < 0:
                raise VErr("INVALID_FIELD")
    elif kind == "counterparty":
        if type(v) is not dict:
            raise VErr("INVALID_FIELD")
        if "first_seen" not in v:
            raise VErr("MISSING_FIELD")
        _str_fields(v, ("account_id", "bank", "name"))
        fs = v["first_seen"]
        if fs is not None and not valid_date(fs):
            raise VErr("INVALID_FIELD")
    elif kind == "beneficiary":
        if type(v) is not dict:
            raise VErr("INVALID_FIELD")
        _str_fields(v, ("account_id", "bank", "name"))
    elif kind == "merchant":
        if type(v) is not dict:
            raise VErr("INVALID_FIELD")
        _str_fields(v, ("id", "category", "country"))
    elif kind == "ruleset":
        if type(v) is not dict:
            raise VErr("INVALID_FIELD")
    elif kind == "config":
        if type(v) is not dict:
            raise VErr("INVALID_FIELD")
        _require(v, ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules"))
        if parse_ts(v["night_start"]) is None or parse_ts(v["night_end"]) is None:
            raise VErr("INVALID_FIELD")
        if not is_int(v["hold_capacity_per_hour"]) or v["hold_capacity_per_hour"] < 0:
            raise VErr("INVALID_FIELD")
        if not is_int(v["gap_timeout_ms"]) or v["gap_timeout_ms"] <= 0:
            raise VErr("INVALID_FIELD")
        if type(v["accounts"]) is not list or type(v["rules"]) is not dict:
            raise VErr("INVALID_FIELD")
        for a in v["accounts"]:
            if type(a) is not dict:
                raise VErr("INVALID_FIELD")
            _require(a, ("account_id", "customer_id", "balance"))
            if not is_str(a["account_id"]) or not is_str(a["customer_id"]):
                raise VErr("INVALID_FIELD")
            if not is_int(a["balance"]) or a["balance"] < 0:
                raise VErr("INVALID_FIELD")


def validate(ev):
    """Validate envelope + type fields. Session/account checks are done by the caller."""
    if type(ev) is not dict:
        raise VErr("MALFORMED_JSON")
    _require(ev, ("session_id", "seq", "type", "ts", "received_at"))
    if not is_str(ev["type"]):
        raise VErr("INVALID_FIELD")
    if ev["type"] not in TYPE_FIELDS:
        raise VErr("UNKNOWN_TYPE")
    if not is_str(ev["session_id"]):
        raise VErr("INVALID_FIELD")
    if not is_int(ev["seq"]) or ev["seq"] < 1:
        raise VErr("INVALID_FIELD")
    t = parse_ts(ev["ts"])
    r = parse_ts(ev["received_at"])
    if t is None or r is None or r < t:
        raise VErr("INVALID_FIELD")
    fields = TYPE_FIELDS[ev["type"]]
    _require(ev, [f for f, _ in fields])
    for f, kind in fields:
        _check(kind, ev[f])
    if ev["type"] in HAS_MEMO and ev.get("memo") is not None and not is_str(ev["memo"]):
        raise VErr("INVALID_FIELD")
    return t
