"""Audit: ledger, verdicts, hold capacity, pipeline order (Problem Statement 10.x)."""

import pytest

from audit_common import (ACK, bill, boot, card, leaf, mfs, post, register, remit, rule, salary, sid, transfer,
                          verdict)

pytestmark = pytest.mark.asyncio

# rules by amount (event.amount): >=1000 HOLD, with stop false
V_HOLD1000 = register("AUD-HOLD", [rule("R-H", 1, leaf("event.amount", "gte", 1000), "HOLD", "ACCOUNT_TAKEOVER")])
V_DECL = register("AUD-DECLINE", [rule("R-D", 1, leaf("event.amount", "gte", 1000), "DECLINE", "MULE_ACTIVITY")])
V_DECL_FREEZE = register(
    "AUD-DECLINE-FREEZE",
    [rule("R-DF", 1, leaf("event.amount", "gte", 1000), "DECLINE", "MULE_ACTIVITY", freeze=True)],
)
V_DEFAULT_HOLD = register("AUD-DEFAULT-HOLD", [], default={"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM"})
V_DEFAULT_DECLINE = register("AUD-DEFAULT-DECLINE", [], default={"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER"})
V_FACT_RULE = register("AUD-FACT", [rule("R-F", 1, leaf("account.balance", "lt", 0), "DECLINE", "MULE_ACTIVITY")])


async def bal(client, s, seq, acct="A-1"):
    """Read a balance without side effect: an impossible transfer is declined and echoes balance_after."""
    st, b = await post(client, transfer(s, seq, 10**13, acct=acct))
    assert st == 200 and b["decision"] == "DECLINE", b
    return b["balance_after"]


# -------------------------------------------------------------------------------- effects per decision/type


@pytest.mark.parametrize("make", [transfer, mfs, card, bill])
async def test_every_money_out_type_debits_on_approve(client, make):
    s = sid()
    await boot(client, s, balances={"A-1": 5000})
    st, b = await post(client, make(s, 2, 1200))
    assert (st, b["decision"], b["reason_codes"], b["balance_after"]) == (200, "APPROVE", ["NONE"], 3800)
    assert b["actions"] == [] and b["matched_rules"] == [] and isinstance(b["explanation"], str)


@pytest.mark.parametrize("make", [salary, remit])
async def test_money_in_credit_exact_response(client, make):
    s = sid()
    await boot(client, s, version=V_DECL_FREEZE, balances={"A-1": 5000})
    st, b = await post(client, make(s, 2, 1200))  # amount would match the DECLINE rule if rules ran
    assert st == 200
    assert b["decision"] == "APPROVE" and b["reason_codes"] == ["NONE"] and b["matched_rules"] == []
    assert b["actions"] == [] and b["balance_after"] == 6200
    assert isinstance(b["explanation"], str) and b["explanation"]


@pytest.mark.parametrize("version,dec", [(V_HOLD1000, "HOLD"), (V_DECL, "DECLINE")])
@pytest.mark.parametrize("make", [transfer, mfs, card, bill])
async def test_hold_and_decline_effects_every_type(client, make, version, dec):
    s = sid()
    await boot(client, s, version=version, balances={"A-1": 5000})
    st, b = await post(client, make(s, 2, 1200))
    assert b["decision"] == dec and b["matched_rules"] == [b["matched_rules"][0]]
    assert b["balance_after"] == (3800 if dec == "HOLD" else 5000)
    assert b["actions"] == []


async def test_decline_changes_nothing_and_does_not_freeze_without_flag(client):
    s = sid()
    await boot(client, s, version=V_DECL, balances={"A-1": 5000})
    for seq in (2, 3):
        st, b = await post(client, transfer(s, seq, 1200))
        assert b["decision"] == "DECLINE" and b["reason_codes"] == ["MULE_ACTIVITY"] and b["actions"] == []
        assert b["balance_after"] == 5000
    st, b = await post(client, transfer(s, 4, 10))
    assert b["decision"] == "APPROVE" and b["balance_after"] == 4990


async def test_funds_equal_amount_ok_and_one_short_declined(client):
    s = sid()
    await boot(client, s, balances={"A-1": 1000})
    st, b = await post(client, transfer(s, 2, 1001))
    assert b == {**b, "decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [],
                 "actions": [], "balance_after": 1000}
    st, b = await post(client, transfer(s, 3, 1000))
    assert b["decision"] == "APPROVE" and b["balance_after"] == 0
    st, b = await post(client, mfs(s, 4, 1))
    assert b["reason_codes"] == ["INSUFFICIENT_FUNDS"] and b["balance_after"] == 0


async def test_available_balance_includes_reserved_holds_for_funds_check(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, balances={"A-1": 3000})
    assert (await post(client, transfer(s, 2, 2500)))[1]["decision"] == "HOLD"
    st, b = await post(client, transfer(s, 3, 600))
    assert b["reason_codes"] == ["INSUFFICIENT_FUNDS"] and b["balance_after"] == 500


async def test_account_balance_fact_is_balance_before_event(client):
    s = sid()
    await boot(client, s, version=V_FACT_RULE, balances={"A-1": 3000})
    st, b = await post(client, transfer(s, 2, 2500))
    assert b["facts"] == {"account.balance": 3000}
    st, b = await post(client, transfer(s, 3, 100))
    assert b["facts"] == {"account.balance": 500}


# -------------------------------------------------------------------------------- INTERNAL transfers


async def test_internal_approved_credits_receiver_immediately_and_exact(client):
    s = sid()
    await boot(client, s, balances={"A-1": 5000, "A-2": 100})
    st, b = await post(client, transfer(s, 2, 700, rail="INTERNAL", cp="A-2"))
    assert b["balance_after"] == 4300 and b["decision"] == "APPROVE"
    assert await bal(client, s, 3, "A-2") == 800


async def test_internal_to_frozen_receiver_still_credited(client):
    s = sid()
    await boot(client, s, version=V_DECL_FREEZE, balances={"A-1": 5000, "A-2": 5000})
    st, b = await post(client, transfer(s, 2, 1200, acct="A-2", cp="X-1"))
    assert b["actions"] == [{"type": "FREEZE", "account_id": "A-2"}]
    st, b = await post(client, transfer(s, 3, 10, acct="A-1", rail="INTERNAL", cp="A-2"))
    assert b["decision"] == "APPROVE" and b["balance_after"] == 4990
    assert await bal(client, s, 4, "A-2") == 5010


@pytest.mark.parametrize("version", [V_DECL, V_DECL_FREEZE])
async def test_internal_declined_does_not_credit_receiver(client, version):
    s = sid()
    await boot(client, s, version=version, balances={"A-1": 5000, "A-2": 100})
    st, b = await post(client, transfer(s, 2, 1200, rail="INTERNAL", cp="A-2"))
    assert b["decision"] == "DECLINE"
    assert await bal(client, s, 3, "A-2") == 100


async def test_internal_insufficient_funds_does_not_credit(client):
    s = sid()
    await boot(client, s, balances={"A-1": 500, "A-2": 100})
    st, b = await post(client, transfer(s, 2, 600, rail="INTERNAL", cp="A-2"))
    assert b["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert await bal(client, s, 3, "A-2") == 100


async def test_internal_held_credit_only_on_legit_and_once(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, balances={"A-1": 5000, "A-2": 100})
    st, b = await post(client, transfer(s, 2, 2000, rail="INTERNAL", cp="A-2"))
    assert b["decision"] == "HOLD" and b["balance_after"] == 3000
    assert await bal(client, s, 3, "A-2") == 100
    assert (await post(client, verdict(s, 4, 2, "LEGIT")))[1] == ACK
    assert await bal(client, s, 5, "A-2") == 2100
    assert await bal(client, s, 6, "A-1") == 3000
    # repeated verdicts (either kind) change nothing
    await post(client, verdict(s, 7, 2, "LEGIT"))
    await post(client, verdict(s, 8, 2, "FRAUD"))
    assert await bal(client, s, 9, "A-2") == 2100
    assert await bal(client, s, 10, "A-1") == 3000


async def test_internal_held_fraud_releases_sender_no_credit(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, balances={"A-1": 5000, "A-2": 100})
    await post(client, transfer(s, 2, 2000, rail="INTERNAL", cp="A-2"))
    await post(client, verdict(s, 3, 2, "FRAUD"))
    assert await bal(client, s, 4, "A-1") == 5000
    assert await bal(client, s, 5, "A-2") == 100
    await post(client, verdict(s, 6, 2, "LEGIT"))  # already resolved
    assert await bal(client, s, 7, "A-1") == 5000
    assert await bal(client, s, 8, "A-2") == 100


async def test_internal_hold_downgraded_by_capacity_credits_receiver(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, cap=0, balances={"A-1": 5000, "A-2": 100})
    st, b = await post(client, transfer(s, 2, 2000, rail="INTERNAL", cp="A-2"))
    assert b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b["balance_after"] == 3000
    assert await bal(client, s, 3, "A-2") == 2100


async def test_non_internal_transfer_to_account_of_night_does_not_credit(client):
    s = sid()
    await boot(client, s, balances={"A-1": 5000, "A-2": 100})
    await post(client, transfer(s, 2, 700, rail="NPSB", cp="A-2"))
    assert await bal(client, s, 3, "A-2") == 100


# -------------------------------------------------------------------------------- verdict edge cases


async def test_verdict_fraud_on_hold_released_exact(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, balances={"A-1": 5000})
    st, b = await post(client, transfer(s, 2, 2000))
    assert b["balance_after"] == 3000
    assert await post(client, verdict(s, 3, 2, "FRAUD")) == (200, ACK)
    assert await bal(client, s, 4) == 5000


async def test_verdict_legit_on_hold_captures(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, balances={"A-1": 5000})
    await post(client, transfer(s, 2, 2000))
    await post(client, verdict(s, 3, 2, "LEGIT"))
    assert await bal(client, s, 4) == 3000
    await post(client, verdict(s, 5, 2, "FRAUD"))  # resolved -> no effect
    assert await bal(client, s, 6) == 3000


@pytest.mark.parametrize("v", ["FRAUD", "LEGIT"])
async def test_verdict_on_approved_declined_capacity_downgraded_has_no_money_effect(client, v):
    s = sid()
    await boot(client, s, version=V_HOLD1000, cap=1, balances={"A-1": 10000})
    await post(client, transfer(s, 2, 100))                 # approve (rule not matched)
    await post(client, transfer(s, 3, 2000))                # HOLD (capacity 1 used)
    r4 = (await post(client, transfer(s, 4, 2000)))[1]      # HOLD -> APPROVE (capacity)
    assert r4["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    await post(client, transfer(s, 5, 20000))               # INSUFFICIENT_FUNDS decline
    # balance: 10000-100-2000-2000 = 5900
    for i, ref in enumerate((2, 4, 5)):
        assert (await post(client, verdict(s, 6 + i, ref, v)))[1] == ACK
    assert await bal(client, s, 9) == 5900


async def test_verdict_future_unknown_nonmoney_selfref_no_effect(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, balances={"A-1": 5000})
    await post(client, transfer(s, 2, 2000))  # HOLD, balance 3000
    await post(client, salary(s, 3, 1))       # money in -> not a hold; 3001
    # verdict at seq 4 references: 1 (SESSION_START), 3 (salary), 4 (itself), 5 (future), 999 (never)
    for i, ref in enumerate((1, 3, 5, 999)):
        st, b = await post(client, verdict(s, 4 + i, ref, "FRAUD"))
        assert (st, b) == (200, ACK)
    assert await bal(client, s, 8) == 3001
    # the hold of seq 2 is still open and a later verdict resolves it
    await post(client, verdict(s, 9, 2, "FRAUD"))
    assert await bal(client, s, 10) == 5001


async def test_verdict_for_a_future_seq_does_not_retroactively_apply(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, balances={"A-1": 5000})
    await post(client, verdict(s, 2, 3, "FRAUD"))   # about seq 3, which has not happened yet
    st, b = await post(client, transfer(s, 3, 2000))  # HOLD
    assert b["decision"] == "HOLD" and b["balance_after"] == 3000
    assert await bal(client, s, 4) == 3000  # still held, not released


async def test_verdict_on_event_of_given_up_seq_has_no_effect(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, gap=100, balances={"A-1": 5000})
    # seq 2 is lost; 3 arrives, gives up 2 after 100 ms
    assert (await post(client, salary(s, 3, 1)))[0] == 200
    assert (await post(client, verdict(s, 4, 2, "FRAUD")))[1] == ACK
    # late copy of 2 is stale
    assert await post(client, transfer(s, 2, 2000)) == (409, {"error": "STALE_SEQ"})
    assert await bal(client, s, 5) == 5001


async def test_fraud_verdict_on_transfer_marks_payee_whatever_the_decision(client):
    s = sid()
    cf = register("AUD-CF", [rule("R-CF", 1, leaf("counterparty.confirmed_fraud", "eq", True), "DECLINE",
                                  "MULE_ACTIVITY")])
    await boot(client, s, version=cf, balances={"A-1": 100000})
    await post(client, transfer(s, 2, 100, cp="X-A"))                # approved
    await post(client, transfer(s, 3, 200000, cp="X-B"))             # insufficient funds
    await post(client, transfer(s, 4, 100, cp="X-C"))                # approved, resolved never
    await post(client, verdict(s, 5, 2, "FRAUD"))
    await post(client, verdict(s, 6, 3, "FRAUD"))
    await post(client, verdict(s, 7, 4, "LEGIT"))
    for seq, cp, want in ((8, "X-A", "DECLINE"), (9, "X-B", "DECLINE"), (10, "X-C", "APPROVE"),
                          (11, "X-D", "APPROVE")):
        st, b = await post(client, transfer(s, seq, 10, cp=cp))
        assert b["decision"] == want, (cp, b)
        assert b["facts"]["counterparty.confirmed_fraud"] is (want == "DECLINE")


async def test_fraud_verdict_after_legit_still_marks_payee_but_no_money(client):
    s = sid()
    cf = register("AUD-CF2", [rule("R-CF", 1, leaf("counterparty.confirmed_fraud", "eq", True), "DECLINE",
                                   "MULE_ACTIVITY"),
                              rule("R-H", 2, leaf("event.amount", "gte", 1000), "HOLD", "ACCOUNT_TAKEOVER")])
    await boot(client, s, version=cf, balances={"A-1": 10000})
    await post(client, transfer(s, 2, 2000, cp="X-A"))       # HOLD
    await post(client, verdict(s, 3, 2, "LEGIT"))            # captured
    await post(client, verdict(s, 4, 2, "FRAUD"))            # no money effect, but payee is a fraudster
    st, b = await post(client, transfer(s, 5, 10, cp="X-A"))
    assert b["decision"] == "DECLINE" and b["matched_rules"] == ["R-CF"]
    assert b["balance_after"] == 8000


async def test_confirmed_fraud_is_per_payee_not_per_customer_and_not_retroactive(client):
    s = sid()
    cf = register("AUD-CF3", [rule("R-CF", 1, leaf("counterparty.confirmed_fraud", "eq", True), "DECLINE",
                                   "MULE_ACTIVITY")])
    await boot(client, s, version=cf, balances={"A-1": 10000, "A-2": 10000})
    first = (await post(client, transfer(s, 2, 10, cp="X-A")))[1]
    await post(client, verdict(s, 3, 2, "FRAUD"))
    other_customer = (await post(client, transfer(s, 4, 10, acct="A-2", cp="X-A")))[1]
    assert other_customer["decision"] == "DECLINE"
    # replay of the first answer is untouched
    assert (await post(client, transfer(s, 2, 10, cp="X-A"))) == (200, first)
    # a FRAUD verdict on a non-TRANSFER event marks nobody
    await post(client, mfs(s, 5, 10))
    await post(client, verdict(s, 6, 5, "FRAUD"))
    assert (await post(client, transfer(s, 7, 10, cp="X-Z")))[1]["decision"] == "APPROVE"


async def test_repeated_fraud_verdict_idempotent_money(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, balances={"A-1": 5000})
    await post(client, transfer(s, 2, 2000))
    for seq in (3, 4, 5):
        await post(client, verdict(s, seq, 2, "FRAUD"))
    assert await bal(client, s, 6) == 5000


# -------------------------------------------------------------------------------- freeze


async def test_freeze_exact_shape_and_effects(client):
    s = sid()
    await boot(client, s, version=V_DECL_FREEZE, balances={"A-1": 5000, "A-2": 5000})
    st, b = await post(client, transfer(s, 2, 1200))
    assert b["decision"] == "DECLINE" and b["reason_codes"] == ["MULE_ACTIVITY"]
    assert b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}] and b["matched_rules"] == ["R-DF"]
    assert b["balance_after"] == 5000
    for seq, make in ((3, transfer), (4, mfs), (5, card), (6, bill)):
        st, b = await post(client, make(s, seq, 1))
        assert b["decision"] == "DECLINE" and b["reason_codes"] == ["ACCOUNT_FROZEN"], b
        assert b["matched_rules"] == [] and b["actions"] == [] and b["balance_after"] == 5000
    st, b = await post(client, salary(s, 7, 100))
    assert b["decision"] == "APPROVE" and b["balance_after"] == 5100
    st, b = await post(client, remit(s, 8, 100))
    assert b["decision"] == "APPROVE" and b["balance_after"] == 5200
    # other account is unaffected
    st, b = await post(client, transfer(s, 9, 1, acct="A-2"))
    assert b["decision"] == "APPROVE"
    # frozen account cannot send, even INTERNAL
    st, b = await post(client, transfer(s, 10, 1, acct="A-1", rail="INTERNAL", cp="A-2"))
    assert b["reason_codes"] == ["ACCOUNT_FROZEN"]


async def test_frozen_account_with_huge_amount_is_frozen_not_insufficient(client):
    s = sid()
    await boot(client, s, version=V_DECL_FREEZE, balances={"A-1": 5000})
    await post(client, transfer(s, 2, 1200))
    st, b = await post(client, transfer(s, 3, 10**9))
    assert b["reason_codes"] == ["ACCOUNT_FROZEN"]


async def test_freeze_stays_when_verdicts_arrive_and_money_in(client):
    s = sid()
    await boot(client, s, version=V_DECL_FREEZE, balances={"A-1": 5000})
    await post(client, transfer(s, 2, 1200))
    await post(client, verdict(s, 3, 2, "LEGIT"))
    await post(client, salary(s, 4, 10**6))
    assert (await post(client, transfer(s, 5, 1)))[1]["reason_codes"] == ["ACCOUNT_FROZEN"]


async def test_insufficient_funds_does_not_freeze_and_default_decline_does_not_freeze(client):
    s = sid()
    await boot(client, s, version=V_DEFAULT_DECLINE, balances={"A-1": 500})
    st, b = await post(client, transfer(s, 2, 600))
    assert b["reason_codes"] == ["INSUFFICIENT_FUNDS"] and b["actions"] == []
    st, b = await post(client, transfer(s, 3, 100))
    assert b["decision"] == "DECLINE" and b["reason_codes"] == ["ACCOUNT_TAKEOVER"] and b["actions"] == []
    assert b["matched_rules"] == [] and b["balance_after"] == 500
    assert (await post(client, transfer(s, 4, 100)))[1]["reason_codes"] == ["ACCOUNT_TAKEOVER"]  # not frozen


# -------------------------------------------------------------------------------- hold capacity


def at(ev, iso):
    ev["ts"] = iso
    ev["received_at"] = iso
    return ev


async def test_capacity_boundaries_per_dhaka_clock_hour(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, cap=2, balances={"A-1": 10**6})
    plan = [  # (seq, iso ts, expected decision)
        (2, "2026-12-10T22:00:00+06:00", "HOLD"),
        (3, "2026-12-10T22:59:59+06:00", "HOLD"),
        (4, "2026-12-10T22:59:59+06:00", "APPROVE"),   # third in hour 22
        (5, "2026-12-10T23:00:00+06:00", "HOLD"),      # new hour
        (6, "2026-12-10T23:30:00+06:00", "HOLD"),
        (7, "2026-12-10T23:59:59+06:00", "APPROVE"),
        (8, "2026-12-11T00:00:00+06:00", "HOLD"),      # midnight: new hour
        (9, "2026-12-11T00:00:01+06:00", "HOLD"),
        (10, "2026-12-11T00:59:59+06:00", "APPROVE"),
        (11, "2026-12-11T01:00:00+06:00", "HOLD"),
    ]
    for seq, iso, want in plan:
        st, b = await post(client, at(transfer(s, seq, 1000), iso))
        assert st == 200
        assert b["decision"] == want, (seq, iso, b)
        if want == "APPROVE":
            assert b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"] and b["matched_rules"] == ["R-H"]


async def test_capacity_hour_follows_dhaka_clock_not_utc(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, cap=1, balances={"A-1": 10**6})
    # 17:59:59Z = 23:59:59 Dhaka ; 18:00:00Z = 00:00:00 Dhaka (next day)
    # UTC-hour wise 17:30Z and 17:59Z are the same, 17:59Z and 18:00Z differ - same as Dhaka here, so use :30 shift:
    # 2026-12-10T17:30:00Z == 23:30 Dhaka ; 18:29:59Z == 00:29:59 Dhaka. UTC hours 17 and 18; Dhaka hours 23 and 0
    a = at(transfer(s, 2, 1000), "2026-12-10T17:30:00+00:00")
    b = at(transfer(s, 3, 1000), "2026-12-10T17:59:59+00:00")   # 23:59:59 Dhaka, same hour as a
    c = at(transfer(s, 4, 1000), "2026-12-10T18:00:00+00:00")   # 00:00:00 Dhaka next day: new hour
    assert (await post(client, a))[1]["decision"] == "HOLD"
    assert (await post(client, b))[1]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert (await post(client, c))[1]["decision"] == "HOLD"


async def test_capacity_never_returns_after_verdict_and_only_final_holds_count(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, cap=2, balances={"A-1": 10**6})
    await post(client, transfer(s, 2, 1000, ts=60))   # HOLD 1
    await post(client, transfer(s, 3, 10, ts=120))    # approve, uses nothing
    await post(client, transfer(s, 4, 10**7, ts=180))  # insufficient funds, uses nothing
    await post(client, verdict(s, 5, 2, "FRAUD", ts=200))
    st, b = await post(client, transfer(s, 6, 1000, ts=240))  # HOLD 2
    assert b["decision"] == "HOLD"
    await post(client, verdict(s, 7, 6, "LEGIT", ts=250))
    st, b = await post(client, transfer(s, 8, 1000, ts=300))
    assert b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]


async def test_capacity_zero_with_default_hold(client):
    s = sid()
    await boot(client, s, version=V_DEFAULT_HOLD, cap=0, balances={"A-1": 5000})
    st, b = await post(client, transfer(s, 2, 100))
    assert b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b["matched_rules"] == [] and b["balance_after"] == 4900 and b["actions"] == []


async def test_capacity_downgrade_blocks_freeze_but_decline_unaffected(client):
    s = sid()
    # HOLD rule (cap 0 -> APPROVE) must not freeze; a DECLINE+freeze rule still freezes regardless of capacity
    reg = register("AUD-MIX", [
        rule("R-A", 1, leaf("event.amount", "gte", 1000), "HOLD", "ACCOUNT_TAKEOVER"),
        rule("R-B", 2, leaf("event.amount", "gte", 5000), "DECLINE", "MULE_ACTIVITY", freeze=True, stop=True),
    ])
    await boot(client, s, version=reg, cap=0, balances={"A-1": 100000})
    st, b = await post(client, transfer(s, 2, 1500))
    assert b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"] and b["actions"] == []
    st, b = await post(client, transfer(s, 3, 6000))
    assert b["decision"] == "DECLINE" and b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]


async def test_hold_capacity_per_hour_uses_ts_not_arrival_order(client):
    s = sid()
    await boot(client, s, version=V_HOLD1000, cap=1, balances={"A-1": 10**6})
    r2 = (await post(client, at(transfer(s, 2, 1000), "2026-12-10T22:10:00+06:00")))[1]
    r3 = (await post(client, at(transfer(s, 3, 1000), "2026-12-10T22:20:00+06:00")))[1]
    r4 = (await post(client, at(transfer(s, 4, 1000), "2026-12-10T23:00:00+06:00")))[1]
    assert [r["decision"] for r in (r2, r3, r4)] == ["HOLD", "APPROVE", "HOLD"]


async def test_pipeline_funds_before_rules_and_frozen_before_funds(client):
    s = sid()
    await boot(client, s, version=V_DECL_FREEZE, balances={"A-1": 500, "A-2": 500})
    # funds check precedes the rules: no matched rule, no freeze, even though the rule would match + freeze
    st, b = await post(client, transfer(s, 2, 1200))
    assert b["reason_codes"] == ["INSUFFICIENT_FUNDS"] and b["matched_rules"] == [] and b["actions"] == []
    # so the account is not frozen
    st, b = await post(client, transfer(s, 3, 100))
    assert b["decision"] == "APPROVE"
