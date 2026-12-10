"""FastAPI app: GET /health, POST /decide (own validation, own error codes)."""

from __future__ import annotations

import json
import logging
import os
from contextlib import asynccontextmanager

import orjson
from fastapi import FastAPI, Request
from fastapi.responses import Response

from . import session as sess_mod
from . import timeutil, validation

log = logging.getLogger("byte_city.app")


def _configure_logging() -> None:
    pkg_log = logging.getLogger("byte_city")
    if not pkg_log.handlers and not logging.getLogger().handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        pkg_log.addHandler(handler)
        pkg_log.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _configure_logging()
    from .compiler import core as compiler_core, llm

    cache = compiler_core.get_cache()
    eps = llm.endpoints()
    log.info("Night Watch ready: cache=%d endpoints=%s", len(cache.mem), [e.name for e in eps])
    try:
        yield
    finally:
        try:
            cache.save()
        except Exception:
            log.exception("cache save on shutdown failed")
        try:
            await llm.aclose_client()
        except Exception:
            log.exception("llm client close on shutdown failed")


app = FastAPI(title="Night Watch", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


class _JSON(Response):
    media_type = "application/json"

    def render(self, content) -> bytes:
        try:
            return orjson.dumps(content)
        except TypeError:
            return json.dumps(content, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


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
