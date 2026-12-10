"""Facts: event fields, built-in facts and features (Rule Language sections 1.5, 1.6 and 2).

compute_fact(name, ctx) returns the value of one keyword for the current event, or None when it is missing.

Features are described DATA-DRIVEN by the FEATURES table below: one FeatureSpec per keyword. A single generic
function (_compute_feature) interprets a spec, so every row can be checked against the keyword table by eye.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from byte_city.keywords import FEATURE_WINDOWS, KNOWN_FACTS

MONEY_OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
DHAKA = timezone(timedelta(hours=6))  # fixed UTC+6, no daylight saving


@dataclass
class FactContext:
    event: dict  # current event (with "_t")
    history: list[dict]  # earlier processed events of this night, in seq order (each with "_t"), current NOT included
    balance_before: int  # available balance of event["account_id"] just before this event
    confirmed_fraud: set[str]  # payee account ids confirmed as fraud by earlier FRAUD verdicts on transfers
    sorted_history: bool = False  # True when history is guaranteed monotonic in _t (session worker)


# ---------------------------------------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------------------------------------

def get_path(event: dict, path: str):
    """Value at a dotted path of an event dict, or None if absent/null/not reachable.

    Keys starting with "_" (such as the internal "_t") are never visible; arrays cannot be indexed.
    """
    current = event
    for key in path.split("."):
        if not key or key.startswith("_") or not isinstance(current, dict):
            return None
        current = current.get(key)
        if current is None:
            return None
    return current


def is_number(value) -> bool:
    """JSON number: int or float, but never a bool."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def same_value(a, b) -> bool:
    """Equality where the JSON types must match (True is not 1, "7" is not 7)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if is_number(a) and is_number(b):
        return a == b
    return type(a) is type(b) and a == b


def dhaka_datetime(epoch: int) -> datetime:
    return datetime.fromtimestamp(epoch, DHAKA)


def whole_minutes(seconds: int) -> int:
    return seconds // 60  # floor, also for negative values


# ---------------------------------------------------------------------------------------------------------
# Features: the spec table
# ---------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class FeatureSpec:
    types: tuple[str, ...]  # event types that are counted
    key: str  # event path that must equal the current event's value (account_id, customer.id, ...)
    agg: str  # count | distinct | sum | max | last_field | mins_since
    window: int | None = None  # minutes before the event, both ends included; None = no window (latest ever)
    field: str | None = None  # path aggregated by distinct / sum / max / last_field
    where: Callable[[dict], bool] | None = None  # extra filter on the counted event
    counts_current: bool = False  # "The current event also counts if it qualifies."
    empty: int | None = 0  # value when nothing counts: 0, or None for "missing if none"


# Filters. Each takes an event dict (past or current) and says whether it qualifies.
def _failed_login(e): return get_path(e, "success") is False  # strictly the boolean false
def _ok_login(e): return get_path(e, "success") is True
def _big(e): return is_number(a := get_path(e, "amount")) and a >= 10000
def _small(e): return is_number(a := get_path(e, "amount")) and a <= 100
def _payee_never_paid(e): return get_path(e, "counterparty.first_seen") is None


OUT = MONEY_OUT_TYPES
ACCOUNT, CUSTOMER, CARD, DEVICE, PAYEE = "account_id", "customer.id", "card_id", "device_id", "counterparty.account_id"
FEATURES: dict[str, FeatureSpec] = {
    # -- counts of earlier events; the current event does not count
    "f.bills_20m": FeatureSpec(("BILL_PAY",), ACCOUNT, "count", 20),
    "f.card_30m": FeatureSpec(("CARD_TXN",), CARD, "count", 30),
    "f.card_cnt_5m": FeatureSpec(("CARD_TXN",), CARD, "count", 5),
    "f.card_count_10m": FeatureSpec(("CARD_TXN",), CARD, "count", 10),
    "f.card_txn_15m": FeatureSpec(("CARD_TXN",), CARD, "count", 15),
    "f.cash_count_60m": FeatureSpec(("MFS_CASHOUT",), CUSTOMER, "count", 60),
    "f.cashouts_10m": FeatureSpec(("MFS_CASHOUT",), ACCOUNT, "count", 10),
    "f.dev_big_60m": FeatureSpec(("TRANSFER", "MFS_CASHOUT"), DEVICE, "count", 60, where=_big),
    "f.dev_fail_30m": FeatureSpec(("LOGIN",), DEVICE, "count", 30, where=_failed_login),
    "f.failed_25m": FeatureSpec(("LOGIN",), CUSTOMER, "count", 25, where=_failed_login),
    "f.out_cnt_60m": FeatureSpec(OUT, ACCOUNT, "count", 60),
    "f.small_card_10m": FeatureSpec(("CARD_TXN",), CARD, "count", 10, where=_small),
    # -- distinct counts
    "f.agents_90m": FeatureSpec(("MFS_CASHOUT",), ACCOUNT, "distinct", 90, "agent_id", counts_current=True),
    "f.cp_senders_30m": FeatureSpec(("TRANSFER",), PAYEE, "distinct", 30, "account_id", counts_current=True),
    "f.dev_people_60m": FeatureSpec(("LOGIN", "TRANSFER"), DEVICE, "distinct", 60, "customer.id"),
    "f.devices_60m": FeatureSpec(("LOGIN",), CUSTOMER, "distinct", 60, "device_id"),
    "f.payers_60m": FeatureSpec(("TRANSFER",), PAYEE, "distinct", 60, "account_id"),
    "f.senders_15m": FeatureSpec(("TRANSFER",), PAYEE, "distinct", 15, "account_id", counts_current=True),
    "f.senders_to_cp_60m": FeatureSpec(("TRANSFER",), PAYEE, "distinct", 60, "account_id", counts_current=True),
    # -- sums (events without event.amount are skipped)
    "f.cust_amt_60m": FeatureSpec(("TRANSFER", "LOGIN"), CUSTOMER, "sum", 60, "amount"),
    "f.out_new_sum_90m": FeatureSpec(("TRANSFER",), ACCOUNT, "sum", 90, "amount", where=_payee_never_paid),
    "f.out_sum_30m_inc": FeatureSpec(OUT, ACCOUNT, "sum", 30, "amount", counts_current=True),
    # -- largest amounts, missing if none
    "f.card_max_120m": FeatureSpec(("CARD_TXN",), CARD, "max", 120, "amount", counts_current=True, empty=None),
    "f.card_max_30m": FeatureSpec(("CARD_TXN",), CARD, "max", 30, "amount", empty=None),
    "f.cash_max_45m": FeatureSpec(("MFS_CASHOUT",), ACCOUNT, "max", 45, "amount", empty=None),
    "f.tr_max_60m": FeatureSpec(("TRANSFER",), ACCOUNT, "max", 60, "amount", empty=None),
    # -- a field of the latest earlier matching event (missing if none, or if that event lacks the field)
    "f.last_memo": FeatureSpec(("TRANSFER",), ACCOUNT, "last_field", field="memo", empty=None),
    "f.last_out_memo": FeatureSpec(("TRANSFER", "MFS_CASHOUT"), ACCOUNT, "last_field", field="memo", empty=None),
    "f.last_reset_method": FeatureSpec(("PASSWORD_RESET",), CUSTOMER, "last_field", field="method", empty=None),
    "f.new_device": FeatureSpec(("DEVICE_CHANGE",), CUSTOMER, "last_field", field="new_device_id", empty=None),
    # -- whole minutes since the latest earlier matching event (missing if none)
    "f.mins_since_device_change": FeatureSpec(("DEVICE_CHANGE",), CUSTOMER, "mins_since", empty=None),
    "f.mins_since_fail": FeatureSpec(("LOGIN",), CUSTOMER, "mins_since", where=_failed_login, empty=None),
    "f.mins_since_login": FeatureSpec(("LOGIN",), CUSTOMER, "mins_since", where=_ok_login, empty=None),
    "f.mins_since_out": FeatureSpec(OUT, ACCOUNT, "mins_since", empty=None),
    "f.mins_since_reset": FeatureSpec(("PASSWORD_RESET",), CUSTOMER, "mins_since", empty=None),
    "f.mins_since_sim_swap": FeatureSpec(("SIM_SWAP",), CUSTOMER, "mins_since", empty=None),
}

# The {N} families of the table, one spec per listed window.
for _n in FEATURE_WINDOWS["f.failed_logins_{N}m"]:
    FEATURES[f"f.failed_logins_{_n}m"] = FeatureSpec(("LOGIN",), CUSTOMER, "count", _n, where=_failed_login)
for _n in FEATURE_WINDOWS["f.out_count_{N}m"]:
    FEATURES[f"f.out_count_{_n}m"] = FeatureSpec(OUT, ACCOUNT, "count", _n)
for _n in FEATURE_WINDOWS["f.out_sum_{N}m"]:
    FEATURES[f"f.out_sum_{_n}m"] = FeatureSpec(OUT, ACCOUNT, "sum", _n, "amount")


def _qualifies(spec: FeatureSpec, event: dict) -> bool:
    """Type counted and filter passed. (Key and window are checked separately.)"""
    return event.get("type") in spec.types and (spec.where is None or spec.where(event))


def _compute_feature(spec: FeatureSpec, ctx: FactContext):
    now = ctx.event["_t"]
    key_value = get_path(ctx.event, spec.key)
    if key_value is None:
        return None  # the current event has no value at the key: the feature is missing

    def in_scope(past: dict) -> bool:
        """Past event of a counted type, passing the filter, with the same key value, inside the window."""
        if not _qualifies(spec, past):
            return False
        if spec.window is not None and not (now - 60 * spec.window <= past["_t"] <= now):
            return False
        past_key = get_path(past, spec.key)  # a past event without a key value never counts
        return past_key is not None and same_value(past_key, key_value)

    if spec.agg in ("last_field", "mins_since"):
        # History is in seq order and ts increases with seq, so the latest match is the last one.
        latest = next((past for past in reversed(ctx.history) if in_scope(past)), None)
        if latest is None:
            return spec.empty
        if spec.agg == "mins_since":
            return whole_minutes(now - latest["_t"])
        return get_path(latest, spec.field)  # None when the event has no such field

    if ctx.sorted_history and spec.window is not None:
        cutoff = now - 60 * spec.window
        counted = []
        for past in reversed(ctx.history):
            if past["_t"] < cutoff:
                break
            if in_scope(past):
                counted.append(past)
        counted.reverse()
    else:
        counted = [past for past in ctx.history if in_scope(past)]
    if spec.counts_current and _qualifies(spec, ctx.event):
        counted.append(ctx.event)  # same key and inside the window by definition

    if spec.agg == "count":
        return len(counted)
    if spec.agg == "distinct":
        values = (get_path(e, spec.field) for e in counted)
        return len({(type(v).__name__, v) for v in values if v is not None})  # (type, value): "7" != 7, True != 1
    amounts = [a for e in counted if is_number(a := get_path(e, spec.field))]
    if spec.agg == "sum":
        return sum(amounts)
    if spec.agg == "max":
        return max(amounts) if amounts else spec.empty
    raise ValueError(f"unknown aggregation {spec.agg}")


# ---------------------------------------------------------------------------------------------------------
# Built-in facts
# ---------------------------------------------------------------------------------------------------------

def _is_money_out(event: dict) -> bool:
    return event.get("type") in MONEY_OUT_TYPES


def _is_transfer(event: dict) -> bool:
    return event.get("type") == "TRANSFER"


def _balance(ctx):
    return ctx.balance_before if _is_money_out(ctx.event) else None


def _hour(ctx):
    return dhaka_datetime(ctx.event["_t"]).hour if _is_money_out(ctx.event) else None


def _geo_is_home(ctx):
    if ctx.event.get("type") not in ("TRANSFER", "MFS_CASHOUT"):
        return None
    geo = get_path(ctx.event, "geo")
    home = get_path(ctx.event, "customer.home_geo")
    if geo is None or home is None:
        return None
    return geo == home


def _amount_pct_of_monthly_avg(ctx):
    amount = get_path(ctx.event, "amount")
    if not _is_money_out(ctx.event) or not is_number(amount):
        return None
    avg = get_path(ctx.event, "customer.avg_monthly_out")
    avg = avg if is_number(avg) else 0
    return int(amount * 100 // max(1, avg))


def _counterparty_is_new(ctx):
    if not _is_transfer(ctx.event):
        return None
    return get_path(ctx.event, "counterparty.first_seen") is None


def _counterparty_first_seen_days(ctx):
    first_seen = get_path(ctx.event, "counterparty.first_seen")
    if not _is_transfer(ctx.event) or not isinstance(first_seen, str):
        return None
    try:
        first_day = date.fromisoformat(first_seen)
    except ValueError:
        return None
    return (dhaka_datetime(ctx.event["_t"]).date() - first_day).days


def _counterparty_confirmed_fraud(ctx):
    payee = get_path(ctx.event, "counterparty.account_id")
    if not _is_transfer(ctx.event) or payee is None:
        return None
    return payee in ctx.confirmed_fraud


def _mins_since_beneficiary_add(ctx):
    payee = get_path(ctx.event, "counterparty.account_id")
    customer = get_path(ctx.event, "customer.id")
    if not _is_transfer(ctx.event) or payee is None or customer is None:
        return None
    for past in reversed(ctx.history):
        if (past.get("type") == "BENEFICIARY_ADD"
                and same_value(get_path(past, "customer.id"), customer)
                and same_value(get_path(past, "beneficiary.account_id"), payee)):
            return whole_minutes(ctx.event["_t"] - past["_t"])
    return None


BUILTINS: dict[str, Callable[[FactContext], object]] = {
    "account.balance": _balance,
    "txn.hour": _hour,
    "txn.geo_is_home": _geo_is_home,
    "txn.amount_pct_of_monthly_avg": _amount_pct_of_monthly_avg,
    "counterparty.is_new": _counterparty_is_new,
    "counterparty.first_seen_days": _counterparty_first_seen_days,
    "counterparty.confirmed_fraud": _counterparty_confirmed_fraud,
    "counterparty.mins_since_beneficiary_add": _mins_since_beneficiary_add,
}


# ---------------------------------------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------------------------------------

def compute_fact(name: str, ctx: FactContext):
    """Value of keyword `name` for the current event; None when missing or not defined by the keyword table."""
    if not isinstance(name, str):
        return None
    if name not in KNOWN_FACTS:
        # Anything the keyword table does not define counts as missing (Rule Language 1.5), including event
        # fields it does not list (stray fields must be ignored, Problem Statement 7.2), f.failed_logins_15m, ...
        return None
    if name.startswith("event."):
        return get_path(ctx.event, name[len("event."):])
    if name in BUILTINS:
        return BUILTINS[name](ctx)
    return _compute_feature(FEATURES[name], ctx)
