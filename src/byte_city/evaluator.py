"""Rule evaluator: conditions (Rule Language 1.3, 1.4) and the walk over a compiled ruleset (DESIGN.md).

eval_condition(cond, getter)   -> bool, exact leaf/group semantics, never raises
evaluate(ruleset, ctx)         -> RuleResult (decision, reasons, matched rules, freeze, facts)
collect_fact_names(ruleset)    -> ordered leaf fact names of all enabled rules
"""

import unicodedata
from dataclasses import dataclass
from typing import Callable

from byte_city.facts import FactContext, compute_fact, is_number, same_value
from byte_city.keywords import KNOWN_FACTS

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


# ---------------------------------------------------------------------------------------------------------
# Conditions
# ---------------------------------------------------------------------------------------------------------

def _is_scalar(value) -> bool:
    return isinstance(value, (bool, str)) or is_number(value)


def _normalize(text: str) -> str:
    """NFC normalization, then lower-casing (the contains_any rule)."""
    return unicodedata.normalize("NFC", text).lower()


def _eval_leaf(fact, op, value) -> bool:
    """Compare one fact value with the rule's value. Missing/None or a type mismatch is false for every
    operator except is_missing (also for neq and not_in)."""
    if op == "is_missing":
        return fact is None
    if fact is None or not _is_scalar(fact):
        return False

    if op == "eq":
        return same_value(fact, value)
    if op == "neq":
        # Same JSON type required, otherwise the leaf is false (not true).
        return _same_json_type(fact, value) and not same_value(fact, value)
    if op in ("gt", "gte", "lt", "lte"):
        if not is_number(fact) or not is_number(value):
            return False
        return {"gt": fact > value, "gte": fact >= value, "lt": fact < value, "lte": fact <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        found = any(same_value(fact, element) for element in value)  # a different type never equals
        return found if op == "in" else not found
    if op == "contains_any":
        if not isinstance(fact, str) or not isinstance(value, list):
            return False
        haystack = _normalize(fact)
        return any(_normalize(needle) in haystack for needle in value if isinstance(needle, str))
    return False  # unknown operator


def _same_json_type(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool)
    if is_number(a) or is_number(b):
        return is_number(a) and is_number(b)
    return isinstance(a, str) and isinstance(b, str)


def eval_condition(cond, getter: Callable[[str], object]) -> bool:
    """True/False for a condition tree. `getter(fact_name)` returns the fact's value (None if missing)."""
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        kids = cond["all"]
        return isinstance(kids, list) and all(eval_condition(child, getter) for child in kids)  # empty all is true
    if "any" in cond:
        kids = cond["any"]
        return isinstance(kids, list) and any(eval_condition(child, getter) for child in kids)  # empty any is false
    if "not" in cond:
        return not eval_condition(cond["not"], getter)
    if "fact" in cond:
        fact_name = cond["fact"]
        if not isinstance(fact_name, str):
            return False
        op = cond.get("op")
        value = cond.get("value")
        return _eval_leaf(getter(fact_name), op, value)
    return False


def _enabled_sorted_rules(ruleset: dict) -> list[dict]:
    enabled = [r for r in ruleset.get("rules", []) if isinstance(r, dict) and r.get("enabled", True)]
    enabled.sort(key=lambda r: (int(r.get("priority", 0)), str(r.get("id", ""))))
    return enabled


def collect_fact_names(ruleset: dict) -> list[str]:
    """Leaf fact names read by any enabled rule of the ruleset, in first-seen order, without duplicates."""
    names: dict[str, None] = {}

    def walk(cond):
        if not isinstance(cond, dict):
            return
        if "fact" in cond and isinstance(cond["fact"], str):
            names.setdefault(cond["fact"], None)
        for group in ("all", "any"):
            kids = cond.get(group)
            if isinstance(kids, list):
                for child in kids:
                    walk(child)
        if "not" in cond:
            walk(cond["not"])

    for rule in _enabled_sorted_rules(ruleset):
        walk(rule.get("when"))
    return list(names)


# ---------------------------------------------------------------------------------------------------------
# Decision
# ---------------------------------------------------------------------------------------------------------

@dataclass
class RuleResult:
    decision: str  # APPROVE | HOLD | DECLINE
    reason_codes: list[str]
    matched_rules: list[str]
    freeze: bool  # final decision is DECLINE and any matched DECLINE rule has freeze true
    facts: dict  # every built-in/feature fact read by any enabled rule -> value (None if missing)


def combine(matched_rules: list[dict], default: dict) -> tuple[str, list[str], bool]:
    """Combine the matched compiled rules into (decision, reason_codes, freeze).

    The spec does not say how several matching rules combine, so this is our documented choice:
    - nothing matched: the ruleset default (its decision and [its reason]);
    - decision: the most severe among the matched rules, DECLINE > HOLD > APPROVE;
    - reason_codes: reasons of the matched rules whose decision is the winning one (organizer clarification,
      10 Dec 20:31), in evaluation order, duplicates removed (first kept),
      NONE dropped unless nothing else is left;
    - freeze: the final decision is DECLINE and at least one matched DECLINE rule has freeze true.
    """
    if not matched_rules:
        return default["decision"], [default["reason"]], False

    decision = max((rule["then"]["decision"] for rule in matched_rules), key=lambda d: SEVERITY[d])
    reasons: list[str] = []
    for rule in matched_rules:
        if rule["then"]["decision"] != decision:  # organizer clarification: only rules with the winning decision
            continue
        reason = rule["then"]["reason"]
        if reason not in reasons:
            reasons.append(reason)
    if len(reasons) > 1:
        reasons = [r for r in reasons if r != "NONE"]
    freeze = decision == "DECLINE" and any(
        rule["then"]["decision"] == "DECLINE" and rule["then"].get("freeze", False) for rule in matched_rules
    )
    return decision, reasons, freeze


def evaluate(ruleset: dict, ctx: FactContext) -> RuleResult:
    """Run the compiled ruleset on the current event."""
    cache: dict[str, object] = {}

    def getter(name: str):
        if name not in cache:  # each fact is computed once per evaluation
            cache[name] = compute_fact(name, ctx)
        return cache[name]

    rules = _enabled_sorted_rules(ruleset)
    matched: list[dict] = []
    for rule in rules:
        if eval_condition(rule["when"], getter):
            matched.append(rule)
            if rule.get("stop", False):
                break

    decision, reasons, freeze = combine(matched, ruleset["default"])
    facts = {
        name: getter(name)
        for name in collect_fact_names(ruleset)
        if name in KNOWN_FACTS and not name.startswith("event.")
    }
    return RuleResult(decision, reasons, [rule["id"] for rule in matched], freeze, facts)
