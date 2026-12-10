import asyncio
import copy
import random
import time

import pytest

from byte_city import session as session_mod
from conftest import (T, base, boot, login, post, raw_rules, rules_update, salary, sid, start, transfer, verdict)

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------- ledger / pipeline


async def test_approve_debits_and_money_in_credits(client):
    s = sid()
    await boot(client, s, balances={"A-1": 1000})
    st, b = await post(client, transfer(s, 2, 300))
    assert (st, b["decision"], b["reason_codes"], b["balance_after"]) == (200, "APPROVE", ["NONE"], 700)
    assert b["matched_rules"] == [] and b["actions"] == [] and b["facts"] == {}
    assert isinstance(b["explanation"], str) and b["explanation"]
    st, b = await post(client, salary(s, 3, 500))
    assert b == {
        "decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
        "balance_after": 1200, "explanation": b["explanation"],
    }
    assert "facts" not in b
    assert list(b)[:5] == ["decision", "reason_codes", "matched_rules", "actions", "balance_after"]


async def test_insufficient_funds(client):
    s = sid()
    await boot(client, s, balances={"A-1": 1000})
    st, b = await post(client, transfer(s, 2, 1001))
    assert b["decision"] == "DECLINE" and b["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert b["matched_rules"] == [] and b["actions"] == [] and b["balance_after"] == 1000 and b["facts"] == {}
    st, b = await post(client, transfer(s, 3, 1000))  # exactly the balance is fine
    assert b["decision"] == "APPROVE" and b["balance_after"] == 0


async def test_non_money_events_ack(client):
    s = sid()
    await boot(client, s)
    st, b = await post(client, login(s, 2))
    assert (st, b) == (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
    assert (await post(client, base(s, 3, "SESSION_END")))[1]["decision"] == "ACK"


async def test_hold_reserves_and_capacity_per_hour(client):
    s = sid()
    await boot(client, s, version="V-HOLD", cap=2, balances={"A-1": 100000})
    # all three in the 23:xx hour
    r2 = (await post(client, transfer(s, 2, 1000, ts=60)))[1]
    r3 = (await post(client, transfer(s, 3, 1000, ts=120)))[1]
    r4 = (await post(client, transfer(s, 4, 1000, ts=180)))[1]
    assert (r2["decision"], r2["balance_after"]) == ("HOLD", 99000) and r2["matched_rules"] == ["R-H"]
    assert (r3["decision"], r3["balance_after"]) == ("HOLD", 98000)
    assert r4["decision"] == "APPROVE" and r4["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert r4["matched_rules"] == ["R-H"] and r4["balance_after"] == 97000
    # LEGIT/FRAUD verdict does not give capacity back
    await post(client, verdict(s, 5, 2, "FRAUD", ts=240))
    r6 = (await post(client, transfer(s, 6, 1000, ts=300)))[1]
    assert r6["decision"] == "APPROVE" and r6["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    # next Dhaka hour (00:xx on 12-11): capacity is fresh
    r7 = (await post(client, transfer(s, 7, 1000, ts=3700)))[1]
    assert r7["decision"] == "HOLD"


async def test_hold_capacity_counts_only_final_holds(client):
    s = sid()
    await boot(client, s, version="V-HOLD", cap=1, balances={"A-1": 100000})
    r = (await post(client, transfer(s, 2, 500)))[1]  # below 1000: no rule, APPROVE
    assert r["decision"] == "APPROVE" and r["reason_codes"] == ["NONE"]
    r = (await post(client, transfer(s, 3, 1000)))[1]
    assert r["decision"] == "HOLD"


async def test_capacity_zero(client):
    s = sid()
    await boot(client, s, version="V-HOLD", cap=0)
    r = (await post(client, transfer(s, 2, 1000)))[1]
    assert r["decision"] == "APPROVE" and r["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]


async def test_hold_hour_uses_dhaka_clock(client):
    s = sid()
    await boot(client, s, version="V-HOLD", cap=1)
    # 2026-12-10T17:59:00+00:00 == 23:59 Dhaka; 18:01Z == 00:01 Dhaka next day
    a = transfer(s, 2, 1000)
    a["ts"], a["received_at"] = "2026-12-10T17:59:00+00:00", "2026-12-10T17:59:00+00:00"
    b = transfer(s, 3, 1000)
    b["ts"], b["received_at"] = "2026-12-10T23:59:30+06:00", "2026-12-10T23:59:30+06:00"
    c = transfer(s, 4, 1000)
    c["ts"], c["received_at"] = "2026-12-11T00:01:00+06:00", "2026-12-11T00:01:00+06:00"
    assert (await post(client, a))[1]["decision"] == "HOLD"
    assert (await post(client, b))[1]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert (await post(client, c))[1]["decision"] == "HOLD"


async def test_freeze(client):
    s = sid()
    await boot(client, s, version="V-FREEZE", balances={"A-1": 20000, "A-2": 100})
    b = (await post(client, transfer(s, 2, 6000)))[1]
    assert b["decision"] == "DECLINE" and b["reason_codes"] == ["MULE_ACTIVITY"]
    assert b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}] and b["balance_after"] == 20000
    b = (await post(client, transfer(s, 3, 10)))[1]
    assert b["reason_codes"] == ["ACCOUNT_FROZEN"] and b["matched_rules"] == [] and b["actions"] == []
    assert b["balance_after"] == 20000 and b["decision"] == "DECLINE"
    b = (await post(client, salary(s, 4, 50)))[1]  # money in still credited
    assert b["decision"] == "APPROVE" and b["balance_after"] == 20050
    b = (await post(client, transfer(s, 5, 10)))[1]
    assert b["reason_codes"] == ["ACCOUNT_FROZEN"]
    # other account unaffected
    b = (await post(client, transfer(s, 6, 10, acct="A-2")))[1]
    assert b["decision"] == "APPROVE" and b["balance_after"] == 90


async def test_frozen_check_precedes_funds_check(client):
    s = sid()
    await boot(client, s, version="V-FREEZE", balances={"A-1": 6000})
    await post(client, transfer(s, 2, 6000))  # funds ok, rule declines + freezes
    b = (await post(client, transfer(s, 3, 999999)))[1]
    assert b["reason_codes"] == ["ACCOUNT_FROZEN"]


# ---------------------------------------------------------------- analyst verdicts


async def test_verdict_fraud_releases_and_legit_captures(client):
    s = sid()
    await boot(client, s, version="V-HOLD", balances={"A-1": 10000})
    assert (await post(client, transfer(s, 2, 1000)))[1]["balance_after"] == 9000   # HOLD
    assert (await post(client, transfer(s, 3, 2000)))[1]["balance_after"] == 7000   # HOLD
    ack = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
    assert await post(client, verdict(s, 4, 2, "FRAUD")) == (200, ack)
    assert (await post(client, salary(s, 5, 1)))[1]["balance_after"] == 8001      # 1000 released
    assert await post(client, verdict(s, 6, 3, "LEGIT")) == (200, ack)
    assert (await post(client, salary(s, 7, 1)))[1]["balance_after"] == 8002      # capture: no change
    # resolved already: a second verdict changes nothing
    await post(client, verdict(s, 8, 2, "FRAUD"))
    await post(client, verdict(s, 9, 3, "FRAUD"))
    assert (await post(client, salary(s, 10, 1)))[1]["balance_after"] == 8003


async def test_verdict_no_effect_cases(client):
    s = sid()
    await boot(client, s, version="V-HOLD", balances={"A-1": 10000})
    await post(client, transfer(s, 2, 100))      # approved (not a hold)
    await post(client, login(s, 3))               # non-money
    for seq, ref in ((4, 2), (5, 3), (6, 999), (7, 1)):
        assert (await post(client, verdict(s, seq, ref, "FRAUD")))[0] == 200
    assert (await post(client, salary(s, 8, 0 + 1)))[1]["balance_after"] == 9901


async def test_internal_transfer_credit(client):
    s = sid()
    await boot(client, s, version="V-HOLD", balances={"A-1": 10000, "A-2": 500})
    # below the hold threshold => APPROVE => receiver credited immediately
    b = (await post(client, transfer(s, 2, 400, rail="INTERNAL", cp="A-2")))[1]
    assert b["decision"] == "APPROVE" and b["balance_after"] == 9600
    assert (await post(client, salary(s, 3, 1, acct="A-2")))[1]["balance_after"] == 901
    # held => receiver credited only on LEGIT
    b = (await post(client, transfer(s, 4, 2000, rail="INTERNAL", cp="A-2")))[1]
    assert b["decision"] == "HOLD" and b["balance_after"] == 7600
    assert (await post(client, salary(s, 5, 1, acct="A-2")))[1]["balance_after"] == 902
    await post(client, verdict(s, 6, 4, "LEGIT"))
    assert (await post(client, salary(s, 7, 1, acct="A-2")))[1]["balance_after"] == 2903
    # held + FRAUD => no credit, sender refunded
    b = (await post(client, transfer(s, 8, 1500, rail="INTERNAL", cp="A-2")))[1]
    assert b["balance_after"] == 6100
    await post(client, verdict(s, 9, 8, "FRAUD"))
    assert (await post(client, salary(s, 10, 1, acct="A-1")))[1]["balance_after"] == 7601
    assert (await post(client, salary(s, 11, 1, acct="A-2")))[1]["balance_after"] == 2904


async def test_confirmed_fraud_payee_via_verdict(client):
    s = sid()
    await boot(client, s, version="V-CF")
    b = (await post(client, transfer(s, 2, 100, cp="X-BAD")))[1]
    assert b["decision"] == "APPROVE" and b["facts"] == {"counterparty.confirmed_fraud": False}
    # FRAUD verdict on an APPROVED transfer still marks the payee
    await post(client, verdict(s, 3, 2, "FRAUD"))
    b = (await post(client, transfer(s, 4, 100, cp="X-BAD")))[1]
    assert b["decision"] == "DECLINE" and b["matched_rules"] == ["R-CF"]
    assert b["facts"] == {"counterparty.confirmed_fraud": True}
    b = (await post(client, transfer(s, 5, 100, cp="X-OK")))[1]
    assert b["decision"] == "APPROVE"
    # LEGIT never marks
    await post(client, verdict(s, 6, 5, "LEGIT"))
    assert (await post(client, transfer(s, 7, 100, cp="X-OK")))[1]["decision"] == "APPROVE"


# ---------------------------------------------------------------- idempotency


async def test_duplicate_replays_even_after_rules_update(client):
    s = sid()
    await boot(client, s, version="V-NONE", balances={"A-1": 10000})
    first = await post(client, transfer(s, 2, 1000))
    assert first[1]["decision"] == "APPROVE"
    assert (await post(client, rules_update(s, 3, "V-HOLD")))[1]["decision"] == "ACK"
    dup = transfer(s, 2, 1000)
    dup["received_at"] = T(9999)  # received_at is excluded from the comparison
    assert await post(client, dup) == first
    assert await post(client, transfer(s, 2, 1000)) == first
    # money moved exactly once
    assert (await post(client, salary(s, 4, 1)))[1]["balance_after"] == 9001
    nxt = (await post(client, transfer(s, 5, 1000)))[1]
    assert nxt["decision"] == "HOLD" and nxt["balance_after"] == 8001


async def test_payload_mismatch(client):
    s = sid()
    await boot(client, s)
    first = await post(client, transfer(s, 2, 100))
    assert await post(client, transfer(s, 2, 101)) == (409, {"error": "PAYLOAD_MISMATCH"})
    assert await post(client, transfer(s, 2, 100, cp="X-OTHER")) == (409, {"error": "PAYLOAD_MISMATCH"})
    assert await post(client, transfer(s, 2, 100)) == first
    # duplicate of seq 1 with a different config
    other = start(s, balances={"A-1": 5})
    assert await post(client, other) == (409, {"error": "PAYLOAD_MISMATCH"})
    assert (await post(client, start(s)))[0] == 200  # identical start replays the ACK


async def test_bool_vs_int_payload_mismatch(client):
    s = sid()
    await boot(client, s)
    a = login(s, 2, success=True)
    assert (await post(client, a))[0] == 200
    b = copy.deepcopy(a)
    b["extra"] = 1
    c = copy.deepcopy(a)
    c["extra"] = True
    assert (await post(client, b))[0] == 409
    assert (await post(client, c))[0] == 409


async def test_dup_of_buffered_event_awaits_same_result_and_mismatch(client):
    s = sid()
    await boot(client, s, gap=2000)
    t5 = asyncio.create_task(post(client, transfer(s, 5, 100)))
    await asyncio.sleep(0.05)
    t5b = asyncio.create_task(post(client, transfer(s, 5, 100)))
    mism = await post(client, transfer(s, 5, 999))
    assert mism == (409, {"error": "PAYLOAD_MISMATCH"})
    for seq in (2, 3, 4):
        await post(client, login(s, seq))
    r1, r2 = await t5, await t5b
    assert r1 == r2 and r1[1]["decision"] == "APPROVE"


async def test_idempotent_422_style_replays_for_ack_events(client):
    s = sid()
    await boot(client, s)
    u = rules_update(s, 2, "V-HOLD")
    a = await post(client, u)
    assert a[1]["decision"] == "ACK"
    assert await post(client, u) == a


# ---------------------------------------------------------------- ordering


async def test_out_of_order_wave(client):
    s = sid()
    await boot(client, s, balances={"A-1": 1000}, gap=1500)
    t0 = time.monotonic()
    # arrive 4, 3, 2 (all money out of the same account): processed 2,3,4
    t4 = asyncio.create_task(post(client, transfer(s, 4, 400)))
    await asyncio.sleep(0.02)
    t3 = asyncio.create_task(post(client, transfer(s, 3, 400)))
    await asyncio.sleep(0.02)
    assert not t4.done() and not t3.done()
    r2 = await post(client, transfer(s, 2, 400))
    r3, r4 = await t3, await t4
    assert time.monotonic() - t0 < 1.0   # nobody waited for the gap timeout
    assert (r2[1]["balance_after"], r3[1]["balance_after"]) == (600, 200)
    assert r4[1]["decision"] == "DECLINE" and r4[1]["reason_codes"] == ["INSUFFICIENT_FUNDS"]


async def test_lost_event_given_up_then_stale(client):
    s = sid()
    await boot(client, s, gap=300, balances={"A-1": 10000})
    t0 = time.monotonic()
    st, b = await post(client, transfer(s, 3, 100))      # seq 2 never arrives
    waited = time.monotonic() - t0
    assert 0.25 <= waited < 1.0, waited
    assert st == 200 and b["decision"] == "APPROVE" and b["balance_after"] == 9900
    assert await post(client, transfer(s, 2, 100)) == (409, {"error": "STALE_SEQ"})
    # later events keep flowing in order
    assert (await post(client, transfer(s, 4, 100)))[1]["balance_after"] == 9800
    # a processed seq with a different payload is a mismatch, not stale
    assert await post(client, login(s, 3)) == (409, {"error": "PAYLOAD_MISMATCH"})


async def test_multiple_missing_seqs_expire_together(client):
    s = sid()
    await boot(client, s, gap=400)
    t0 = time.monotonic()
    st, b = await post(client, login(s, 5))              # 2, 3, 4 all missing
    waited = time.monotonic() - t0
    assert st == 200 and 0.35 <= waited < 0.7, waited    # one gap timeout, not three
    for seq in (2, 3, 4):
        assert await post(client, login(s, seq)) == (409, {"error": "STALE_SEQ"})


async def test_gap_measured_from_earliest_buffered(client):
    s = sid()
    await boot(client, s, gap=500)
    t0 = time.monotonic()
    a = asyncio.create_task(post(client, login(s, 4)))     # missing 2,3
    await asyncio.sleep(0.3)
    b = asyncio.create_task(post(client, login(s, 6)))     # missing 5 too
    ra = await a
    elapsed_a = time.monotonic() - t0
    assert 0.45 <= elapsed_a < 0.7, elapsed_a              # 4 waited from its own arrival
    rb = await b
    elapsed_b = time.monotonic() - t0
    assert ra[0] == rb[0] == 200
    assert 0.75 <= elapsed_b < 1.1, elapsed_b              # seq 5 expires 500ms after 6 arrived


async def test_late_arrival_fills_gap_before_timeout(client):
    s = sid()
    await boot(client, s, gap=800)
    t3 = asyncio.create_task(post(client, login(s, 3)))
    await asyncio.sleep(0.2)
    assert (await post(client, login(s, 2)))[0] == 200
    assert (await asyncio.wait_for(t3, 0.3))[0] == 200


async def test_sessions_are_isolated(client):
    a, b = sid(), sid()
    await boot(client, a, balances={"A-1": 100})
    await boot(client, b, balances={"A-1": 5000})
    assert (await post(client, transfer(a, 2, 500)))[1]["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert (await post(client, transfer(b, 2, 500)))[1]["balance_after"] == 4500
    # a gap in session a does not delay session b
    ta = asyncio.create_task(post(client, login(a, 9)))
    t0 = time.monotonic()
    assert (await post(client, transfer(b, 3, 500)))[1]["balance_after"] == 4000
    assert time.monotonic() - t0 < 0.2
    await ta


# ---------------------------------------------------------------- rules lifecycle


async def test_rules_update_applies_to_later_events_only(client):
    s = sid()
    await boot(client, s, version="V-NONE", balances={"A-1": 10000})
    assert (await post(client, transfer(s, 2, 2000)))[1]["decision"] == "APPROVE"
    await post(client, rules_update(s, 3, "V-HOLD"))
    assert (await post(client, transfer(s, 4, 2000)))[1]["decision"] == "HOLD"
    await post(client, rules_update(s, 5, "V-NONE"))
    assert (await post(client, transfer(s, 6, 2000)))[1]["decision"] == "APPROVE"


async def test_failed_compile_session_start_uses_default(client):
    s = sid()
    await boot(client, s, version="V-BAD")
    b = (await post(client, transfer(s, 2, 100)))[1]
    assert b["decision"] == "APPROVE" and b["reason_codes"] == ["NONE"] and b["matched_rules"] == []


async def test_failed_compile_rules_update_keeps_previous(client):
    s = sid()
    await boot(client, s, version="V-HOLD")
    assert (await post(client, rules_update(s, 2, "V-BAD")))[1]["decision"] == "ACK"
    assert (await post(client, transfer(s, 3, 2000)))[1]["decision"] == "HOLD"


async def test_slow_compile_falls_back_to_default_within_budget(client):
    from byte_city import compiler

    async def slow(rs):
        await asyncio.sleep(30)

    compiler.set_compiler_override(slow)
    session_mod.COMPILE_BUDGET_S = 0.4
    s = sid()
    t0 = time.monotonic()
    await boot(client, s)
    assert time.monotonic() - t0 < 0.3   # ACK does not wait for the compile
    t0 = time.monotonic()
    b = (await post(client, transfer(s, 2, 100)))[1]
    assert 0.3 <= time.monotonic() - t0 < 1.0
    assert b["decision"] == "APPROVE" and b["matched_rules"] == []


async def test_compiler_crash_is_treated_as_failure(client):
    from byte_city import compiler

    def boom(rs):
        raise RuntimeError("nope")

    compiler.set_compiler_override(boom)
    s = sid()
    await boot(client, s)
    assert (await post(client, transfer(s, 2, 100)))[1]["decision"] == "APPROVE"


# ---------------------------------------------------------------- concurrency


async def _burst_results(client, s, order):
    tasks = []
    for seq in order:
        tasks.append(asyncio.create_task(post(client, transfer(s, seq, 1000, ts=seq * 10))))
        await asyncio.sleep(0)
    out = await asyncio.gather(*tasks)
    return {seq: r for seq, r in zip(order, out)}


async def test_concurrent_burst_never_overdraws(client):
    seqs = list(range(2, 32))  # 30 transfers of 1000 against a 10000 balance
    seq_session, burst_session = sid(), sid()
    await boot(client, seq_session, balances={"A-1": 10000})
    await boot(client, burst_session, balances={"A-1": 10000})
    expected = {}
    for seq in seqs:
        expected[seq] = (await post(client, transfer(seq_session, seq, 1000, ts=seq * 10)))[1]
    order = seqs[:]
    random.Random(7).shuffle(order)
    got = await _burst_results(client, burst_session, order)
    for seq in seqs:
        st, body = got[seq]
        assert st == 200
        assert body == expected[seq], seq
    approved = [s for s in seqs if expected[s]["decision"] == "APPROVE"]
    assert len(approved) == 10
    assert min(got[s][1]["balance_after"] for s in seqs) >= 0
    assert got[31][1]["balance_after"] == 0


async def test_concurrent_burst_with_holds_and_verdicts(client):
    a, b = sid(), sid()
    for s in (a, b):
        await boot(client, s, version="V-HOLD", cap=4, balances={"A-1": 8000})
    events = [transfer("{}", seq, 1000, ts=seq * 10) for seq in range(2, 22)]
    events.append(verdict("{}", 22, 2, "FRAUD", ts=300))
    events.append(transfer("{}", 23, 1000, ts=310))
    seq_res = {}
    for e in events:
        e = {**e, "session_id": a}
        seq_res[e["seq"]] = (await post(client, e))[1]
    order = list(range(len(events)))
    random.Random(3).shuffle(order)
    tasks = {}
    for i in order:
        e = {**events[i], "session_id": b}
        tasks[e["seq"]] = asyncio.create_task(post(client, e))
        await asyncio.sleep(0)
    for seq, t in tasks.items():
        assert (await t)[1] == seq_res[seq], seq


async def test_many_sessions_in_parallel(client):
    async def night(i):
        s = sid()
        await boot(client, s, balances={"A-1": 1000 * (i + 1)})
        rs = await asyncio.gather(*[post(client, transfer(s, seq, 1000, ts=seq * 10)) for seq in range(2, 8)])
        return [r[1]["decision"] for r in rs]

    results = await asyncio.gather(*[night(i) for i in range(6)])
    for i, decisions in enumerate(results):
        assert decisions.count("APPROVE") == min(i + 1, 6)
