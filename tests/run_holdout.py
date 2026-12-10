"""Blind holdout: compile tests/holdout_corpus.json through the real LLM and compare semantically.

  uv run python tests/run_holdout.py [--batch 6] [--only H01,H02]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from byte_city.keywords import KNOWN_FACTS  # noqa: E402


def canon(c):
    """Canonical, order-insensitive, flattened form of a condition."""
    if "fact" in c:
        f = c["fact"]
        if f not in KNOWN_FACTS:
            f = "<undefined>"
        if c["op"] == "is_missing":
            return ("leaf", f, "is_missing", None)
        return ("leaf", f, c["op"], json.dumps(c.get("value"), sort_keys=True, ensure_ascii=False))
    if "not" in c:
        return ("not", canon(c["not"]))
    for kind in ("all", "any"):
        if kind in c:
            kids = []
            for k in c[kind]:
                ck = canon(k)
                if ck[0] == kind:
                    kids.extend(ck[1])
                else:
                    kids.append(ck)
            return (kind, tuple(sorted(kids, key=repr)))
    raise ValueError(f"bad condition {c}")


def norm(rule):
    t = rule["then"]
    return (canon(rule["when"]),
            (t.get("decision"), t.get("reason"), bool(t.get("freeze", False))),
            bool(rule["stop"]))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=6)
    ap.add_argument("--only")
    a = ap.parse_args()
    try:
        from byte_city.compiler import llm
        llm.load_dotenv()
    except Exception:
        pass
    from byte_city.compiler import compile_texts

    corpus = json.loads((ROOT / "tests" / "holdout_corpus.json").read_text(encoding="utf-8"))
    if a.only:
        ids = set(a.only.split(","))
        corpus = [c for c in corpus if c["id"] in ids]

    async def run():
        ok, fails = 0, []
        t0 = time.monotonic()
        for i in range(0, len(corpus), a.batch):
            batch = corpus[i:i + a.batch]
            res = await compile_texts([c["text"] for c in batch], use_cache=False)
            for c in batch:
                got = res.get(c["text"])
                good = got is not None and norm(got) == norm(c["expected"])
                ok += good
                if not good:
                    fails.append((c, got))
            print(f"batch {i // a.batch + 1} done", flush=True)
        for c, got in fails:
            print(f"\n--- {c['id']}: {c['text']}")
            if c.get("note"):
                print("  note    :", c["note"])
            print("  expected:", json.dumps(c["expected"], ensure_ascii=False))
            print("  got     :", json.dumps(got, ensure_ascii=False) if got else None)
        print(f"\nACCURACY {ok}/{len(corpus)} = {100 * ok / max(1, len(corpus)):.1f}%  ({time.monotonic() - t0:.0f}s)")

    asyncio.run(run())


if __name__ == "__main__":
    main()
