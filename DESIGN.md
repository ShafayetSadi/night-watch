# Night Watch: design contract (shared by all modules)

Source of truth: `problem_set/Night_Watch_Problem_Statement.pdf` and `problem_set/Night_Watch_Rule_Language.pdf`
(text extracts: `docs/problem_statement.txt`, `docs/rule_language.txt`). Practice night: `problem_set/Night_Watch_Night_0.json`.
When this doc and the PDFs disagree, the PDFs win. Tell the lead.

Stack: Python 3.13, FastAPI, uvicorn (ONE worker, all state in process memory), httpx, orjson. Run with `uv run`.

## Layout and ownership

```
src/byte_city/
  app.py          [core]     FastAPI: GET /health -> {"status":"ok"}; POST /decide
  validation.py   [core]     request validation -> (event dict) or (status, error code)
  session.py      [core]     per-session state, reorder buffer, gap timeout, idempotency, ledger, pipeline
  timeutil.py     [core]     parse "YYYY-MM-DDTHH:MM:SS+06:00" -> epoch seconds; Dhaka hour/date helpers
  keywords.py     [facts]    KNOWN_FACTS: frozenset of every keyword of the Rule Language keyword table (built-ins + all features with {N} expanded)
  facts.py        [facts]    FactContext + compute_fact(name, ctx)
  evaluator.py    [facts]    eval_condition, evaluate(ruleset, ctx) -> RuleResult, collect_fact_names(ruleset)
  compiler/       [compiler] English rule text -> compiled rule (LLM, cached), compile_ruleset()
tests/                       pytest; each owner writes tests for their own modules
scripts/replay.py [core]     replays a Night JSON file against a base URL and diffs graded fields
```

## Shared data conventions

- **Event dict**: the request JSON as a Python dict, after validation, plus one added key `"_t"`: int epoch seconds of `ts`.
  The `"_t"` key is never visible to rules (`event._t` is not a valid path; treat keys starting with `_` as absent).
- **Missing**: Python `None` means missing or null. There is no difference between them anywhere in this contest.
- **Money-in types**: `SALARY_CREDIT`, `REMITTANCE_IN`. **Money-out types**: `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`.
  Only money-out events reach the rule engine (pipeline step 4), so facts are only computed for them.
- **Ruleset (raw)**: `{"version", "default": {"decision","reason"}, "rules": [{"id","priority","enabled","text"}]}`.
- **CompiledRuleset** (what `compile_ruleset` returns, plain dicts):
  ```
  {"version": str,
   "default": {"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": str},
   "rules": [   # ONLY enabled rules, sorted by (priority, id) with id compared by code point (plain Python str order)
      {"id": str, "priority": int,
       "when": condition,          # {"fact","op","value"} | {"all":[...]} | {"any":[...]} | {"not": cond}
       "then": {"decision": str, "reason": str, "freeze": bool},
       "stop": bool}
   ],
   "failed": bool                  # True only if there were enabled rules and NONE of them compiled
  }
  ```
  A rule whose text could not be compiled is left out (logged). Ops: `eq neq gt gte lt lte in not_in contains_any is_missing`.

## Interfaces between modules

```python
# compiler/__init__.py
async def compile_ruleset(ruleset: dict) -> dict      # CompiledRuleset. Never raises.
def set_compiler_override(fn) -> None                 # tests: fn(ruleset)->CompiledRuleset (sync or async), None restores

# facts.py
@dataclass
class FactContext:
    event: dict                 # current event (with "_t")
    history: list[dict]         # earlier processed events of this night, in seq order (each with "_t"), current NOT included
    balance_before: int         # available balance of event["account_id"] just before this event
    confirmed_fraud: set[str]   # payee account ids confirmed as fraud by earlier FRAUD verdicts on transfers
def compute_fact(name: str, ctx: FactContext) -> object   # None when missing / undefined keyword

# evaluator.py
@dataclass
class RuleResult:
    decision: str               # APPROVE | HOLD | DECLINE
    reason_codes: list[str]
    matched_rules: list[str]
    freeze: bool                # final decision is DECLINE and any matched DECLINE rule has freeze true
    facts: dict                 # see "facts" below
def evaluate(ruleset: dict, ctx: FactContext) -> RuleResult
```

## Rule engine semantics (evaluator)

1. Walk the enabled rules in order. A rule whose `when` is true is *matched* (append its id). If it has `stop: true`, stop walking.
2. No rule matched: decision = default.decision, reason_codes = [default.reason].
3. Otherwise decision = the most severe matched decision: DECLINE > HOLD > APPROVE.
   reason_codes = the reasons of the matched rules in evaluation order, de-duplicated (keep first), with `NONE`
   dropped unless it is the only one. (The spec does not state how matches combine. Keep this in ONE small function `combine()`.)
4. freeze = decision == DECLINE and any matched rule with decision DECLINE has freeze true.
5. facts = for every leaf fact name read by any enabled rule (all rules, not only the evaluated ones), in first-seen order:
   include it only if it is in KNOWN_FACTS and does not start with `event.`; value = compute_fact(...) (None if missing).
6. Leaf semantics (Rule Language §1.4): strict types. bool is never a number; `True == 1` must be false. For every op
   except is_missing, a missing/None fact or type mismatch makes the leaf false (including neq and not_in).
   contains_any: NFC-normalize and lower-case both sides, substring test; fact must be a str; empty list is false;
   empty-string element matches any present string. in/not_in: element of a different type never equals.

## Pipeline (core, Problem Statement §10)

Per money event, in seq order: money-in (credit, APPROVE ["NONE"], no rules, no facts) -> frozen (DECLINE ["ACCOUNT_FROZEN"])
-> funds (available < amount: DECLINE ["INSUFFICIENT_FUNDS"]) -> evaluate -> hold capacity (HOLD with this Dhaka
clock-hour's capacity used up becomes APPROVE with ["HOLD_CAPACITY_EXCEEDED"], matched_rules unchanged)
-> freeze action -> apply money effect, set balance_after, store response.
Response keys: decision, reason_codes, matched_rules, actions, balance_after (money events), facts (only if the rule engine ran),
explanation (money events, free text). Non-money events: `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`.

## Ordering (core)

- Events are processed strictly in seq order per session by one async worker per session.
- An event that arrives ahead of a gap waits (its HTTP request stays open) until the gap fills or is given up.
- Give up a missing seq once the EARLIEST-arrived event still buffered behind it has waited `gap_timeout_ms`.
  Several missing seqs therefore expire together, never one after another.
- A given-up seq is never processed; a later copy gets 409 STALE_SEQ.
- Duplicate of a processed seq: same payload (compare everything except `received_at`) -> replay stored (status, body);
  different payload -> 409 PAYLOAD_MISMATCH. A duplicate of a still-buffered seq waits for the same result.
- 400 errors are returned immediately, never stored, and do not take the seq's turn.
- RULES_UPDATE / SESSION_START: ACK immediately, start compiling in the background; the next money event that needs the
  rules awaits the compile (bounded so its own response still lands within ~7 s of its arrival).
