"""Rule compiler: English rule text -> compiled rule ASTs.

Public interface (see DESIGN.md):
    async compile_ruleset(ruleset) -> CompiledRuleset      (never raises)
    set_compiler_override(fn)                              (tests: fn(ruleset) sync/async, None restores)
"""
from __future__ import annotations

import inspect
import logging

from .core import compile_texts, provisional_rule

log = logging.getLogger("byte_city.compiler")

_override = None


def set_compiler_override(fn) -> None:
    global _override
    _override = fn


def _sort_key(r: dict):
    return (r["priority"], r["id"])


async def compile_ruleset(ruleset: dict) -> dict:
    try:
        if _override is not None:
            res = _override(ruleset)
            if inspect.isawaitable(res):
                res = await res
            return res
        return await _compile(ruleset)
    except Exception as e:  # contract: never raises
        log.exception("compile_ruleset crashed: %r", e)
        return {"version": str((ruleset or {}).get("version", "")) if isinstance(ruleset, dict) else "",
                "default": (ruleset or {}).get("default") if isinstance(ruleset, dict) else None,
                "rules": [], "failed": True}


async def _compile(ruleset: dict) -> dict:
    enabled = [r for r in ruleset.get("rules", []) if r.get("enabled", True)]
    texts = [r.get("text", "") for r in enabled]
    compiled = await compile_texts(texts)
    rules = []
    for r in enabled:
        c = compiled.get(r.get("text", ""))
        if c is None:
            log.error("rule %s dropped: could not compile", r.get("id"))
            continue
        rules.append({"id": r["id"], "priority": int(r["priority"]), "when": c["when"], "then": dict(c["then"]),
                      "stop": c["stop"]})
    rules.sort(key=_sort_key)
    return {"version": ruleset.get("version"), "default": ruleset.get("default"), "rules": rules,
            "failed": bool(enabled) and not rules}


def provisional_ruleset(ruleset: dict) -> dict | None:
    """Best ruleset available right now without waiting (cache + first-round answers), or None if nothing is
    known yet. Used when a money event's compile budget runs out while adjudication is still running."""
    if _override is not None or not isinstance(ruleset, dict):
        return None
    enabled = [r for r in ruleset.get("rules", []) if r.get("enabled", True)]
    rules = []
    for r in enabled:
        c = provisional_rule(r.get("text", ""))
        if c is not None:
            rules.append({"id": r["id"], "priority": int(r["priority"]), "when": c["when"],
                          "then": dict(c["then"]), "stop": c["stop"]})
    if enabled and not rules:
        return None
    rules.sort(key=_sort_key)
    return {"version": ruleset.get("version"), "default": ruleset.get("default"), "rules": rules, "failed": False}


__all__ = ["compile_ruleset", "set_compiler_override", "compile_texts", "provisional_ruleset"]
