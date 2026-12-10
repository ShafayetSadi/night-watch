"""FastAPI app: GET /health, POST /decide (own validation, own error codes)."""

from __future__ import annotations

import logging

import orjson
from fastapi import FastAPI, Request
from fastapi.responses import Response

from . import session as sess_mod
from . import timeutil, validation

log = logging.getLogger("byte_city.app")

app = FastAPI(title="Night Watch", docs_url=None, redoc_url=None, openapi_url=None)


class _JSON(Response):
    media_type = "application/json"

    def render(self, content) -> bytes:
        return orjson.dumps(content)


def _err(status: int, code: str) -> _JSON:
    return _JSON({"error": code}, status_code=status)


@app.get("/health")
async def health() -> _JSON:
    return _JSON({"status": "ok"})


@app.post("/decide")
async def decide(request: Request) -> _JSON:
    raw = await request.body()
    try:
        d = orjson.loads(raw)
    except Exception:
        return _err(400, "MALFORMED_JSON")
    if type(d) is not dict:
        return _err(400, "MALFORMED_JSON")

    code = validation.validate_envelope(d)
    if code:
        return _err(400, code)

    is_start = d["type"] == "SESSION_START"
    session = sess_mod.get_session(d["session_id"])
    if session is None and not is_start:
        return _err(400, "UNKNOWN_SESSION")

    code = validation.validate_fields(d)
    if code:
        return _err(400, code)
    if session is not None:
        code = validation.check_accounts(d, session.accounts)
        if code:
            return _err(400, code)

    key = sess_mod.payload_key(d)
    ev = dict(d)
    ev["_t"] = timeutil.parse_ts(d["ts"])
    if session is None:
        # re-check: another request may have created it while we validated (no awaits above, so cannot, but be safe)
        session = sess_mod.get_session(d["session_id"]) or sess_mod.create_session(d["session_id"], d)
    try:
        status, body = await session.submit(ev, key)
    except Exception:
        log.exception("submit failed")
        return _err(500, "INTERNAL_ERROR")
    return _JSON(body, status_code=status)
