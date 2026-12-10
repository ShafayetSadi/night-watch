#!/usr/bin/env python
"""Replay a Night JSON file against a running service and diff the graded fields.

    uv run python scripts/replay.py problem_set/Night_Watch_Night_0.json http://localhost:8000 [--session-suffix X]

Consecutive deliveries with wave "seq" are sent one at a time (awaiting each response). Deliveries of an "ooo" wave
that share a "block" number are sent concurrently, in file order, with a ~20 ms stagger. Exit status is non-zero if
any delivery differs from its expected response.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import sys
import time
import uuid

import httpx

STAGGER_S = 0.020


def same(a: object, b: object) -> bool:
    """Strict equality: bool is not int, int is not float, containers compared element by element."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def compare(exp_status: int, exp_body: dict, status: int, body: object) -> list[str]:
    """List of human-readable differences (empty means pass)."""
    diffs: list[str] = []
    if status != exp_status:
        diffs.append(f"status: expected {exp_status}, got {status}")
    if not isinstance(body, dict):
        diffs.append(f"body is not an object: {body!r}")
        return diffs
    if exp_status != 200 or "error" in exp_body:
        if body.get("error") != exp_body.get("error"):
            diffs.append(f"error: expected {exp_body.get('error')!r}, got {body.get('error')!r}")
        return diffs
    if status != 200:
        return diffs
    for key in ("decision", "reason_codes", "matched_rules", "actions"):
        if not same(body.get(key), exp_body.get(key)):
            diffs.append(f"{key}: expected {exp_body.get(key)!r}, got {body.get(key)!r}")
    if not same(body.get("balance_after"), exp_body.get("balance_after")):
        diffs.append(f"balance_after: expected {exp_body.get('balance_after')!r}, got {body.get('balance_after')!r}")
    got_facts = body.get("facts") or {}
    for name in exp_body.get("facts_absent") or []:  # optional: facts that must NOT be reported (e.g. disabled rules)
        if name in got_facts:
            diffs.append(f"facts[{name}]: must be absent, got {got_facts[name]!r}")
    exp_facts = exp_body.get("facts")
    if exp_facts is not None:
        for name, want in exp_facts.items():
            got = got_facts.get(name)
            if not same(got, want):
                diffs.append(f"facts[{name}]: expected {want!r}, got {got!r}")
        for name in got_facts:
            if name not in exp_facts:
                diffs.append(f"facts[{name}]: unexpected extra fact {got_facts[name]!r}")
    return diffs


def build_groups(deliveries: list[dict]) -> list[list[dict]]:
    """Split deliveries into groups: a single sequential delivery, or a concurrent ooo block."""
    groups: list[list[dict]] = []
    for d in deliveries:
        if d.get("wave") == "ooo" and groups and groups[-1][0].get("wave") == "ooo" and groups[-1][0].get("block") == d.get("block"):
            groups[-1].append(d)
        else:
            groups.append([d])
    return groups


async def _send(client: httpx.AsyncClient, url: str, event: dict) -> tuple[int, object, float]:
    t0 = time.monotonic()
    try:
        r = await client.post(url, json=event, timeout=8.0)
    except Exception as exc:  # noqa: BLE001
        return 0, f"request failed: {exc!r}", time.monotonic() - t0
    try:
        body = r.json()
    except ValueError:
        body = r.text
    return r.status_code, body, time.monotonic() - t0


async def replay(night: dict, client: httpx.AsyncClient, suffix: str, url: str = "/decide",
                 wave_order: bool = False, verbose: bool = True) -> list[dict]:
    """Replay a night; returns one result dict per delivery: {seq, ok, diffs, status, body, elapsed}."""
    deliveries = copy.deepcopy(night["deliveries"])
    for d in deliveries:
        d["event"]["session_id"] = f"{d['event']['session_id']}-{suffix}"
    results: list[dict] = []

    async def one(d: dict, delay: float) -> dict:
        delay += d.get("delay_ms", 0) / 1000.0  # optional: e.g. a late copy of a lost event, sent >= 4 s later
        if delay:
            await asyncio.sleep(delay)
        status, body, elapsed = await _send(client, url, d["event"])
        diffs = compare(d["status"], d["body"], status, body)
        res = {"seq": d["event"]["seq"], "type": d["event"]["type"], "ok": not diffs, "diffs": diffs,
               "status": status, "body": body, "elapsed": elapsed, "wave": d.get("wave")}
        if verbose:
            tag = "PASS" if res["ok"] else "FAIL"
            print(f"[{tag}] seq={res['seq']:<3} {res['type']:<16} {status} {elapsed * 1000:7.0f}ms")
            for diff in diffs:
                print(f"        - {diff}")
        return res

    for group in build_groups(deliveries):
        if len(group) == 1:
            results.append(await one(group[0], 0.0))
            continue
        if wave_order:
            orders = [w.get("order") for w in night.get("waves", []) if w.get("kind") == "ooo"]
            idx = group[0].get("block", 0)
            if idx < len(orders) and orders[idx]:
                pos = {s: i for i, s in enumerate(orders[idx])}
                group = sorted(group, key=lambda d: pos.get(d["event"]["seq"], len(pos)))
        tasks = [asyncio.create_task(one(d, i * STAGGER_S)) for i, d in enumerate(group)]
        results.extend(await asyncio.gather(*tasks))
    return results


async def _main(args: argparse.Namespace) -> int:
    with open(args.night, encoding="utf-8") as fh:
        night = json.load(fh)
    suffix = args.session_suffix or uuid.uuid4().hex[:6]
    base = args.base_url.rstrip("/")
    async with httpx.AsyncClient(base_url=base) as client:
        results = await replay(night, client, suffix, wave_order=args.wave_order)
    failed = [r for r in results if not r["ok"]]
    print(f"\n{len(results) - len(failed)}/{len(results)} deliveries passed (night {night.get('night')}, suffix {suffix})")
    return 1 if failed else 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("night", help="path to a Night JSON file")
    ap.add_argument("base_url", help="e.g. http://localhost:8000")
    ap.add_argument("--session-suffix", default=None, help="suffix appended to session_id (default: random)")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--wave-order", dest="wave_order", action="store_true", default=True,
                       help="send ooo blocks in waves[].order (default)")
    group.add_argument("--file-order", dest="wave_order", action="store_false",
                       help="send ooo blocks in file order instead of waves[].order")
    sys.exit(asyncio.run(_main(ap.parse_args())))


if __name__ == "__main__":
    main()
