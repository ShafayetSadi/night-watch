"""Targeted regression tests and real-compiler FastAPI integration tests from the full audit."""
from __future__ import annotations

import asyncio
import json
import math
import time
from pathlib import Path

import pytest

import byte_city.compiler as comp
from audit_common import ACK, bill, boot, card, leaf, login, post, register, rule, salary, sid, start, transfer
from byte_city import session as session_mod
from byte_city.compiler import cache as cache_mod, core as core_mod, llm as llm_mod
from byte_city.compiler.outcome import parse_outcome
from byte_city.compiler.validate import (
    InvalidRule,
    canonical_semantic_rule,
    sanity_issues,
    semantic,
    validate_when,
)
from byte_city.evaluator import collect_fact_names, evaluate
from byte_city.facts import FactContext
from conftest import rules_update

ROOT = Path(__file__).resolve().parents[1]
COMPILER_CORPUS = json.loads((ROOT / "tests" / "compiler_corpus.json").read_text(encoding="utf-8"))
HOLDOUT_CORPUS = json.loads((ROOT / "tests" / "holdout_corpus.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ 1. outcome.py & validate.py regressions


def test_outcome_freeze_not_triggered_by_condition_or_non_decline():
    o1 = parse_outcome(
        "Decline it as an account takeover and don't check any further rules when the account's frozen count is 1 or more."
    )
    assert (o1.decision, o1.reason, o1.freeze, o1.stop) == ("DECLINE", "ACCOUNT_TAKEOVER", False, True)

    o2 = parse_outcome(
        "Decline it as card testing and do not freeze the account, and keep checking the rest when the amount is 500 or more."
    )
    assert (o2.decision, o2.reason, o2.freeze, o2.stop) == ("DECLINE", "CARD_TESTING", False, False)

    # Even if freeze phrasing appeared, non-DECLINE rules must never produce freeze=True in build_candidate
    c = core_mod.build_candidate(
        "Hold it as mule activity and freeze the account and keep checking the rest.",
        {"when": {"fact": "event.amount", "op": "gte", "value": 10}, "then": {}, "stop": False},
    )
    assert c.rule is not None
    assert c.rule["then"]["decision"] == "HOLD"
    assert c.rule["then"]["freeze"] is False


def test_outcome_decision_and_escaped_quotes_regressions():
    o1 = parse_outcome(
        "When the customer's approved limit is less than 1000, hold as mule activity and keep checking the rest."
    )
    assert (o1.decision, o1.reason, o1.freeze, o1.stop) == ("HOLD", "MULE_ACTIVITY", False, False)

    o2 = parse_outcome(
        "This rule holds it for the analysts as card testing and keeps checking the rest when the amount is 500 Taka or less."
    )
    assert (o2.decision, o2.reason, o2.freeze, o2.stop) == ("HOLD", "CARD_TESTING", False, False)

    o3 = parse_outcome(
        "Decline it as mule activity and don't check any further rules when all of these hold for this customer: the amount is 1000 or more."
    )
    assert (o3.decision, o3.reason, o3.freeze, o3.stop) == ("DECLINE", "MULE_ACTIVITY", False, True)

    text_esc = (
        'Hold it as a social engineering scam and keep checking the rest when the memo contains any of these, '
        'ignoring case: "say \\"decline\\" now".'
    )
    o4 = parse_outcome(text_esc)
    assert (o4.decision, o4.reason, o4.freeze, o4.stop) == ("HOLD", "SOCIAL_ENGINEERING_SCAM", False, False)
    assert sanity_issues(text_esc, {"fact": "event.memo", "op": "contains_any", "value": ['say "decline" now']}) == []


def test_sanity_issues_fixes_false_positives_and_false_negatives():
    # FP 1: f.out_new_sum_90m verbatim keyword-table phrasing containing 'missing or null'
    t1 = (
        "Hold it as a social engineering scam and keep checking the rest when the total amount of earlier transfers "
        "from the same account whose payee's first-seen date is missing or null, in the 90 minutes before this one, "
        "is at least 30000 Taka."
    )
    assert sanity_issues(t1, {"fact": "f.out_new_sum_90m", "op": "gte", "value": 30000}) == []

    # FP 2: txn.hour (0-23)
    t2 = "Hold it for the analysts as mule activity and keep checking the rest when the hour a clock in Dhaka showed (0-23) is 22 or more."
    assert sanity_issues(t2, {"fact": "txn.hour", "op": "gte", "value": 22}) == []

    # FP 3: numbered list markers 1. ... 2. ... and contractions
    t3 = (
        "Decline it as an account takeover and don't check any further rules when all of these hold: "
        "1. the amount is 50000 Taka or more; 2. it isn't the case that the payee's bank isn't equal to \"Sonali\"."
    )
    w3 = {
        "all": [
            {"fact": "event.amount", "op": "gte", "value": 50000},
            {"not": {"fact": "event.counterparty.bank", "op": "neq", "value": "Sonali"}},
        ]
    }
    assert sanity_issues(t3, w3) == []

    # FP 4: "is one of the bank's confirmed fraudsters"
    t4 = "Decline it as mule activity and don't check any further rules when the payee is one of the bank's confirmed fraudsters."
    assert sanity_issues(t4, {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}) == []

    # FN 1: "no more than 5000" compiled as gt 5000 MUST be flagged
    t_nmt = "Hold it as mule activity and keep checking the rest when the amount is no more than 5000 Taka."
    assert sanity_issues(t_nmt, {"fact": "event.amount", "op": "gt", "value": 5000})

    # FN 2: Hallucinated real-looking feature names MUST be flagged, while undefined.* MUST pass
    t_cnt = (
        "Hold it as mule activity and keep checking the rest when the account sent 3 or more outgoing payments "
        "(transfers, MFS cash-outs, card payments or bill payments) in the 60 minutes before this one."
    )
    issues = sanity_issues(t_cnt, {"fact": "f.out_count_60m", "op": "gte", "value": 3})
    assert any("f.out_cnt_60m" in iss for iss in issues), issues
    assert sanity_issues(t_cnt, {"fact": "f.out_cnt_60m", "op": "gte", "value": 3}) == []

    issues_fail = sanity_issues(
        "Hold it as account takeover and keep checking the rest when the customer failed to log in 2 or more times in the 25 minutes before this event.",
        {"fact": "f.failed_logins_25m", "op": "gte", "value": 2},
    )
    assert any("f.failed_25m" in iss for iss in issues_fail), issues_fail

    issues_cp = sanity_issues(
        "Hold it as mule activity and keep checking the rest when it's a transfer to a payee they have never paid before.",
        {"fact": "event.counterparty.is_new", "op": "eq", "value": True},
    )
    assert any("counterparty.is_new" in iss for iss in issues_cp), issues_cp

    # Intentional undefined.* passes cleanly
    t_undef = "Hold it as an account takeover and keep checking the rest when the customer's risk score is 80 or more."
    assert sanity_issues(t_undef, {"fact": "undefined.risk_score", "op": "gte", "value": 80}) == []


def test_semantic_and_canonical_semantic_rule():
    # Unlisted event.* must become "undefined"
    assert semantic({"fact": "event.risk_score", "op": "gte", "value": 80})["fact"] == "undefined"
    assert semantic({"fact": "event.amount", "op": "gte", "value": 80})["fact"] == "event.amount"

    r1 = {
        "when": {"fact": "undefined.risk_score", "op": "gte", "value": 80},
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
        "stop": False,
    }
    r2 = {
        "when": {"fact": "undefined.customer_risk_score", "op": "gte", "value": 80},
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
        "stop": False,
    }
    assert canonical_semantic_rule(r1) == canonical_semantic_rule(r2)


def test_nonfinite_numbers_rejected_cleanly():
    for bad in (float("nan"), float("inf"), float("-inf")):
        assert not math.isfinite(bad)
        with pytest.raises(InvalidRule):
            validate_when({"fact": "event.amount", "op": "gt", "value": bad})
    for raw in ('{"rules":[{"a": NaN}]}', '{"rules":[{"a": Infinity}]}'):
        with pytest.raises(llm_mod.LLMError):
            llm_mod.extract_json(raw)


def test_align_one_indexed_and_partial_zero_indexed():
    items_1based = [{"i": 2, "x": "b"}, {"i": 1, "x": "a"}]
    aligned = core_mod._align(items_1based, 2)
    assert [x["x"] for x in aligned] == ["a", "b"]

    items_1based_single = [{"i": 1, "x": "only"}]
    assert core_mod._align(items_1based_single, 1)[0]["x"] == "only"

    # Partial 0-indexed drop still maps i=1 to slot 1 and None to slot 0
    partial = [{"i": 1, "x": "b"}]
    assert core_mod._align(partial, 2) == [None, {"i": 1, "x": "b"}]


@pytest.mark.parametrize("case", COMPILER_CORPUS + HOLDOUT_CORPUS, ids=lambda c: c["id"])
def test_all_162_corpus_and_holdout_rules_pass_outcome_and_sanity(case):
    e = case["expected"]
    w = validate_when(e["when"])
    assert sanity_issues(case["text"], w) == []
    o = parse_outcome(case["text"])
    assert (o.decision, o.reason, o.freeze, o.stop) == (
        e["then"]["decision"],
        e["then"]["reason"],
        e["then"]["freeze"],
        e["stop"],
    )


# ------------------------------------------------------------------ 2. Real-compiler + FastAPI/Session integration


@pytest.fixture
def real_compiler_env(monkeypatch, tmp_path):
    """Use the REAL compiler package (no set_compiler_override) with a controllable async transport."""
    comp.set_compiler_override(None)
    llm_mod._env_loaded = True
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("LLM_ORDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_MODELS", "m1,m2")
    monkeypatch.setenv("COMPILE_MODE", "vote")
    monkeypatch.setenv("COMPILE_CHUNK", "1")
    cache_path = str(tmp_path / "cache.json")
    monkeypatch.setenv("COMPILE_CACHE", cache_path)
    for k in ("GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    core_mod.reset_cache(cache_path)

    handlers: dict[str, object] = {}

    async def fake_transport(ep, messages, timeout):
        user = messages[-1]["content"].split("\n\n")[0]
        texts = json.loads(user)["rules"]
        items = []
        for idx, t in enumerate(texts):
            h = handlers[t]
            res = await h(ep, idx, t) if callable(h) else h
            items.append({"i": idx, **res})
        return json.dumps({"rules": items}), {"prompt_tokens": 10, "completion_tokens": 5}

    llm_mod.set_transport(fake_transport)
    yield handlers, cache_path
    llm_mod.set_transport(None)
    core_mod.reset_cache(None)


@pytest.mark.asyncio
async def test_real_compiler_enabled_false_and_priority_id_tie_via_decide(client, real_compiler_env):
    handlers, _ = real_compiler_env
    t_off = "If the number of earlier card payments with the same card in the 30 minutes before this one is 3 or more, decline it as card testing and don't check any further rules."
    t_r9 = "If the transfer was sent by RTGS and the amount is 30000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest."
    t_r10 = "Decline it as a social engineering scam and keep checking the rest when it's a transfer to a payee this customer has never paid before and the amount is more than 40000 Taka."

    handlers[t_off] = {
        "when": {"fact": "f.card_30m", "op": "gte", "value": 3},
        "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False},
        "stop": True,
    }
    handlers[t_r9] = {
        "when": {"all": [{"fact": "event.rail", "op": "eq", "value": "RTGS"}, {"fact": "event.amount", "op": "gte", "value": 30000}]},
        "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
        "stop": False,
    }
    handlers[t_r10] = {
        "when": {"all": [{"fact": "counterparty.is_new", "op": "eq", "value": True}, {"fact": "event.amount", "op": "gt", "value": 40000}]},
        "then": {"decision": "DECLINE", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False},
        "stop": False,
    }

    s = sid()
    ev_start = start(s, balances={"A-1": 100000})
    ev_start["config"]["rules"] = {
        "version": "REAL-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R-OFF", "priority": 1, "enabled": False, "text": t_off},
            {"id": "R-9", "priority": 10, "enabled": True, "text": t_r9},
            {"id": "R-10", "priority": 10, "enabled": True, "text": t_r10},
        ],
    }
    assert (await post(client, ev_start))[0] == 200
    st, b = await post(client, transfer(s, 2, 45000, rail="RTGS", first_seen=None))
    assert st == 200
    assert b["decision"] == "DECLINE"
    assert b["matched_rules"] == ["R-10", "R-9"]  # code-point order: '1' < '9'
    assert b["reason_codes"] == ["SOCIAL_ENGINEERING_SCAM"]  # only reasons of rules with the winning decision
    assert b["facts"] == {"counterparty.is_new": True}
    assert "f.card_30m" not in b["facts"]


@pytest.mark.asyncio
async def test_incremental_provisional_and_no_partial_ruleset(client, real_compiler_env):
    handlers, _ = real_compiler_env
    t_fast = "If the amount is 1000 Taka or less, approve it with no fraud reason, and keep checking the rest."
    t_slow = "Hold it for the analysts as mule activity when the amount is more than 2000 Taka, and keep checking the rest."

    voter1_done = asyncio.Event()

    async def h_fast(ep, idx, t):
        if ep.model == "m1":
            voter1_done.set()
            return {"when": {"fact": "event.amount", "op": "lte", "value": 1000}, "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}, "stop": False}
        await asyncio.sleep(5.0)
        return {"when": {"fact": "event.amount", "op": "lte", "value": 1000}, "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}, "stop": False}

    async def h_slow(ep, idx, t):
        await asyncio.sleep(5.0)
        return {"when": {"fact": "event.amount", "op": "gt", "value": 2000}, "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False}

    handlers[t_fast] = h_fast
    handlers[t_slow] = h_slow

    rs_two = {
        "version": "P-TWO",
        "default": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"},
        "rules": [
            {"id": "R-1", "priority": 1, "enabled": True, "text": t_fast},
            {"id": "R-2", "priority": 2, "enabled": True, "text": t_slow},
        ],
    }
    rs_one = {
        "version": "P-ONE",
        "default": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"},
        "rules": [{"id": "R-1", "priority": 1, "enabled": True, "text": t_fast}],
    }

    task = asyncio.create_task(comp.compile_ruleset(rs_two))
    await asyncio.wait_for(voter1_done.wait(), timeout=1.0)
    await asyncio.sleep(0.05)

    # Voter 1 finished on t_fast while voter 2 is hanging -> provisional_ruleset(rs_one) MUST be ready!
    prov_one = comp.provisional_ruleset(rs_one)
    assert prov_one is not None and len(prov_one["rules"]) == 1
    # Partial readiness (1 of 2 rules ready) MUST return None, never drop R-2!
    assert comp.provisional_ruleset(rs_two) is None

    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_cross_session_inflight_no_head_of_line_blocking(client, real_compiler_env):
    handlers, _ = real_compiler_env
    t_fast = "If the amount is 5000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest."
    t_slow = "Hold it for the analysts as card testing when the amount is less than 200 Taka, and keep checking the rest."

    async def h_fast(ep, idx, t):
        await asyncio.sleep(0.02)
        return {"when": {"fact": "event.amount", "op": "gte", "value": 5000}, "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False}

    async def h_slow(ep, idx, t):
        await asyncio.sleep(2.5)
        return {"when": {"fact": "event.amount", "op": "lt", "value": 200}, "then": {"decision": "HOLD", "reason": "CARD_TESTING", "freeze": False}, "stop": False}

    handlers[t_fast] = h_fast
    handlers[t_slow] = h_slow

    sa, sb = sid(), sid()
    ea = start(sa)
    ea["config"]["rules"] = {
        "version": "A",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R-F", "priority": 1, "enabled": True, "text": t_fast},
            {"id": "R-S", "priority": 2, "enabled": True, "text": t_slow},
        ],
    }
    eb = start(sb)
    eb["config"]["rules"] = {
        "version": "B",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-F", "priority": 1, "enabled": True, "text": t_fast}],
    }
    await post(client, ea)
    await asyncio.sleep(0.01)
    await post(client, eb)

    t0 = time.monotonic()
    st, b = await post(client, transfer(sb, 2, 6000))
    elapsed = time.monotonic() - t0
    assert st == 200 and b["decision"] == "HOLD"
    assert elapsed < 0.8, f"Session B stalled behind Session A's slow rule: {elapsed:.2f}s"


@pytest.mark.asyncio
async def test_ooo_compile_deadline_uses_earliest_pending_arrival(client):
    async def very_slow(rs):
        await asyncio.sleep(5.0)
        return {"version": rs["version"], "default": rs["default"], "rules": [], "failed": False}

    comp.set_compiler_override(very_slow)
    session_mod.COMPILE_BUDGET_S = 0.5
    s = sid()
    await boot(client, s, gap=2000, balances={"A-1": 10000})

    t0 = time.monotonic()
    t7 = asyncio.create_task(post(client, transfer(s, 3, 100)))  # seq 3 arrives at t=0 (waits for seq 2)
    await asyncio.sleep(0.25)
    t6 = asyncio.create_task(post(client, transfer(s, 2, 100)))  # seq 2 arrives at t=0.25
    r6, r7 = await asyncio.gather(t6, t7)
    total = time.monotonic() - t0
    assert r6[0] == 200 and r7[0] == 200
    assert total < 0.7, f"seq 3 deadline slipped past earliest_pending + budget: {total:.2f}s"


@pytest.mark.asyncio
async def test_rules_update_timeout_falls_back_to_prev_when_provisional_empty(client, real_compiler_env):
    handlers, _ = real_compiler_env
    t_prev = "If the amount is 1000 Taka or more, hold it for the analysts as account takeover, and keep checking the rest."
    t_new = "Decline it as mule activity and don't check any further rules when the amount is 1000 Taka or more."

    handlers[t_prev] = {
        "when": {"fact": "event.amount", "op": "gte", "value": 1000},
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
        "stop": False,
    }

    async def h_hang(ep, idx, t):
        await asyncio.sleep(5.0)
        return {"when": {"fact": "event.amount", "op": "gte", "value": 1000}, "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": True}

    handlers[t_new] = h_hang

    session_mod.COMPILE_BUDGET_S = 0.3
    s = sid()
    e1 = start(s, balances={"A-1": 10000})
    e1["config"]["rules"] = {
        "version": "V1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-1", "priority": 1, "enabled": True, "text": t_prev}],
    }
    await post(client, e1)
    # Wait briefly so V1 finishes compiling (even without any money event awaiting it yet)
    await asyncio.sleep(0.1)

    eu = rules_update(s, 2, "V2")
    eu["rules"] = {
        "version": "V2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-2", "priority": 1, "enabled": True, "text": t_new}],
    }
    assert (await post(client, eu))[0] == 200

    st, b = await post(client, transfer(s, 3, 2000))
    assert st == 200
    assert b["decision"] == "HOLD" and b["matched_rules"] == ["R-1"]


@pytest.mark.asyncio
async def test_huge_seq_gap_jumps_in_o1_without_hanging(client):
    s = sid()
    await boot(client, s, gap=100, balances={"A-1": 10000})
    t0 = time.monotonic()
    st, b = await post(client, salary(s, 100000, 500))
    dt = time.monotonic() - t0
    assert st == 200 and b["balance_after"] == 10500
    assert dt < 0.5


@pytest.mark.asyncio
async def test_start_compile_wait_s_awaits_start_compile_bounded(client, monkeypatch):
    async def medium(rs):
        await asyncio.sleep(0.15)
        return {"version": rs["version"], "default": rs["default"], "rules": [], "failed": False}

    comp.set_compiler_override(medium)
    monkeypatch.setenv("START_COMPILE_WAIT_S", "0.4")
    s = sid()
    t0 = time.monotonic()
    st, b = await post(client, start(s))
    dt = time.monotonic() - t0
    assert (st, b) == (200, ACK)
    assert dt >= 0.14
    sess = session_mod.get_session(s)
    assert sess is not None and sess.slot is not None and sess.slot.task.done()


@pytest.mark.asyncio
async def test_purge_idle_ended_and_max_sessions_never_drops_pending(client, monkeypatch):
    monkeypatch.setattr(session_mod, "ENDED_PURGE_S", 0.05)
    monkeypatch.setattr(session_mod, "MAX_SESSIONS", 3)

    s_ended = sid()
    await boot(client, s_ended)
    await post(client, {"session_id": s_ended, "seq": 2, "type": "SESSION_END", "ts": start(s_ended)["ts"], "received_at": start(s_ended)["ts"]})
    await asyncio.sleep(0.08)

    # Create 3 more sessions; one has a pending OOO event so it MUST NOT be evicted by MAX_SESSIONS
    s_keep = [sid() for _ in range(3)]
    for s in s_keep:
        await boot(client, s, gap=500)
    pending_task = asyncio.create_task(post(client, salary(s_keep[0], 3, 10)))
    await asyncio.sleep(0.02)

    s_extra = sid()
    await boot(client, s_extra)
    assert session_mod.get_session(s_ended) is None
    assert session_mod.get_session(s_keep[0]) is not None  # pending protected!
    assert len(session_mod.SESSIONS) <= 3
    await pending_task


@pytest.mark.asyncio
async def test_64bit_json_render_fallback_and_stray_geo_and_evaluator_defense(client):
    # >64-bit computed fact (txn.amount_pct_of_monthly_avg = 10**20) must return HTTP 200, not 500
    v_pct = register(
        "AUD-BIG-PCT",
        [rule("R-P", 1, leaf("txn.amount_pct_of_monthly_avg", "gte", 10), "HOLD", "MULE_ACTIVITY")],
    )
    s = sid()
    await boot(client, s, version=v_pct, balances={"A-1": 10**19})
    ev = transfer(s, 2, 10**18)
    ev["customer"]["avg_monthly_out"] = 0
    r = await client.post("/decide", json=ev)
    assert r.status_code == 200
    body = r.json()
    assert body["facts"]["txn.amount_pct_of_monthly_avg"] == 10**20

    # Stray "geo" on CARD_TXN must give txn.geo_is_home = None
    v_geo = register("AUD-GEO", [rule("R-G", 1, leaf("txn.geo_is_home", "eq", True), "HOLD", "ACCOUNT_TAKEOVER")])
    s2 = sid()
    await boot(client, s2, version=v_geo, balances={"A-1": 10000})
    c_ev = card(s2, 2, 500)
    c_ev["geo"] = "Rajshahi"  # matches home_geo, but CARD_TXN does not carry geo per spec
    st, b2 = await post(client, c_ev)
    assert st == 200 and b2["facts"] == {"txn.geo_is_home": None}

    # Evaluator defensively filters enabled=False and sorts by (priority, id) even when called directly
    ruleset = {
        "version": "D",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R-OFF", "priority": 1, "enabled": False, "when": leaf("f.card_30m", "gte", 0), "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False}, "stop": True},
            {"id": "R-B", "priority": 10, "enabled": True, "when": leaf("event.amount", "gte", 1), "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False},
            {"id": "R-A", "priority": 10, "enabled": True, "when": leaf("event.amount", "gte", 1), "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False},
        ],
    }
    assert collect_fact_names(ruleset) == ["event.amount"]
    res = evaluate(ruleset, FactContext(c_ev | {"_t": 1000}, [], 10000, set()))
    assert res.matched_rules == ["R-A", "R-B"]
    assert res.facts == {}


@pytest.mark.asyncio
async def test_cache_save_async_and_dirty_rules_not_cached(tmp_path, real_compiler_env):
    handlers, cache_path = real_compiler_env
    t_dirty = "Hold it as mule activity and keep checking the rest when the amount is 50000 Taka or more."
    # Wrong value 5000 triggers sanity issue -> clean=False -> must NOT stay in cache.mem or persist to disk
    handlers[t_dirty] = {
        "when": {"fact": "event.amount", "op": "gte", "value": 5000},
        "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
        "stop": False,
    }
    out = await comp.compile_ruleset(
        {"version": "D", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [{"id": "R1", "priority": 1, "enabled": True, "text": t_dirty}]}
    )
    assert len(out["rules"]) == 1
    assert core_mod.get_cache().get(t_dirty) is None

    # Clean save_async writes atomically and leaves no temp files
    c = cache_mod.CompileCache(str(tmp_path / "async_cache.json"))
    c.put("clean text", {"when": {"fact": "event.amount", "op": "gte", "value": 10}, "then": {"decision": "HOLD", "reason": "NONE", "freeze": False}, "stop": False}, persist=True)
    await c.save_async()
    assert (tmp_path / "async_cache.json").is_file()
    assert not list(tmp_path.glob(".cc_*"))


def test_hallucinated_card_window_suggestions_and_replay_extra_facts():
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import replay

    iss5 = sanity_issues(
        "Hold it as card testing and keep checking the rest when the card made 2 or more card payments in the 5 minutes before this one.",
        {"fact": "f.card_count_5m", "op": "gte", "value": 2},
    )
    assert any("f.card_cnt_5m" in i for i in iss5), iss5

    iss30 = sanity_issues(
        "Hold it as card testing and keep checking the rest when the card made 2 or more card payments in the 30 minutes before this one.",
        {"fact": "f.card_count_30m", "op": "gte", "value": 2},
    )
    assert any("f.card_30m" in i for i in iss30), iss30

    diffs = replay.compare(
        200,
        {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [], "facts": {"a": 1}},
        200,
        {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [], "facts": {"a": 1, "extra": 2}},
    )
    assert any("extra" in d for d in diffs), diffs


@pytest.mark.asyncio
async def test_llm_race_respects_overall_deadline(monkeypatch):
    llm_mod._env_loaded = True
    eps = [
        llm_mod.Endpoint("openrouter", "m1", "http://x", "k"),
        llm_mod.Endpoint("openrouter", "m2", "http://x", "k"),
        llm_mod.Endpoint("openrouter", "m3", "http://x", "k"),
    ]

    async def slow_tr(ep, messages, timeout):
        await asyncio.sleep(5.0)
        return '{"rules":[]}', {}

    llm_mod.set_transport(slow_tr)
    try:
        t0 = time.monotonic()
        with pytest.raises(llm_mod.LLMError):
            await llm_mod.race(
                eps,
                [{"role": "user", "content": "hi"}],
                timeout=3.0,
                hedge=0.1,
                deadline=time.monotonic() + 0.35,
            )
        dt = time.monotonic() - t0
        assert dt < 0.7, dt
    finally:
        llm_mod.set_transport(None)


# ------------------------------------------------------------------ review fixes (2026-12-10 evening)

@pytest.mark.asyncio
async def test_late_copy_is_stale_even_while_worker_waits_for_compile(client):
    async def slow(rs):
        await asyncio.sleep(1.2)
        return {"version": rs["version"], "default": rs["default"], "rules": [], "failed": False}

    comp.set_compiler_override(slow)
    s = sid()
    await boot(client, s, gap=300, balances={"A-1": 10000})
    t2 = asyncio.create_task(post(client, transfer(s, 2, 100)))  # waits for the compile (~1.2 s)
    await asyncio.sleep(0.05)
    t4 = asyncio.create_task(post(client, transfer(s, 4, 100)))  # seq 3 is lost; its slot expires at ~0.35 s
    await asyncio.sleep(0.7)
    r3 = await post(client, transfer(s, 3, 100))  # late copy while the worker is still stuck on seq 2
    r2, r4 = await asyncio.gather(t2, t4)
    assert r3 == (409, {"error": "STALE_SEQ"})
    assert r2[0] == 200 and r4[0] == 200 and r4[1]["balance_after"] == 9800


@pytest.mark.asyncio
async def test_failed_compile_is_retried_in_background_and_swapped_in(client, monkeypatch):
    register("V-RETRY", [rule("R-1", 1, leaf("event.amount", "gte", 1), "HOLD", "ACCOUNT_TAKEOVER")])
    calls = []

    def flaky(rs):
        calls.append(1)
        if len(calls) == 1:
            return {"version": rs["version"], "default": rs["default"], "rules": [], "failed": True}
        return json.loads(json.dumps(conftest_compiled("V-RETRY")))

    comp.set_compiler_override(flaky)
    monkeypatch.setattr(session_mod, "RETRY_GAP_S", 0.0)
    s = sid()
    await boot(client, s, version="V-RETRY", balances={"A-1": 10000})
    r2 = await post(client, transfer(s, 2, 100))
    assert r2[1]["decision"] == "APPROVE" and r2[1]["matched_rules"] == []  # default while the compile failed
    await asyncio.sleep(0.05)
    r3 = await post(client, transfer(s, 3, 100))
    assert r3[1]["decision"] == "HOLD" and r3[1]["matched_rules"] == ["R-1"]
    assert len(calls) == 2


def conftest_compiled(version):
    import conftest
    return conftest.COMPILED[version]


def test_combine_reasons_only_from_rules_with_winning_decision():
    """Organizer clarification (10 Dec 20:31): strictest decision wins; reason_codes only from matched rules whose
    decision is the winning one."""
    from byte_city.evaluator import combine

    def r(d, reason, freeze=False):
        return {"then": {"decision": d, "reason": reason, "freeze": freeze}}

    dflt = {"decision": "APPROVE", "reason": "NONE"}
    assert combine([r("HOLD", "MULE_ACTIVITY"), r("DECLINE", "CARD_TESTING")], dflt) == ("DECLINE", ["CARD_TESTING"], False)
    assert combine([r("APPROVE", "NONE"), r("HOLD", "ACCOUNT_TAKEOVER"), r("HOLD", "MULE_ACTIVITY")], dflt) == (
        "HOLD", ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"], False)
    assert combine([r("APPROVE", "NONE"), r("HOLD", "NONE")], dflt) == ("HOLD", ["NONE"], False)
    assert combine([r("APPROVE", "MULE_ACTIVITY"), r("APPROVE", "NONE")], dflt) == ("APPROVE", ["MULE_ACTIVITY"], False)
    assert combine([r("DECLINE", "ACCOUNT_TAKEOVER", True), r("DECLINE", "ACCOUNT_TAKEOVER")], dflt) == (
        "DECLINE", ["ACCOUNT_TAKEOVER"], True)
