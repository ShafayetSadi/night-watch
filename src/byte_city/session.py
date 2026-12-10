"""Per-session state: ordering, idempotency, ledger and the decision pipeline (DESIGN.md "Ordering"/"Pipeline")."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

import orjson

from . import timeutil

log = logging.getLogger("byte_city.session")

MONEY_IN = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})

# A money-out event that needs the rules waits for the compile for at most this long, measured from its own arrival.
COMPILE_BUDGET_S = 7.0

Response = tuple[int, dict]


def payload_key(event: dict) -> bytes:
    """Canonical bytes of a payload excluding received_at (type-strict: true != 1)."""
    d = {k: v for k, v in event.items() if k != "received_at" and k != "_t"}
    return orjson.dumps(d, option=orjson.OPT_SORT_KEYS)


def _ack() -> dict:
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def _fmt(v: object) -> str:
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    return str(v)


def _facts_text(facts: dict) -> str:
    if not facts:
        return ""
    return "; facts: " + ", ".join(f"{k}={_fmt(v)}" for k, v in facts.items())


# ---------------------------------------------------------------- compiled-ruleset slots


def _default_only(raw: dict | None) -> dict:
    d = (raw or {}).get("default") if isinstance(raw, dict) else None
    if not isinstance(d, dict) or "decision" not in d:
        d = {"decision": "APPROVE", "reason": "NONE"}
    return {
        "version": (raw or {}).get("version", "") if isinstance(raw, dict) else "",
        "default": {"decision": d.get("decision", "APPROVE"), "reason": d.get("reason", "NONE")},
        "rules": [],
        "failed": False,
    }


async def _compile_safely(raw: dict) -> dict:
    try:
        from . import compiler

        res = compiler.compile_ruleset(raw)
        if asyncio.iscoroutine(res) or isinstance(res, asyncio.Future):
            res = await res
        if not isinstance(res, dict):
            raise TypeError("compile_ruleset returned %r" % type(res))
        return res
    except Exception:
        log.exception("ruleset compile crashed; treating as failed")
        return {"failed": True}


class RulesSlot:
    """A ruleset whose compile may still be running. `prev` is what stays in force if the compile fails."""

    def __init__(self, raw: dict, prev: "RulesSlot | None", task: asyncio.Task | None = None) -> None:
        self.raw = raw
        self.prev = prev
        self.result: dict | None = None
        self.task: asyncio.Task = task or asyncio.get_running_loop().create_task(_compile_safely(raw))

    async def resolve(self, deadline: float) -> dict | None:
        """Compiled ruleset in force for this slot, or None if the compile is not done by `deadline` (monotonic)."""
        if self.result is None:
            if not self.task.done():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                await asyncio.wait({self.task}, timeout=remaining)
                if not self.task.done():
                    return None
            self.result = self.task.result()
        if self.result.get("failed"):
            if self.prev is not None:
                return await self.prev.resolve(deadline)
            return _default_only(self.raw)
        return self.result


# ---------------------------------------------------------------- session


@dataclass
class Pending:
    ev: dict
    key: bytes
    arrival: float
    future: asyncio.Future
    compile_task: asyncio.Task | None = None  # started on arrival for SESSION_START / RULES_UPDATE


@dataclass
class Hold:
    account: str
    amount: int
    receiver: str | None
    open: bool = True


class Session:
    def __init__(self, session_id: str, config: dict, first_seq: int = 1) -> None:
        self.id = session_id
        self.balances: dict[str, int] = {a["account_id"]: a["balance"] for a in config["accounts"]}
        self.hold_capacity: int = config["hold_capacity_per_hour"]
        self.gap_s: float = config["gap_timeout_ms"] / 1000.0
        self.cursor = first_seq
        self.pending: dict[int, Pending] = {}
        self.results: dict[int, tuple[bytes, int, dict]] = {}
        self.processed: dict[int, dict] = {}
        self.history: list[dict] = []
        self.frozen: set[str] = set()
        self.confirmed_fraud: set[str] = set()
        self.holds: dict[int, Hold] = {}
        self.hold_used: dict[int, int] = {}
        self.slot: RulesSlot | None = None
        self.last_activity = time.monotonic()
        self._wake = asyncio.Event()
        self._worker: asyncio.Task | None = None

    # ------------------------------------------------------------ intake

    @property
    def accounts(self) -> dict[str, int]:
        return self.balances

    async def submit(self, ev: dict, key: bytes) -> Response:
        seq = ev["seq"]
        stored = self.results.get(seq)
        if stored is not None:
            if stored[0] == key:
                return stored[1], stored[2]
            return 409, {"error": "PAYLOAD_MISMATCH"}
        p = self.pending.get(seq)
        if p is not None:
            if p.key != key:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return await asyncio.shield(p.future)
        if seq < self.cursor:
            return 409, {"error": "STALE_SEQ"}
        loop = asyncio.get_running_loop()
        p = Pending(ev, key, time.monotonic(), loop.create_future())
        raw_rules = ev["config"]["rules"] if ev["type"] == "SESSION_START" else (
            ev["rules"] if ev["type"] == "RULES_UPDATE" else None
        )
        if raw_rules is not None:  # overlap the compile with any wait for earlier seqs
            p.compile_task = loop.create_task(_compile_safely(raw_rules))
        self.last_activity = time.monotonic()
        self.pending[seq] = p
        self._ensure_worker()
        self._wake.set()
        return await asyncio.shield(p.future)

    def _ensure_worker(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.get_running_loop().create_task(self._run())

    # ------------------------------------------------------------ worker

    async def _run(self) -> None:
        while self.pending:
            p = self.pending.get(self.cursor)
            if p is not None:
                await self._process(p)
                continue
            # Gap: the next seq is missing. Give it up once the earliest-arrived buffered event has waited gap_s.
            earliest = min(q.arrival for q in self.pending.values())
            wait = earliest + self.gap_s - time.monotonic()
            if wait <= 0:
                log.info("session %s: giving up missing seq %d", self.id, self.cursor)
                self.cursor += 1
                continue
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass

    async def _process(self, p: Pending) -> None:
        ev = p.ev
        seq = ev["seq"]
        try:
            body = await self._handle(ev, p)
        except Exception:
            log.exception("session %s: processing seq %s crashed", self.id, seq)
            body = _ack()
        resp: Response = (200, body)
        self.results[seq] = (p.key, 200, body)
        self.processed[seq] = ev
        self.history.append(ev)
        del self.pending[seq]
        self.cursor = seq + 1
        if not p.future.done():
            p.future.set_result(resp)

    # ------------------------------------------------------------ event handling

    async def _handle(self, ev: dict, p: Pending) -> dict:
        t = ev["type"]
        arrival = p.arrival
        if t == "SESSION_START":
            self.slot = RulesSlot(ev["config"]["rules"], None, p.compile_task)
            return _ack()
        if t == "RULES_UPDATE":
            self.slot = RulesSlot(ev["rules"], self.slot, p.compile_task)
            return _ack()
        if t == "ANALYST_VERDICT":
            self._verdict(ev)
            return _ack()
        if t in MONEY_IN:
            return self._money_in(ev)
        if t in MONEY_OUT:
            return await self._money_out(ev, arrival)
        return _ack()

    def _money_in(self, ev: dict) -> dict:
        acct, amt = ev["account_id"], ev["amount"]
        self.balances[acct] += amt
        ev["_decision"] = "APPROVE"
        return {
            "decision": "APPROVE",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
            "balance_after": self.balances[acct],
            "explanation": f"Money in: credited {amt} Taka to {acct}.",
        }

    def _verdict(self, ev: dict) -> None:
        ref, verdict = ev["ref_seq"], ev["verdict"]
        hold = self.holds.get(ref)
        if hold is not None and hold.open:
            hold.open = False
            if verdict == "FRAUD":
                self.balances[hold.account] += hold.amount
            elif hold.receiver is not None:
                self.balances[hold.receiver] += hold.amount
        if verdict == "FRAUD":
            src = self.processed.get(ref)
            if src is not None and src["type"] == "TRANSFER":
                self.confirmed_fraud.add(src["counterparty"]["account_id"])

    def _evaluate(self, ruleset: dict, ctx):
        from . import evaluator

        try:
            return evaluator.evaluate(ruleset, ctx)
        except Exception:
            log.exception("session %s: evaluator crashed; falling back to default", self.id)
            return evaluator.evaluate(_default_only(ruleset), ctx)

    async def _money_out(self, ev: dict, arrival: float) -> dict:
        acct, amt = ev["account_id"], ev["amount"]
        bal = self.balances[acct]

        def system_decline(code: str, text: str) -> dict:
            ev["_decision"] = "DECLINE"
            return {
                "decision": "DECLINE",
                "reason_codes": [code],
                "matched_rules": [],
                "actions": [],
                "balance_after": bal,
                "facts": {},
                "explanation": text,
            }

        if acct in self.frozen:  # step 2
            return system_decline("ACCOUNT_FROZEN", "Declined: account frozen")
        if bal < amt:  # step 3
            return system_decline(
                "INSUFFICIENT_FUNDS", f"Declined: available balance {bal} is lower than amount {amt}"
            )

        # step 4: rule engine
        from . import facts as facts_mod

        deadline = arrival + COMPILE_BUDGET_S
        ruleset = await self.slot.resolve(deadline) if self.slot is not None else None
        if ruleset is None and self.slot is not None:
            try:
                from . import compiler

                ruleset = compiler.provisional_ruleset(self.slot.raw)
            except Exception:
                log.exception("provisional ruleset failed")
            if ruleset is not None:
                log.warning("session %s seq %s: compile not finished; using provisional rules", self.id, ev["seq"])
        if ruleset is None:
            log.warning(
                "session %s seq %s: compile not ready in time; evaluating default-only", self.id, ev["seq"]
            )
            ruleset = _default_only(self.slot.raw if self.slot is not None else None)
        ctx = facts_mod.FactContext(
            event=ev, history=self.history, balance_before=bal, confirmed_fraud=self.confirmed_fraud
        )
        rr = self._evaluate(ruleset, ctx)
        decision = rr.decision
        reason_codes = list(rr.reason_codes)
        matched = list(rr.matched_rules)
        facts = rr.facts if rr.facts is not None else {}
        orig_decision = decision

        # step 5: hold capacity
        hour = timeutil.dhaka_hour_key(ev["_t"])
        capacity_exceeded = False
        if decision == "HOLD" and self.hold_used.get(hour, 0) >= self.hold_capacity:
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            capacity_exceeded = True

        # step 6: freeze
        actions: list[dict] = []
        if decision == "DECLINE" and rr.freeze:
            actions = [{"type": "FREEZE", "account_id": acct}]
            self.frozen.add(acct)

        # step 7: apply money effect
        receiver = None
        if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL":
            cp = ev["counterparty"]["account_id"]
            if cp in self.balances:
                receiver = cp
        if decision == "APPROVE":
            self.balances[acct] -= amt
            if receiver is not None:
                self.balances[receiver] += amt
        elif decision == "HOLD":
            self.balances[acct] -= amt
            self.holds[ev["seq"]] = Hold(acct, amt, receiver)
            self.hold_used[hour] = self.hold_used.get(hour, 0) + 1
        ev["_decision"] = decision

        by = ", ".join(matched) if matched else "default"
        if capacity_exceeded:
            expl = (
                f"{orig_decision} by {by} downgraded to APPROVE (HOLD_CAPACITY_EXCEEDED: "
                f"this hour's analyst capacity is used up)"
            )
        else:
            expl = f"{decision} by {by} ({', '.join(reason_codes)})"
        if actions:
            expl += f"; account {acct} frozen"
        expl += _facts_text(facts) + "."
        return {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched,
            "actions": actions,
            "balance_after": self.balances[acct],
            "facts": facts,
            "explanation": expl,
        }


# ---------------------------------------------------------------- registry

SESSIONS: dict[str, Session] = {}


IDLE_PURGE_S = 6 * 3600


def _purge_idle() -> None:
    """Drop nights that have been silent for hours (nights are minutes long); keeps memory bounded."""
    now = time.monotonic()
    for k in [k for k, v in SESSIONS.items() if not v.pending and now - v.last_activity > IDLE_PURGE_S]:
        del SESSIONS[k]


def get_session(session_id: str) -> Session | None:
    return SESSIONS.get(session_id)


def create_session(session_id: str, start_event: dict) -> Session:
    _purge_idle()
    s = Session(session_id, start_event["config"], first_seq=start_event["seq"])
    SESSIONS[session_id] = s
    return s


def reset_sessions() -> None:
    SESSIONS.clear()
