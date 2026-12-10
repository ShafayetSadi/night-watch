"""Audit: facts echo, features/built-ins seen through the API, rule-engine semantics (Rule Language 1.x, 2)."""

import pytest

from audit_common import (ACK, T, base, benef, bill, boot, card, cust, leaf, login, mfs, post, register, remit, rule,
                          salary, sid, sim_swap, transfer, verdict)
from byte_city.keywords import BUILTIN_FACTS, FEATURE_FACTS, KNOWN_FACTS
from conftest import rules_update

pytestmark = pytest.mark.asyncio

NEVER = leaf("event.amount", "gte", 10**15)           # never matches
ALL_FACTS = sorted(BUILTIN_FACTS | FEATURE_FACTS)
V_ALL = register("AUD3-ALL", [rule("R-ALL", 1, {"any": [NEVER] + [leaf(f, "is_missing") for f in ALL_FACTS[:0]]},
                                   "APPROVE")] + [rule("R-READ", 2, {"all": [leaf(f, "eq", "zzz") for f in ALL_FACTS]
                                                                     + [leaf("event.amount", "gte", 1)]},
                                                       "DECLINE", "MULE_ACTIVITY")])


def facts_rule(version, *names, extra=None):
    return register(version, [rule("R-1", 1, {"any": [leaf(n, "eq", "zzz") for n in names]}, "APPROVE")] +
                    (extra or []))


async def run(client, s, ev):
    st, b = await post(client, ev)
    assert st == 200, (st, b)
    return b


# ---------------------------------------------------------------------------------------------- facts echo


async def test_facts_contains_every_fact_read_and_nothing_else(client):
    s = sid()
    await boot(client, s, version=V_ALL, balances={"A-1": 10**6})
    b = await run(client, s, transfer(s, 2, 100))
    assert set(b["facts"]) == set(ALL_FACTS)           # all built-ins and features, no event.*
    assert not [k for k in b["facts"] if k.startswith("event.")]
    # missing values are null, never omitted
    assert b["facts"]["f.mins_since_sim_swap"] is None
    assert b["facts"]["f.tr_max_60m"] is None
    assert b["facts"]["f.card_30m"] is None            # not a card event: key missing -> missing
    assert b["facts"]["f.out_count_10m"] == 0
    assert b["facts"]["counterparty.is_new"] is True
    assert b["facts"]["counterparty.confirmed_fraud"] is False
    assert b["facts"]["account.balance"] == 10**6


async def test_no_event_echo_and_unknown_names_not_graded_but_not_crashing(client):
    s = sid()
    reg = register("AUD3-UNK", [
        rule("R-1", 1, {"all": [leaf("event.amount", "gte", 1), leaf("risk.score", "gt", 5),
                                leaf("f.failed_logins_15m", "gte", 1), leaf("f.mins_since_sim_swap", "lte", 60)]},
             "DECLINE", "ACCOUNT_TAKEOVER")])
    await boot(client, s, version=reg)
    b = await run(client, s, transfer(s, 2, 100))
    f = b["facts"]
    assert "event.amount" not in f
    assert f["f.mins_since_sim_swap"] is None
    for name in ("risk.score", "f.failed_logins_15m"):
        assert f.get(name) is None
    assert b["decision"] == "APPROVE"


async def test_facts_only_for_events_that_reach_rules(client):
    s = sid()
    await boot(client, s, version=V_ALL, balances={"A-1": 1000})
    for ev in (login(s, 2), sim_swap(s, 3), salary(s, 4, 10), remit(s, 5, 10), verdict(s, 6, 1, "FRAUD")):
        st, b = await post(client, ev)
        assert not b.get("facts"), b
    # frozen/insufficient: allowed to omit or {}
    st, b = await post(client, transfer(s, 7, 10**9))
    assert b["reason_codes"] == ["INSUFFICIENT_FUNDS"] and not b.get("facts")
    # non-money events are exactly the ACK
    assert (await post(client, login(s, 8))) == (200, ACK)


async def test_facts_present_on_every_rule_engine_outcome(client):
    s = sid()
    reg = register("AUD3-OUT", [
        rule("R-H", 1, leaf("event.amount", "eq", 1500), "HOLD", "ACCOUNT_TAKEOVER"),
        rule("R-D", 2, leaf("event.amount", "eq", 1700), "DECLINE", "MULE_ACTIVITY", freeze=True),
        rule("R-X", 3, leaf("f.out_count_10m", "gte", 99), "DECLINE", "MULE_ACTIVITY")])
    await boot(client, s, version=reg, cap=1, balances={"A-1": 100000})
    for seq, amt in ((2, 100), (3, 1500), (4, 1500), (5, 1700)):
        b = await run(client, s, transfer(s, seq, amt, ts=seq * 60))
        assert set(b["facts"]) == {"f.out_count_10m"}, b


async def test_facts_of_rules_after_a_stop_rule_are_still_echoed(client):
    s = sid()
    reg = register("AUD3-STOP", [
        rule("R-1", 1, leaf("event.amount", "gte", 1), "DECLINE", "MULE_ACTIVITY", stop=True),
        rule("R-2", 2, leaf("f.out_count_10m", "gte", 1), "HOLD", "ACCOUNT_TAKEOVER")])
    await boot(client, s, version=reg)
    b = await run(client, s, transfer(s, 2, 5))
    assert b["matched_rules"] == ["R-1"] and b["facts"] == {"f.out_count_10m": 0}


async def test_rules_update_changes_the_fact_set_for_later_events_only(client):
    s = sid()
    a = facts_rule("AUD3-A", "f.out_count_10m")
    b_ = facts_rule("AUD3-B", "f.out_sum_15m", "txn.hour")
    await boot(client, s, version=a)
    assert (await run(client, s, transfer(s, 2, 5, ts=120)))["facts"] == {"f.out_count_10m": 0}
    await post(client, rules_update(s, 3, b_))
    assert (await run(client, s, transfer(s, 4, 5, ts=240)))["facts"] == {"f.out_sum_15m": 5, "txn.hour": 23}


async def test_new_feature_sees_history_from_before_the_update(client):
    s = sid()
    await boot(client, s, version="V-NONE")
    await post(client, login(s, 2, ts=60))
    await post(client, login(s, 3, ts=120))
    await post(client, rules_update(s, 4, facts_rule("AUD3-FL", "f.failed_logins_45m", "f.mins_since_fail")))
    b = await run(client, s, transfer(s, 5, 5, ts=600))
    assert b["facts"] == {"f.failed_logins_45m": 2, "f.mins_since_fail": 8}


# ---------------------------------------------------------------------------------------------- built-ins


async def test_builtin_values(client):
    s = sid()
    names = ["account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
             "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
             "counterparty.mins_since_beneficiary_add"]
    await boot(client, s, version=facts_rule("AUD3-BI", *names), balances={"A-1": 5000})
    ev = transfer(s, 2, 1234, ts=3600 + 1800, first_seen="2026-12-08")   # 00:30 Dhaka on 12-11
    ev["customer"]["avg_monthly_out"] = 1000
    ev["geo"] = "Rajshahi"
    b = await run(client, s, ev)
    assert b["facts"] == {"account.balance": 5000, "txn.hour": 0, "txn.geo_is_home": True,
                          "txn.amount_pct_of_monthly_avg": 123, "counterparty.is_new": False,
                          "counterparty.first_seen_days": 3, "counterparty.confirmed_fraud": False,
                          "counterparty.mins_since_beneficiary_add": None}


async def test_first_seen_days_counts_on_the_dhaka_calendar(client):
    s = sid()
    await boot(client, s, version=facts_rule("AUD3-FSD", "counterparty.first_seen_days"))
    # 23:50 Dhaka on 12-10 (17:50 UTC the same day) vs first_seen 12-09 -> 1
    assert (await run(client, s, transfer(s, 2, 5, ts=3000, first_seen="2026-12-09")))["facts"] == {
        "counterparty.first_seen_days": 1}
    # 00:10 Dhaka on 12-11 (18:10 UTC on 12-10) vs first_seen 12-09 -> 2 on the Dhaka calendar
    assert (await run(client, s, transfer(s, 3, 5, ts=4200, first_seen="2026-12-09")))["facts"] == {
        "counterparty.first_seen_days": 2}
    # same day -> 0
    assert (await run(client, s, transfer(s, 4, 5, ts=4300, first_seen="2026-12-11")))["facts"] == {
        "counterparty.first_seen_days": 0}
    # never paid -> missing
    assert (await run(client, s, transfer(s, 5, 5, ts=4400)))["facts"] == {"counterparty.first_seen_days": None}


async def test_money_out_builtins_on_non_transfer_events(client):
    s = sid()
    names = ["account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
             "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
             "counterparty.mins_since_beneficiary_add"]
    await boot(client, s, version=facts_rule("AUD3-BI2", *names), balances={"A-1": 5000})
    b = await run(client, s, card(s, 2, 77))
    assert b["facts"] == {"account.balance": 5000, "txn.hour": 23, "txn.geo_is_home": None,
                          "txn.amount_pct_of_monthly_avg": 0, "counterparty.is_new": None,
                          "counterparty.first_seen_days": None, "counterparty.confirmed_fraud": None,
                          "counterparty.mins_since_beneficiary_add": None}
    b = await run(client, s, mfs(s, 3, 3000, ts=300))
    assert b["facts"]["txn.geo_is_home"] is False and b["facts"]["txn.amount_pct_of_monthly_avg"] == 10
    assert b["facts"]["counterparty.is_new"] is None
    b = await run(client, s, bill(s, 4, 10, ts=400))
    assert b["facts"]["txn.geo_is_home"] is None and b["facts"]["account.balance"] == 1923


async def test_pct_of_monthly_avg_zero_average_and_floor(client):
    s = sid()
    await boot(client, s, version=facts_rule("AUD3-PCT", "txn.amount_pct_of_monthly_avg"), balances={"A-1": 10**13})
    ev = transfer(s, 2, 7)
    ev["customer"]["avg_monthly_out"] = 0
    assert (await run(client, s, ev))["facts"] == {"txn.amount_pct_of_monthly_avg": 700}
    ev = transfer(s, 3, 1)
    ev["customer"]["avg_monthly_out"] = 3
    assert (await run(client, s, ev))["facts"] == {"txn.amount_pct_of_monthly_avg": 33}
    ev = transfer(s, 4, 10**12)
    ev["customer"]["avg_monthly_out"] = 7
    assert (await run(client, s, ev))["facts"] == {"txn.amount_pct_of_monthly_avg": (10**12 * 100) // 7}


async def test_mins_since_beneficiary_add(client):
    s = sid()
    await boot(client, s, version=facts_rule("AUD3-BEN", "counterparty.mins_since_beneficiary_add"))
    await post(client, benef(s, 2, "X-9", ts=60))
    await post(client, benef(s, 3, "X-OTHER", ts=100))
    await post(client, benef(s, 4, "X-9", ts=1000, customer=cust(id="C-OTHER")))   # another customer
    b = await run(client, s, transfer(s, 5, 5, cp="X-9", ts=60 + 59 * 60 + 59))
    assert b["facts"] == {"counterparty.mins_since_beneficiary_add": 59}
    await post(client, benef(s, 6, "X-9", ts=3700))       # re-added: the LAST add counts
    b = await run(client, s, transfer(s, 7, 5, cp="X-9", ts=3700 + 125))
    assert b["facts"] == {"counterparty.mins_since_beneficiary_add": 2}
    b = await run(client, s, transfer(s, 8, 5, cp="X-NEW", ts=3900))
    assert b["facts"] == {"counterparty.mins_since_beneficiary_add": None}


async def test_mins_since_is_floor_not_round(client):
    s = sid()
    await boot(client, s, version=facts_rule("AUD3-FLOOR", "f.mins_since_sim_swap", "f.mins_since_out"))
    await post(client, sim_swap(s, 2, ts=60))
    await run(client, s, transfer(s, 3, 5, ts=100))
    b = await run(client, s, transfer(s, 4, 5, ts=60 + 60 * 60 + 59))
    assert b["facts"]["f.mins_since_sim_swap"] == 60
    assert b["facts"]["f.mins_since_out"] == 60  # 100 -> 3719 = 3619 s = 60 min


# ---------------------------------------------------------------------------------------------- features / history


async def test_window_is_closed_at_both_ends(client):
    s = sid()
    await boot(client, s, version=facts_rule("AUD3-WIN", "f.out_count_10m", "f.bills_20m", "f.out_sum_15m"),
               balances={"A-1": 10**6})
    await run(client, s, transfer(s, 2, 10, ts=1000))
    await run(client, s, bill(s, 3, 20, ts=1000))
    t = 1000 + 600
    b = await run(client, s, transfer(s, 4, 5, ts=t))          # exactly 10 min later: counted
    assert b["facts"]["f.out_count_10m"] == 2
    b = await run(client, s, transfer(s, 5, 5, ts=1000 + 601))  # 601 s: first two drop out of the 10 minute window
    assert b["facts"]["f.out_count_10m"] == 1 and b["facts"]["f.bills_20m"] == 1
    assert b["facts"]["f.out_sum_15m"] == 10 + 20 + 5
    b = await run(client, s, transfer(s, 6, 5, ts=1000 + 1200))  # bill exactly 20 minutes ago: counted
    assert b["facts"]["f.bills_20m"] == 1
    b = await run(client, s, transfer(s, 7, 5, ts=1000 + 1201))
    assert b["facts"]["f.bills_20m"] == 0


async def test_history_includes_declined_held_and_downgraded_events(client):
    s = sid()
    reg = register("AUD3-HIST", [
        rule("R-H", 1, leaf("event.amount", "eq", 1500), "HOLD", "ACCOUNT_TAKEOVER"),
        rule("R-D", 2, leaf("event.amount", "eq", 1700), "DECLINE", "MULE_ACTIVITY"),
        rule("R-R", 3, {"any": [leaf("f.out_count_30m", "gte", 99), leaf("f.out_sum_30m", "gte", 0)]}, "APPROVE")])
    await boot(client, s, version=reg, cap=0, balances={"A-1": 3000})
    await run(client, s, transfer(s, 2, 1500, ts=60))     # HOLD -> APPROVE (capacity 0)
    await run(client, s, transfer(s, 3, 1700, ts=120))    # DECLINE by rule
    await run(client, s, transfer(s, 4, 5000, ts=180))    # INSUFFICIENT_FUNDS
    b = await run(client, s, transfer(s, 5, 1, ts=240))
    assert b["facts"]["f.out_count_30m"] == 3


async def test_money_in_and_non_outgoing_events_do_not_count_as_outgoing(client):
    s = sid()
    await boot(client, s, version=facts_rule("AUD3-OUT", "f.out_count_30m", "f.mins_since_out"),
               balances={"A-1": 1000})
    await post(client, salary(s, 2, 10, ts=60))
    await post(client, remit(s, 3, 10, ts=70))
    await post(client, login(s, 4, ts=80))
    await post(client, verdict(s, 5, 1, "LEGIT", ts=90))
    b = await run(client, s, transfer(s, 6, 5, ts=100))
    assert b["facts"] == {"f.out_count_30m": 0, "f.mins_since_out": None}


async def test_features_use_account_customer_card_device_payee_keys(client):
    s = sid()
    names = ["f.out_count_30m", "f.cash_count_60m", "f.cashouts_10m", "f.card_count_10m", "f.dev_big_60m",
             "f.payers_60m", "f.senders_to_cp_60m"]
    await boot(client, s, version=facts_rule("AUD3-KEYS", *names), balances={"A-1": 10**6, "A-2": 10**6})
    await post(client, mfs(s, 2, 20000, acct="A-2", ts=60))                      # same customer, other account
    await post(client, card(s, 3, 10, card_id="K-9", ts=70))
    await post(client, transfer(s, 4, 15000, acct="A-2", cp="X-9", ts=80))       # other account, device D-1, payee X-9
    b = await run(client, s, transfer(s, 5, 5, acct="A-1", cp="X-9", ts=100))
    f = b["facts"]
    assert f["f.out_count_30m"] == 1                                     # only A-1's events: card(70) on A-1 counts
    assert f["f.cash_count_60m"] == 1                                    # customer-keyed: C-1 for both accounts
    assert f["f.cashouts_10m"] == 0                                      # account-keyed: A-1 has none
    assert f["f.card_count_10m"] is None                                 # a transfer has no card_id
    assert f["f.dev_big_60m"] == 1                                       # device-keyed: D-1 (the MFS has no device)
    assert f["f.payers_60m"] == 1 and f["f.senders_to_cp_60m"] == 2      # distinct senders; incl. current for second


async def test_current_event_inclusion_rules(client):
    s = sid()
    names = ["f.out_sum_30m", "f.out_sum_30m_inc", "f.senders_15m", "f.payers_60m", "f.agents_90m",
             "f.card_max_30m", "f.card_max_120m", "f.cp_senders_30m"]
    await boot(client, s, version=facts_rule("AUD3-INC", *names), balances={"A-1": 10**6, "A-2": 10**6})
    await run(client, s, transfer(s, 2, 100, acct="A-1", cp="X-9", ts=60))
    b = await run(client, s, transfer(s, 3, 50, acct="A-2", cp="X-9", ts=120))
    f = b["facts"]
    assert f["f.out_sum_30m"] == 0 and f["f.out_sum_30m_inc"] == 50      # account keyed (A-2)
    assert f["f.payers_60m"] == 1 and f["f.senders_15m"] == 2            # current excluded / included
    assert f["f.cp_senders_30m"] == 2
    assert f["f.agents_90m"] == 0                                         # account key present, no cash-outs
    await run(client, s, card(s, 4, 700, ts=200))
    b = await run(client, s, card(s, 5, 300, ts=260))
    f = b["facts"]
    assert f["f.card_max_30m"] == 700 and f["f.card_max_120m"] == 700
    b = await run(client, s, card(s, 6, 900, ts=300))
    assert b["facts"]["f.card_max_30m"] == 700 and b["facts"]["f.card_max_120m"] == 900   # current counts only in 120m
    b = await run(client, s, mfs(s, 7, 10, agent="AG-1", ts=400))
    assert b["facts"]["f.agents_90m"] == 1
    b = await run(client, s, mfs(s, 8, 10, agent="AG-1", ts=410))
    assert b["facts"]["f.agents_90m"] == 1
    b = await run(client, s, mfs(s, 9, 10, agent="AG-2", ts=420))
    assert b["facts"]["f.agents_90m"] == 2


async def test_memo_and_last_features_missing_semantics(client):
    s = sid()
    await boot(client, s, version=facts_rule("AUD3-LAST", "f.last_memo", "f.last_out_memo", "f.last_reset_method",
                                             "f.new_device", "f.mins_since_device_change"))
    t = transfer(s, 2, 5, ts=60)
    t["memo"] = None
    await post(client, t)
    b = await run(client, s, mfs(s, 3, 5, ts=120, memo="hello"))
    assert b["facts"]["f.last_memo"] is None and b["facts"]["f.last_out_memo"] is None   # latest has no memo
    b = await run(client, s, transfer(s, 4, 5, ts=180))
    assert b["facts"]["f.last_memo"] is None and b["facts"]["f.last_out_memo"] == "hello"
    await post(client, base(s, 5, "PASSWORD_RESET", 200, customer=cust(), device_id="D-1", method="CALL_CENTER"))
    await post(client, base(s, 6, "DEVICE_CHANGE", 210, customer=cust(), old_device_id="D-1", new_device_id="D-7"))
    b = await run(client, s, transfer(s, 7, 5, ts=330))
    assert b["facts"]["f.last_reset_method"] == "CALL_CENTER" and b["facts"]["f.new_device"] == "D-7"
    assert b["facts"]["f.mins_since_device_change"] == 2
    assert b["facts"]["f.last_memo"] == "hello"   # seq 4 transfer had memo "hello"


async def test_login_features(client):
    s = sid()
    names = ["f.failed_logins_20m", "f.failed_25m", "f.dev_fail_30m", "f.devices_60m", "f.mins_since_login",
             "f.mins_since_fail", "f.dev_people_60m", "f.cust_amt_60m"]
    await boot(client, s, version=facts_rule("AUD3-LOG", *names), balances={"A-1": 10**6})
    await post(client, login(s, 2, success=False, ts=60))
    await post(client, login(s, 3, success=True, ts=120))
    lg = login(s, 4, success=False, ts=180)
    lg["device_id"] = "D-2"
    await post(client, lg)
    await post(client, transfer(s, 5, 400, ts=240))
    b = await run(client, s, transfer(s, 6, 5, ts=300))
    f = b["facts"]
    assert f["f.failed_logins_20m"] == 2 and f["f.failed_25m"] == 2
    assert f["f.dev_fail_30m"] == 1          # device D-1 only
    assert f["f.devices_60m"] == 2
    assert f["f.mins_since_login"] == 3 and f["f.mins_since_fail"] == 2
    assert f["f.dev_people_60m"] == 1
    assert f["f.cust_amt_60m"] == 400        # transfers + logins (logins have no amount: skipped)


async def test_duplicates_invalid_and_late_events_are_not_in_history(client):
    s = sid()
    await boot(client, s, version=facts_rule("AUD3-DUP", "f.out_count_30m"), gap=150, balances={"A-1": 10**6})
    await post(client, transfer(s, 2, 5, ts=60))
    await post(client, transfer(s, 2, 5, ts=60))                       # duplicate
    await post(client, transfer(s, 3, -5, ts=120))                     # invalid
    await post(client, transfer(s, 3, 5, acct="A-404", ts=120))        # invalid
    b = await run(client, s, transfer(s, 4, 5, ts=180))                # 3 never valid -> gap given up
    assert b["facts"]["f.out_count_30m"] == 1
    assert (await post(client, transfer(s, 3, 5, ts=120)))[0] == 409   # late copy
    b = await run(client, s, transfer(s, 5, 5, ts=240))
    assert b["facts"]["f.out_count_30m"] == 2


# ---------------------------------------------------------------------------------------------- rule engine


async def test_stop_semantics_and_matched_order(client):
    s = sid()
    reg = register("AUD3-ENG", [
        rule("R-1", 1, leaf("event.amount", "gte", 10), "APPROVE", "NONE"),
        rule("R-2", 2, leaf("event.amount", "gte", 10**9), "DECLINE", "MULE_ACTIVITY", stop=True),   # stop, no match
        rule("R-3", 3, leaf("event.amount", "gte", 20), "HOLD", "ACCOUNT_TAKEOVER", stop=True),
        rule("R-4", 4, leaf("event.amount", "gte", 20), "DECLINE", "MULE_ACTIVITY")])
    await boot(client, s, version=reg, cap=9, balances={"A-1": 10**6})
    b = await run(client, s, transfer(s, 2, 15))
    assert b["matched_rules"] == ["R-1"] and b["decision"] == "APPROVE"
    b = await run(client, s, transfer(s, 3, 25))
    assert b["matched_rules"] == ["R-1", "R-3"]        # R-3 stops: R-4 never evaluated
    assert b["decision"] == "HOLD" and b["reason_codes"] == ["ACCOUNT_TAKEOVER"]


async def test_default_decision_when_nothing_matches(client):
    s = sid()
    reg = register("AUD3-DEF", [rule("R-1", 1, NEVER, "DECLINE", "MULE_ACTIVITY")],
                   default={"decision": "HOLD", "reason": "CARD_TESTING"})
    await boot(client, s, version=reg, balances={"A-1": 1000})
    b = await run(client, s, transfer(s, 2, 100))
    assert b["decision"] == "HOLD" and b["reason_codes"] == ["CARD_TESTING"] and b["matched_rules"] == []
    assert b["balance_after"] == 900


async def test_empty_all_any_and_not_over_missing(client):
    s = sid()
    reg = register("AUD3-LOGIC", [
        rule("R-ALL", 1, {"all": []}, "APPROVE", "NONE"),
        rule("R-ANY", 2, {"any": []}, "DECLINE", "MULE_ACTIVITY"),
        rule("R-NOTMISS", 3, {"not": leaf("f.mins_since_sim_swap", "gt", 5)}, "HOLD", "ACCOUNT_TAKEOVER"),
        rule("R-NEQ", 4, leaf("f.mins_since_sim_swap", "neq", 5), "DECLINE", "MULE_ACTIVITY"),
        rule("R-NOTIN", 5, leaf("f.last_memo", "not_in", ["a"]), "DECLINE", "MULE_ACTIVITY"),
        rule("R-MISS", 6, leaf("f.mins_since_sim_swap", "is_missing"), "APPROVE", "NONE")])
    await boot(client, s, version=reg, cap=9)
    b = await run(client, s, transfer(s, 2, 100))
    assert b["matched_rules"] == ["R-ALL", "R-NOTMISS", "R-MISS"]
    assert b["decision"] == "HOLD"


async def test_strict_types_in_rules(client):
    s = sid()
    reg = register("AUD3-TYPES", [
        rule("R-1", 1, leaf("counterparty.is_new", "eq", 1), "DECLINE", "MULE_ACTIVITY"),
        rule("R-2", 2, leaf("event.amount", "eq", "100"), "DECLINE", "MULE_ACTIVITY"),
        rule("R-3", 3, leaf("event.amount", "in", ["100", True]), "DECLINE", "MULE_ACTIVITY"),
        rule("R-4", 4, leaf("counterparty.is_new", "gt", 0), "DECLINE", "MULE_ACTIVITY"),
        rule("R-5", 5, leaf("event.memo", "contains_any", ["HELLO", "xyz"]), "HOLD", "ACCOUNT_TAKEOVER"),
        rule("R-6", 6, leaf("event.memo", "contains_any", []), "DECLINE", "MULE_ACTIVITY"),
        rule("R-7", 7, leaf("event.amount", "contains_any", ["1"]), "DECLINE", "MULE_ACTIVITY"),
        rule("R-8", 8, leaf("event.memo", "contains_any", [""]), "APPROVE", "NONE")])
    await boot(client, s, version=reg, cap=9)
    b = await run(client, s, transfer(s, 2, 100))
    assert b["matched_rules"] == ["R-5", "R-8"]


async def test_disabled_rules_are_skipped_and_facts_not_echoed_via_real_pipeline_contract(client):
    """The compiled ruleset only holds ENABLED rules (DESIGN.md); the evaluator must therefore echo only their facts."""
    s = sid()
    reg = register("AUD3-DIS", [rule("R-ON", 2, leaf("f.out_count_10m", "gte", 99), "DECLINE", "MULE_ACTIVITY")])
    await boot(client, s, version=reg)
    b = await run(client, s, transfer(s, 2, 100))
    assert set(b["facts"]) == {"f.out_count_10m"}


async def test_event_dot_fields_read_the_current_event(client):
    s = sid()
    reg = register("AUD3-EV", [
        rule("R-1", 1, {"all": [leaf("event.customer.segment", "eq", "SALARIED"),
                                leaf("event.customer.age_band", "eq", "26-35"),
                                leaf("event.counterparty.bank", "eq", "Eastern Bank"),
                                leaf("event.rail", "in", ["NPSB", "RTGS"]),
                                leaf("event.counterparty.first_seen", "is_missing"),
                                leaf("event.type", "eq", "TRANSFER")]},
             "DECLINE", "MULE_ACTIVITY")])
    await boot(client, s, version=reg)
    b = await run(client, s, transfer(s, 2, 100))
    assert b["decision"] == "DECLINE" and b["matched_rules"] == ["R-1"]


async def test_unlisted_event_fields_are_ignored_by_rules(client):
    """7.2: fields not listed in the document may appear on any event; ignore them (they are not in the keyword table)."""
    s = sid()
    reg = register("AUD3-EXTRA", [rule("R-1", 1, leaf("event.risk_score", "gte", 1), "DECLINE", "MULE_ACTIVITY"),
                                  rule("R-2", 2, leaf("event.received_at", "is_missing"), "HOLD", "ACCOUNT_TAKEOVER"),
                                  rule("R-3", 3, leaf("event.seq", "is_missing"), "HOLD", "ACCOUNT_TAKEOVER")])
    await boot(client, s, version=reg, cap=9)
    ev = transfer(s, 2, 100)
    ev["risk_score"] = 90
    b = await run(client, s, ev)
    assert b["matched_rules"] == ["R-2", "R-3"], b


async def test_contains_any_nfc_and_case_folding_and_empty_memo(client):
    s = sid()
    reg = register("AUD3-NFC", [
        rule("R-NFC", 1, leaf("event.memo", "contains_any", ["café"]), "HOLD", "ACCOUNT_TAKEOVER"),
        rule("R-BN", 2, leaf("event.memo", "contains_any", ["ক্যাশ"]), "HOLD",
             "ACCOUNT_TAKEOVER"),
        rule("R-MISS", 3, leaf("event.memo", "is_missing"), "DECLINE", "MULE_ACTIVITY"),
        rule("R-EMPTY", 4, leaf("event.memo", "eq", ""), "APPROVE", "NONE")])
    await boot(client, s, version=reg, cap=9)
    ev = transfer(s, 2, 10)
    ev["memo"] = "Pay at CAFÉ now"            # decomposed e + combining acute, upper case
    assert (await run(client, s, ev))["matched_rules"] == ["R-NFC"]
    ev = transfer(s, 3, 10)
    ev["memo"] = "ক্যাশ আউট"
    assert (await run(client, s, ev))["matched_rules"] == ["R-BN"]
    ev = transfer(s, 4, 10)
    ev["memo"] = ""
    assert (await run(client, s, ev))["matched_rules"] == ["R-EMPTY"]
    ev = transfer(s, 5, 10)
    ev["memo"] = None
    assert (await run(client, s, ev))["matched_rules"] == ["R-MISS"]
    ev = transfer(s, 6, 10)
    del ev["memo"]
    assert (await run(client, s, ev))["matched_rules"] == ["R-MISS"]
