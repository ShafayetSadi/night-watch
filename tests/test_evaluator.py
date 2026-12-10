"""Tests for evaluator.py."""

from datetime import datetime

import pytest

from byte_city.evaluator import collect_fact_names, combine, eval_condition, evaluate
from byte_city.facts import FactContext

BASE = int(datetime.fromisoformat("2026-12-10T23:00:00+06:00").timestamp())
CUSTOMER = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
            "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Rajshahi"}


def ev(type_, minute=0.0, **fields):
    """Event at BASE + minute minutes. Money-out events get account A-1; customer is C-1."""
    event = {"type": type_, "_t": BASE + int(minute * 60), "customer": dict(CUSTOMER)}
    if type_ in ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"):
        event["account_id"] = "A-1"
    event.update(fields)
    return event


def leaf(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


def check(fact_value, op, value=None):
    return eval_condition(leaf("x", op, value), {"x": fact_value}.get)


# --------------------------------------------------------------------------------------------- groups

def test_groups():
    t, f = leaf("t", "eq", 1), leaf("t", "eq", 2)
    getter = {"t": 1}.get
    assert eval_condition({"all": []}, getter) is True
    assert eval_condition({"any": []}, getter) is False
    assert eval_condition({"all": [t, t]}, getter) and not eval_condition({"all": [t, f]}, getter)
    assert eval_condition({"any": [f, t]}, getter) and not eval_condition({"any": [f, f]}, getter)
    assert eval_condition({"not": f}, getter) is True and eval_condition({"not": t}, getter) is False
    assert eval_condition({"not": {"all": []}}, getter) is False
    assert eval_condition({"not": {"any": []}}, getter) is True
    assert eval_condition({"all": [{"any": [f, {"not": f}]}, t]}, getter) is True


def test_not_turns_missing_false_into_true():
    assert eval_condition({"not": leaf("missing", "eq", 1)}, {}.get) is True
    assert eval_condition({"not": leaf("missing", "neq", 1)}, {}.get) is True


def test_malformed_conditions_are_false_never_raise():
    assert eval_condition(None, {}.get) is False
    assert eval_condition({}, {}.get) is False
    assert eval_condition(leaf("x", "bogus", 1), {"x": 1}.get) is False


# --------------------------------------------------------------------------------------------- operators

def test_eq_strict_types():
    assert check(True, "eq", True) and not check(True, "eq", False)
    assert not check(True, "eq", 1)  # the spec's own example: is_new eq the number 1 never matches
    assert not check(1, "eq", True)
    assert not check(False, "eq", 0)
    assert check(5, "eq", 5) and not check(5, "eq", 6)
    assert not check("7000", "eq", 7000) and not check(7000, "eq", "7000")
    assert check("Cash", "eq", "Cash") and not check("cash", "eq", "Cash") and not check("Cash ", "eq", "Cash")
    assert check("", "eq", "")
    assert not check(None, "eq", None)  # missing never compares, even to null
    assert not check(None, "eq", 1)
    assert not check(10**12, "eq", 10**12 + 1) and check(10**12, "eq", 10**12)


def test_neq_missing_and_type_mismatch_are_false():
    assert check(5, "neq", 6) and not check(5, "neq", 5)
    assert not check(None, "neq", 6)
    assert not check("5", "neq", 6)  # type mismatch: false, not true
    assert not check(True, "neq", 1)
    assert check(True, "neq", False) and not check(True, "neq", True)
    assert check("a", "neq", "A")


@pytest.mark.parametrize("op, fact_value, value, expected", [
    ("gt", 5, 4, True), ("gt", 5, 5, False), ("gte", 5, 5, True), ("gte", 4, 5, False),
    ("lt", 4, 5, True), ("lt", 5, 5, False), ("lte", 5, 5, True), ("lte", 6, 5, False),
    ("gt", -3, -5, True), ("lte", -5, -5, True),
    ("gt", 2**40, 2**33, True),
    ("gt", True, 0, False), ("gte", True, 1, False), ("lt", False, 1, False), ("lte", False, 0, False),
    ("gt", 5, True, False),  # value must be a number too
    ("gt", "10", 5, False), ("gt", None, 5, False), ("lte", None, 5, False), ("gte", "abc", 5, False),
    ("gt", 5, "4", False),
])
def test_numeric_comparisons(op, fact_value, value, expected):
    assert check(fact_value, op, value) is expected


def test_in_and_not_in():
    assert check("BD", "in", ["BD", "US"]) and not check("PK", "in", ["BD", "US"])
    assert check("PK", "not_in", ["BD", "US"]) and not check("BD", "not_in", ["BD", "US"])
    assert not check("BD", "in", []) and check("BD", "not_in", [])  # empty list
    assert not check(None, "in", ["BD"]) and not check(None, "not_in", ["BD"]) and not check(None, "not_in", [])
    # mixed element types: an element of another type never equals the fact
    assert check(1, "in", [True, 1]) and not check(1, "in", [True, "1"])
    assert not check(True, "in", [1, "true"]) and check(True, "in", [1, True])
    assert check(1, "not_in", [True, "1"]) and check(True, "not_in", [1, "True"])
    assert not check(0, "in", [False]) and check(0, "not_in", [False])
    assert check("7", "not_in", [7]) and not check("7", "in", [7])
    assert not check("x", "in", "x") and not check("x", "not_in", "y")  # value must be an array


def test_contains_any():
    assert check("Send to Rakib Traders", "contains_any", ["rakib"])
    assert check("URGENT payment", "contains_any", ["xyz", "urgent"])
    assert check("abc", "contains_any", ["", "zzz"]) is True  # empty string matches any present string
    assert check("", "contains_any", [""]) is True  # even the empty string (present)
    assert not check("abc", "contains_any", [])  # empty list
    assert not check(None, "contains_any", [""])  # missing
    assert not check(12345, "contains_any", ["1"]) and not check(True, "contains_any", ["t"])
    assert not check("abc", "contains_any", "abc")
    assert check("ÉCOLE", "contains_any", ["école"])
    assert check("café", "contains_any", ["café"])  # NFD fact vs NFC needle
    assert check("café", "contains_any", ["café"])  # NFC fact vs NFD needle
    assert check("টাকা পাঠাও", "contains_any", ["টাকা"])  # Bangla kept as is
    assert not check("tomato", "contains_any", ["Tomatoes"])


def test_is_missing():
    assert check(None, "is_missing") is True
    assert check("", "is_missing") is False  # empty string is present
    assert check(0, "is_missing") is False
    assert check(False, "is_missing") is False
    assert check(None, "is_missing", "ignored") is True


# --------------------------------------------------------------------------------------------- evaluate()

def rule(id_, when, decision, reason, freeze=False, stop=False, priority=10):
    then = {"decision": decision, "reason": reason, "freeze": freeze}
    return {"id": id_, "priority": priority, "when": when, "then": then, "stop": stop}


DEFAULT = {"decision": "APPROVE", "reason": "NONE"}
ALWAYS = {"all": []}
NEVER = {"any": []}


def run(rules, current=None, history=(), default=DEFAULT):
    ctx = FactContext(current or ev("TRANSFER", amount=100), list(history), 1000, set())
    return evaluate({"version": "t", "default": default, "rules": rules}, ctx)


def test_no_rule_matches_gives_default():
    result = run([rule("R1", NEVER, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True)],
                 default={"decision": "HOLD", "reason": "MULE_ACTIVITY"})
    assert (result.decision, result.reason_codes, result.matched_rules, result.freeze) == \
           ("HOLD", ["MULE_ACTIVITY"], [], False)


def test_empty_ruleset_and_failed_compile():
    result = run([], default={"decision": "DECLINE", "reason": "NONE"})
    assert result.decision == "DECLINE" and result.reason_codes == ["NONE"] and result.facts == {}
    assert result.freeze is False


def test_single_match_and_freeze():
    result = run([rule("R1", ALWAYS, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True)])
    assert (result.decision, result.reason_codes, result.matched_rules, result.freeze) == \
           ("DECLINE", ["ACCOUNT_TAKEOVER"], ["R1"], True)


def test_stop_ends_the_walk_only_when_matched():
    rules = [rule("R1", NEVER, "DECLINE", "NONE", stop=True), rule("R2", ALWAYS, "HOLD", "MULE_ACTIVITY", stop=True),
             rule("R3", ALWAYS, "DECLINE", "CARD_TESTING")]
    result = run(rules)
    assert result.matched_rules == ["R2"] and result.decision == "HOLD"
    assert run(rules[:1] + rules[2:]).matched_rules == ["R3"]  # an unmatched stop rule has no effect


def test_stop_rule_still_matched_when_it_stops():
    result = run([rule("R1", ALWAYS, "APPROVE", "NONE", stop=True), rule("R2", ALWAYS, "DECLINE", "NONE")])
    assert result.matched_rules == ["R1"] and result.decision == "APPROVE"


def test_combine_most_severe_wins():
    a = rule("A", ALWAYS, "APPROVE", "NONE")
    h = rule("H", ALWAYS, "HOLD", "MULE_ACTIVITY")
    d = rule("D", ALWAYS, "DECLINE", "ACCOUNT_TAKEOVER")
    assert combine([a, h, d], DEFAULT)[0] == "DECLINE"
    assert combine([h, a], DEFAULT)[0] == "HOLD"
    assert combine([a], DEFAULT)[0] == "APPROVE"
    assert combine([d, h], DEFAULT)[0] == "DECLINE"


def test_combine_reasons_dedup_and_none_dropped():
    h1 = rule("H1", ALWAYS, "HOLD", "MULE_ACTIVITY")
    h2 = rule("H2", ALWAYS, "HOLD", "ACCOUNT_TAKEOVER")
    h3 = rule("H3", ALWAYS, "HOLD", "MULE_ACTIVITY")
    n = rule("N", ALWAYS, "APPROVE", "NONE")
    assert combine([h1, h2, h3], DEFAULT)[1] == ["MULE_ACTIVITY", "ACCOUNT_TAKEOVER"]
    assert combine([n, h1], DEFAULT)[1] == ["MULE_ACTIVITY"]
    assert combine([n, n], DEFAULT)[1] == ["NONE"]
    assert combine([n], DEFAULT)[1] == ["NONE"]


def test_combine_freeze_needs_final_decline_and_a_freezing_decline_rule():
    d_freeze = rule("DF", ALWAYS, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True)
    d_plain = rule("DP", ALWAYS, "DECLINE", "MULE_ACTIVITY")
    h_freeze_flag = rule("H", ALWAYS, "HOLD", "NONE", freeze=True)  # freeze only counts on DECLINE rules
    assert combine([d_plain, d_freeze], DEFAULT)[2] is True
    assert combine([d_plain], DEFAULT)[2] is False
    assert combine([h_freeze_flag], DEFAULT)[2] is False
    assert combine([h_freeze_flag, d_plain], DEFAULT)[2] is False


def test_facts_cover_all_rules_not_only_evaluated_ones_and_skip_event_and_unknown():
    rules = [
        rule("R1", {"all": [leaf("event.amount", "gte", 1), leaf("f.out_count_10m", "gte", 5)]},
             "HOLD", "NONE", stop=True),
        rule("R2", {"any": [{"not": leaf("account.balance", "lt", 5)}, leaf("risk.score", "gt", 3),
                            leaf("f.failed_logins_15m", "gt", 3), leaf("f.last_memo", "contains_any", ["x"]),
                            leaf("f.out_count_10m", "eq", 0)]}, "DECLINE", "NONE"),
    ]
    result = run(rules, ev("TRANSFER", amount=100))
    assert list(result.facts) == ["f.out_count_10m", "account.balance", "f.last_memo"]
    assert result.facts == {"f.out_count_10m": 0, "account.balance": 1000, "f.last_memo": None}
    assert collect_fact_names({"rules": rules}) == [
        "event.amount", "f.out_count_10m", "account.balance", "risk.score", "f.failed_logins_15m", "f.last_memo"]


def test_each_fact_is_computed_once(monkeypatch):
    calls = []
    import byte_city.evaluator as module
    real = module.compute_fact
    monkeypatch.setattr(module, "compute_fact", lambda name, ctx: calls.append(name) or real(name, ctx))
    rules = [rule("R1", leaf("f.out_count_10m", "gte", 0), "APPROVE", "NONE"),
             rule("R2", leaf("f.out_count_10m", "lt", 5), "APPROVE", "NONE")]
    run(rules)
    assert calls == ["f.out_count_10m"]


def test_condition_on_event_fields_and_types():
    cur = ev("TRANSFER", amount=50000, rail="RTGS", memo="Urgent please")
    rules = [rule("R1", {"all": [leaf("event.amount", "gte", 50000), leaf("event.rail", "in", ["RTGS", "BEFTN"]),
                                 leaf("event.memo", "contains_any", ["urgent"]),
                                 {"not": leaf("event.merchant.category", "eq", "GROCERY")}]}, "HOLD", "NONE")]
    assert run(rules, cur).matched_rules == ["R1"]


# --------------------------------------------------------------------------------------------- Night 0

R2_RULES = [
    {"id": "R-ATO-02", "priority": 10,
     "when": {"all": [leaf("f.mins_since_sim_swap", "lte", 60), leaf("counterparty.is_new", "eq", True),
                      {"any": [leaf("event.amount", "gte", 50000), leaf("f.out_count_10m", "gte", 1)]}]},
     "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True},
    {"id": "R-ATO-03", "priority": 20,
     "when": {"all": [leaf("f.failed_logins_45m", "gte", 2), leaf("f.mins_since_sim_swap", "lte", 60)]},
     "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"}, "stop": False},
]


def test_night_0_seq_6():
    history = [ev("LOGIN", -40, success=False), ev("LOGIN", -17, success=False), ev("SIM_SWAP", -15)]
    cur = ev("TRANSFER", amount=15000, counterparty={"account_id": "X-771", "first_seen": None})
    assert cur["_t"] == BASE
    ruleset = {"version": "R-2", "default": DEFAULT, "rules": R2_RULES}
    result = evaluate(ruleset, FactContext(cur, history, 80000, set()))
    assert result.decision == "HOLD"
    assert result.reason_codes == ["ACCOUNT_TAKEOVER"]
    assert result.matched_rules == ["R-ATO-03"]
    assert result.freeze is False
    assert result.facts == {"f.mins_since_sim_swap": 15, "counterparty.is_new": True, "f.out_count_10m": 0,
                            "f.failed_logins_45m": 2}


def test_night_0_ato_02_declines_and_freezes_on_big_amount():
    history = [ev("SIM_SWAP", -15)]
    cur = ev("TRANSFER", amount=50000, counterparty={"account_id": "X-1", "first_seen": None})
    result = evaluate({"version": "R", "default": DEFAULT, "rules": R2_RULES}, FactContext(cur, history, 80000, set()))
    assert (result.decision, result.matched_rules, result.freeze) == ("DECLINE", ["R-ATO-02"], True)
