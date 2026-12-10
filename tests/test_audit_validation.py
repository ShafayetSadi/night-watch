"""Audit: validation (Problem Statement 7.x, 8.4). Every case is exactly one problem."""

import json

import pytest

from audit_common import (ACK, T, base, benef, bill, boot, card, cust, end, login, mfs, mutate, post, remit, salary,
                          sid, sim_swap, start, transfer, verdict)
from conftest import CUSTOMER

pytestmark = pytest.mark.asyncio


def valid_events(s):
    """One valid event per type, seq 2 (session s booted with A-1 and A-2)."""
    return {
        "ANALYST_VERDICT": verdict(s, 2, 1, "LEGIT"),
        "BENEFICIARY_ADD": benef(s, 2, "X-5"),
        "BILL_PAY": bill(s, 2, 10),
        "CARD_TXN": card(s, 2, 10),
        "DEVICE_CHANGE": base(s, 2, "DEVICE_CHANGE", customer=cust(), old_device_id="D-1", new_device_id="D-2"),
        "LOGIN": login(s, 2),
        "MFS_CASHOUT": mfs(s, 2, 10),
        "PASSWORD_RESET": base(s, 2, "PASSWORD_RESET", customer=cust(), device_id="D-1", method="SMS_OTP"),
        "REMITTANCE_IN": remit(s, 2, 10),
        "SALARY_CREDIT": salary(s, 2, 10),
        "SIM_SWAP": sim_swap(s, 2),
        "TRANSFER": transfer(s, 2, 10, cp="A-2", rail="INTERNAL"),
        "SESSION_END": end(s, 2),
    }


# (type, path, kind) for every required listed field, nested blocks included
CUSTOMER_PATHS = [(f"customer.{k}", kind) for k, kind in (
    ("id", "str"), ("segment", "enum"), ("age_band", "enum"), ("account_age_days", "int"),
    ("last_active_days", "int"), ("avg_monthly_out", "int"), ("home_geo", "str"))]
FIELDS = {
    "ANALYST_VERDICT": [("ref_seq", "int"), ("verdict", "enum")],
    "BENEFICIARY_ADD": CUSTOMER_PATHS + [("beneficiary", "obj"), ("beneficiary.account_id", "str"),
                                         ("beneficiary.bank", "str"), ("beneficiary.name", "str")],
    "BILL_PAY": CUSTOMER_PATHS + [("account_id", "str"), ("amount", "int"), ("biller_category", "str")],
    "CARD_TXN": CUSTOMER_PATHS + [("account_id", "str"), ("amount", "int"), ("card_id", "str"),
                                  ("merchant", "obj"), ("merchant.id", "str"), ("merchant.category", "str"),
                                  ("merchant.country", "str"), ("entry_mode", "enum")],
    "DEVICE_CHANGE": CUSTOMER_PATHS + [("old_device_id", "str"), ("new_device_id", "str")],
    "LOGIN": CUSTOMER_PATHS + [("device_id", "str"), ("geo", "str"), ("success", "bool")],
    "MFS_CASHOUT": CUSTOMER_PATHS + [("account_id", "str"), ("amount", "int"), ("agent_id", "str"),
                                     ("geo", "str")],
    "PASSWORD_RESET": CUSTOMER_PATHS + [("device_id", "str"), ("method", "str")],
    "REMITTANCE_IN": CUSTOMER_PATHS + [("account_id", "str"), ("amount", "int"), ("source_country", "str")],
    "SALARY_CREDIT": CUSTOMER_PATHS + [("account_id", "str"), ("amount", "int"), ("source", "str")],
    "SIM_SWAP": CUSTOMER_PATHS,
    "TRANSFER": CUSTOMER_PATHS + [("account_id", "str"), ("amount", "int"), ("rail", "enum"), ("device_id", "str"),
                                  ("geo", "str"), ("counterparty", "obj"), ("counterparty.account_id", "str"),
                                  ("counterparty.bank", "str"), ("counterparty.name", "str"),
                                  ("counterparty.first_seen", "date")],
}
ENVELOPE = [("session_id", "str"), ("seq", "int"), ("type", "str"), ("ts", "ts"), ("received_at", "ts")]
WRONG = {
    "str": [123, True, [], {}, 1.5],
    "int": ["5", 5.5, True, [], {}],
    "bool": [1, 0, "true", "false", [], {}],
    "enum": ["", "lower", 7, True, [], {}],
    "ts": ["2026-12-10 23:20:00", 123, True, [], {}, ""],
    "obj": ["x", 5, [], True],
    "date": ["yesterday", 5, True, [], {}, "2026-13-01", "2026-02-30", "10/12/2026"],
}

CASES = [(t, p, k) for t, fl in FIELDS.items() for p, k in fl]
CASES_IDS = [f"{t}:{p}" for t, p, _ in CASES]


async def assert_err(client, ev, status, code):
    got = await post(client, ev)
    assert got == (status, {"error": code}), (got, code)


@pytest.mark.parametrize("type_,path,kind", CASES, ids=CASES_IDS)
async def test_required_field_absent_or_null_is_MISSING_FIELD(client, type_, path, kind):
    s = sid()
    await boot(client, s, balances={"A-1": 1000, "A-2": 1000})
    ev = valid_events(s)[type_]
    await assert_err(client, mutate(ev, path), 400, "MISSING_FIELD")
    if kind == "date":  # first_seen: key required, null allowed
        got = await post(client, mutate(ev, path, None))
        assert got[0] == 200, got
        return
    await assert_err(client, mutate(ev, path, None), 400, "MISSING_FIELD")
    # nothing was stored: the same seq is still free for a valid event
    assert (await post(client, ev))[0] == 200


@pytest.mark.parametrize("type_,path,kind", CASES, ids=CASES_IDS)
async def test_wrong_type_is_INVALID_FIELD(client, type_, path, kind):
    s = sid()
    await boot(client, s, balances={"A-1": 1000, "A-2": 1000})
    ev = valid_events(s)[type_]
    for bad in WRONG[kind]:
        if kind == "int" and path == "amount" and bad == 5.5:
            pass
        await assert_err(client, mutate(ev, path, bad), 400, "INVALID_FIELD")
    assert (await post(client, ev))[0] == 200


@pytest.mark.parametrize("field,kind", ENVELOPE)
async def test_envelope_missing_null_wrong(client, field, kind):
    s = sid()
    await boot(client, s)
    ev = login(s, 2)
    if field != "type":
        await assert_err(client, mutate(ev, field), 400, "MISSING_FIELD")
        await assert_err(client, mutate(ev, field, None), 400, "MISSING_FIELD")
    else:
        await assert_err(client, mutate(ev, field), 400, "MISSING_FIELD")
    wrong = {"str": [123, True, []], "int": ["2", 2.5, True, 0, -1], "ts": WRONG["ts"]}.get(kind, [])
    if field == "type":
        wrong = []  # 'type: 5' could be INVALID_FIELD or UNKNOWN_TYPE: ambiguous, not asserted here
    for bad in wrong:
        await assert_err(client, mutate(ev, field, bad), 400, "INVALID_FIELD")
    assert (await post(client, ev))[0] == 200


@pytest.mark.parametrize("bad", [
    "2026-12-10 23:20:00+06:00", "2026-12-10T23:20:00", "2026-12-10T23:20:00Z", "2026-12-10T23:20:00.5+06:00",
    "2026-13-10T23:20:00+06:00", "2026-12-32T23:20:00+06:00", "2026-12-10T24:00:00+06:00",
    "2026-12-10T23:60:00+06:00", "2026-12-10T23:20:61+06:00", "2026-02-30T23:20:00+06:00", "tomorrow",
    "2026-12-10T23:20+06:00", "26-12-10T23:20:00+06:00", "2026-12-10T23:20:00+0600", 1765383600,
])
@pytest.mark.parametrize("field", ["ts", "received_at"])
async def test_malformed_timestamps(client, field, bad):
    s = sid()
    await boot(client, s)
    ev = login(s, 2)
    ev[field] = bad
    if field == "ts":
        ev["received_at"] = T(3600)
    await assert_err(client, ev, 400, "INVALID_FIELD")


@pytest.mark.parametrize("amount", [0, -1, -100, 1.5, 100.5, "100", "1e3", True, False, None, [], {}, 1e3])
async def test_amount_variants(client, amount):
    s = sid()
    await boot(client, s)
    for make in (transfer, mfs, card, bill, salary, remit):
        ev = make(s, 2, 10)
        ev["amount"] = amount
        want = "MISSING_FIELD" if amount is None else "INVALID_FIELD"
        await assert_err(client, ev, 400, want)


async def test_big_amounts_above_32_bits_are_valid(client):
    s = sid()
    await boot(client, s, balances={"A-1": 5_000_000_000_000})
    st, b = await post(client, transfer(s, 2, 4_294_967_296 * 100))
    assert st == 200 and b["decision"] == "APPROVE" and b["balance_after"] == 5_000_000_000_000 - 429_496_729_600


@pytest.mark.parametrize("rail", ["npsb", "SWIFT", "", "NPSB ", None, 1])
async def test_unknown_rail(client, rail):
    s = sid()
    await boot(client, s)
    ev = transfer(s, 2, 10)
    ev["rail"] = rail
    await assert_err(client, ev, 400, "MISSING_FIELD" if rail is None else "INVALID_FIELD")


@pytest.mark.parametrize("val", ["pos", "online", "CHIP", 1])
async def test_entry_mode(client, val):
    s = sid()
    await boot(client, s)
    ev = card(s, 2, 10)
    ev["entry_mode"] = val
    await assert_err(client, ev, 400, "INVALID_FIELD")


@pytest.mark.parametrize("path,val", [
    ("customer.segment", "VIP"), ("customer.segment", "student"), ("customer.age_band", "60-70"),
    ("customer.age_band", "18-26"), ("customer.age_band", "60"), ("customer.age_band", 25),
    ("customer.account_age_days", -1), ("customer.last_active_days", -5), ("customer.avg_monthly_out", -1),
    ("customer.avg_monthly_out", 10.5), ("customer.avg_monthly_out", "0"), ("customer.account_age_days", True),
])
async def test_customer_block_values(client, path, val):
    s = sid()
    await boot(client, s)
    await assert_err(client, mutate(login(s, 2), path, val), 400, "INVALID_FIELD")


async def test_customer_valid_edge_values(client):
    s = sid()
    await boot(client, s)
    c = cust(avg_monthly_out=0, account_age_days=0, last_active_days=0, age_band="60+", segment="EXPAT_FAMILY")
    ev = login(s, 2)
    ev["customer"] = c
    assert (await post(client, ev))[0] == 200
    for seg in ("STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"):
        pass


@pytest.mark.parametrize("seg", ["STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"])
async def test_every_segment_valid(client, seg):
    s = sid()
    await boot(client, s)
    ev = login(s, 2)
    ev["customer"]["segment"] = seg
    assert (await post(client, ev))[0] == 200


@pytest.mark.parametrize("band", ["18-25", "26-35", "36-45", "46-59", "60+"])
async def test_every_age_band_valid(client, band):
    s = sid()
    await boot(client, s)
    ev = login(s, 2)
    ev["customer"]["age_band"] = band
    assert (await post(client, ev))[0] == 200


@pytest.mark.parametrize("verdict_val", ["fraud", "MAYBE", 1, True])
async def test_verdict_enum(client, verdict_val):
    s = sid()
    await boot(client, s)
    await assert_err(client, verdict(s, 2, 1, verdict_val), 400, "INVALID_FIELD")


@pytest.mark.parametrize("ref", [0, -3, 1.5, "1", True])
async def test_ref_seq_values(client, ref):
    s = sid()
    await boot(client, s)
    await assert_err(client, verdict(s, 2, ref, "FRAUD"), 400, "INVALID_FIELD")


async def test_ref_seq_future_or_huge_is_valid(client):
    s = sid()
    await boot(client, s)
    assert (await post(client, verdict(s, 2, 9999, "FRAUD")))[1] == ACK


@pytest.mark.parametrize("memo", [None, "", "টাকা পাঠালাম, bhai", "x" * 5000])
async def test_memo_optional(client, memo):
    s = sid()
    await boot(client, s)
    ev = transfer(s, 2, 10)
    ev["memo"] = memo
    assert (await post(client, ev))[0] == 200
    ev = mfs(s, 3, 10)
    ev["memo"] = memo
    assert (await post(client, ev))[0] == 200


async def test_memo_absent_ok_and_wrong_type_invalid(client):
    s = sid()
    await boot(client, s)
    ev = transfer(s, 2, 10)
    del ev["memo"]
    assert (await post(client, ev))[0] == 200
    for bad in (5, True, [], {}):
        await assert_err(client, mutate(mfs(s, 3, 10), "memo", bad), 400, "INVALID_FIELD")


@pytest.mark.parametrize("first_seen", ["2026-12-09", "2020-02-29", None])
async def test_first_seen_valid(client, first_seen):
    s = sid()
    await boot(client, s)
    ev = transfer(s, 2, 10, first_seen=first_seen)
    assert (await post(client, ev))[0] == 200


async def test_first_seen_datetime_string_is_not_a_date(client):
    s = sid()
    await boot(client, s)
    await assert_err(client, transfer(s, 2, 10, first_seen="2026-12-09T10:00:00+06:00"), 400, "INVALID_FIELD")


@pytest.mark.parametrize("blockname,ev_make", [
    ("customer", lambda s: login(s, 2)), ("counterparty", lambda s: transfer(s, 2, 10)),
    ("merchant", lambda s: card(s, 2, 10)), ("beneficiary", lambda s: benef(s, 2, "X-1")),
])
async def test_empty_block_is_missing_field_and_non_object_invalid(client, blockname, ev_make):
    s = sid()
    await boot(client, s)
    ev = ev_make(s)
    await assert_err(client, mutate(ev, blockname, {}), 400, "MISSING_FIELD")
    await assert_err(client, mutate(ev, blockname, None), 400, "MISSING_FIELD")
    for bad in ("x", 5, [], [{}], True):
        await assert_err(client, mutate(ev, blockname, bad), 400, "INVALID_FIELD")


async def test_unknown_type(client):
    s = sid()
    await boot(client, s)
    for t in ("transfer", "Transfer", "REFUND", "", "TRANSFER ", "SESSION"):
        await assert_err(client, mutate(login(s, 2), "type", t), 400, "UNKNOWN_TYPE")


async def test_unknown_session_for_every_type_but_session_start(client):
    s = sid()
    await boot(client, s, balances={"A-1": 1000, "A-2": 1000})
    evs = valid_events(s)
    evs["RULES_UPDATE"] = base(s, 2, "RULES_UPDATE", rules={"version": "V-NONE", "default": {}, "rules": []})
    for t, ev in evs.items():
        ev = mutate(ev, "session_id", "S-never-started")
        await assert_err(client, ev, 400, "UNKNOWN_SESSION")


async def test_invalid_session_start_does_not_create_session(client):
    s = sid()
    bad = start(s)
    bad["config"]["hold_capacity_per_hour"] = "5"
    await assert_err(client, bad, 400, "INVALID_FIELD")
    await assert_err(client, login(s, 2), 400, "UNKNOWN_SESSION")
    # and the valid SESSION_START is then accepted as a fresh one
    assert (await post(client, start(s)))[0] == 200


async def test_unknown_account_every_money_type(client):
    s = sid()
    await boot(client, s, balances={"A-1": 1000, "A-2": 1000})
    for make in (transfer, mfs, card, bill, salary, remit):
        await assert_err(client, make(s, 2, 10, acct="A-404"), 400, "UNKNOWN_ACCOUNT")
    # an account of ANOTHER session is unknown here
    other = sid()
    await boot(client, other, balances={"A-77": 100})
    await assert_err(client, transfer(s, 2, 10, acct="A-77"), 400, "UNKNOWN_ACCOUNT")
    # nothing was stored: valid events with these seqs work
    assert (await post(client, transfer(s, 2, 10)))[0] == 200


async def test_internal_counterparty_unknown_but_external_ok(client):
    s = sid()
    await boot(client, s, balances={"A-1": 1000, "A-2": 1000})
    await assert_err(client, transfer(s, 2, 10, rail="INTERNAL", cp="A-404"), 400, "UNKNOWN_ACCOUNT")
    await assert_err(client, transfer(s, 2, 10, rail="INTERNAL", cp="X-1"), 400, "UNKNOWN_ACCOUNT")
    # not INTERNAL: counterparty need not be an account of the night
    assert (await post(client, transfer(s, 2, 10, rail="NPSB", cp="A-404")))[0] == 200
    assert (await post(client, transfer(s, 3, 10, rail="INTERNAL", cp="A-2")))[0] == 200


async def test_unknown_account_does_not_change_balance_or_history(client):
    s = sid()
    await boot(client, s, balances={"A-1": 1000, "A-2": 1000})
    await assert_err(client, transfer(s, 2, 10, rail="INTERNAL", cp="A-404"), 400, "UNKNOWN_ACCOUNT")
    st, b = await post(client, transfer(s, 2, 10, cp="X-1"))
    assert b["balance_after"] == 990


async def test_extra_fields_ignored_everywhere(client):
    s = sid()
    await boot(client, s)
    ev = transfer(s, 2, 10)
    ev["risk_score"] = 99
    ev["customer"]["vip"] = True
    ev["counterparty"]["country"] = "XX"
    ev["whatever"] = {"a": [1]}
    st, b = await post(client, ev)
    assert st == 200 and b["decision"] == "APPROVE"
    ev = base(s, 3, "SESSION_END", flag=True, customer="garbage")
    assert await post(client, ev) == (200, ACK)


async def test_session_end_needs_only_envelope(client):
    s = sid()
    await boot(client, s)
    assert await post(client, end(s, 2)) == (200, ACK)


async def test_content_type_does_not_matter(client):
    s = sid()
    r = await client.post("/decide", content=json.dumps(start(s)))
    assert r.status_code == 200
    r = await client.post("/decide", content=json.dumps(login(s, 2)), headers={"content-type": "text/plain"})
    assert r.status_code == 200 and r.json() == ACK


@pytest.mark.parametrize("path,val,code", [
    ("config.night_start", "nope", "INVALID_FIELD"), ("config.night_end", 5, "INVALID_FIELD"),
    ("config.hold_capacity_per_hour", -1, "INVALID_FIELD"), ("config.hold_capacity_per_hour", 2.5, "INVALID_FIELD"),
    ("config.hold_capacity_per_hour", True, "INVALID_FIELD"), ("config.gap_timeout_ms", -5, "INVALID_FIELD"),
    ("config.gap_timeout_ms", "1500", "INVALID_FIELD"), ("config.accounts", {}, "INVALID_FIELD"),
    ("config.accounts", "A-1", "INVALID_FIELD"), ("config.accounts", [5], "INVALID_FIELD"),
    ("config.accounts", [{"account_id": "A-1", "customer_id": "C-1"}], "MISSING_FIELD"),
    ("config.accounts", [{"account_id": "A-1", "customer_id": "C-1", "balance": None}], "MISSING_FIELD"),
    ("config.accounts", [{"account_id": "A-1", "customer_id": "C-1", "balance": -5}], "INVALID_FIELD"),
    ("config.accounts", [{"account_id": "A-1", "customer_id": "C-1", "balance": 1.5}], "INVALID_FIELD"),
    ("config.accounts", [{"account_id": "A-1", "customer_id": "C-1", "balance": "9"}], "INVALID_FIELD"),
    ("config.accounts", [{"customer_id": "C-1", "balance": 5}], "MISSING_FIELD"),
    ("config.accounts", [{"account_id": 1, "customer_id": "C-1", "balance": 5}], "INVALID_FIELD"),
    ("config", "x", "INVALID_FIELD"), ("config", None, "MISSING_FIELD"), ("config", {}, "MISSING_FIELD"),
    ("config.rules", "text", "INVALID_FIELD"), ("config.rules", None, "MISSING_FIELD"),
])
async def test_session_start_validation(client, path, val, code):
    s = sid()
    ev = mutate(start(s), path, val)
    await assert_err(client, ev, 400, code)


@pytest.mark.parametrize("key", ["night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts",
                                 "rules"])
async def test_session_start_missing_config_keys(client, key):
    s = sid()
    await assert_err(client, mutate(start(s), f"config.{key}"), 400, "MISSING_FIELD")


async def test_session_start_capacity_zero_and_zero_balance_accounts_valid(client):
    s = sid()
    ev = start(s, cap=0, balances={"A-1": 0})
    assert await post(client, ev) == (200, ACK)


async def test_rules_update_validation(client):
    s = sid()
    await boot(client, s)
    ev = base(s, 2, "RULES_UPDATE", rules={"version": "V-NONE", "default": {"decision": "APPROVE", "reason": "NONE"},
                                           "rules": []})
    await assert_err(client, mutate(ev, "rules"), 400, "MISSING_FIELD")
    await assert_err(client, mutate(ev, "rules", None), 400, "MISSING_FIELD")
    await assert_err(client, mutate(ev, "rules", "text"), 400, "INVALID_FIELD")
    await assert_err(client, mutate(ev, "rules", [1]), 400, "INVALID_FIELD")
    assert await post(client, ev) == (200, ACK)


async def test_invalid_event_is_not_a_duplicate_later(client):
    """An invalid event is not stored: the same invalid event gets the same 400 again, not 409."""
    s = sid()
    await boot(client, s)
    bad = transfer(s, 2, 0)
    for _ in range(3):
        await assert_err(client, bad, 400, "INVALID_FIELD")
    # a DIFFERENT valid payload with that seq is accepted as new (no PAYLOAD_MISMATCH)
    assert (await post(client, transfer(s, 2, 5)))[0] == 200


async def test_malformed_json_variants(client):
    for body in (b"", b"   ", b"{", b"[]", b"[{}]", b"null", b"true", b"1", b'"s"', b"{'a':1}", b'{"a":}',
                 b"{} {}", b"NaN", b'{"seq": NaN}', b'{"seq": Infinity}'):
        r = await client.post("/decide", content=body, headers={"content-type": "application/json"})
        assert (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"}), body


async def test_valid_json_object_with_nothing_is_missing_field(client):
    r = await client.post("/decide", json={})
    assert (r.status_code, r.json()) == (400, {"error": "MISSING_FIELD"})


async def test_error_bodies_are_exactly_error_only(client):
    r = await client.post("/decide", json={"session_id": "S-x", "seq": 1, "type": "BOGUS", "ts": T(0),
                                           "received_at": T(0)})
    assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_TYPE"}
    assert r.headers["content-type"].startswith("application/json")


async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
