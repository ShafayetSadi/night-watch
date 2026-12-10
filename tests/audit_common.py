"""Helpers shared by the tests/test_audit_*.py files (independent audit of the API against the PDFs)."""

from __future__ import annotations

import asyncio
import copy
import time

import conftest
from conftest import CUSTOMER, T, base, boot, login, post, raw_rules, salary, sid, start, transfer, verdict  # noqa: F401

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def rule(rid, prio, when, decision, reason="NONE", freeze=False, stop=False):
    return {
        "id": rid,
        "priority": prio,
        "when": when,
        "then": {"decision": decision, "reason": reason, "freeze": freeze},
        "stop": stop,
    }


def leaf(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


def register(version, rules, default=None):
    """Register a hand-compiled ruleset under `version` (the stand-in compiler looks it up by ruleset['version'])."""
    conftest.COMPILED[version] = {
        "version": version,
        "default": dict(default or {"decision": "APPROVE", "reason": "NONE"}),
        "rules": rules,
        "failed": False,
    }
    return version


def cust(**kw):
    c = dict(CUSTOMER)
    c.update(kw)
    return c


def mfs(s, seq, amount, acct="A-1", agent="AG-1", ts=None, **kw):
    return base(s, seq, "MFS_CASHOUT", ts, customer=cust(), account_id=acct, amount=amount, agent_id=agent,
                geo="Dhaka", **kw)


def card(s, seq, amount, acct="A-1", card_id="K-1", ts=None, **kw):
    return base(s, seq, "CARD_TXN", ts, customer=cust(), account_id=acct, amount=amount, card_id=card_id,
                merchant={"id": "M-1", "category": "GROCERY", "country": "BD"}, entry_mode="POS", **kw)


def bill(s, seq, amount, acct="A-1", ts=None, **kw):
    return base(s, seq, "BILL_PAY", ts, customer=cust(), account_id=acct, amount=amount,
                biller_category="ELECTRICITY", **kw)


def remit(s, seq, amount, acct="A-1", ts=None):
    return base(s, seq, "REMITTANCE_IN", ts, customer=cust(), account_id=acct, amount=amount, source_country="MY")


def sim_swap(s, seq, ts=None):
    return base(s, seq, "SIM_SWAP", ts, customer=cust())


def benef(s, seq, acct_id, ts=None, customer=None):
    return base(s, seq, "BENEFICIARY_ADD", ts, customer=customer or cust(),
                beneficiary={"account_id": acct_id, "bank": "Eastern Bank", "name": "N"})


def end(s, seq, ts=None):
    return base(s, seq, "SESSION_END", ts)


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


async def timed(client, event):
    t0 = time.monotonic()
    st, body = await post(client, event)
    return st, body, time.monotonic() - t0


async def gather_posts(client, events, stagger=0.0):
    async def one(i, e):
        if stagger:
            await asyncio.sleep(i * stagger)
        return await post(client, e)

    return await asyncio.gather(*(one(i, e) for i, e in enumerate(events)))
