"""Validation, normalization and sanity checks of compiled conditions."""
from __future__ import annotations

import difflib
import json
import math
import re

from byte_city.keywords import KNOWN_FACTS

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
        if not math.isfinite(v) or v != int(v):
            raise InvalidRule(f"{where}: non-integer number {v}")
        return int(v)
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
        fact = fact.strip()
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


def canonical_semantic_rule(rule: dict) -> str:
    return canonical_rule({**rule, "when": semantic(rule["when"])})


# ----------------------------------------------------------------------- sanity checks vs the text

# thresholds that are part of a feature's own definition (so they appear in the text but not as a value)
_FEATURE_CONSTANTS = {
    0: ("txn.hour",),
    23: ("txn.hour",),
    10000: ("f.dev_big_60m",),
    100: ("f.small_card_10m", "txn.amount_pct_of_monthly_avg"),  # pct formula: "amount times 100 / max(1, avg)"
    1: ("txn.amount_pct_of_monthly_avg",),
}
_AGE_BANDS = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})
_ENUM_VALUES = {
    "event.rail": frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"}),
    "event.customer.segment": frozenset({"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}),
    "event.customer.age_band": _AGE_BANDS,
    "event.entry_mode": frozenset({"ONLINE", "POS"}),
    "event.verdict": frozenset({"FRAUD", "LEGIT"}),
    "event.type": frozenset({
        "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE", "LOGIN", "MFS_CASHOUT",
        "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT", "SESSION_END", "SESSION_START",
        "SIM_SWAP", "TRANSFER",
    }),
}
_LIST_MARKER_RE = re.compile(
    r"\(\d+\)|(?:^|(?<=[:;\n]))\s*\d+[.)](?=\s)|\b(?:all|any)\s+\d+\s+of\s+these\b|\b\d+\s+(?:things|kinds)\b",
    re.I,
)
_QUOTED_CAP = re.compile(r'"((?:\\.|[^"\\])*)"|“([^”]*)”')
_UNESC_RE = re.compile(r'\\(.)')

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
    raw_quoted = _QUOTED_CAP.findall(text)
    quoted = [_UNESC_RE.sub(r"\1", a) if (a or b == "") else b for a, b in raw_quoted]
    t = normalize_text(strip_quoted(text))
    values = list(_all_values(when))
    leaves = list(iter_leaves(when))
    ints = {v for v in values if isinstance(v, int) and not isinstance(v, bool)}
    strs = [v for v in values if isinstance(v, str)]
    fact_set = {l["fact"] for l in leaves}
    fact_digits = " ".join(l["fact"] for l in leaves)

    # 1. every number written in the text appears as a value or inside a fact name
    for m in _NUM_RE.finditer(_LIST_MARKER_RE.sub(" ", strip_quoted(text))):
        tok = m.group(0)
        n = int(tok)
        if n in ints:
            continue
        digits = tok.lstrip("-")
        if any(s == tok or (s in _AGE_BANDS and digits in s) for s in strs):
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

    # 2b. a number said in digits is an integer, not a string, unless the text quotes it ("the string \"7000\"")
    for v in present:
        if re.fullmatch(r"-?\d+", v) and v not in quoted:
            issues.append(f'value "{v}" is a string but the text gives a number; use the integer {v}')
    # 2c. published enum values must be exact (upper case), unless the text quotes the odd value on purpose
    for l in leaves:
        allowed = _ENUM_VALUES.get(l["fact"])
        if allowed is None or l["op"] not in ("eq", "neq", "in", "not_in"):
            continue
        vals = l["value"] if isinstance(l["value"], list) else [l["value"]]
        for v in vals:
            if isinstance(v, str) and v not in allowed and v not in quoted:
                issues.append(f'{l["fact"]} value "{v}" is not one of {sorted(allowed)}')

    # 3. boundary words imply the right operator is present
    ops = {l["op"] for l in leaves}
    num_leaf_ops = {l["op"] for l in leaves if isinstance(l["value"], int) and not isinstance(l["value"], bool)}
    if "gte" in num_leaf_ops and not re.search(r"\bor more\b|\bat least\b", t):
        issues.append("uses gte but the text has no 'or more' / 'at least'")
    if "lte" in num_leaf_ops and not re.search(r"\bor less\b|\bno more than\b|\bat most\b", t):
        issues.append("uses lte but the text has no 'or less' / 'no more than'")
    if "gt" in num_leaf_ops and not re.search(r"(?<!\bno\s)\bmore than\b|\bgreater than\b", t):
        issues.append("uses gt but the text has no 'more than'")
    if "lt" in num_leaf_ops and not re.search(r"\bless than\b|\bfewer than\b", t):
        issues.append("uses lt but the text has no 'less than'")

    # 4. structural words <-> operators
    if has_not(when) != bool(re.search(r"\b(?:not|isn't|isnt) the case\b", t)):
        issues.append("'it is not the case that' must correspond to exactly a {'not':...} node")
    t_miss = re.sub(r"\bmissing if (?:none|never)\b", " ", t)
    has_missing_word = bool(re.search(r"\bmissing\b", t_miss))
    if "f.out_new_sum_90m" in fact_set:
        if "is_missing" in ops and not has_missing_word:
            issues.append("'is missing or null' must correspond to an is_missing leaf (and vice versa)")
    elif ("is_missing" in ops) != has_missing_word:
        issues.append("'is missing or null' must correspond to an is_missing leaf (and vice versa)")
    if re.search(r"\b(?:is|are) none of\b", t) and "not_in" not in ops:
        issues.append("'is none of' must be not_in (even for one element)")
    if re.search(r"\b(?:is|are) one of (?:these|the following|an empty list)\b|\bone of an empty list of values\b", t) and "in" not in ops:
        issues.append("'is one of' must be in (even for one element)")
    if re.search(r"\bcontains? any\b|\bignoring case\b", t) and "contains_any" not in ops:
        issues.append("'contains any of these, ignoring case' must be contains_any")
    if "contains_any" in ops and not re.search(r"\bcontains? any\b|\bignoring case\b|\bcontain", t):
        issues.append("contains_any used but the text does not say 'contains any'")
    if "neq" in ops and not re.search(r"\b(?:not|isn't|isnt|doesn't|doesnt|does not) equal\b|\bsomething other than\b|\bother than\b", t):
        issues.append("neq used but the text does not say 'is not equal to / something other than'")

    # 5. hallucinated real-looking fact names (must be a KNOWN_FACTS keyword or explicitly undefined.*)
    seen_bad: set[str] = set()
    known_sorted = sorted(KNOWN_FACTS)
    for l in leaves:
        f = l["fact"]
        if f not in KNOWN_FACTS and not f.startswith("undefined.") and f not in seen_bad:
            seen_bad.add(f)
            win_m = re.search(r"_(\d+m)$", f)
            same_win = (
                difflib.get_close_matches(f, [k for k in known_sorted if k.endswith(f"_{win_m.group(1)}")], n=2, cutoff=0.7)
                if win_m
                else []
            )
            general = difflib.get_close_matches(f, known_sorted, n=3, cutoff=0.6)
            close = list(dict.fromkeys(same_win + general))[:3]
            hint = f" (did you mean {', '.join(close)}?)" if close else ""
            issues.append(
                f"fact {f!r} is not in the keyword table{hint}; use the exact keyword or prefix with 'undefined.' if truly undefined"
            )
    return issues


def semantic(node):
    """Copy of a condition where facts not in KNOWN_FACTS become 'undefined'
    (they all evaluate as missing, so they are interchangeable)."""
    if "all" in node or "any" in node:
        k = "all" if "all" in node else "any"
        return {k: [semantic(c) for c in node[k]]}
    if "not" in node:
        return {"not": semantic(node["not"])}
    f = node["fact"]
    if f not in KNOWN_FACTS:
        f = "undefined"
    return {**node, "fact": f}
