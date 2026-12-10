"""Audit: idempotency (6, 8.4) and out-of-order handling (6, 6.2)."""

import asyncio
import copy
import time

import pytest

from audit_common import (ACK, T, base, bill, boot, end, gather_posts, leaf, login, mfs, mutate, post, register,
                          rule, salary, sid, sim_swap, start, timed, transfer, verdict)
from conftest import rules_update

pytestmark = pytest.mark.asyncio

V_HOLD = register("AUD2-HOLD", [rule("R-H", 1, leaf("event.amount", "gte", 1000), "HOLD", "ACCOUNT_TAKEOVER")])
V_DECL = register("AUD2-DECL", [rule("R-D", 1, leaf("event.amount", "gte", 1000), "DECLINE", "MULE_ACTIVITY",
                                     freeze=True)])
V_NONE = "V-NONE"


# ---------------------------------------------------------------------------------------------- idempotency


async def test_duplicate_money_event_replays_exact_first_response_after_rules_update(client):
    s = sid()
    await boot(client, s, version=V_HOLD, balances={"A-1": 10000})
    first = await post(client, transfer(s, 2, 2000))
    assert first[1]["decision"] == "HOLD"
    assert (await post(client, rules_update(s, 3, V_DECL)))[1] == ACK
    again = await post(client, transfer(s, 2, 2000))
    assert again == first
    # and a new event under the new rules behaves per the new rules
    assert (await post(client, transfer(s, 4, 2000)))[1]["decision"] == "DECLINE"
    # replay again after more changes in the account state (balance_after must still be the first one)
    await post(client, salary(s, 5, 777))
    assert await post(client, transfer(s, 2, 2000)) == first


async def test_duplicate_does_not_apply_money_twice_and_not_in_history(client):
    s = sid()
    cnt = register("AUD2-CNT", [rule("R-C", 1, leaf("f.out_count_10m", "gte", 2), "DECLINE", "MULE_ACTIVITY")])
    await boot(client, s, version=cnt, balances={"A-1": 10000})
    r2 = await post(client, transfer(s, 2, 100, ts=60))
    for _ in range(4):
        assert await post(client, transfer(s, 2, 100, ts=60)) == r2
    st, b = await post(client, transfer(s, 3, 100, ts=120))
    assert b["balance_after"] == 9800 and b["facts"] == {"f.out_count_10m": 1} and b["decision"] == "APPROVE"


async def test_duplicate_with_different_received_at_is_still_a_duplicate(client):
    s = sid()
    await boot(client, s, balances={"A-1": 10000})
    ev = transfer(s, 2, 100)
    first = await post(client, ev)
    ev2 = copy.deepcopy(ev)
    ev2["received_at"] = T(9999)
    assert await post(client, ev2) == first
    assert await post(client, mutate(ev, "amount", 101)) == (409, {"error": "PAYLOAD_MISMATCH"})


@pytest.mark.parametrize("make,change", [
    (lambda s: transfer(s, 2, 100), ("amount", 101)),
    (lambda s: transfer(s, 2, 100), ("counterparty.account_id", "X-OTHER")),
    (lambda s: transfer(s, 2, 100), ("memo", "different")),
    (lambda s: transfer(s, 2, 100), ("customer.home_geo", "Dhaka")),
    (lambda s: transfer(s, 2, 100), ("ts", T(61))),
    (lambda s: login(s, 2), ("success", True)),
    (lambda s: login(s, 2), ("device_id", "D-9")),
    (lambda s: sim_swap(s, 2), ("customer.id", "C-2")),
    (lambda s: verdict(s, 2, 1, "FRAUD"), ("verdict", "LEGIT")),
    (lambda s: verdict(s, 2, 1, "FRAUD"), ("ref_seq", 5)),
    (lambda s: end(s, 2), ("ts", T(100))),
])
async def test_payload_mismatch_409_for_every_kind_and_no_state_change(client, make, change):
    s = sid()
    await boot(client, s, balances={"A-1": 10000})
    ev = make(s)
    first = await post(client, ev)
    assert first[0] == 200
    got = await post(client, mutate(ev, *change))
    assert got == (409, {"error": "PAYLOAD_MISMATCH"}), got
    assert await post(client, ev) == first


async def test_duplicate_of_session_start(client):
    s = sid()
    ev = start(s, version=V_HOLD)
    assert await post(client, ev) == (200, ACK)
    assert (await post(client, transfer(s, 2, 2000)))[0] == 200
    assert await post(client, ev) == (200, ACK)
    ev2 = copy.deepcopy(ev)
    ev2["received_at"] = T(50)
    assert await post(client, ev2) == (200, ACK)
    changed = copy.deepcopy(ev)
    changed["config"]["hold_capacity_per_hour"] = 99
    assert await post(client, changed) == (409, {"error": "PAYLOAD_MISMATCH"})
    # balances of the night were not reset by the duplicates
    st, b = await post(client, transfer(s, 3, 1))
    assert st == 200 and b["balance_after"] == 100000 - 2000 - 1


async def test_duplicate_session_start_does_not_reset_state(client):
    s = sid()
    ev = start(s, balances={"A-1": 1000})
    await post(client, ev)
    await post(client, transfer(s, 2, 400))
    await post(client, ev)
    await post(client, ev)
    st, b = await post(client, transfer(s, 3, 100))
    assert b["balance_after"] == 500


async def test_duplicate_rules_update_does_not_reinstate_old_rules(client):
    s = sid()
    await boot(client, s, version=V_NONE, balances={"A-1": 10**6})
    await post(client, rules_update(s, 2, V_DECL))
    await post(client, rules_update(s, 3, V_NONE))
    for _ in range(2):
        assert await post(client, rules_update(s, 2, V_DECL)) == (200, ACK)
    st, b = await post(client, transfer(s, 4, 5000))
    assert b["decision"] == "APPROVE" and b["matched_rules"] == []


async def test_duplicate_of_invalid_event_is_invalid_again_and_never_409(client):
    s = sid()
    await boot(client, s)
    for bad, code in ((transfer(s, 2, -5), "INVALID_FIELD"), (mutate(transfer(s, 2, 5), "rail"), "MISSING_FIELD"),
                      (transfer(s, 2, 5, acct="A-404"), "UNKNOWN_ACCOUNT")):
        for _ in range(2):
            assert await post(client, bad) == (400, {"error": code})
    # the seq is still free, and exact duplicates of the valid one replay
    ok = transfer(s, 2, 5)
    first = await post(client, ok)
    assert first[0] == 200
    assert await post(client, ok) == first
    assert await post(client, transfer(s, 2, -5)) == (400, {"error": "INVALID_FIELD"})


async def test_duplicate_of_stale_or_error_responses_are_not_stored(client):
    s = sid()
    await boot(client, s, gap=50)
    assert (await post(client, login(s, 3)))[0] == 200            # gives up seq 2
    late = login(s, 2)
    assert await post(client, late) == (409, {"error": "STALE_SEQ"})
    assert await post(client, late) == (409, {"error": "STALE_SEQ"})
    # a processed event is still a duplicate, never stale, after the cursor moved on
    assert await post(client, login(s, 3)) == (200, ACK)
    assert await post(client, mutate(login(s, 3), "success", True)) == (409, {"error": "PAYLOAD_MISMATCH"})


async def test_simultaneous_duplicates_get_the_same_answer_and_apply_once(client):
    s = sid()
    await boot(client, s, version=V_HOLD, balances={"A-1": 10000})
    ev = transfer(s, 2, 2000)
    res = await asyncio.gather(*(post(client, ev) for _ in range(30)))
    assert all(r == res[0] for r in res), res
    assert res[0][1]["balance_after"] == 8000
    st, b = await post(client, transfer(s, 3, 1))
    assert b["balance_after"] == 7999


async def test_duplicate_of_buffered_event_waits_then_replays(client):
    s = sid()
    await boot(client, s, balances={"A-1": 10000}, gap=700)
    ev3 = salary(s, 3, 500)
    t0 = time.monotonic()
    r_a, r_b = await asyncio.gather(post(client, ev3), post(client, copy.deepcopy(ev3)))
    assert r_a == r_b and r_a[1]["balance_after"] == 10500
    assert time.monotonic() - t0 >= 0.6


async def test_duplicate_money_replay_for_each_outcome(client):
    s = sid()
    reg = register("AUD2-ALL", [rule("R-H", 1, leaf("event.amount", "eq", 1500), "HOLD", "ACCOUNT_TAKEOVER"),
                                rule("R-D", 2, leaf("event.amount", "eq", 1700), "DECLINE", "MULE_ACTIVITY",
                                     freeze=True)])
    await boot(client, s, version=reg, cap=1, balances={"A-1": 10000})
    evs = [transfer(s, 2, 1500), transfer(s, 3, 1500), transfer(s, 4, 20000), salary(s, 5, 10),
           transfer(s, 6, 1700), transfer(s, 7, 100), bill(s, 8, 1)]
    first = [await post(client, e) for e in evs]
    assert [f[1]["decision"] for f in first] == ["HOLD", "APPROVE", "DECLINE", "APPROVE", "DECLINE", "DECLINE",
                                                 "DECLINE"]
    assert first[1][1]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert first[6][1]["reason_codes"] == ["ACCOUNT_FROZEN"]
    for e, f in zip(evs, first):
        assert await post(client, e) == f


# ---------------------------------------------------------------------------------------------- ordering


async def test_wave_two_events_reversed(client):
    s = sid()
    await boot(client, s, balances={"A-1": 1000}, gap=1500)
    e3, e4 = salary(s, 2, 500), transfer(s, 3, 1200)
    t0 = time.monotonic()
    r4, r3 = await asyncio.gather(post(client, e4), _later(0.05, post(client, e3)))
    assert time.monotonic() - t0 < 1.0
    # processed in seq order: the salary (2) is credited before the transfer (3) is funds-checked
    assert r3[1]["balance_after"] == 1500
    assert r4[1]["decision"] == "APPROVE" and r4[1]["balance_after"] == 300


async def _later(delay, coro):
    await asyncio.sleep(delay)
    return await coro


async def test_wave_reordered_ledger_is_applied_in_seq_order(client):
    s = sid()
    await boot(client, s, version=V_DECL, balances={"A-1": 500})
    evs = [login(s, 2), salary(s, 3, 1000), transfer(s, 4, 1200, ts=240), login(s, 5), transfer(s, 6, 5)]
    # wave arrives in reverse order, staggered by <= 100 ms
    results = await asyncio.gather(*(_later(0.02 * i, post(client, e)) for i, e in enumerate(reversed(evs))))
    by_seq = {e["seq"]: r for e, r in zip(reversed(evs), results)}
    assert all(r[0] == 200 for r in by_seq.values())
    assert by_seq[3][1]["balance_after"] == 1500
    assert by_seq[4][1]["decision"] == "DECLINE" and by_seq[4][1]["actions"][0]["type"] == "FREEZE"
    assert by_seq[6][1]["reason_codes"] == ["ACCOUNT_FROZEN"]


async def test_gap_given_up_after_gap_timeout_not_before(client):
    s = sid()
    await boot(client, s, gap=1500, balances={"A-1": 1000})
    st, b, dt = await timed(client, salary(s, 3, 10))   # seq 2 never arrives
    assert st == 200 and b["balance_after"] == 1010
    assert 1.4 <= dt <= 2.3, dt


@pytest.mark.parametrize("gap_ms", [300, 800])
async def test_gap_uses_config_gap_timeout_ms(client, gap_ms):
    s = sid()
    await boot(client, s, gap=gap_ms, balances={"A-1": 1000})
    st, b, dt = await timed(client, salary(s, 3, 10))
    assert st == 200
    assert gap_ms / 1000 - 0.05 <= dt <= gap_ms / 1000 + 0.6, dt


async def test_late_copy_of_given_up_seq_is_stale_even_when_identical_or_different(client):
    s = sid()
    await boot(client, s, gap=200, balances={"A-1": 1000})
    await post(client, salary(s, 3, 10))
    e = salary(s, 2, 500)
    assert await post(client, e) == (409, {"error": "STALE_SEQ"})
    assert await post(client, mutate(e, "amount", 7)) == (409, {"error": "STALE_SEQ"})
    # and it had no effect on the ledger
    st, b = await post(client, salary(s, 4, 1))
    assert b["balance_after"] == 1011


async def test_missing_event_arriving_inside_the_gap_is_processed_normally(client):
    s = sid()
    await boot(client, s, gap=1500, balances={"A-1": 1000})
    t0 = time.monotonic()
    r3, r2 = await asyncio.gather(post(client, salary(s, 3, 10)), _later(0.5, post(client, salary(s, 2, 100))))
    dt = time.monotonic() - t0
    assert r2[0] == 200 and r3[0] == 200
    assert r2[1]["balance_after"] == 1100 and r3[1]["balance_after"] == 1110
    assert dt < 1.2


async def test_two_missing_slots_expire_together(client):
    s = sid()
    await boot(client, s, gap=600, balances={"A-1": 1000})
    t0 = time.monotonic()
    st, b = await post(client, salary(s, 4, 10))   # 2 and 3 missing
    dt = time.monotonic() - t0
    assert st == 200 and 0.5 <= dt <= 1.0, dt
    assert await post(client, salary(s, 2, 1)) == (409, {"error": "STALE_SEQ"})
    assert await post(client, salary(s, 3, 1)) == (409, {"error": "STALE_SEQ"})


async def test_buffered_events_behind_a_gap_all_answered_in_order_after_giveup(client):
    s = sid()
    await boot(client, s, gap=400, balances={"A-1": 1000})
    evs = [transfer(s, 3, 100, ts=180), salary(s, 4, 50, ts=240), transfer(s, 5, 25, ts=300)]
    res = await asyncio.gather(*(_later(0.02 * i, post(client, e)) for i, e in enumerate(evs)))
    assert [r[1]["balance_after"] for r in res] == [900, 950, 925]


async def test_invalid_event_does_not_take_its_turn_and_next_event_keeps_waiting(client):
    s = sid()
    await boot(client, s, gap=1500, balances={"A-1": 1000})

    async def scenario():
        r4 = asyncio.ensure_future(post(client, salary(s, 4, 10)))
        await asyncio.sleep(0.1)
        bad = await post(client, mutate(salary(s, 3, 5), "amount", 0))
        assert bad == (400, {"error": "INVALID_FIELD"})
        await asyncio.sleep(0.2)
        assert not r4.done(), "seq 4 must still wait for seq 3 (an invalid event does not take the turn)"
        # seq 2 and seq 3 valid now arrive
        r2 = await post(client, salary(s, 2, 1))
        r3 = await post(client, salary(s, 3, 5))
        return r2, r3, await r4

    r2, r3, r4 = await scenario()
    assert (r2[1]["balance_after"], r3[1]["balance_after"], r4[1]["balance_after"]) == (1001, 1006, 1016)


async def test_invalid_event_never_resent_is_a_gap_that_expires(client):
    s = sid()
    await boot(client, s, gap=300, balances={"A-1": 1000})
    assert (await post(client, mutate(salary(s, 2, 5), "amount", -1)))[0] == 400
    st, b, dt = await timed(client, salary(s, 3, 10))
    assert st == 200 and 0.25 <= dt <= 1.0
    assert await post(client, salary(s, 2, 5)) == (409, {"error": "STALE_SEQ"})


async def test_missing_seq_state_effects_are_absent_from_features(client):
    s = sid()
    cnt = register("AUD2-CNT2", [rule("R-C", 1, leaf("f.out_count_30m", "gte", 99), "DECLINE", "MULE_ACTIVITY")])
    await boot(client, s, version=cnt, gap=200, balances={"A-1": 10**6})
    await post(client, transfer(s, 2, 10, ts=60))
    await post(client, transfer(s, 4, 10, ts=240))      # seq 3 lost
    assert await post(client, transfer(s, 3, 10, ts=180)) == (409, {"error": "STALE_SEQ"})
    st, b = await post(client, transfer(s, 5, 10, ts=300))
    assert b["facts"] == {"f.out_count_30m": 2}


async def test_session_end_waits_for_missing_and_acks(client):
    s = sid()
    await boot(client, s, gap=300)
    await post(client, login(s, 2))
    st, b, dt = await timed(client, end(s, 4))   # 3 lost
    assert (st, b) == (200, ACK) and 0.25 <= dt <= 1.0
    assert await post(client, end(s, 4)) == (200, ACK)


async def test_many_slots_lost_still_answers_within_8_seconds(client):
    s = sid()
    await boot(client, s, gap=1500, balances={"A-1": 10**6})
    evs = [salary(s, q, 1) for q in (5, 9, 11, 14, 20)]
    t0 = time.monotonic()
    res = await asyncio.gather(*(_later(0.05 * i, post(client, e)) for i, e in enumerate(evs)))
    assert all(r[0] == 200 for r in res)
    assert [r[1]["balance_after"] for r in res] == [10**6 + i for i in range(1, 6)]
    assert time.monotonic() - t0 < 4.0
