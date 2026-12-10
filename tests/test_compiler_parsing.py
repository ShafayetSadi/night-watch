"""Offline tests: outcome regex, condition validation/normalization, sanity checks, corpus self-consistency."""
import json
from pathlib import Path

import pytest

from byte_city.compiler.outcome import parse_outcome
from byte_city.compiler.validate import (InvalidRule, KNOWN_FACTS, canonical, canonical_rule, sanity_issues, semantic,
                                         validate_when)

CORPUS = json.loads((Path(__file__).parent / "compiler_corpus.json").read_text(encoding="utf-8"))


def L(f, op, v=None):
    return {"fact": f, "op": op, "value": v}


# ------------------------------------------------------------------ outcome

@pytest.mark.parametrize("text,exp", [
    ("then decline it as an account takeover, freeze the account, and don't check any further rules.",
     ("DECLINE", "ACCOUNT_TAKEOVER", True, True)),
    ("then decline it as an account takeover, freeze the account, and don’t check any further rules.",
     ("DECLINE", "ACCOUNT_TAKEOVER", True, True)),
    ("hold it for the analysts as mule activity, and keep checking the rest.", ("HOLD", "MULE_ACTIVITY", False, False)),
    ("Approve it with no fraud reason and keep checking the rest when the amount is 5 or less.", ("APPROVE", "NONE", False, False)),
    ("Once that matches, don't check any further rules. Hold it as card testing when X.", ("HOLD", "CARD_TESTING", False, True)),
    ("Decline it as a dormant reactivation and freeze the account, and keep checking the rest.", ("DECLINE", "DORMANT_REACTIVATION", True, False)),
    ("hold it as a social engineering scam; do not check any further rules", ("HOLD", "SOCIAL_ENGINEERING_SCAM", False, True)),
    # 'hold' as a verb in the condition must not count as the decision; quoted words are ignored
    ("Decline it as card testing, and keep checking the rest, when all of these hold: the memo is \"hold\" or \"approve\".",
     ("DECLINE", "CARD_TESTING", False, False)),
])
def test_outcome_regex(text, exp):
    o = parse_outcome(text)
    assert (o.decision, o.reason, o.freeze, o.stop) == exp


def test_outcome_ambiguous_is_none():
    o = parse_outcome("Hold it or decline it as mule activity.")
    assert o.decision is None
    assert parse_outcome("Hold it for the analysts.").stop is None


# ------------------------------------------------------------------ validation

def test_validate_ok_and_cleaning():
    w = validate_when({"all": [L("f.a", "gte", 3.0), {"not": {"any": [L("x", "is_missing", "junk")]}}]})
    assert w["all"][0]["value"] == 3 and isinstance(w["all"][0]["value"], int)
    assert w["all"][1] == {"not": L("x", "is_missing", None)}


def test_single_child_groups_collapse_but_empty_stay():
    assert validate_when({"all": [L("a", "eq", 1)]}) == L("a", "eq", 1)
    assert validate_when({"any": []}) == {"any": []}
    assert validate_when({"all": []}) == {"all": []}


@pytest.mark.parametrize("bad", [
    "x", [], {}, {"fact": "a"}, {"fact": "a", "op": "like", "value": 1}, {"fact": "a", "op": "in", "value": 3},
    {"fact": "a", "op": "contains_any", "value": [1]}, {"fact": "a", "op": "eq", "value": [1]},
    {"fact": "a", "op": "gte", "value": 1.5}, {"all": 3}, {"not": [1]}, {"all": [], "any": []},
    {"fact": "", "op": "eq", "value": 1}, {"fact": "a", "op": "gt", "value": None},
])
def test_validate_rejects(bad):
    with pytest.raises(InvalidRule):
        validate_when(bad)


def test_types_are_preserved():
    w = validate_when(L("counterparty.is_new", "eq", 1))
    assert w["value"] == 1 and w["value"] is not True
    w = validate_when(L("counterparty.is_new", "eq", True))
    assert w["value"] is True


def test_canonical_flatten_and_order():
    a = {"all": [L("a", "eq", 1), {"all": [L("b", "eq", 2), L("c", "in", [1, 2])]}]}
    b = {"all": [L("c", "in", [2, 1]), L("b", "eq", 2), L("a", "eq", 1)]}
    assert canonical(a) == canonical(b)
    # not flattened across kinds
    assert canonical({"all": [{"any": [L("a", "eq", 1)] * 2}]}) != canonical({"any": [L("a", "eq", 1)] * 2})
    # type-aware: 1 != True != "1"
    assert canonical(L("a", "eq", 1)) != canonical(L("a", "eq", True))
    assert canonical(L("a", "eq", 1)) != canonical(L("a", "eq", "1"))


def test_semantic_undefined_names():
    assert KNOWN_FACTS >= {"f.out_count_10m", "f.out_sum_15m", "f.failed_logins_45m", "f.card_30m", "txn.hour"}
    assert "f.failed_logins_15m" not in KNOWN_FACTS and "f.out_count_60m" not in KNOWN_FACTS
    assert "f.out_cnt_60m" in KNOWN_FACTS and "f.out_sum_30m_inc" in KNOWN_FACTS
    assert semantic(L("undefined.x", "gte", 1)) == semantic(L("f.out_count_12m", "gte", 1))
    assert semantic(L("event.amount", "gte", 1))["fact"] == "event.amount"


# ------------------------------------------------------------------ sanity checks

def test_sanity_missing_number_and_string():
    t = 'Hold it as mule activity and keep checking the rest when the amount is 50000 Taka or more and the memo is equal to "Cash".'
    ok = {"all": [L("event.amount", "gte", 50000), L("event.memo", "eq", "Cash")]}
    assert sanity_issues(t, ok) == []
    assert any("50000" in i for i in sanity_issues(t, {"all": [L("event.amount", "gte", 5000), L("event.memo", "eq", "Cash")]}))
    assert any("Cash" in i for i in sanity_issues(t, {"all": [L("event.amount", "gte", 50000), L("event.memo", "eq", "cash")]}))


def test_sanity_window_number_in_fact_name_or_value():
    t = "Hold it as mule activity when the account sent 2 or more outgoing payments in the 12 minutes before this one."
    assert sanity_issues(t, L("undefined.out_count_12m", "gte", 2)) == []
    assert any("12" in i for i in sanity_issues(t, L("f.out_count_10m", "gte", 2)))  # snapped to 10


def test_sanity_boundary_words():
    t = "Hold it when the amount is at least 5."
    assert sanity_issues(t, L("event.amount", "gte", 5)) == []
    assert sanity_issues(t, L("event.amount", "gt", 5))


def test_sanity_not_and_missing_and_lists():
    assert sanity_issues("Hold it when it is not the case that the memo is missing or null.", {"not": L("event.memo", "is_missing")}) == []
    assert sanity_issues("Hold it when it is not the case that the amount is 5 or more.", L("event.amount", "gte", 5))
    assert sanity_issues('Hold it when the bank is none of these: "A".', L("event.b", "neq", "A"))
    assert sanity_issues('Hold it when the bank is one of these: "A".', L("event.b", "eq", "A"))


def test_sanity_feature_constants_do_not_false_positive():
    t = "Hold it when the same device made at least 2 transfers or MFS cash-outs of 10000 Taka or more in the 60 minutes before this event."
    assert sanity_issues(t, L("f.dev_big_60m", "gte", 2)) == []


def test_negative_numbers_and_ranges():
    assert sanity_issues("Decline it when the balance is less than -100.", L("account.balance", "lt", -100)) == []
    assert sanity_issues("Decline it when the balance is less than -100.", L("account.balance", "lt", 100))
    assert sanity_issues("Hold it when the customer is aged 18 to 25.", L("event.customer.age_band", "eq", "18-25")) == []


# ------------------------------------------------------------------ the corpus itself must be self-consistent

@pytest.mark.parametrize("case", CORPUS, ids=[c["id"] for c in CORPUS])
def test_corpus_expected_is_valid_and_consistent(case):
    e = case["expected"]
    assert validate_when(e["when"]) == e["when"]
    assert sanity_issues(case["text"], e["when"]) == []
    o = parse_outcome(case["text"])
    assert (o.decision, o.reason, o.freeze, o.stop) == (e["then"]["decision"], e["then"]["reason"], e["then"]["freeze"], e["stop"])
    json.dumps(canonical_rule(e))


def test_corpus_size():
    assert len(CORPUS) >= 40
