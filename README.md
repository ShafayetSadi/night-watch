# Night Watch: Byte City Mission 01

A real-time fraud rule engine API for Byte City Bank (RUET CSE Fest 2K27, Byte City AI Hackathon, online preliminary).
The grader streams simulated banking nights to `POST /decide`. For every event the service puts it in its place
in the night, keeps the bank's state, evaluates the live ruleset (written in spoken English, compiled by an LLM into
exact rules), and returns the single correct decision synchronously.

- `GET /health` → `{"status":"ok"}`
- `POST /decide` → one event in, one decision out (or a 400/409 error body)

## How it works

| Piece | File | What it does |
|---|---|---|
| HTTP layer | `src/byte_city/app.py` | Reads the raw body, returns the exact error codes, no framework validation. |
| Validation | `src/byte_city/validation.py` | `MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`. |
| Night state | `src/byte_city/session.py` | One async worker per session processes events strictly in `seq` order. A reorder buffer holds early events; a missing `seq` is given up after `gap_timeout_ms`, and a late copy gets `409 STALE_SEQ`. Duplicates replay the first answer; a different payload gets `409 PAYLOAD_MISMATCH`. Holds the ledger: available balances, holds, freezes, analyst capacity per Dhaka clock hour, analyst verdicts, confirmed fraud payees. |
| Decision pipeline | `src/byte_city/session.py` | Money in → frozen → funds → rule engine → hold capacity → freeze → apply and store (Problem Statement §10.2). |
| Facts and features | `src/byte_city/facts.py`, `keywords.py` | Every keyword of the Rule Language table. Features are one declarative row each (types, key, window, aggregation, whether the current event counts, empty value) interpreted by one function. |
| Rule evaluator | `src/byte_city/evaluator.py` | Exact condition semantics: strict JSON types (a boolean is never a number), missing facts make every leaf false except `is_missing`, NFC and lower-case `contains_any`, priority then id ordering, stop rules. |
| Rule compiler | `src/byte_city/compiler/` | Turns each rule's English text into a condition tree with an LLM (OpenRouter), guided by the published desk conventions and the keyword table. The outcome (decision, reason, freeze, stop) is parsed deterministically from its fixed vocabulary; the condition is validated, sanity-checked (every number and quoted string must appear), and cached per exact text on disk. Rules compile in the background right after the ACK, so the ACK is instant. |

Design notes: [`DESIGN.md`](DESIGN.md).

## Run locally

```bash
uv sync
cp .env.example .env        # put OPENROUTER_API_KEY in it
uv run uvicorn byte_city.app:app --port 8000 --workers 1
uv run pytest -q            # unit and scenario tests
uv run python scripts/replay.py problem_set/Night_Watch_Night_0.json http://127.0.0.1:8000
```

Run it with one worker: the state of every night lives in the process's memory.

## Testing

- `uv run pytest -q`: ~950 unit and scenario tests (validation, ordering, idempotency, ledger, facts, evaluator,
  compiler parsing), including an independent spec-audit suite (`tests/test_audit_*.py`).
- `scripts/replay.py <night.json> <base_url>`: replays a night in the grader's delivery format (sequential and
  out-of-order waves, delays) and diffs every graded field. Nights: `problem_set/Night_Watch_Night_0.json` and
  four hand-derived end-to-end nights in `tests/nights/` (77 deliveries: multi-rule rulesets, priority ties, disabled
  rules, mid-night rule updates, holds, verdicts, freezes, hold capacity, lost/late/duplicate/invalid events).
- `tests/run_compiler_corpus.py` (88 rules) and `tests/run_holdout.py` (74 blind rules written without seeing the
  prompt) measure the rule compiler against expected condition trees through the real LLM.

## Deploy

An AWS EC2 t3.small (ap-south-1) runs Docker Compose: the app container plus Caddy, which terminates HTTPS with
automatic Let's Encrypt certificates. `scripts/deploy.sh` ships exactly the committed `HEAD` (`git archive`), writes
the deployed commit to `DEPLOYED_SHA`, and rebuilds.

## Tech stack

Python 3.13, FastAPI, Uvicorn (uvloop, httptools), httpx, orjson, pytest, Docker, Caddy, AWS EC2.
LLM: OpenRouter (model configurable with `OPENROUTER_MODELS`).

## AI tools used

- **Claude Code** (Anthropic, Claude Opus 5.5 and Sonnet 5.5 subagents): planning, writing code and tests, review, deployment.
- **LLM at runtime**: rule texts are compiled to exact rules through the OpenRouter API (see `src/byte_city/compiler/`).

## Credits

Open-source libraries: FastAPI, Starlette, Uvicorn, uvloop, httptools, httpx, orjson, pytest, pytest-asyncio, uv.
Infrastructure: Caddy, Docker, Let's Encrypt, sslip.io.
