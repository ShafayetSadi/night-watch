import copy

import pytest

from conftest import base, boot, login, post, salary, sid, start, transfer, verdict, rules_update, T, CUSTOMER

pytestmark = pytest.mark.asyncio


async def raw(client, content: bytes):
    r = await client.post("/decide", content=content, headers={"content-type": "application/json"})
    return r.status_code, r.json()


@pytest.mark.parametrize("body", [b"", b"{", b"[1,2]", b"null", b'"x"', b"42", b"{'a':1}", b"\xff\xfe"])
async def test_malformed_json(client, body):
    assert await raw(client, body) == (400, {"error": "MALFORMED_JSON"})


async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def mutate(event, path, value="__DEL__"):
    e = copy.deepcopy(event)
    cur = e
    keys = path.split(".")
    for k in keys[:-1]:
        cur = cur[k]
    if value == "__DEL__":
        del cur[keys[-1]]
    else:
        cur[keys[-1]] = value
    return e


async def check(client, event, expected):
    got = await post(client, event)
    assert got == (400, {"error": expected}), (got, expected)


ENVELOPE_CASES = [
    ("session_id", "__DEL__", "MISSING_FIELD"),
    ("session_id", None, "MISSING_FIELD"),
    ("session_id", 5, "INVALID_FIELD"),
    ("seq", "__DEL__", "MISSING_FIELD"),
    ("seq", None, "MISSING_FIELD"),
    ("seq", "3", "INVALID_FIELD"),
    ("seq", 3.0, "INVALID_FIELD"),
    ("seq", True, "INVALID_FIELD"),
    ("seq", 0, "INVALID_FIELD"),
    ("seq", -2, "INVALID_FIELD"),
    ("type", "__DEL__", "MISSING_FIELD"),
    ("type", None, "MISSING_FIELD"),
    ("type", 7, "INVALID_FIELD"),
    ("type", "WIRE", "UNKNOWN_TYPE"),
    ("type", "transfer", "UNKNOWN_TYPE"),
    ("ts", "__DEL__", "MISSING_FIELD"),
    ("ts", None, "MISSING_FIELD"),
    ("ts", 1700000000, "INVALID_FIELD"),
    ("ts", "2026-12-10 23:00:00+06:00", "INVALID_FIELD"),
    ("ts", "2026-12-10T23:00:00Z", "INVALID_FIELD"),
    ("ts", "2026-12-10T23:00:00", "INVALID_FIELD"),
    ("ts", "2026-12-10T23:00:00.5+06:00", "INVALID_FIELD"),
    ("ts", "2026-12-10T23:00:00+0600", "INVALID_FIELD"),
    ("ts", "2026-02-30T23:00:00+06:00", "INVALID_FIELD"),
    ("ts", "2026-13-10T23:00:00+06:00", "INVALID_FIELD"),
    ("ts", "2026-12-10T25:00:00+06:00", "INVALID_FIELD"),
    ("ts", "2026-12-10T23:61:00+06:00", "INVALID_FIELD"),
    ("received_at", "__DEL__", "MISSING_FIELD"),
    ("received_at", None, "MISSING_FIELD"),
    ("received_at", "yesterday", "INVALID_FIELD"),
    ("received_at", "2026-12-10T22:59:00+06:00", "INVALID_FIELD"),
]


@pytest.mark.parametrize("field,value,code", ENVELOPE_CASES)
async def test_envelope(client, field, value, code):
    s = sid()
    await boot(client, s)
    ev = transfer(s, 2, 100)
    if value == "__DEL__":
        del ev[field]
    else:
        ev[field] = value
    await check(client, ev, code)


TRANSFER_CASES = [
    ("customer", "__DEL__", "MISSING_FIELD"),
    ("customer", None, "MISSING_FIELD"),
    ("customer", "C-1", "INVALID_FIELD"),
    ("customer.id", "__DEL__", "MISSING_FIELD"),
    ("customer.id", 5, "INVALID_FIELD"),
    ("customer.segment", "VIP", "INVALID_FIELD"),
    ("customer.segment", None, "MISSING_FIELD"),
    ("customer.age_band", "20-30", "INVALID_FIELD"),
    ("customer.age_band", "__DEL__", "MISSING_FIELD"),
    ("customer.account_age_days", "5", "INVALID_FIELD"),
    ("customer.account_age_days", True, "INVALID_FIELD"),
    ("customer.last_active_days", 1.5, "INVALID_FIELD"),
    ("customer.avg_monthly_out", None, "MISSING_FIELD"),
    ("customer.home_geo", 3, "INVALID_FIELD"),
    ("account_id", "__DEL__", "MISSING_FIELD"),
    ("account_id", None, "MISSING_FIELD"),
    ("account_id", 12, "INVALID_FIELD"),
    ("amount", "__DEL__", "MISSING_FIELD"),
    ("amount", None, "MISSING_FIELD"),
    ("amount", 0, "INVALID_FIELD"),
    ("amount", -5, "INVALID_FIELD"),
    ("amount", 10.5, "INVALID_FIELD"),
    ("amount", 100.0, "INVALID_FIELD"),
    ("amount", "100", "INVALID_FIELD"),
    ("amount", True, "INVALID_FIELD"),
    ("rail", "__DEL__", "MISSING_FIELD"),
    ("rail", "SWIFT", "INVALID_FIELD"),
    ("rail", "npsb", "INVALID_FIELD"),
    ("rail", 3, "INVALID_FIELD"),
    ("device_id", None, "MISSING_FIELD"),
    ("device_id", 9, "INVALID_FIELD"),
    ("geo", "__DEL__", "MISSING_FIELD"),
    ("geo", [], "INVALID_FIELD"),
    ("counterparty", "__DEL__", "MISSING_FIELD"),
    ("counterparty", None, "MISSING_FIELD"),
    ("counterparty", "X-9", "INVALID_FIELD"),
    ("counterparty.account_id", "__DEL__", "MISSING_FIELD"),
    ("counterparty.account_id", 4, "INVALID_FIELD"),
    ("counterparty.bank", None, "MISSING_FIELD"),
    ("counterparty.name", 4, "INVALID_FIELD"),
    ("counterparty.first_seen", "__DEL__", "MISSING_FIELD"),
    ("counterparty.first_seen", "2026-02-30", "INVALID_FIELD"),
    ("counterparty.first_seen", "10/12/2026", "INVALID_FIELD"),
    ("counterparty.first_seen", 20261210, "INVALID_FIELD"),
    ("counterparty.first_seen", "2026-12-10T00:00:00+06:00", "INVALID_FIELD"),
    ("memo", 5, "INVALID_FIELD"),
    ("account_id", "A-404", "UNKNOWN_ACCOUNT"),
]


@pytest.mark.parametrize("path,value,code", TRANSFER_CASES)
async def test_transfer_fields(client, path, value, code):
    s = sid()
    await boot(client, s)
    await check(client, mutate(transfer(s, 2, 100), path, value), code)


async def test_transfer_valid_variants(client):
    s = sid()
    await boot(client, s, balances={"A-1": 10000, "A-2": 0})
    ev = transfer(s, 2, 100, first_seen="2026-11-01")
    ev["memo"] = None
    ev["extra_field"] = {"anything": 1}
    ev["customer"]["new_prop"] = 1
    assert (await post(client, ev))[0] == 200
    ev = transfer(s, 3, 100)
    del ev["memo"]
    assert (await post(client, ev))[0] == 200


async def test_internal_counterparty_unknown_account(client):
    s = sid()
    await boot(client, s, balances={"A-1": 10000, "A-2": 0})
    await check(client, transfer(s, 2, 100, rail="INTERNAL", cp="A-404"), "UNKNOWN_ACCOUNT")
    # external payee on a non-INTERNAL rail need not be in the accounts
    assert (await post(client, transfer(s, 2, 100, rail="NPSB", cp="A-404")))[0] == 200


async def test_invalid_event_does_not_take_its_turn(client):
    s = sid()
    await boot(client, s)
    await check(client, transfer(s, 2, -1), "INVALID_FIELD")
    # a valid seq 2 afterwards is processed normally (not stale, not mismatch)
    st, body = await post(client, transfer(s, 2, 100))
    assert st == 200 and body["decision"] == "APPROVE"


async def test_unknown_session(client):
    s = sid()
    await check(client, transfer(s, 2, 100), "UNKNOWN_SESSION")
    await check(client, base(s, 7, "SESSION_END"), "UNKNOWN_SESSION")
    # still unknown after a rejected attempt; unknown type outranks unknown session
    await check(client, base(s, 7, "NOPE"), "UNKNOWN_TYPE")


async def test_unknown_session_before_field_errors(client):
    s = sid()
    await check(client, transfer(s, 2, -5), "UNKNOWN_SESSION")


OTHER_CASES = [
    (lambda s: login(s, 2), "success", "yes", "INVALID_FIELD"),
    (lambda s: login(s, 2), "success", 1, "INVALID_FIELD"),
    (lambda s: login(s, 2), "success", None, "MISSING_FIELD"),
    (lambda s: login(s, 2), "geo", "__DEL__", "MISSING_FIELD"),
    (lambda s: verdict(s, 2, 1, "FRAUD"), "verdict", "MAYBE", "INVALID_FIELD"),
    (lambda s: verdict(s, 2, 1, "FRAUD"), "verdict", "__DEL__", "MISSING_FIELD"),
    (lambda s: verdict(s, 2, 1, "FRAUD"), "ref_seq", "1", "INVALID_FIELD"),
    (lambda s: verdict(s, 2, 1, "FRAUD"), "ref_seq", None, "MISSING_FIELD"),
    (lambda s: verdict(s, 2, 1, "FRAUD"), "ref_seq", True, "INVALID_FIELD"),
    (lambda s: salary(s, 2, 100), "source", "__DEL__", "MISSING_FIELD"),
    (lambda s: salary(s, 2, 100), "amount", 0, "INVALID_FIELD"),
    (lambda s: salary(s, 2, 100), "account_id", "A-77", "UNKNOWN_ACCOUNT"),
    (lambda s: rules_update(s, 2, "V-NONE"), "rules", "__DEL__", "MISSING_FIELD"),
    (lambda s: rules_update(s, 2, "V-NONE"), "rules", None, "MISSING_FIELD"),
    (lambda s: rules_update(s, 2, "V-NONE"), "rules", "text", "INVALID_FIELD"),
    (lambda s: rules_update(s, 2, "V-NONE"), "rules", [], "INVALID_FIELD"),
]


@pytest.mark.parametrize("make,field,value,code", OTHER_CASES)
async def test_other_types(client, make, field, value, code):
    s = sid()
    await boot(client, s)
    ev = make(s)
    if value == "__DEL__":
        del ev[field]
    else:
        ev[field] = value
    await check(client, ev, code)


def typed_event(s, type_, **fields):
    return base(s, 2, type_, customer=dict(CUSTOMER), **fields)


TYPE_SPECS = [
    ("BENEFICIARY_ADD", {"beneficiary": {"account_id": "X-1", "bank": "B", "name": "N"}}),
    ("BILL_PAY", {"account_id": "A-1", "amount": 5, "biller_category": "ELECTRICITY"}),
    ("CARD_TXN", {"account_id": "A-1", "amount": 5, "card_id": "K-1",
                  "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"}, "entry_mode": "POS"}),
    ("DEVICE_CHANGE", {"old_device_id": "D-1", "new_device_id": "D-2"}),
    ("MFS_CASHOUT", {"account_id": "A-1", "amount": 5, "agent_id": "AG-1", "geo": "Dhaka"}),
    ("PASSWORD_RESET", {"device_id": "D-1", "method": "SMS_OTP"}),
    ("REMITTANCE_IN", {"account_id": "A-1", "amount": 5, "source_country": "MY"}),
    ("SIM_SWAP", {}),
]


@pytest.mark.parametrize("type_,fields", TYPE_SPECS)
async def test_each_type_valid_and_missing_fields(client, type_, fields):
    s = sid()
    await boot(client, s)
    ev = typed_event(s, type_, **fields)
    assert (await post(client, ev))[0] == 200, type_
    for name in list(fields) + ["customer"]:
        e2 = copy.deepcopy(ev)
        e2["seq"] = 3
        e2["ts"], e2["received_at"] = T(300), T(301)
        del e2[name]
        await check(client, e2, "MISSING_FIELD")
        e2[name] = None
        await check(client, e2, "MISSING_FIELD")


async def test_card_and_beneficiary_blocks(client):
    s = sid()
    await boot(client, s)
    ev = typed_event(s, "CARD_TXN", **dict(TYPE_SPECS[2][1]))
    await check(client, mutate(ev, "entry_mode", "ATM"), "INVALID_FIELD")
    await check(client, mutate(ev, "merchant.country", 5), "INVALID_FIELD")
    await check(client, mutate(ev, "merchant.id", "__DEL__"), "MISSING_FIELD")
    await check(client, mutate(ev, "merchant", "M"), "INVALID_FIELD")
    b = typed_event(s, "BENEFICIARY_ADD", **dict(TYPE_SPECS[0][1]))
    await check(client, mutate(b, "beneficiary.bank", None), "MISSING_FIELD")
    await check(client, mutate(b, "beneficiary.name", 3), "INVALID_FIELD")


START_CASES = [
    ("config", "__DEL__", "MISSING_FIELD"),
    ("config", "cfg", "INVALID_FIELD"),
    ("config.hold_capacity_per_hour", "__DEL__", "MISSING_FIELD"),
    ("config.hold_capacity_per_hour", -1, "INVALID_FIELD"),
    ("config.hold_capacity_per_hour", "5", "INVALID_FIELD"),
    ("config.gap_timeout_ms", 1.5, "INVALID_FIELD"),
    ("config.gap_timeout_ms", None, "MISSING_FIELD"),
    ("config.night_start", "tonight", "INVALID_FIELD"),
    ("config.night_end", "__DEL__", "MISSING_FIELD"),
    ("config.accounts", "__DEL__", "MISSING_FIELD"),
    ("config.accounts", {"a": 1}, "INVALID_FIELD"),
    ("config.accounts", ["A-1"], "INVALID_FIELD"),
    ("config.accounts", [{"account_id": "A-1", "customer_id": "C-1"}], "MISSING_FIELD"),
    ("config.accounts", [{"account_id": "A-1", "customer_id": "C-1", "balance": "5"}], "INVALID_FIELD"),
    ("config.accounts", [{"account_id": "A-1", "customer_id": "C-1", "balance": -5}], "INVALID_FIELD"),
    ("config.accounts", [{"account_id": 1, "customer_id": "C-1", "balance": 5}], "INVALID_FIELD"),
    ("config.rules", "__DEL__", "MISSING_FIELD"),
    ("config.rules", "text", "INVALID_FIELD"),
]


@pytest.mark.parametrize("path,value,code", START_CASES)
async def test_session_start_validation(client, path, value, code):
    s = sid()
    await check(client, mutate(start(s), path, value), code)
    # the invalid start created nothing
    await check(client, transfer(s, 2, 1), "UNKNOWN_SESSION")


async def test_session_start_zero_balance_and_empty_accounts(client):
    s = sid()
    assert (await post(client, start(s, balances={"A-1": 0})))[0] == 200
    s2 = sid()
    e = start(s2)
    e["config"]["accounts"] = []
    assert (await post(client, e))[0] == 200
