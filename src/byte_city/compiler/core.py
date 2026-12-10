"""Compile English rule texts into condition ASTs (LLM + deterministic post-processing)."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field

from . import llm
from .cache import CompileCache
from .outcome import _FREEZE_NEG, DECISIONS, REASONS, normalize_text, parse_outcome, strip_quoted
from .prompt import SEEDS, SYSTEM_PROMPT, retry_hint, user_message
from .validate import InvalidRule, canonical_semantic_rule, sanity_issues, validate_when

log = logging.getLogger("byte_city.compiler")

_FREEZE_WORD = re.compile(r"\bfreez|\bfrozen\b")

_cache: CompileCache | None = None
_inflight: dict[str, asyncio.Future] = {}
_bg_tasks: set[asyncio.Task] = set()
# Best answer known after the first voting round, before any adjudication finishes. A money event whose
# compile budget runs out uses it instead of the bare default (see compiler.provisional_ruleset).
_provisional: dict[str, dict] = {}


def provisional_rule(text: str) -> dict | None:
    hit = get_cache().get(text)
    return hit if hit is not None else _provisional.get(text)


def get_cache() -> CompileCache:
    global _cache
    if _cache is None:
        llm.load_dotenv()
        _cache = CompileCache(os.environ.get("COMPILE_CACHE", "./data/compile_cache.json"))
        if os.environ.get("COMPILE_SEED") == "1":  # optional: pre-seed the rules published in the Rule Language doc
            for text, rule in SEEDS:
                _cache.put(text, rule, persist=False)
    return _cache


def reset_cache(path: str | None = None, seed: bool = False) -> CompileCache:
    """Tests / benchmarks: replace the cache."""
    global _cache
    _cache = CompileCache(path)
    if seed:
        for text, rule in SEEDS:
            _cache.put(text, rule, persist=False)
    _inflight.clear()
    _provisional.clear()
    return _cache


@dataclass
class Cand:
    rule: dict | None
    issues: list = field(default_factory=list)
    source: str = ""
    persist: bool = True  # False: chosen without two agreeing clean answers -> do not write to the disk cache

    @property
    def clean(self) -> bool:
        return self.rule is not None and not self.issues


def build_candidate(text: str, item, source: str = "") -> Cand:
    """LLM item -> validated rule {"when","then","stop"} with deterministic outcome override."""
    if not isinstance(item, dict):
        return Cand(None, ["rule missing from the response"], source)
    try:
        when = validate_when(item.get("when"))
    except InvalidRule as e:
        return Cand(None, [f"invalid when: {e}"], source)
    then = item.get("then") if isinstance(item.get("then"), dict) else {}
    out = parse_outcome(text)
    decision = out.decision or str(then.get("decision", "")).upper()
    reason = out.reason or str(then.get("reason", "")).upper()
    stop = out.stop if out.stop is not None else item.get("stop")
    issues: list[str] = []
    if out.decision and str(then.get("decision", "")).upper() != out.decision:
        log.warning("outcome override decision %s -> %s", then.get("decision"), out.decision)
    if out.reason and str(then.get("reason", "")).upper() != out.reason:
        log.warning("outcome override reason %s -> %s", then.get("reason"), out.reason)
    if out.stop is not None and item.get("stop") is not out.stop:
        log.warning("outcome override stop %s -> %s", item.get("stop"), out.stop)
    if decision not in DECISIONS:
        return Cand(None, [f"bad decision {decision!r}"], source)
    if reason not in REASONS:
        return Cand(None, [f"bad reason {reason!r}"], source)
    if not isinstance(stop, bool):
        return Cand(None, ["stop is not determined"], source)
    if out.freeze:
        freeze = True
    elif _FREEZE_WORD.search(normalize_text(strip_quoted(text))) and not _FREEZE_NEG.search(normalize_text(strip_quoted(text))):
        freeze = then.get("freeze") is True  # freeze wording the regex does not know: trust the model
    else:
        freeze = False
    freeze = freeze if decision == "DECLINE" else False
    rule = {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}
    issues += sanity_issues(text, when)
    return Cand(rule, issues, source)


def _shape(parsed) -> list:
    rules = parsed.get("rules") if isinstance(parsed, dict) else parsed
    if not isinstance(rules, list):
        raise llm.LLMError("response has no 'rules' array")
    return rules


def _align(items: list, n: int) -> list:
    """Order items by their "i" when present (missing -> None), else by position; handles strict 1..n indexing too."""
    if items and all(isinstance(x, dict) and isinstance(x.get("i"), int) for x in items):
        raw_is = [x["i"] for x in items]
        if n > 0 and len(items) == n and set(raw_is) == set(range(1, n + 1)):
            by_i = {x["i"] - 1: x for x in items}
        else:
            by_i = {x["i"]: x for x in items if 0 <= x["i"] < n}
        if by_i:
            return [by_i.get(i) for i in range(n)]
    if len(items) != n:
        raise llm.LLMError(f"expected {n} rules, got {len(items)}")
    return items


def _messages(texts: list[str], hints: dict[int, str] | None = None) -> list:
    user = user_message(texts)
    if hints:
        user += "\n\n" + retry_hint({i: [h] for i, h in hints.items()})
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


async def _ask(texts, eps, hints=None, deadline: float | None = None):
    """Race the endpoints (in order, with hedge) -> (endpoint, [Cand...])."""
    timeout = llm.timeout_for(len(texts))

    def shape_ok(parsed):
        _align(_shape(parsed), len(texts))

    ep, parsed = await llm.race(eps, _messages(texts, hints), timeout, shape_ok=shape_ok, deadline=deadline)
    items = _align(_shape(parsed), len(texts))
    return ep, [build_candidate(t, it, ep.name) for t, it in zip(texts, items)]


async def _ask_one(texts, ep, hints=None):
    timeout = llm.timeout_for(len(texts))

    def shape_ok(parsed):
        _align(_shape(parsed), len(texts))

    parsed = await llm.call_one(ep, _messages(texts, hints), timeout, shape_ok)
    items = _align(_shape(parsed), len(texts))
    return [build_candidate(t, it, ep.name) for t, it in zip(texts, items)]


def _describe(c: Cand) -> str:
    if c.rule is None:
        return f"[{c.source}] invalid: {'; '.join(c.issues)}"
    s = f"[{c.source}] {json.dumps(c.rule, ensure_ascii=False, separators=(',', ':'))}"
    if c.issues:
        s += " ISSUES: " + "; ".join(c.issues)
    return s


def _choose(cands: list[Cand]) -> Cand | None:
    """Majority (by semantic canonical form) among clean candidates, else among valid ones with issues."""
    for pool in ([c for c in cands if c.clean], [c for c in cands if c.rule is not None]):
        if not pool:
            continue
        groups: dict[str, list[Cand]] = {}
        for c in pool:
            groups.setdefault(canonical_semantic_rule(c.rule), []).append(c)
        best = max(groups.values(), key=lambda g: (len(g), pool.index(g[-1])))  # ties: latest (adjudicator / stronger) wins
        return best[0]
    return None


async def _compile_chunk(texts: list[str]) -> dict[str, Cand | None]:
    eps = llm.endpoints()
    if not eps:
        log.error("no LLM key configured: cannot compile %d rule(s)", len(texts))
        return {t: None for t in texts}
    t_start = time.monotonic()
    mode = os.environ.get("COMPILE_MODE", "vote").lower()
    all_c: dict[int, list[Cand]] = {i: [] for i in range(len(texts))}
    prov_rank: dict[int, tuple[bool, int]] = {}
    used = 1
    voters_ok = 2

    def update_provisional(rank: int, cs: list[Cand]) -> None:
        for i, (t, c) in enumerate(zip(texts, cs)):
            if c.rule is not None:
                score = (c.clean, rank)
                if score > prov_rank.get(i, (False, -1)):
                    prov_rank[i] = score
                    _provisional[t] = c.rule

    async def run_voter(rank: int, ep: llm.Endpoint) -> list[Cand]:
        cs = await _ask_one(texts, ep)
        update_provisional(rank, cs)
        return cs

    try:
        if mode == "vote" and len(eps) >= 2:
            used = 2
            res = await asyncio.gather(run_voter(0, eps[0]), run_voter(1, eps[1]), return_exceptions=True)
            voters_ok = 0
            for r in res:
                if isinstance(r, Exception):
                    log.warning("vote call failed: %s", r)
                    continue
                voters_ok += 1
                for i, c in enumerate(r):
                    all_c[i].append(c)
        else:
            ep, cs = await _ask(texts, eps)
            used = eps.index(ep) + 1
            update_provisional(used, cs)
            for i, c in enumerate(cs):
                all_c[i].append(c)
    except Exception as e:
        log.warning("first round failed: %s", e)

    def settled(i: int) -> bool:
        cs = all_c[i]
        if mode == "vote" and len(eps) >= 2:
            if len(cs) == 2:
                return (
                    cs[0].clean
                    and cs[1].clean
                    and canonical_semantic_rule(cs[0].rule) == canonical_semantic_rule(cs[1].rule)
                )
            return len(cs) == 1 and cs[0].clean and voters_ok < 2  # one voter failed entirely: trust the other
        return bool(cs) and cs[0].clean

    todo = [i for i in range(len(texts)) if not settled(i)]
    if todo:
        if mode == "vote" and len(eps) >= 2:
            order = eps[2:] + [eps[1], eps[0]]  # adjudicator: third model, else the second (stronger) listed
        else:
            order = eps[used % len(eps):] + eps[:used % len(eps)]
        sub = [texts[i] for i in todo]
        hints = {}
        for k, i in enumerate(todo):
            cs = all_c[i]
            if cs:
                hints[k] = "previous attempt(s): " + " || ".join(_describe(c) for c in cs)
        budget = max(float(os.environ.get("COMPILE_TOTAL_BUDGET_S", "6.2")), llm.timeout_for(len(texts)))
        rem_deadline = t_start + budget
        if rem_deadline - time.monotonic() >= 0.5:
            try:
                _, cs2 = await _ask(sub, order, hints or None, deadline=rem_deadline)
                for k, i in enumerate(todo):
                    all_c[i].append(cs2[k])
            except Exception as e:
                log.warning("retry round failed: %s", e)
    out: dict[str, Cand | None] = {}
    vote = mode == "vote" and len(eps) >= 2
    for i, t in enumerate(texts):
        ch = _choose(all_c[i])
        if ch is not None and vote:
            key = canonical_semantic_rule(ch.rule)
            agree = sum(1 for c in all_c[i] if c.clean and canonical_semantic_rule(c.rule) == key)
            if agree < 2:
                ch.persist = False
                log.warning("no two clean answers agree; using but not caching: %.80s", t)
        if ch is not None and ch.issues:
            log.warning("accepting rule with unresolved issues %s: %.80s", ch.issues, t)
        if ch is None:
            log.error("rule could not be compiled: %.100s", t)
        out[t] = ch
    return out


async def _compile_owned(texts: list[str], use_cache: bool) -> dict[str, dict | None]:
    chunk = max(1, int(os.environ.get("COMPILE_CHUNK", "1")))
    parts = [texts[i:i + chunk] for i in range(0, len(texts), chunk)]
    cache = get_cache() if use_cache else None
    out: dict[str, dict | None] = {}

    async def _run_chunk(part: list[str]) -> dict[str, dict | None]:
        res: dict[str, Cand | None]
        try:
            res = await _compile_chunk(part)
        except Exception as e:
            log.error("chunk compile crashed: %r", e)
            res = {t: None for t in part}
        part_out: dict[str, dict | None] = {}
        for t in part:
            cand = res.get(t)
            rule = cand.rule if cand is not None else None
            part_out[t] = rule
            if rule is not None and cache is not None and cand.clean and cand.persist:
                cache.put(t, rule, persist=True)
            _provisional.pop(t, None)
            if use_cache:
                f = _inflight.pop(t, None)
                if f is not None and not f.done():
                    f.set_result(rule)
        return part_out

    results = await asyncio.gather(*[_run_chunk(p) for p in parts], return_exceptions=True)
    for part, part_res in zip(parts, results):
        if isinstance(part_res, Exception):
            log.error("chunk wrapper crashed: %r", part_res)
            for t in part:
                out[t] = None
        else:
            out.update(part_res)
    if cache is not None:
        await cache.save_async()
    return out


async def compile_texts(texts: list[str], use_cache: bool = True) -> dict[str, dict | None]:
    """text -> {"when","then","stop"} or None (failed). Never raises."""
    uniq = list(dict.fromkeys(t for t in texts if isinstance(t, str)))
    out: dict[str, dict | None] = {}
    waiters: dict[str, asyncio.Future] = {}
    owned: list[str] = []
    loop = asyncio.get_running_loop()
    cache = get_cache() if use_cache else None
    for t in uniq:
        if not t.strip():
            out[t] = None
            continue
        if cache is not None:
            hit = cache.get(t)
            if hit is not None:
                out[t] = hit
                continue
            fut = _inflight.get(t)
            if fut is not None and not fut.done():
                waiters[t] = fut
                continue
            _inflight[t] = loop.create_future()
        owned.append(t)
    if owned:
        async def runner():
            res: dict[str, dict | None] = {}
            try:
                res = await _compile_owned(owned, use_cache)
            except Exception as e:  # never propagate
                log.error("compile crashed: %r", e)
            finally:
                for t in owned:
                    _provisional.pop(t, None)
                    f = _inflight.pop(t, None) if use_cache else None
                    if f is not None and not f.done():
                        f.set_result(res.get(t))
            return res

        task = asyncio.ensure_future(runner())  # detached: survives caller cancellation/timeouts
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)
        res = await asyncio.shield(task)
        out.update({t: res.get(t) for t in owned})
    for t, f in waiters.items():
        out[t] = await asyncio.shield(f)
    return out
