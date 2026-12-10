"""Request validation (Problem Statement §7, §8.4).

Check order used by the app:
  1. validate_envelope   -> type presence/known, then session_id, seq, ts, received_at
  2. (app) UNKNOWN_SESSION
  3. validate_fields     -> type-specific fields
  4. check_accounts      -> UNKNOWN_ACCOUNT
Each returns an error code string or None.
"""

from __future__ import annotations

from . import timeutil

MISSING = "MISSING_FIELD"
INVALID = "INVALID_FIELD"
UNKNOWN_TYPE = "UNKNOWN_TYPE"
UNKNOWN_ACCOUNT = "UNKNOWN_ACCOUNT"

MONEY_IN = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES = MONEY_IN | MONEY_OUT

RAILS = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
ENTRY_MODES = frozenset({"ONLINE", "POS"})
VERDICTS = frozenset({"FRAUD", "LEGIT"})
SEGMENTS = frozenset({"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"})
AGE_BANDS = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})

# Field specs. Kinds: "str" "int" "pos" "nonneg" "bool" "ts" "date_or_null" "object" "list",
# a frozenset (enum), or a block name.
CUSTOMER_FIELDS = (
    ("id", "str"),
    ("segment", SEGMENTS),
    ("age_band", AGE_BANDS),
    ("account_age_days", "nonneg"),
    ("last_active_days", "nonneg"),
    ("avg_monthly_out", "nonneg"),
    ("home_geo", "str"),
)
BLOCKS = {
    "customer": CUSTOMER_FIELDS,
    "counterparty": (
        ("account_id", "str"),
        ("bank", "str"),
        ("name", "str"),
        ("first_seen", "date_or_null"),
    ),
    "merchant": (("id", "str"), ("category", "str"), ("country", "str")),
    "beneficiary": (("account_id", "str"), ("bank", "str"), ("name", "str")),
}
ACCOUNT_ITEM_FIELDS = (("account_id", "str"), ("customer_id", "str"), ("balance", "nonneg"))
CONFIG_FIELDS = (
    ("night_start", "ts"),
    ("night_end", "ts"),
    ("hold_capacity_per_hour", "nonneg"),
    ("gap_timeout_ms", "nonneg"),
    ("accounts", "accounts"),
    ("rules", "object"),
)

TYPE_FIELDS: dict[str, tuple] = {
    "ANALYST_VERDICT": (("ref_seq", "pos"), ("verdict", VERDICTS)),
    "BENEFICIARY_ADD": (("customer", "customer"), ("beneficiary", "beneficiary")),
    "BILL_PAY": (
        ("customer", "customer"),
        ("account_id", "str"),
        ("amount", "pos"),
        ("biller_category", "str"),
    ),
    "CARD_TXN": (
        ("customer", "customer"),
        ("account_id", "str"),
        ("amount", "pos"),
        ("card_id", "str"),
        ("merchant", "merchant"),
        ("entry_mode", ENTRY_MODES),
    ),
    "DEVICE_CHANGE": (
        ("customer", "customer"),
        ("old_device_id", "str"),
        ("new_device_id", "str"),
    ),
    "LOGIN": (
        ("customer", "customer"),
        ("device_id", "str"),
        ("geo", "str"),
        ("success", "bool"),
    ),
    "MFS_CASHOUT": (
        ("customer", "customer"),
        ("account_id", "str"),
        ("amount", "pos"),
        ("agent_id", "str"),
        ("geo", "str"),
    ),
    "PASSWORD_RESET": (("customer", "customer"), ("device_id", "str"), ("method", "str")),
    "REMITTANCE_IN": (
        ("customer", "customer"),
        ("account_id", "str"),
        ("amount", "pos"),
        ("source_country", "str"),
    ),
    "RULES_UPDATE": (("rules", "object"),),
    "SALARY_CREDIT": (
        ("customer", "customer"),
        ("account_id", "str"),
        ("amount", "pos"),
        ("source", "str"),
    ),
    "SESSION_END": (),
    "SESSION_START": (("config", "config"),),
    "SIM_SWAP": (("customer", "customer"),),
    "TRANSFER": (
        ("customer", "customer"),
        ("account_id", "str"),
        ("amount", "pos"),
        ("rail", RAILS),
        ("device_id", "str"),
        ("geo", "str"),
        ("counterparty", "counterparty"),
    ),
}
OPTIONAL_STR = {"MFS_CASHOUT": ("memo",), "TRANSFER": ("memo",)}


def _is_int(v: object) -> bool:
    return type(v) is int


def _valid(kind, v) -> bool:
    """Scalar/enum validity of a non-null value (blocks handled by _check_value)."""
    if isinstance(kind, frozenset):
        return type(v) is str and v in kind
    if kind == "str":
        return type(v) is str
    if kind == "int":
        return _is_int(v)
    if kind == "pos":
        return _is_int(v) and v > 0
    if kind == "nonneg":
        return _is_int(v) and v >= 0
    if kind == "bool":
        return type(v) is bool
    if kind == "ts":
        return timeutil.parse_ts(v) is not None
    if kind == "date_or_null":
        return timeutil.is_valid_date(v)
    if kind == "object":
        return type(v) is dict
    return False


def _check_fields(obj: dict, fields) -> str | None:
    for name, kind in fields:
        err = _check_value(obj, name, kind)
        if err:
            return err
    return None


def _check_value(obj: dict, name: str, kind) -> str | None:
    if name not in obj:
        return MISSING
    v = obj[name]
    if v is None:
        # first_seen is the one field whose key is required but whose value may be null.
        return None if kind == "date_or_null" else MISSING
    if isinstance(kind, str) and kind in BLOCKS:
        if type(v) is not dict:
            return INVALID
        return _check_fields(v, BLOCKS[kind])
    if kind == "accounts":
        if type(v) is not list:
            return INVALID
        for item in v:
            if type(item) is not dict:
                return INVALID
            err = _check_fields(item, ACCOUNT_ITEM_FIELDS)
            if err:
                return err
        return None
    if kind == "config":
        if type(v) is not dict:
            return INVALID
        return _check_fields(v, CONFIG_FIELDS)
    return None if _valid(kind, v) else INVALID


def validate_envelope(d: dict) -> str | None:
    """type, session_id, seq, ts, received_at."""
    t = d.get("type")
    if t is None:
        return MISSING
    if type(t) is not str:
        return INVALID
    if t not in TYPE_FIELDS:
        return UNKNOWN_TYPE
    sid = d.get("session_id")
    if sid is None:
        return MISSING
    if type(sid) is not str or sid == "":
        return INVALID
    for name, kind in (("seq", "pos"), ("ts", "ts"), ("received_at", "ts")):
        err = _check_value(d, name, kind)
        if err:
            return err
    if timeutil.parse_ts(d["received_at"]) < timeutil.parse_ts(d["ts"]):
        return INVALID
    return None


def validate_fields(d: dict) -> str | None:
    """Type-specific fields (envelope already valid)."""
    t = d["type"]
    err = _check_fields(d, TYPE_FIELDS[t])
    if err:
        return err
    for name in OPTIONAL_STR.get(t, ()):
        v = d.get(name)
        if v is not None and type(v) is not str:
            return INVALID
    return None


def check_accounts(d: dict, accounts) -> str | None:
    """UNKNOWN_ACCOUNT for money events (and the payee of an INTERNAL transfer)."""
    t = d["type"]
    if t not in MONEY_TYPES:
        return None
    if d["account_id"] not in accounts:
        return UNKNOWN_ACCOUNT
    if t == "TRANSFER" and d["rail"] == "INTERNAL":
        if d["counterparty"]["account_id"] not in accounts:
            return UNKNOWN_ACCOUNT
    return None
