"""Compile tests/compiler_corpus.json through the real LLM and report exact (semantic) AST matches + latency.

  uv run python tests/run_compiler_corpus.py [--provider openrouter] [--models a,b] [--batch 6] [--mode single|vote]
                                              [--limit N] [--only C05,C07] [--show-ok]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", help="LLM_ORDER override, e.g. openrouter or gemini,groq")
    ap.add_argument("--models", help="OPENROUTER_MODELS override (comma separated, slug[@effort])")
    ap.add_argument("--batch", type=int, default=6, help="rules per LLM request (like one ruleset)")
    ap.add_argument("--mode", choices=["single", "vote"])
    ap.add_argument("--limit", type=int)
    ap.add_argument("--only", help="comma separated corpus ids")
    ap.add_argument("--show-ok", action="store_true")
    ap.add_argument("--serial", action="store_true", help="run batches one after another (default: sequential too, to be frugal)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    from byte_city.compiler import llm
    llm.load_dotenv()
    if a.provider:
        os.environ["LLM_ORDER"] = a.provider
    if a.models:
        os.environ["OPENROUTER_MODELS"] = a.models
    if a.mode:
        os.environ["COMPILE_MODE"] = a.mode
    os.environ["COMPILE_CHUNK"] = "1000"
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING, format="%(levelname)s %(message)s")

    from byte_city.compiler import compile_texts
    from byte_city.compiler.core import reset_cache
    from byte_city.compiler.validate import canonical_rule, semantic

    corpus = json.loads((ROOT / "tests" / "compiler_corpus.json").read_text(encoding="utf-8"))
    if a.only:
        ids = set(a.only.split(","))
        corpus = [c for c in corpus if c["id"] in ids]
    if a.limit:
        corpus = corpus[:a.limit]
    eps = llm.endpoints()
    print("chain:", [e.name + (f"@{e.effort}" if e.effort else "") for e in eps], "mode:", os.environ.get("COMPILE_MODE", "vote"))
    if not eps:
        sys.exit("no LLM key configured")

    def norm(rule):
        r = {"when": semantic(rule["when"]), "then": rule["then"], "stop": rule["stop"]}
        return canonical_rule(r)

    async def run():
        reset_cache(None)  # no seeds, no disk
        ok = 0
        lat = []
        fails = []
        for i in range(0, len(corpus), a.batch):
            batch = corpus[i:i + a.batch]
            t0 = time.monotonic()
            res = await compile_texts([c["text"] for c in batch], use_cache=False)
            dt = time.monotonic() - t0
            lat.append(dt)
            for c in batch:
                got = res.get(c["text"])
                good = got is not None and norm(got) == norm(c["expected"])
                ok += good
                if not good:
                    fails.append((c, got))
                if a.show_ok or not good:
                    print(("OK   " if good else "FAIL ") + c["id"], c.get("note", ""))
            print(f"  batch {i // a.batch + 1}: {len(batch)} rules in {dt:.2f}s")
        print()
        for c, got in fails:
            print(f"--- {c['id']}: {c['text']}")
            print("  expected:", json.dumps(c["expected"], ensure_ascii=False))
            print("  got     :", json.dumps(got, ensure_ascii=False) if got else None)
        print(f"\nACCURACY {ok}/{len(corpus)} = {100 * ok / max(1, len(corpus)):.1f}%")
        if lat:
            s = sorted(lat)
            print(f"latency per batch of {a.batch}: mean {sum(lat) / len(lat):.2f}s  median {s[len(s) // 2]:.2f}s  max {s[-1]:.2f}s")
        st = llm.STATS
        print(f"LLM calls {st.calls} (failures {st.failures}); tokens in {st.prompt_tokens} out {st.completion_tokens}; cost ${st.cost_usd:.4f}")
        for k, v in st.by_model.items():
            print(f"   {k}: calls {v['calls']} cost ${v['cost']:.4f} avg latency {v['latency'] / max(1, v['calls']):.2f}s")

    asyncio.run(run())


if __name__ == "__main__":
    main()
