"""Validation, normalization and sanity checks of compiled conditions."""
from __future__ import annotations

import json
import re

from .outcome import normalize_text, strip_quoted

OPS = frozenset({"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"})
_NUM_OPS = frozenset({"gt", "gte", "lt", "lte"})
MAX_DEPTH = 12


class InvalidRule(ValueError):
    pass


def _scalar_ok(v) -> bool:
    return v is None or isinstance(v, (str, bool, int))


def _clean_value(v, where: str):
    if isinstance(v, float):
        if v == int(v):
            return int(v)
        raise InvalidRule(f"{where}: non-integer number {v}")
    if not _scalar_ok(v):
        raise InvalidRule(f"{where}: value must be a JSON scalar, got {type(v).__name__}")
    return v


def validate_when(node, depth: int = 0):
    """Return a cleaned copy of the condition, or raise InvalidRule."""
    if depth > MAX_DEPTH:
        raise InvalidRule("condition nested too deeply")
    if not isinstance(node, dict):
        raise InvalidRule(f"condition must be an object, got {type(node).__name__}")
    if "all" in node or "any" in node:
        kind = "all" if "all" in node else "any"
        if len(node) != 1 or not isinstance(node[kind], list):
            raise InvalidRule(f"'{kind}' must be the only key and hold an array")
        kids = [validate_when(c, depth + 1) for c in node[kind]]
        if len(kids) == 1:  # all/any of a single condition is that condition
            return kids[0]
        return {kind: kids}
    if "not" in node:
        if len(node) != 1:
            raise InvalidRule("'not' must be the only key")
        return {"not": validate_when(node["not"], depth + 1)}
    if "fact" in node and "op" in node:
        fact, op = node["fact"], node["op"]
        if not isinstance(fact, str) or not fact.strip():
            raise InvalidRule("leaf fact must be a non-empty string")
        if op not in OPS:
            raise InvalidRule(f"unknown op {op!r}")
        if op == "is_missing":
            return {"fact": fact, "op": op, "value": None}
        if "value" not in node:
            raise InvalidRule(f"leaf {fact} {op} has no value")
        v = node["value"]
        if op in ("in", "not_in", "contains_any"):
            if not isinstance(v, list):
                raise InvalidRule(f"{op} needs an array value")
            v = [_clean_value(x, op) for x in v]
            if op == "contains_any" and not all(isinstance(x, str) for x in v):
                raise InvalidRule("contains_any needs an array of strings")
            return {"fact": fact, "op": op, "value": v}
        v = _clean_value(v, f"{fact} {op}")
        if op in _NUM_OPS and v is None:
            raise InvalidRule(f"{op} needs a value")
        return {"fact": fact, "op": op, "value": v}
    raise InvalidRule(f"not a condition: {json.dumps(node, ensure_ascii=False)[:120]}")


def iter_leaves(node):
    if "all" in node:
        for c in node["all"]:
            yield from iter_leaves(c)
    elif "any" in node:
        for c in node["any"]:
            yield from iter_leaves(c)
    elif "not" in node:
        yield from iter_leaves(node["not"])
    else:
        yield node


def has_not(node) -> bool:
    if "not" in node:
        return True
    for k in ("all", "any"):
        if k in node:
            return any(has_not(c) for c in node[k])
    return False


# ----------------------------------------------------------------------- canonical form (comparison)

def _tkey(v):
    """Type-aware key so that True != 1 and '1' != 1."""
    return (type(v).__name__, json.dumps(v, ensure_ascii=False, sort_keys=True))


def canonical(node):
    """Semantic normal form: flatten nested same-kind all/any, children order-insensitive,
    list values order-insensitive, is_missing value ignored."""
    if "all" in node or "any" in node:
        kind = "all" if "all" in node else "any"
        kids = []
        for c in node[kind]:
            cc = canonical(c)
            if kind in cc:
                kids.extend(cc[kind])
            else:
                kids.append(cc)
        kids.sort(key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))
        return {kind: kids}
    if "not" in node:
        return {"not": canonical(node["not"])}
    op = node["op"]
    v = node.get("value")
    if op == "is_missing":
        v = None
    elif op in ("in", "not_in", "contains_any"):
        v = sorted(({"t": type(x).__name__, "v": x} for x in v), key=lambda d: json.dumps(d, sort_keys=True, ensure_ascii=False))
    else:
        v = {"t": type(v).__name__, "v": v}
    return {"fact": node["fact"], "op": op, "value": v}


def canonical_rule(rule: dict) -> str:
    return json.dumps({"when": canonical(rule["when"]),
                       "then": {"decision": rule["then"]["decision"], "reason": rule["then"]["reason"],
                                "freeze": bool(rule["then"].get("freeze", False))},
                       "stop": bool(rule["stop"])}, sort_keys=True, ensure_ascii=False)


# ----------------------------------------------------------------------- sanity checks vs the text

# thresholds that are part of a feature's own definition (so they appear in the text but not as a value)
_FEATURE_CONSTANTS = {
    10000: ("f.dev_big_60m",),
    100: ("f.small_card_10m", "txn.amount_pct_of_monthly_avg"),  # pct formula: "amount times 100 / max(1, avg)"
    1: ("txn.amount_pct_of_monthly_avg",),
}
_LIST_MARKER_RE = re.compile(r"\(\d+\)")  # "(1) ... (2) ..." spoken-list markers are not values

_NUM_RE = re.compile(r"(?<![\w.])-?\d+(?![\w])")


def _all_values(node):
    for leaf in iter_leaves(node):
        v = leaf["value"]
        if isinstance(v, list):
            yield from v
        else:
            yield v


def sanity_issues(text: str, when: dict) -> list[str]:
    """Cross-checks between the English text and the compiled condition.  Returns problems."""
    issues: list[str] = []
    raw_quoted = re.findall(r'"([^"]*)"|“([^”]*)”', text)
    quoted = [a or b for a, b in raw_quoted]
    t = normalize_text(strip_quoted(text))
    values = list(_all_values(when))
    leaves = list(iter_leaves(when))
    ints = {v for v in values if isinstance(v, int) and not isinstance(v, bool)}
    strs = [v for v in values if isinstance(v, str)]
    fact_digits = " ".join(l["fact"] for l in leaves)

    # 1. every number written in the text appears as a value or inside a fact name
    for m in _NUM_RE.finditer(_LIST_MARKER_RE.sub(" ", strip_quoted(text))):
        tok = m.group(0)
        n = int(tok)
        if n in ints:
            continue
        digits = tok.lstrip("-")
        if any(digits in s for s in strs):
            continue
        if re.search(r"(?<!\d)" + re.escape(digits) + r"(?!\d)", fact_digits):
            continue
        if n in _FEATURE_CONSTANTS and any(f in fact_digits for f in _FEATURE_CONSTANTS[n]):
            continue
        issues.append(f"number {tok} from the text is not used anywhere in the condition")

    # 2. every double-quoted string appears as a value / list element (exact)
    present = [v for v in values if isinstance(v, str)]
    for q in quoted:
        if q not in present:
            issues.append(f'quoted string "{q}" from the text is not used as a value')

    # 3. boundary words imply the right operator is present
    ops = {l["op"] for l in leaves}
    num_leaf_ops = {l["op"] for l in leaves if isinstance(l["value"], int) and not isinstance(l["value"], bool)}
    if "gte" in num_leaf_ops and not re.search(r"\bor more\b|\bat least\b", t):
        issues.append("uses gte but the text has no 'or more' / 'at least'")
    if "lte" in num_leaf_ops and not re.search(r"\bor less\b|\bno more than\b|\bat most\b", t):
        issues.append("uses lte but the text has no 'or less' / 'no more than'")
    if "gt" in num_leaf_ops and not re.search(r"\bmore than\b|\bgreater than\b", t):
        issues.append("uses gt but the text has no 'more than'")
    if "lt" in num_leaf_ops and not re.search(r"\bless than\b|\bfewer than\b", t):
        issues.append("uses lt but the text has no 'less than'")

    # 4. structural words <-> operators
    if has_not(when) != bool(re.search(r"\bnot the case\b", t)):
        issues.append("'it is not the case that' must correspond to exactly a {'not':...} node")
    if ("is_missing" in ops) != bool(re.search(r"\bmissing\b", t)):
        issues.append("'is missing or null' must correspond to an is_missing leaf (and vice versa)")
    if re.search(r"\b(?:is|are) none of\b", t) and "not_in" not in ops:
        issues.append("'is none of' must be not_in (even for one element)")
    if re.search(r"\b(?:is|are) one of\b|\bone of an empty list of values\b", t) and "in" not in ops:
        issues.append("'is one of' must be in (even for one element)")
    if re.search(r"\bcontains? any\b|\bignoring case\b", t) and "contains_any" not in ops:
        issues.append("'contains any of these, ignoring case' must be contains_any")
    if "contains_any" in ops and not re.search(r"\bcontains? any\b|\bignoring case\b|\bcontain", t):
        issues.append("contains_any used but the text does not say 'contains any'")
    if "neq" in ops and not re.search(r"\bnot equal\b|\bsomething other than\b|\bother than\b", t):
        issues.append("neq used but the text does not say 'is not equal to / something other than'")
    return issues


# ----------------------------------------------------------------------- known facts (from our copy of the table)

def _build_known() -> frozenset:
    from .prompt import KEYWORD_TABLE
    names = {"account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg", "counterparty.is_new",
             "counterparty.first_seen_days", "counterparty.confirmed_fraud", "counterparty.mins_since_beneficiary_add"}
    for line in KEYWORD_TABLE.splitlines():
        m = re.match(r"(f\.[a-zA-Z_0-9{}]+):", line)
        if not m:
            continue
        name = m.group(1)
        if "{N}" in name:
            ns = re.search(r"N is ([\d, or]+) ONLY", line)
            for n in re.findall(r"\d+", ns.group(1)) if ns else []:
                names.add(name.replace("{N}", n))
        else:
            names.add(name)
    return frozenset(names)


KNOWN_FACTS = _build_known()


def semantic(node):
    """Copy of a condition where facts that are neither event.* nor a table keyword become 'undefined'
    (they all evaluate as missing, so they are interchangeable)."""
    if "all" in node or "any" in node:
        k = "all" if "all" in node else "any"
        return {k: [semantic(c) for c in node[k]]}
    if "not" in node:
        return {"not": semantic(node["not"])}
    f = node["fact"]
    if not (f.startswith("event.") or f in KNOWN_FACTS):
        f = "undefined"
    return {**node, "fact": f}
