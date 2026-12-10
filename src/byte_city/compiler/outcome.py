"""Deterministic parsing of the OUTCOME part of a rule text (fixed vocabulary, Rule Language 1.7)."""
from __future__ import annotations

import re
from dataclasses import dataclass

DECISIONS = ("APPROVE", "HOLD", "DECLINE")
REASONS = ("ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING", "DORMANT_REACTIVATION", "NONE")

_QUOTED = re.compile(r'"(?:\\.|[^"\\])*"|“[^”]*”|„[^“”]*[“”]')


def normalize_text(text: str) -> str:
    return (text.replace("’", "'").replace("‘", "'").replace("`", "'")).lower()


def strip_quoted(text: str) -> str:
    return _QUOTED.sub(" ", text)


_DECISION_RE = {
    "APPROVE": re.compile(
        r"\bapprov(?:e|es|ing)\s+(?:it|this|that|the\s+(?:event|transaction|payment|transfer|cash-out|card\s+payment|bill\s+payment|money|funds))\b"
        r"|\bapprov(?:e|es)\s+(?:with|as)\b"
    ),
    "HOLD": re.compile(
        r"\bhold(?:s|ing)?\s+(?:it|this|that|them|as|the\s+(?:event|transaction|payment|transfer|cash-out|card\s+payment|bill\s+payment|money|funds))\b"
        r"|\bhold(?:s|ing)?\s+for\s+the\s+analysts?\b"
        r"|\bon\s+hold\b"
        r"|\bplace\s+(?:it|this)\s+on\s+hold\b"
        r"|\bheld\s+for\s+the\s+analysts?\b"
    ),
    "DECLINE": re.compile(
        r"\bdeclin(?:e|es|ing)\s+(?:it|this|that|the\s+(?:event|transaction|payment|transfer|cash-out|card\s+payment|bill\s+payment|money|funds))\b"
        r"|\bdeclin(?:e|es)\s+(?:with|as)\b"
    ),
}
_REASON_RE = {"ACCOUNT_TAKEOVER": re.compile(r"\baccount[ -]takeover"),
              "MULE_ACTIVITY": re.compile(r"\bmule activity"),
              "SOCIAL_ENGINEERING_SCAM": re.compile(r"\bsocial[ -]engineering scam"),
              "CARD_TESTING": re.compile(r"\bcard[ -]testing"),
              "DORMANT_REACTIVATION": re.compile(r"\bdormant[ -]reactivation"),
              "NONE": re.compile(r"\bno fraud reason")}
_FREEZE_POS = re.compile(r"\bfreez(?:e|es|ing)\s+(?:the\s+|this\s+|that\s+|their\s+)?account\b")
_FREEZE_NEG = re.compile(
    r"\b(?:do\s+not|don't|dont|never|not|without)\s+(?:\w+\s+){0,2}?freez(?:e|es|ing)\s+(?:the\s+|this\s+|that\s+|their\s+)?account\b"
)
_NEG = r"(?:do not|don't|dont|never|not|stop)"
_STOP_TRUE = [
    re.compile(_NEG + r"\s+(?:\w+\s+){0,2}?(?:check|checking|evaluat\w*)\s+"
               r"(?:\w+\s+){0,4}?(?:further|more|other|any|remaining|later|following|rest|next|lower)"),
    re.compile(r"\b(?:no|zero) (?:further|more|other|later|remaining) rules?\b"),
    re.compile(r"\bstop checking\b|\bstops? (?:the )?(?:check|evaluation)"),
    re.compile(r"\b(?:nothing|no rules?) (?:else |further |more )?(?:is |are |gets? |will be )?(?:checked|evaluated)"),
]
_STOP_FALSE = [
    re.compile(r"\b(?:keep|continue|carry on|go on|proceed)\s+(?:on\s+)?(?:to\s+)?(?:checking|check|evaluating|with)\b"),
    re.compile(r"\bcheck(?:ing)? the (?:rest|remaining rules?)\b"),
]


@dataclass
class Outcome:
    decision: str | None
    reason: str | None
    freeze: bool
    stop: bool | None


def _unique(found: list[str]) -> str | None:
    s = set(found)
    return s.pop() if len(s) == 1 else None


def parse_outcome(text: str) -> Outcome:
    t = normalize_text(strip_quoted(text))
    decision = _unique([k for k, r in _DECISION_RE.items() if r.search(t)])
    reason = _unique([k for k, r in _REASON_RE.items() if r.search(t)])
    freeze = bool(_FREEZE_POS.search(t)) and not bool(_FREEZE_NEG.search(t))
    st = any(r.search(t) for r in _STOP_TRUE)
    sf = any(r.search(t) for r in _STOP_FALSE)
    stop: bool | None
    if st and not sf:
        stop = True
    elif sf and not st:
        stop = False
    else:
        stop = None
    return Outcome(decision, reason, freeze, stop)
