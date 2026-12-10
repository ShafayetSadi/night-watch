"""Tests for keywords.py and facts.py."""

import re
from datetime import datetime

import pytest

from byte_city.facts import FEATURES, FactContext, compute_fact
from byte_city.keywords import (
    EVENT_FIELD_FACTS, FEATURE_FACTS, FIXED_FEATURES, KEYWORD_TABLE_TEXT, KNOWN_FACTS,
)

BASE = int(datetime.fromisoformat("2026-12-10T23:00:00+06:00").timestamp())
CUSTOMER = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
            "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Rajshahi"}


def ev(type_, minute=0.0, **fields):
    """Event at BASE + minute minutes (negative = before). Defaults: customer C-1, account A-1."""
    event = {"type": type_, "_t": BASE + int(minute * 60), "customer": dict(CUSTOMER)}
    if type_ in ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"):
        event["account_id"] = "A-1"
    event.update(fields)
    return event


def fact(name, current, history=(), balance=1000, fraud=()):
    return compute_fact(name, FactContext(current, list(history), balance, set(fraud)))


# --------------------------------------------------------------------------------------------- keywords

def test_known_facts_counts_and_windows():
    assert "f.failed_logins_45m" in KNOWN_FACTS and "f.failed_logins_15m" not in KNOWN_FACTS
    assert {f"f.out_count_{n}m" for n in (10, 15, 20, 25, 30)} <= KNOWN_FACTS
    assert "f.out_count_5m" not in KNOWN_FACTS and "f.out_count_60m" not in KNOWN_FACTS
    assert {f"f.out_sum_{n}m" for n in (15, 30, 60, 90)} <= KNOWN_FACTS
    assert "f.out_sum_20m" not in KNOWN_FACTS
    assert len(FIXED_FEATURES) == 36 and len(FEATURE_FACTS) == 49 and len(EVENT_FIELD_FACTS) == 36
    assert len(KNOWN_FACTS) == 49 + 36 + 8


def test_every_known_fact_is_in_the_table_text():
    rows = set(re.findall(r"^(\S+): ", KEYWORD_TABLE_TEXT, re.M))
    for name in KNOWN_FACTS:
        if re.match(r"f\.(failed_logins|out_count|out_sum)_\d+m$", name):
            name = re.sub(r"\d+", "{N}", name, count=1)
        assert name in rows, name
    for outcome in ("DECLINE", "ACCOUNT_TAKEOVER", "NONE", "freeze", "TRANSFER", "SIM_SWAP"):
        assert outcome in rows or f"{outcome} (" in KEYWORD_TABLE_TEXT


def test_every_feature_has_a_spec_and_vice_versa():
    assert set(FEATURES) == FEATURE_FACTS


# --------------------------------------------------------------------------------------------- generic

COUNT_FEATURES = {  # name -> (window, past-event factory, current-event factory) for unfiltered counters
    "f.bills_20m": (20, lambda m: ev("BILL_PAY", m), lambda: ev("BILL_PAY")),
    "f.card_30m": (30, lambda m: ev("CARD_TXN", m, card_id="K1"), lambda: ev("CARD_TXN", card_id="K1")),
    "f.card_cnt_5m": (5, lambda m: ev("CARD_TXN", m, card_id="K1"), lambda: ev("CARD_TXN", card_id="K1")),
    "f.card_count_10m": (10, lambda m: ev("CARD_TXN", m, card_id="K1"), lambda: ev("CARD_TXN", card_id="K1")),
    "f.card_txn_15m": (15, lambda m: ev("CARD_TXN", m, card_id="K1"), lambda: ev("CARD_TXN", card_id="K1")),
    "f.cash_count_60m": (60, lambda m: ev("MFS_CASHOUT", m), lambda: ev("MFS_CASHOUT")),
    "f.cashouts_10m": (10, lambda m: ev("MFS_CASHOUT", m), lambda: ev("MFS_CASHOUT")),
    "f.out_cnt_60m": (60, lambda m: ev("BILL_PAY", m), lambda: ev("TRANSFER")),
    "f.out_count_10m": (10, lambda m: ev("CARD_TXN", m), lambda: ev("TRANSFER")),
    "f.out_count_15m": (15, lambda m: ev("MFS_CASHOUT", m), lambda: ev("TRANSFER")),
    "f.out_count_20m": (20, lambda m: ev("TRANSFER", m), lambda: ev("TRANSFER")),
    "f.out_count_25m": (25, lambda m: ev("BILL_PAY", m), lambda: ev("TRANSFER")),
    "f.out_count_30m": (30, lambda m: ev("BILL_PAY", m), lambda: ev("TRANSFER")),
    "f.failed_logins_20m": (20, lambda m: ev("LOGIN", m, success=False), lambda: ev("TRANSFER")),
    "f.failed_logins_30m": (30, lambda m: ev("LOGIN", m, success=False), lambda: ev("TRANSFER")),
    "f.failed_logins_45m": (45, lambda m: ev("LOGIN", m, success=False), lambda: ev("TRANSFER")),
    "f.failed_logins_60m": (60, lambda m: ev("LOGIN", m, success=False), lambda: ev("TRANSFER")),
    "f.failed_25m": (25, lambda m: ev("LOGIN", m, success=False), lambda: ev("TRANSFER")),
    "f.dev_fail_30m": (30, lambda m: ev("LOGIN", m, device_id="D1", success=False),
                       lambda: ev("TRANSFER", device_id="D1")),
    "f.dev_big_60m": (60, lambda m: ev("TRANSFER", m, device_id="D1", amount=10000),
                      lambda: ev("TRANSFER", device_id="D1")),
}


@pytest.mark.parametrize("name", sorted(COUNT_FEATURES))
def test_count_window_boundaries_and_key(name):
    window, past, current = COUNT_FEATURES[name]
    cur = current()
    assert fact(name, cur, []) == 0  # nothing counts: 0, not missing
    assert fact(name, cur, [past(-window)]) == 1  # exactly W minutes before: included
    assert fact(name, cur, [past(-window - 1 / 60)]) == 0  # one second outside: excluded
    assert fact(name, cur, [past(-window), past(-1)]) == 2
    assert fact(name, cur, [past(0)]) == 1  # same second as the current event is inside the window


@pytest.mark.parametrize("name", ["f.out_count_10m", "f.bills_20m", "f.cashouts_10m", "f.out_cnt_60m"])
def test_account_key_mismatch_and_missing_key(name):
    window, past, current = COUNT_FEATURES[name]
    other_account = past(-1)
    other_account["account_id"] = "A-2"
    assert fact(name, current(), [other_account]) == 0
    no_key_past = past(-1)
    del no_key_past["account_id"]
    assert fact(name, current(), [no_key_past]) == 0  # a past event without a key never counts
    no_key_now = current()
    del no_key_now["account_id"]
    assert fact(name, no_key_now, [past(-1)]) is None  # missing key on the current event: missing, not 0
    no_key_now["account_id"] = None
    assert fact(name, no_key_now, [past(-1)]) is None


def test_customer_key_feature_missing_when_customer_has_no_id():
    cur = ev("TRANSFER")
    cur["customer"] = {}
    assert fact("f.failed_logins_45m", cur, [ev("LOGIN", -1, success=False)]) is None


def test_current_event_never_counts_for_plain_counts():
    cur = ev("TRANSFER")
    assert fact("f.out_count_10m", cur, []) == 0
    assert fact("f.cashouts_10m", ev("MFS_CASHOUT"), []) == 0


def test_filter_success_must_be_strictly_false():
    cur = ev("TRANSFER")
    history = [ev("LOGIN", -1, success=False), ev("LOGIN", -2, success=True), ev("LOGIN", -3),
               ev("LOGIN", -4, success=None), ev("LOGIN", -5, success=0), ev("LOGIN", -6, success="false")]
    assert fact("f.failed_logins_20m", cur, history) == 1
    assert fact("f.failed_25m", cur, history) == 1


def test_other_event_types_do_not_count():
    history = [ev("LOGIN", -1, success=False), ev("SIM_SWAP", -1), ev("CARD_TXN", -1, card_id="K")]
    assert fact("f.bills_20m", ev("BILL_PAY"), history) == 0
    assert fact("f.out_count_10m", ev("TRANSFER"), history) == 1  # only the card payment


def test_failed_logins_night0_style():
    history = [ev("LOGIN", -40, success=False), ev("LOGIN", -17, success=False), ev("SIM_SWAP", -15)]
    assert fact("f.failed_logins_45m", ev("TRANSFER"), history) == 2
    assert fact("f.failed_logins_30m", ev("TRANSFER"), history) == 1
    assert fact("f.failed_logins_60m", ev("TRANSFER"), history) == 2
    assert fact("f.failed_logins_15m", ev("TRANSFER"), history) is None  # undefined window


# --------------------------------------------------------------------------------------------- features

def test_card_features_use_card_key():
    cur = ev("CARD_TXN", card_id="K1")
    history = [ev("CARD_TXN", -1, card_id="K2"), ev("CARD_TXN", -1, card_id="K1"), ev("CARD_TXN", -1)]
    assert fact("f.card_30m", cur, history) == 1
    assert fact("f.card_cnt_5m", ev("TRANSFER"), history) is None  # no card_id on a transfer


def test_small_card_10m_filter_at_most_100():
    cur = ev("CARD_TXN", card_id="K1", amount=5000)
    history = [ev("CARD_TXN", -1, card_id="K1", amount=100), ev("CARD_TXN", -2, card_id="K1", amount=101),
               ev("CARD_TXN", -3, card_id="K1", amount=1), ev("CARD_TXN", -4, card_id="K1"),
               ev("CARD_TXN", -11, card_id="K1", amount=1)]
    assert fact("f.small_card_10m", cur, history) == 2


def test_dev_big_60m_threshold_and_types():
    cur = ev("TRANSFER", device_id="D1", amount=1)
    history = [ev("TRANSFER", -1, device_id="D1", amount=10000), ev("MFS_CASHOUT", -1, device_id="D1", amount=9999),
               ev("MFS_CASHOUT", -2, device_id="D1", amount=20000), ev("CARD_TXN", -2, device_id="D1", amount=50000),
               ev("TRANSFER", -3, device_id="D2", amount=50000)]
    assert fact("f.dev_big_60m", cur, history) == 2


def test_dev_fail_30m_uses_device_not_customer():
    cur = ev("LOGIN", device_id="D1", success=True)
    other_customer = ev("LOGIN", -1, device_id="D1", success=False)
    other_customer["customer"] = {**CUSTOMER, "id": "C-2"}
    assert fact("f.dev_fail_30m", cur, [other_customer, ev("LOGIN", -2, device_id="D9", success=False)]) == 1


def test_cash_count_60m_is_per_customer_not_account():
    cur = ev("MFS_CASHOUT")
    other_account_same_customer = ev("MFS_CASHOUT", -1, account_id="A-9")
    other_customer = ev("MFS_CASHOUT", -1)
    other_customer["customer"] = {**CUSTOMER, "id": "C-2"}
    assert fact("f.cash_count_60m", cur, [other_account_same_customer, other_customer]) == 1
    assert fact("f.cashouts_10m", cur, [other_account_same_customer, other_customer]) == 1  # other_customer


def test_agents_90m_distinct_includes_current_and_types_differ():
    cur = ev("MFS_CASHOUT", agent_id="G1")
    history = [ev("MFS_CASHOUT", -10, agent_id="G1"), ev("MFS_CASHOUT", -20, agent_id="G2"),
               ev("MFS_CASHOUT", -30, agent_id="7"), ev("MFS_CASHOUT", -31, agent_id=7),
               ev("MFS_CASHOUT", -32), ev("MFS_CASHOUT", -91, agent_id="G9"), ev("TRANSFER", -5, agent_id="G5")]
    # G1 (also current), G2, "7", 7 -> 4; no agent_id skipped; outside window skipped; wrong type skipped
    assert fact("f.agents_90m", cur, history) == 4
    assert fact("f.agents_90m", cur, []) == 1  # only the current event
    assert fact("f.agents_90m", ev("MFS_CASHOUT"), history) == 4  # current has no agent: it adds nothing
    assert fact("f.agents_90m", ev("TRANSFER", agent_id="G7"), history) == 4  # non-qualifying current type: G7 not added


def test_agents_90m_window_edge():
    cur = ev("MFS_CASHOUT", agent_id="G1")
    assert fact("f.agents_90m", cur, [ev("MFS_CASHOUT", -90, agent_id="G2")]) == 2
    assert fact("f.agents_90m", cur, [ev("MFS_CASHOUT", -90.02, agent_id="G2")]) == 1


def _transfer(minute, sender, payee="X-1", **kw):
    return ev("TRANSFER", minute, account_id=sender,
              counterparty={"account_id": payee, "first_seen": None}, **kw)


def test_payee_sender_features_current_counts_or_not():
    cur = _transfer(0, "A-1")
    history = [_transfer(-5, "A-2"), _transfer(-6, "A-2"), _transfer(-7, "A-3", payee="X-2"),
               _transfer(-8, "A-1"), _transfer(-20, "A-4")]
    assert fact("f.senders_15m", cur, history) == 2  # A-1 (current & history), A-2
    assert fact("f.payers_60m", cur, history) == 3  # A-2, A-1, A-4 (current excluded but A-1 is in history)
    assert fact("f.senders_to_cp_60m", cur, history) == 3
    assert fact("f.cp_senders_30m", cur, history) == 3
    assert fact("f.payers_60m", cur, []) == 0
    assert fact("f.senders_to_cp_60m", cur, []) == 1  # the current event qualifies
    assert fact("f.cp_senders_30m", ev("TRANSFER"), history) is None  # no payee on the current event


def test_payers_excludes_current_only():
    cur = _transfer(0, "A-9")
    history = [_transfer(-1, "A-2")]
    assert fact("f.payers_60m", cur, history) == 1
    assert fact("f.senders_to_cp_60m", cur, history) == 2


def test_dev_people_60m_distinct_customers_logins_or_transfers():
    cur = ev("TRANSFER", device_id="D1")
    def by(customer, minute, type_="LOGIN", device="D1"):
        e = ev(type_, minute, device_id=device)
        e["customer"] = {**CUSTOMER, "id": customer}
        return e
    history = [by("C-1", -1), by("C-2", -2), by("C-2", -3, "TRANSFER"), by("C-3", -4, device="D2"),
               by("C-4", -5, "SIM_SWAP"), by("C-5", -61)]
    assert fact("f.dev_people_60m", cur, history) == 2  # C-1 (history), C-2; the current event does not count
    assert fact("f.dev_people_60m", cur, []) == 0


def test_devices_60m_distinct_devices_per_customer():
    cur = ev("LOGIN", device_id="D1", success=True)
    history = [ev("LOGIN", -1, device_id="D2"), ev("LOGIN", -2, device_id="D2"), ev("LOGIN", -3, device_id="D3"),
               ev("LOGIN", -4), ev("LOGIN", -60, device_id="D4"), ev("TRANSFER", -1, device_id="D5")]
    assert fact("f.devices_60m", cur, history) == 3  # D2, D3, D4; current D1 not counted


def test_cust_amt_60m_sums_transfers_and_logins_skipping_no_amount():
    cur = ev("TRANSFER", amount=999)
    history = [ev("TRANSFER", -1, amount=100), ev("LOGIN", -2, amount=50), ev("LOGIN", -3, success=True),
               ev("MFS_CASHOUT", -4, amount=1000), ev("TRANSFER", -60, amount=7), ev("TRANSFER", -61, amount=9)]
    assert fact("f.cust_amt_60m", cur, history) == 157
    assert fact("f.cust_amt_60m", cur, []) == 0


def test_out_sums_current_excluded_vs_included():
    cur = ev("CARD_TXN", amount=300, card_id="K")
    history = [ev("TRANSFER", -15, amount=1000), ev("BILL_PAY", -16, amount=2000), ev("MFS_CASHOUT", -10),
               ev("CARD_TXN", -30, amount=10), ev("TRANSFER", -31, amount=5), ev("SALARY_CREDIT", -1, amount=99999)]
    assert fact("f.out_sum_15m", cur, history) == 1000
    assert fact("f.out_sum_30m", cur, history) == 3010
    assert fact("f.out_sum_60m", cur, history) == 3015
    assert fact("f.out_sum_90m", cur, history) == 3015
    assert fact("f.out_sum_30m_inc", cur, history) == 3310  # + current 300
    assert fact("f.out_sum_15m", cur, []) == 0
    assert fact("f.out_sum_30m_inc", cur, []) == 300


def test_out_new_sum_90m_filter_first_seen_null_or_missing():
    cur = ev("TRANSFER", amount=1)
    def tr(minute, amount, **cp):
        return ev("TRANSFER", minute, amount=amount, counterparty=cp)
    history = [tr(-1, 100, account_id="X", first_seen=None), tr(-2, 20, account_id="X"),
               tr(-3, 4000, account_id="X", first_seen="2026-12-01"), ev("TRANSFER", -4, amount=3),
               tr(-5, 1000, account_id="X", first_seen=None)]
    history[-1].pop("amount")
    assert fact("f.out_new_sum_90m", cur, history) == 123


def test_max_features():
    cur = ev("CARD_TXN", card_id="K1", amount=9000)
    history = [ev("CARD_TXN", -10, card_id="K1", amount=500), ev("CARD_TXN", -40, card_id="K1", amount=700),
               ev("CARD_TXN", -20, card_id="K2", amount=99999), ev("CARD_TXN", -121, card_id="K1", amount=88888)]
    assert fact("f.card_max_30m", cur, history) == 500  # excludes the current event
    assert fact("f.card_max_120m", cur, history) == 9000  # includes the current event
    assert fact("f.card_max_120m", cur, history[:1]) == 9000
    assert fact("f.card_max_30m", cur, []) is None  # missing if none, not 0
    assert fact("f.card_max_120m", ev("CARD_TXN", card_id="K1"), []) is None  # current has no amount
    assert fact("f.card_max_120m", ev("CARD_TXN", card_id="K1", amount=1), [ev("CARD_TXN", -120, card_id="K1", amount=5)]) == 5


def test_cash_max_45m_and_tr_max_60m():
    cur = ev("MFS_CASHOUT", amount=1)
    assert fact("f.cash_max_45m", cur, [ev("MFS_CASHOUT", -45, amount=70), ev("MFS_CASHOUT", -44, amount=60)]) == 70
    assert fact("f.cash_max_45m", cur, [ev("MFS_CASHOUT", -46, amount=70)]) is None
    cur = ev("TRANSFER", amount=1)
    assert fact("f.tr_max_60m", cur, [ev("TRANSFER", -60, amount=7), ev("MFS_CASHOUT", -1, amount=99)]) == 7
    assert fact("f.tr_max_60m", cur, []) is None


def test_last_memo_and_last_out_memo():
    cur = ev("TRANSFER")
    history = [ev("TRANSFER", -50, memo="old"), ev("MFS_CASHOUT", -10, memo="cash"), ev("CARD_TXN", -1, memo="x")]
    assert fact("f.last_memo", cur, history) == "old"  # no window: any earlier transfer
    assert fact("f.last_out_memo", cur, history) == "cash"
    assert fact("f.last_memo", cur, []) is None
    # the latest event decides, even when it has no memo: no fall back to an older one
    history.append(ev("TRANSFER", -5))
    assert fact("f.last_memo", cur, history) is None
    assert fact("f.last_out_memo", cur, history) is None
    history[-1]["memo"] = None
    assert fact("f.last_memo", cur, history) is None
    history[-1]["memo"] = ""
    assert fact("f.last_memo", cur, history) == ""  # empty string is present
    other = ev("TRANSFER", -1, memo="m", account_id="A-2")
    assert fact("f.last_memo", cur, [other]) is None


def test_last_reset_method_and_new_device():
    cur = ev("TRANSFER")
    history = [ev("PASSWORD_RESET", -300, method="SMS_OTP"), ev("PASSWORD_RESET", -200, method="CALL_CENTER"),
               ev("DEVICE_CHANGE", -100, old_device_id="D1", new_device_id="D2"),
               ev("DEVICE_CHANGE", -50, old_device_id="D2", new_device_id="D3")]
    assert fact("f.last_reset_method", cur, history) == "CALL_CENTER"
    assert fact("f.new_device", cur, history) == "D3"
    assert fact("f.new_device", cur, []) is None
    history.append(ev("PASSWORD_RESET", -1))
    assert fact("f.last_reset_method", cur, history) is None


def test_mins_since_floor_and_missing():
    cur = ev("TRANSFER")
    swap = ev("SIM_SWAP", -15.5)
    assert fact("f.mins_since_sim_swap", cur, [swap]) == 15  # 930 s -> 15 whole minutes
    assert fact("f.mins_since_sim_swap", cur, [ev("SIM_SWAP", -15 / 60)]) == 0  # 15 s
    assert fact("f.mins_since_sim_swap", cur, []) is None
    assert fact("f.mins_since_sim_swap", cur, [ev("SIM_SWAP", -400)]) == 400  # no window
    assert fact("f.mins_since_sim_swap", cur, [ev("SIM_SWAP", -400), ev("SIM_SWAP", -20)]) == 20  # latest
    other = ev("SIM_SWAP", -1)
    other["customer"] = {**CUSTOMER, "id": "C-2"}
    assert fact("f.mins_since_sim_swap", cur, [other]) is None
    assert fact("f.mins_since_device_change", cur, [ev("DEVICE_CHANGE", -2.5)]) == 2
    assert fact("f.mins_since_reset", cur, [ev("PASSWORD_RESET", -61)]) == 61


def test_mins_since_login_and_fail_filters():
    cur = ev("TRANSFER")
    history = [ev("LOGIN", -30, success=True), ev("LOGIN", -20, success=False), ev("LOGIN", -10),
               ev("LOGIN", -5, success=True), ev("LOGIN", -3, success=False)]
    assert fact("f.mins_since_login", cur, history) == 5
    assert fact("f.mins_since_fail", cur, history) == 3
    assert fact("f.mins_since_login", cur, [ev("LOGIN", -3, success=False)]) is None
    assert fact("f.mins_since_fail", cur, [ev("LOGIN", -3, success=True)]) is None


def test_mins_since_out_uses_account_and_all_money_out_types():
    cur = ev("TRANSFER")
    history = [ev("BILL_PAY", -40), ev("CARD_TXN", -7), ev("SALARY_CREDIT", -1, account_id="A-1")]
    assert fact("f.mins_since_out", cur, history) == 7
    assert fact("f.mins_since_out", cur, history[2:]) is None
    assert fact("f.mins_since_out", cur, [ev("TRANSFER", -1, account_id="A-2")]) is None


# --------------------------------------------------------------------------------------------- built-ins

def test_account_balance_and_money_out_only():
    assert fact("account.balance", ev("TRANSFER"), balance=65000) == 65000
    assert fact("account.balance", ev("CARD_TXN"), balance=0) == 0
    assert fact("account.balance", ev("LOGIN"), balance=5) is None


@pytest.mark.parametrize("iso, hour", [
    ("2026-12-10T23:59:59+06:00", 23), ("2026-12-11T00:00:00+06:00", 0), ("2026-12-11T03:30:00+06:00", 3),
    ("2026-12-10T22:30:00+06:00", 22),
])
def test_txn_hour_is_dhaka_clock(iso, hour):
    event = ev("BILL_PAY")
    event["_t"] = int(datetime.fromisoformat(iso).timestamp())
    assert fact("txn.hour", event) == hour
    assert fact("txn.hour", {**event, "type": "SIM_SWAP"}) is None


def test_txn_geo_is_home():
    assert fact("txn.geo_is_home", ev("TRANSFER", geo="Rajshahi")) is True
    assert fact("txn.geo_is_home", ev("MFS_CASHOUT", geo="Dhaka")) is False
    assert fact("txn.geo_is_home", ev("MFS_CASHOUT", geo="rajshahi")) is False  # exact comparison
    assert fact("txn.geo_is_home", ev("CARD_TXN")) is None  # no geo
    assert fact("txn.geo_is_home", ev("BILL_PAY")) is None
    assert fact("txn.geo_is_home", ev("LOGIN", geo="Rajshahi")) is None  # not money-out
    assert fact("txn.geo_is_home", ev("TRANSFER", geo=None)) is None


def test_amount_pct_of_monthly_avg():
    assert fact("txn.amount_pct_of_monthly_avg", ev("TRANSFER", amount=15000)) == 50
    assert fact("txn.amount_pct_of_monthly_avg", ev("TRANSFER", amount=10)) == 0
    assert fact("txn.amount_pct_of_monthly_avg", ev("TRANSFER", amount=1)) == 0
    assert fact("txn.amount_pct_of_monthly_avg", ev("TRANSFER", amount=30001)) == 100  # floor(100.0033)
    big = ev("TRANSFER", amount=7)
    big["customer"] = {**CUSTOMER, "avg_monthly_out": 0}
    assert fact("txn.amount_pct_of_monthly_avg", big) == 700  # max(1, 0) = 1
    huge = ev("CARD_TXN", amount=10**12)
    assert fact("txn.amount_pct_of_monthly_avg", huge) == 10**12 * 100 // 30000  # exceeds 32 bits, exact ints
    assert fact("txn.amount_pct_of_monthly_avg", ev("SALARY_CREDIT", amount=5)) is None


def test_counterparty_is_new_and_transfer_only():
    assert fact("counterparty.is_new", ev("TRANSFER", counterparty={"account_id": "X", "first_seen": None})) is True
    assert fact("counterparty.is_new", ev("TRANSFER", counterparty={"account_id": "X", "first_seen": "2026-12-01"})) is False
    assert fact("counterparty.is_new", ev("TRANSFER", counterparty={"account_id": "X"})) is True  # missing = null
    assert fact("counterparty.is_new", ev("MFS_CASHOUT")) is None
    assert fact("counterparty.is_new", ev("CARD_TXN")) is None


def test_first_seen_days_counts_dhaka_calendar_days():
    def transfer(iso, first_seen):
        event = ev("TRANSFER", counterparty={"account_id": "X", "first_seen": first_seen})
        event["_t"] = int(datetime.fromisoformat(iso).timestamp())
        return event
    assert fact("counterparty.first_seen_days", transfer("2026-12-10T23:30:00+06:00", "2026-12-09")) == 1
    assert fact("counterparty.first_seen_days", transfer("2026-12-11T00:05:00+06:00", "2026-12-10")) == 1  # Dhaka date
    assert fact("counterparty.first_seen_days", transfer("2026-12-10T23:30:00+06:00", "2026-12-10")) == 0
    assert fact("counterparty.first_seen_days", transfer("2026-12-10T23:30:00+06:00", "2026-11-10")) == 30
    assert fact("counterparty.first_seen_days", transfer("2026-12-10T23:30:00+06:00", None)) is None
    assert fact("counterparty.first_seen_days", ev("MFS_CASHOUT")) is None


def test_confirmed_fraud():
    cur = ev("TRANSFER", counterparty={"account_id": "X-9", "first_seen": None})
    assert fact("counterparty.confirmed_fraud", cur, fraud={"X-9"}) is True
    assert fact("counterparty.confirmed_fraud", cur, fraud={"X-1"}) is False
    assert fact("counterparty.confirmed_fraud", cur) is False
    assert fact("counterparty.confirmed_fraud", ev("MFS_CASHOUT"), fraud={"X-9"}) is None


def test_mins_since_beneficiary_add():
    cur = ev("TRANSFER", counterparty={"account_id": "X-1", "first_seen": None})
    def add(minute, account="X-1", customer="C-1"):
        e = ev("BENEFICIARY_ADD", minute, beneficiary={"account_id": account, "bank": "B", "name": "N"})
        e["customer"] = {**CUSTOMER, "id": customer}
        return e
    assert fact("counterparty.mins_since_beneficiary_add", cur, [add(-90.5)]) == 90
    assert fact("counterparty.mins_since_beneficiary_add", cur, [add(-90), add(-10)]) == 10  # latest add
    assert fact("counterparty.mins_since_beneficiary_add", cur, [add(-10, account="X-2")]) is None
    assert fact("counterparty.mins_since_beneficiary_add", cur, [add(-10, customer="C-2")]) is None
    assert fact("counterparty.mins_since_beneficiary_add", cur, []) is None
    assert fact("counterparty.mins_since_beneficiary_add", ev("MFS_CASHOUT"), [add(-1)]) is None


# --------------------------------------------------------------------------------------------- event.*

def test_event_paths():
    e = ev("TRANSFER", amount=500, memo=None, geo="", rail="NPSB", success=False,
           counterparty={"account_id": "X-1", "first_seen": None}, tags=["a", "b"])
    assert fact("event.amount", e) == 500
    assert fact("event.type", e) == "TRANSFER"
    assert fact("event.customer.segment", e) == "SALARIED"
    assert fact("event.counterparty.account_id", e) == "X-1"
    assert fact("event.memo", e) is None  # null is missing
    assert fact("event.geo", e) == ""  # empty string is present
    assert fact("event.success", e) is False
    assert fact("event.merchant.country", e) is None
    assert fact("event.counterparty.first_seen", e) is None
    assert fact("event.tags", e) is None  # not a keyword-table field: ignored (PS 7.2, RL 1.5)
    assert fact("event.tags.0", e) is None  # elements cannot be addressed
    assert fact("event.tags[0]", e) is None
    assert fact("event._t", e) is None  # internal key is invisible
    assert fact("event.", e) is None
    assert fact("event.amount.x", e) is None
    assert fact("event.session_id", {**e, "session_id": "S-1"}) is None  # only keyword-table event fields


@pytest.mark.parametrize("name", ["f.failed_logins_15m", "f.out_count_5m", "risk.score", "f.nothing", "", "amount",
                                  "txn.hour2", "account_balance"])
def test_undefined_keywords_are_missing(name):
    assert fact(name, ev("TRANSFER", amount=1), [ev("LOGIN", -1, success=False)]) is None


def test_night_0_seq_6_facts():
    login1 = ev("LOGIN", -40, success=False)
    login2 = ev("LOGIN", -17, success=False)
    swap = ev("SIM_SWAP", -15)
    cur = ev("TRANSFER", amount=15000, counterparty={"account_id": "X-771", "first_seen": None})
    history = [login1, login2, swap]
    assert fact("f.mins_since_sim_swap", cur, history) == 15
    assert fact("counterparty.is_new", cur, history) is True
    assert fact("f.out_count_10m", cur, history) == 0
    assert fact("f.failed_logins_45m", cur, history) == 2
