"""Shared fixtures/helpers for the core tests (app, validation, session)."""

from __future__ import annotations

import copy
import sys
import types
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import pytest_asyncio

try:  # the real compiler package, once it lands
    from byte_city import compiler as _compiler

    if not hasattr(_compiler, "set_compiler_override"):
        raise ImportError("compiler package incomplete")
except ImportError:  # minimal stand-in so the core can be tested on its own
    _stub = types.ModuleType("byte_city.compiler")
    _stub._override = None

    def set_compiler_override(fn):
        _stub._override = fn

    async def compile_ruleset(ruleset):
        import inspect

        if _stub._override is None:
            return {"version": ruleset.get("version", ""), "default": ruleset["default"], "rules": [], "failed": False}
        res = _stub._override(ruleset)
        if inspect.isawaitable(res):
            res = await res
        return res

    _stub.set_compiler_override = set_compiler_override
    _stub.compile_ruleset = compile_ruleset
    sys.modules["byte_city.compiler"] = _stub
    import byte_city

    byte_city.compiler = _stub

from byte_city import compiler, session as session_mod  # noqa: E402
from byte_city.app import app  # noqa: E402

DHAKA = timezone(timedelta(hours=6))
BASE = datetime(2026, 12, 10, 23, 0, 0, tzinfo=DHAKA)


def T(seconds: int = 0) -> str:
    return (BASE + timedelta(seconds=seconds)).isoformat()


CUSTOMER = {
    "id": "C-1",
    "segment": "SALARIED",
    "age_band": "26-35",
    "avg_monthly_out": 30000,
    "home_geo": "Rajshahi",
    "account_age_days": 1460,
    "last_active_days": 1,
}

DEFAULT = {"decision": "APPROVE", "reason": "NONE"}


def raw_rules(version: str) -> dict:
    return {
        "version": version,
        "default": dict(DEFAULT),
        "rules": [{"id": "R-X", "priority": 1, "enabled": True, "text": "placeholder"}],
    }


def _rule(rid, prio, when, decision, reason, freeze=False, stop=False):
    return {
        "id": rid,
        "priority": prio,
        "when": when,
        "then": {"decision": decision, "reason": reason, "freeze": freeze},
        "stop": stop,
    }


def _cs(version, rules, failed=False):
    return {"version": version, "default": dict(DEFAULT), "rules": rules, "failed": failed}


# Night 0 (Rule Language §1.7), hand-compiled
R_ATO_02 = _rule(
    "R-ATO-02",
    10,
    {
        "all": [
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            {"fact": "counterparty.is_new", "op": "eq", "value": True},
            {
                "any": [
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                ]
            },
        ]
    },
    "DECLINE",
    "ACCOUNT_TAKEOVER",
    freeze=True,
    stop=True,
)
R_ATO_03 = _rule(
    "R-ATO-03",
    20,
    {
        "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        ]
    },
    "HOLD",
    "ACCOUNT_TAKEOVER",
)

COMPILED = {
    "R-1": _cs("R-1", [R_ATO_02]),
    "R-2": _cs("R-2", [R_ATO_02, R_ATO_03]),
    "V-NONE": _cs("V-NONE", []),
    "V-HOLD": _cs(
        "V-HOLD",
        [_rule("R-H", 1, {"fact": "event.amount", "op": "gte", "value": 1000}, "HOLD", "ACCOUNT_TAKEOVER")],
    ),
    "V-FREEZE": _cs(
        "V-FREEZE",
        [
            _rule(
                "R-F",
                1,
                {"fact": "event.amount", "op": "gte", "value": 5000},
                "DECLINE",
                "MULE_ACTIVITY",
                freeze=True,
                stop=True,
            )
        ],
    ),
    "V-CF": _cs(
        "V-CF",
        [_rule("R-CF", 1, {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}, "DECLINE", "MULE_ACTIVITY")],
    ),
    "V-BAD": _cs("V-BAD", [], failed=True),
}


def _override(ruleset):
    return copy.deepcopy(COMPILED[ruleset["version"]])


@pytest.fixture(autouse=True)
def _core_env():
    session_mod.reset_sessions()
    compiler.set_compiler_override(_override)
    old_budget = session_mod.COMPILE_BUDGET_S
    yield
    session_mod.COMPILE_BUDGET_S = old_budget
    compiler.set_compiler_override(None)
    session_mod.reset_sessions()


@pytest_asyncio.fixture
async def client():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


def sid() -> str:
    return "S-" + uuid.uuid4().hex[:8]


def base(session_id: str, seq: int, type_: str, ts: int | None = None, **fields) -> dict:
    t = seq * 60 if ts is None else ts
    d = {"session_id": session_id, "seq": seq, "type": type_, "ts": T(t), "received_at": T(t + 2)}
    d.update(fields)
    return d


def start(session_id, balances=None, version="V-NONE", cap=5, gap=300, seq=1) -> dict:
    balances = balances or {"A-1": 100000}
    return base(
        session_id,
        seq,
        "SESSION_START",
        0,
        config={
            "night_start": T(0),
            "night_end": T(20000),
            "hold_capacity_per_hour": cap,
            "gap_timeout_ms": gap,
            "accounts": [
                {"account_id": a, "customer_id": "C-" + a[2:], "balance": b} for a, b in balances.items()
            ],
            "rules": raw_rules(version),
        },
    )


def rules_update(session_id, seq, version, ts=None) -> dict:
    return base(session_id, seq, "RULES_UPDATE", ts, rules=raw_rules(version))


def transfer(session_id, seq, amount, acct="A-1", cp="X-9", rail="NPSB", ts=None, first_seen=None, **kw) -> dict:
    return base(
        session_id,
        seq,
        "TRANSFER",
        ts,
        customer=dict(CUSTOMER),
        account_id=acct,
        amount=amount,
        rail=rail,
        device_id="D-1",
        geo="Dhaka",
        counterparty={"account_id": cp, "bank": "Eastern Bank", "name": "Payee", "first_seen": first_seen},
        memo="hello",
        **kw,
    )


def salary(session_id, seq, amount, acct="A-1", ts=None) -> dict:
    return base(
        session_id, seq, "SALARY_CREDIT", ts, customer=dict(CUSTOMER), account_id=acct, amount=amount, source="ACME"
    )


def verdict(session_id, seq, ref_seq, v, ts=None) -> dict:
    return base(session_id, seq, "ANALYST_VERDICT", ts, ref_seq=ref_seq, verdict=v)


def login(session_id, seq, success=False, ts=None) -> dict:
    return base(session_id, seq, "LOGIN", ts, customer=dict(CUSTOMER), device_id="D-1", geo="Dhaka", success=success)


async def post(client, event):
    r = await client.post("/decide", json=event)
    return r.status_code, r.json()


async def boot(client, session_id, **kw):
    r = await post(client, start(session_id, **kw))
    assert r[0] == 200, r
    return r
