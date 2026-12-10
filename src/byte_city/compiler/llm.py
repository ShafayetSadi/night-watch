"""OpenAI-compatible chat-completions transport over httpx, with a model/provider chain.

Chain = ordered list of Endpoint(provider, model).  Providers are configured by env vars and
tried in LLM_ORDER (default "openrouter,gemini,groq"); providers without a key are skipped.
OpenRouter can have several models (OPENROUTER_MODELS="slug[@effort],slug2,..."), tried in order.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

import httpx

log = logging.getLogger("byte_city.compiler")

_BASES = {
    "openrouter": "https://openrouter.ai/api/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "groq": "https://api.groq.com/openai/v1",
}
_KEYS = {"openrouter": "OPENROUTER_API_KEY", "gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY"}
DEFAULT_OPENROUTER_MODELS = "google/gemini-2.5-flash-lite,anthropic/claude-haiku-5.5,openai/gpt-5.4-mini@none,openai/gpt-4.1-mini"


class LLMError(Exception):
    pass


@dataclass(frozen=True)
class Endpoint:
    provider: str
    model: str
    base_url: str
    api_key: str
    effort: str = ""  # reasoning effort ("low"/"medium"/"high"/"none") or ""

    @property
    def name(self) -> str:
        return f"{self.provider}:{self.model}"


@dataclass
class Stats:
    calls: int = 0
    failures: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    by_model: dict = field(default_factory=dict)

    def add(self, ep: Endpoint, usage: dict, latency: float) -> None:
        self.calls += 1
        pt = int(usage.get("prompt_tokens") or 0)
        ct = int(usage.get("completion_tokens") or 0)
        cost = usage.get("cost")
        if cost is None:
            cost = _estimate_cost(ep.model, pt, ct)
        self.prompt_tokens += pt
        self.completion_tokens += ct
        self.cost_usd += float(cost or 0.0)
        m = self.by_model.setdefault(ep.name, {"calls": 0, "cost": 0.0, "latency": 0.0})
        m["calls"] += 1
        m["cost"] += float(cost or 0.0)
        m["latency"] += latency
        log.info("llm %s %.2fs in=%d out=%d cost=$%.5f (total $%.4f)", ep.name, latency, pt, ct,
                 float(cost or 0.0), self.cost_usd)


STATS = Stats()

# rough $/M tokens (in, out) used only when the response carries no cost
_PRICES = {
    "openai/gpt-oss-120b": (0.09, 0.36),
    "qwen/qwen3-235b-a22b-2507": (0.09, 0.55),
    "deepseek/deepseek-chat-v3.1": (0.25, 0.95),
    "google/gemini-2.5-flash-lite": (0.10, 0.40),
    "anthropic/claude-haiku-5.5": (0.10, 0.50),
    "openai/gpt-5.4-mini": (0.25, 2.00),
    "openai/gpt-4.1-mini": (0.40, 1.60),
}


def _estimate_cost(model: str, pt: int, ct: int) -> float:
    pin, pout = _PRICES.get(model, (0.3, 1.0))
    return (pt * pin + ct * pout) / 1e6


# ---------------------------------------------------------------- env / config

_env_loaded = False


def load_dotenv() -> None:
    """Tiny .env loader: looks in cwd and the repo root; never overrides real env vars."""
    global _env_loaded
    if _env_loaded:
        return
    _env_loaded = True
    cands = [Path.cwd()]
    here = Path(__file__).resolve()
    cands += list(here.parents)[:5]
    seen = set()
    for d in cands:
        p = d / ".env"
        if p in seen or not p.is_file():
            continue
        seen.add(p)
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:]
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                os.environ.setdefault(k, v)
        except OSError:
            pass


def _parse_models(spec: str) -> list[tuple[str, str]]:
    out = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "@" in part:
            m, e = part.rsplit("@", 1)
        else:
            m, e = part, ""
        out.append((m.strip(), e.strip()))
    return out


def endpoints() -> list[Endpoint]:
    load_dotenv()
    order = [x.strip().lower() for x in os.environ.get("LLM_ORDER", "openrouter,gemini,groq").split(",") if x.strip()]
    eps: list[Endpoint] = []
    for prov in order:
        key = os.environ.get(_KEYS.get(prov, ""), "").strip()
        if prov not in _BASES or not key:
            continue
        base = os.environ.get(prov.upper() + "_BASE_URL", _BASES[prov]).rstrip("/")
        if prov == "openrouter":
            spec = os.environ.get("OPENROUTER_MODELS") or os.environ.get("OPENROUTER_MODEL") or DEFAULT_OPENROUTER_MODELS
            default_effort = os.environ.get("OPENROUTER_REASONING", "")
        elif prov == "gemini":
            spec = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
            default_effort = os.environ.get("GEMINI_REASONING", "")
        else:
            spec = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
            default_effort = os.environ.get("GROQ_REASONING", "")
        for model, eff in _parse_models(spec):
            eps.append(Endpoint(prov, model, base, key, eff or default_effort))
    return eps


def timeout_for(n_rules: int) -> float:
    base = float(os.environ.get("LLM_TIMEOUT", "6"))
    return min(base + 0.5 * max(0, n_rules - 1), float(os.environ.get("LLM_TIMEOUT_MAX", "14")))


# ---------------------------------------------------------------- transport

# transport(endpoint, messages, timeout) -> (content_text, usage_dict).  Tests replace it.
Transport = Callable[[Endpoint, list, float], Awaitable[tuple[str, dict]]]
_transport_override: Transport | None = None


def set_transport(fn: Transport | None) -> None:
    global _transport_override
    _transport_override = fn


_client: httpx.AsyncClient | None = None
_client_loop = None
_sem: asyncio.Semaphore | None = None
_sem_loop = None
_no_json_mode: set[str] = set()


def _get_client() -> httpx.AsyncClient:
    global _client, _client_loop
    loop = asyncio.get_running_loop()
    if _client is None or _client_loop is not loop or _client.is_closed:
        _client = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=320, max_keepalive_connections=64, keepalive_expiry=60)
        )
        _client_loop = loop
    return _client


def _get_sem() -> asyncio.Semaphore:
    global _sem, _sem_loop
    loop = asyncio.get_running_loop()
    limit = max(1, int(os.environ.get("LLM_MAX_CONCURRENCY", "256")))
    if _sem is None or _sem_loop is not loop:
        _sem = asyncio.Semaphore(limit)
        _sem_loop = loop
    return _sem


async def aclose_client() -> None:
    global _client, _client_loop
    client = _client
    _client = None
    _client_loop = None
    if client is not None and not client.is_closed:
        await client.aclose()


async def http_transport(ep: Endpoint, messages: list, timeout: float) -> tuple[str, dict]:
    t0 = time.monotonic()
    body: dict = {"model": ep.model, "messages": messages, "temperature": 0, "max_tokens": 2048}
    if ep.name not in _no_json_mode:
        body["response_format"] = {"type": "json_object"}
    if ep.provider == "openrouter":
        body["usage"] = {"include": True}
        if ep.model.startswith("anthropic/") and messages and messages[0].get("role") == "system" \
                and isinstance(messages[0].get("content"), str):
            # Prompt caching: the ~4k-token system prompt is identical on every call.
            body["messages"] = [{"role": "system", "content": [
                {"type": "text", "text": messages[0]["content"], "cache_control": {"type": "ephemeral"}}]}
            ] + list(messages[1:])
        if ep.effort:
            body["reasoning"] = {"effort": ep.effort} if ep.effort != "none" else {"enabled": False}
        sort = os.environ.get("OPENROUTER_SORT", "")
        if sort:
            body["provider"] = {"sort": sort}
    elif ep.effort:
        body["reasoning_effort"] = ep.effort
    headers = {"Authorization": f"Bearer {ep.api_key}", "Content-Type": "application/json"}
    client = _get_client()
    url = ep.base_url + "/chat/completions"
    sem = _get_sem()

    r: httpx.Response | None = None
    for attempt in range(2):
        rem = timeout - (time.monotonic() - t0)
        if rem <= 0.1:
            raise LLMError(f"{ep.name} timeout {timeout:.1f}s")
        async with sem:
            r = await client.post(url, json=body, headers=headers, timeout=rem)
            if r.status_code == 400:
                err_l = r.text.lower()
                if "response_format" in err_l or "json_object" in err_l or "json mode" in err_l:
                    _no_json_mode.add(ep.name)
                    if "response_format" in body:
                        body.pop("response_format", None)
                        rem2 = timeout - (time.monotonic() - t0)
                        if rem2 > 0.1:
                            r = await client.post(url, json=body, headers=headers, timeout=rem2)
        if r.status_code in (429, 502, 503) and attempt == 0:
            rem = timeout - (time.monotonic() - t0)
            if rem >= 1.5:
                await asyncio.sleep(0.2 + random.uniform(0.0, 0.25))
                continue
        break
    assert r is not None
    if r.status_code != 200:
        raise LLMError(f"{ep.name} HTTP {r.status_code}: {r.text[:200]}")
    data = r.json()
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise LLMError(f"{ep.name} bad response shape: {str(data)[:200]}")
    if not content:
        raise LLMError(f"{ep.name} empty content")
    return content, (data.get("usage") or {})


_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.I)


def _reject_nonfinite(tok: str):
    raise ValueError(f"non-finite JSON constant {tok!r}")


def extract_json(text: str):
    """Parse model output into a JSON value, stripping ``` fences / surrounding prose."""
    t = _FENCE.sub("", text.strip())
    try:
        return json.loads(t, parse_constant=_reject_nonfinite)
    except ValueError:
        pass
    # last resort: the outermost {...} or [...]
    for o, c in (("{", "}"), ("[", "]")):
        i, j = t.find(o), t.rfind(c)
        if 0 <= i < j:
            try:
                return json.loads(t[i:j + 1], parse_constant=_reject_nonfinite)
            except ValueError:
                continue
    raise LLMError("unparseable JSON from model")


async def call_one(ep: Endpoint, messages: list, timeout: float, shape_ok: Callable | None = None):
    """One call to one endpoint -> parsed JSON. Raises LLMError on any failure."""
    t0 = time.monotonic()
    tr = _transport_override or http_transport
    try:
        content, usage = await asyncio.wait_for(tr(ep, messages, timeout), timeout)
    except asyncio.TimeoutError:
        STATS.failures += 1
        raise LLMError(f"{ep.name} timeout {timeout:.1f}s")
    except LLMError:
        STATS.failures += 1
        raise
    except Exception as e:  # network errors etc.
        STATS.failures += 1
        raise LLMError(f"{ep.name} {type(e).__name__}: {e}")
    STATS.add(ep, usage or {}, time.monotonic() - t0)
    try:
        parsed = extract_json(content)
        if shape_ok is not None:
            shape_ok(parsed)
    except LLMError:
        STATS.failures += 1
        raise
    return parsed


async def race(eps: list[Endpoint], messages: list, timeout: float, hedge: float | None = None,
               shape_ok: Callable | None = None, deadline: float | None = None):
    """Try endpoints in order; start the next one on failure, or after `hedge` seconds of waiting
    (running concurrently). First valid answer wins. Returns (endpoint, parsed)."""
    if not eps:
        raise LLMError("no LLM endpoint configured (set OPENROUTER_API_KEY / GEMINI_API_KEY / GROQ_API_KEY)")
    if hedge is None:
        hedge = float(os.environ.get("LLM_HEDGE_S", "3.5"))
    if deadline is None:
        deadline = time.monotonic() + max(timeout, 1.0) + 1.5
    pending: dict[asyncio.Task, Endpoint] = {}
    idx = 0
    errors: list[str] = []

    def launch():
        nonlocal idx
        rem = deadline - time.monotonic()
        if idx >= len(eps) or rem <= 0.1:
            return False
        ep = eps[idx]
        idx += 1
        pending[asyncio.ensure_future(call_one(ep, messages, min(timeout, rem), shape_ok))] = ep
        return True

    launch()
    try:
        while pending:
            rem = deadline - time.monotonic()
            if rem <= 0:
                errors.append("overall race deadline reached")
                break
            wait_for = min(hedge, rem) if (idx < len(eps) and hedge > 0) else rem
            done, _ = await asyncio.wait(list(pending), timeout=max(0.01, wait_for), return_when=asyncio.FIRST_COMPLETED)
            if not done:
                if deadline - time.monotonic() <= 0:
                    errors.append("overall race deadline reached")
                    break
                if not launch() and not pending:
                    break
                continue
            for t in done:
                ep = pending.pop(t)
                try:
                    return ep, t.result()
                except Exception as e:
                    errors.append(str(e))
                    log.warning("llm failed: %s", e)
            if not pending and idx < len(eps):
                launch()
    finally:
        for t in list(pending):
            t.add_done_callback(lambda fut: fut.exception() if not fut.cancelled() else None)
            if not t.done():
                t.cancel()
    raise LLMError("all endpoints failed: " + " | ".join(errors))
