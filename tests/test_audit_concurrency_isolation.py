"""Audit: concurrency (bursts of ~30 on one account), many sessions at once, isolation between sessions."""

import asyncio
import copy
import random
import time

import pytest

from audit_common import (ACK, bill, boot, card, leaf, login, mfs, post, register, remit, rule, salary, sid, start,
                          transfer, verdict)
from conftest import rules_update

pytestmark = pytest.mark.asyncio

V_RICH = register("AUD4-RICH", [
    rule("R-BIG", 1, leaf("event.amount", "gte", 3000), "HOLD", "ACCOUNT_TAKEOVER"),
    rule("R-BURST", 2, leaf("f.out_count_10m", "gte", 6), "DECLINE", "MULE_ACTIVITY", freeze=True, stop=True),
    rule("R-CF", 3, leaf("counterparty.confirmed_fraud", "eq", True), "DECLINE", "MULE_ACTIVITY"),
])


def night(s, n=60, seed=1):
    """A rich night of n events (seq 2..n+1) with all kinds of effects, ts increasing with seq."""
    rnd = random.Random(seed)
    evs = []
    for seq in range(2, n + 2):
        ts = seq * 30
        kind = rnd.choice(["t", "t", "t", "m", "c", "b", "s", "r", "v", "l", "i"])
        if kind == "t":
            evs.append(transfer(s, seq, rnd.choice([50, 400, 2500, 3200, 4000]), ts=ts,
                                cp=rnd.choice(["X-1", "X-2", "X-3"])))
        elif kind == "i":
            evs.append(transfer(s, seq, rnd.choice([300, 3500]), rail="INTERNAL", cp="A-2", ts=ts))
        elif kind == "m":
            evs.append(mfs(s, seq, rnd.choice([100, 900]), ts=ts))
        elif kind == "c":
            evs.append(card(s, seq, rnd.choice([10, 700]), ts=ts))
        elif kind == "b":
            evs.append(bill(s, seq, 120, ts=ts))
        elif kind == "s":
            evs.append(salary(s, seq, 1000, ts=ts))
        elif kind == "r":
            evs.append(remit(s, seq, 500, ts=ts, acct="A-2"))
        elif kind == "v":
            evs.append(verdict(s, seq, rnd.randint(2, seq - 1), rnd.choice(["FRAUD", "LEGIT"]), ts=ts))
        else:
            evs.append(login(s, seq, success=rnd.random() < 0.5, ts=ts))
    return evs


async def play_sequential(client, s, evs):
    await boot(client, s, version=V_RICH, cap=3, gap=300, balances={"A-1": 20000, "A-2": 500})
    return {e["seq"]: await post(client, e) for e in evs}


async def play_concurrent(client, s, evs, jitter=0.0, seed=7):
    await boot(client, s, version=V_RICH, cap=3, gap=300, balances={"A-1": 20000, "A-2": 500})
    shuffled = list(evs)
    random.Random(seed).shuffle(shuffled)

    async def one(e):
        if jitter:
            await asyncio.sleep(random.Random(e["seq"]).random() * jitter)
        return e["seq"], await post(client, e)

    return dict(await asyncio.gather(*(one(e) for e in shuffled)))


async def test_concurrent_shuffled_delivery_equals_sequential(client):
    ref_s, con_s = sid(), sid()
    evs_ref = night(ref_s)
    evs_con = night(con_s)
    ref = await play_sequential(client, ref_s, evs_ref)
    got = await play_concurrent(client, con_s, evs_con)
    assert got == ref
    # the night actually exercised the interesting paths
    decisions = {(r[1]["decision"], tuple(r[1]["reason_codes"])) for r in ref.values()}
    assert ("HOLD", ("ACCOUNT_TAKEOVER",)) in decisions
    assert any(r[1].get("reason_codes") == ["HOLD_CAPACITY_EXCEEDED"] for r in ref.values())


async def test_burst_of_30_on_one_account_in_random_order_never_overdraws(client):
    s = sid()
    await boot(client, s, balances={"A-1": 1000}, gap=1500)
    evs = [transfer(s, seq, 100, ts=seq * 10) for seq in range(2, 32)]   # 30 x 100 vs balance 1000
    random.Random(3).shuffle(evs)
    res = await asyncio.gather(*(post(client, e) for e in evs))
    by_seq = {e["seq"]: r[1] for e, r in zip(evs, res)}
    assert all(r[0] == 200 for r in res)
    approved = [q for q in sorted(by_seq) if by_seq[q]["decision"] == "APPROVE"]
    assert approved == list(range(2, 12)), "the first 10 (by seq, not by arrival) are approved"
    assert [by_seq[q]["balance_after"] for q in range(2, 12)] == [900 - 100 * i for i in range(10)]
    for q in range(12, 32):
        assert by_seq[q]["reason_codes"] == ["INSUFFICIENT_FUNDS"] and by_seq[q]["balance_after"] == 0


async def test_burst_with_missing_seqs_answers_everyone_within_limits(client):
    s = sid()
    await boot(client, s, balances={"A-1": 10**6}, gap=1500)
    seqs = [q for q in range(2, 34) if q not in (5, 6, 20)]            # 5,6,20 lost
    evs = [transfer(s, q, 10, ts=q * 10) for q in seqs]
    random.Random(5).shuffle(evs)
    t0 = time.monotonic()
    res = await asyncio.gather(*(post(client, e) for e in evs))
    assert time.monotonic() - t0 < 4.0
    assert all(r[0] == 200 for r in res)
    got = sorted((e["seq"], r[1]["balance_after"]) for e, r in zip(evs, res))
    assert got == [(q, 10**6 - 10 * (i + 1)) for i, q in enumerate(seqs)]
    for q in (5, 6, 20):
        assert await post(client, transfer(s, q, 10, ts=q * 10)) == (409, {"error": "STALE_SEQ"})


async def test_burst_across_two_accounts_and_internal_credits(client):
    s = sid()
    await boot(client, s, balances={"A-1": 3000, "A-2": 0}, gap=1500)
    evs = []
    seq = 2
    for i in range(15):
        evs.append(transfer(s, seq, 100, acct="A-1", rail="INTERNAL", cp="A-2", ts=seq * 10)); seq += 1
        evs.append(transfer(s, seq, 150, acct="A-2", cp="X-1", ts=seq * 10)); seq += 1
    ref_s = sid()
    await boot(client, ref_s, balances={"A-1": 3000, "A-2": 0}, gap=1500)
    ref = {}
    for e in evs:
        ref[e["seq"]] = (await post(client, {**copy.deepcopy(e), "session_id": ref_s}))[1]["balance_after"]
    shuffled = list(evs)
    random.Random(11).shuffle(shuffled)
    res = await asyncio.gather(*(post(client, e) for e in shuffled))
    got = {e["seq"]: r[1]["balance_after"] for e, r in zip(shuffled, res)}
    assert got == ref


async def test_concurrent_verdict_and_holds_burst(client):
    s = sid()
    await boot(client, s, version="V-HOLD", cap=50, balances={"A-1": 100000}, gap=1500)
    evs = [transfer(s, q, 3000, ts=q * 10) for q in range(2, 12)]                    # 10 holds
    evs += [verdict(s, q, q - 10, "FRAUD" if q % 2 == 0 else "LEGIT", ts=q * 10) for q in range(12, 22)]
    random.Random(2).shuffle(evs)
    res = await asyncio.gather(*(post(client, e) for e in evs))
    assert all(r[0] == 200 for r in res)
    st, b = await post(client, transfer(s, 22, 10**9, ts=220))   # side-effect-free balance probe
    # FRAUD (even seq verdict -> refs 2,4,6,8,10) released: 5 x 3000 ; LEGIT captured: 5 x 3000 debited
    assert b["balance_after"] == 100000 - 5 * 3000


async def test_many_sessions_concurrently_with_the_same_ids_are_isolated(client):
    n = 12
    sessions = [sid() for _ in range(n)]
    plans = {s: night(s, n=40, seed=i) for i, s in enumerate(sessions)}
    refs = {}
    for i, s in enumerate(sessions):
        r_s = sid()
        evs = night(r_s, n=40, seed=i)
        refs[s] = [r[1] for r in (await play_sequential(client, r_s, evs)).values()]

    async def run_night(s):
        res = await play_concurrent(client, s, plans[s], jitter=0.05, seed=hash(s) & 0xFFFF)
        return [res[q][1] for q in sorted(res)]

    got = await asyncio.gather(*(run_night(s) for s in sessions))
    for s, g in zip(sessions, got):
        assert g == refs[s], s


async def test_one_session_waiting_on_a_gap_does_not_delay_another(client):
    a, b = sid(), sid()
    await boot(client, a, gap=1500, balances={"A-1": 1000})
    await boot(client, b, gap=1500, balances={"A-1": 1000})
    blocked = asyncio.ensure_future(post(client, salary(a, 3, 5)))      # seq 2 of a never arrives
    await asyncio.sleep(0.05)
    t0 = time.monotonic()
    for q in range(2, 12):
        st, body = await post(client, salary(b, q, 1))
        assert st == 200 and body["balance_after"] == 1000 + (q - 1)
    assert time.monotonic() - t0 < 0.5
    assert not blocked.done()
    st, body = await blocked
    assert st == 200 and body["balance_after"] == 1005


async def test_sessions_do_not_share_balances_freezes_verdicts_capacity_or_rules(client):
    a, b = sid(), sid()
    fz = register("AUD4-FZ", [rule("R-F", 1, leaf("event.amount", "gte", 1000), "DECLINE", "MULE_ACTIVITY",
                                   freeze=True),
                              rule("R-CF", 2, leaf("counterparty.confirmed_fraud", "eq", True), "DECLINE",
                                   "MULE_ACTIVITY")])
    hd = register("AUD4-HD", [rule("R-H", 1, leaf("event.amount", "gte", 1000), "HOLD", "ACCOUNT_TAKEOVER")])
    await boot(client, a, version=fz, cap=1, balances={"A-1": 5000, "A-2": 100})
    await boot(client, b, version=hd, cap=1, balances={"A-1": 8000, "A-2": 700})
    ra = await post(client, transfer(a, 2, 1500, cp="X-1"))                # a: DECLINE + freeze A-1
    assert ra[1]["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    await post(client, verdict(a, 3, 2, "FRAUD"))                          # a: X-1 confirmed fraud
    rb = await post(client, transfer(b, 2, 1500, cp="X-1"))                # b: HOLD (own capacity), not frozen
    assert rb[1]["decision"] == "HOLD" and rb[1]["balance_after"] == 6500
    rb2 = await post(client, transfer(b, 3, 1500, cp="X-1"))
    assert rb2[1]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    ra2 = await post(client, transfer(a, 4, 10, cp="X-1"))
    assert ra2[1]["reason_codes"] == ["ACCOUNT_FROZEN"]
    rb3 = await post(client, transfer(b, 4, 10, cp="X-1"))
    assert rb3[1]["decision"] == "APPROVE" and rb3[1]["balance_after"] == 4990   # 8000-1500-1500-10
    # a verdict in a does not release b's hold; same seq numbers, different nights
    await post(client, verdict(a, 5, 2, "LEGIT"))
    st, probe = await post(client, transfer(b, 5, 10**9))
    assert probe["balance_after"] == 4990
    # a RULES_UPDATE in a leaves b's rules alone
    await post(client, rules_update(a, 6, "V-NONE"))
    assert (await post(client, transfer(b, 6, 1500)))[1]["matched_rules"] == ["R-H"]
    # an account that exists only in a is unknown in b
    await boot(client, sid(), balances={"A-9": 1})
    assert await post(client, transfer(b, 7, 1, acct="A-9")) == (400, {"error": "UNKNOWN_ACCOUNT"})


async def test_same_seq_in_two_sessions_is_not_a_duplicate_or_mismatch(client):
    a, b = sid(), sid()
    await boot(client, a, balances={"A-1": 1000})
    await boot(client, b, balances={"A-1": 1000})
    ra = await post(client, transfer(a, 2, 100))
    rb = await post(client, transfer(b, 2, 300))
    assert (ra[0], rb[0]) == (200, 200) and ra[1]["balance_after"] == 900 and rb[1]["balance_after"] == 700
    assert await post(client, transfer(a, 2, 100)) == ra
    assert await post(client, transfer(b, 2, 300)) == rb


async def test_late_stale_in_one_session_does_not_affect_another_with_same_seq(client):
    a, b = sid(), sid()
    await boot(client, a, gap=100)
    await boot(client, b, gap=100)
    await post(client, login(a, 3))                         # a gave up seq 2
    assert await post(client, login(a, 2)) == (409, {"error": "STALE_SEQ"})
    assert await post(client, login(b, 2)) == (200, ACK)    # b's seq 2 is fine


async def test_thirty_concurrent_money_in_and_out_on_one_account_exact_final_balance(client):
    s = sid()
    await boot(client, s, balances={"A-1": 500}, gap=1500)
    evs = []
    for q in range(2, 32):
        evs.append(salary(s, q, 40, ts=q * 10) if q % 3 == 0 else transfer(s, q, 70, ts=q * 10))
    random.Random(9).shuffle(evs)
    res = await asyncio.gather(*(post(client, e) for e in evs))
    by_seq = {e["seq"]: r[1] for e, r in zip(evs, res)}
    bal = 500
    for q in range(2, 32):
        if q % 3 == 0:
            bal += 40
            assert by_seq[q]["balance_after"] == bal
        elif bal >= 70:
            bal -= 70
            assert by_seq[q]["decision"] == "APPROVE" and by_seq[q]["balance_after"] == bal
        else:
            assert by_seq[q]["reason_codes"] == ["INSUFFICIENT_FUNDS"] and by_seq[q]["balance_after"] == bal
