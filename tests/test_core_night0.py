import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import replay  # noqa: E402

NIGHT0 = ROOT / "problem_set" / "Night_Watch_Night_0.json"

pytestmark = pytest.mark.asyncio


async def test_night0_file_order(client):
    night = json.loads(NIGHT0.read_text())
    results = await replay.replay(night, client, "t1", verbose=False)
    bad = [(r["seq"], r["diffs"]) for r in results if not r["ok"]]
    assert not bad, bad
    assert len(results) == 7


async def test_night0_wave_order_4_before_3(client):
    night = json.loads(NIGHT0.read_text())
    results = await replay.replay(night, client, "t2", wave_order=True, verbose=False)
    bad = [(r["seq"], r["diffs"]) for r in results if not r["ok"]]
    assert not bad, bad


async def test_night0_exact_hold_body(client):
    night = json.loads(NIGHT0.read_text())
    await replay.replay(night, client, "t3", verbose=False)
    ev = next(d["event"] for d in night["deliveries"] if d["event"]["seq"] == 6)
    ev["session_id"] += "-t3"
    r = await client.post("/decide", json=ev)
    body = r.json()
    assert list(body) == ["decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts", "explanation"]
    assert body["explanation"] == next(d["body"] for d in night["deliveries"] if d["event"]["seq"] == 6)["explanation"]


async def test_compare_is_strict():
    assert replay.compare(200, {"facts": {"a": True}}, 200, {"facts": {"a": 1}})
    assert not replay.compare(200, {"balance_after": None}, 200, {})
    assert not replay.compare(409, {"error": "STALE_SEQ"}, 409, {"error": "STALE_SEQ"})
    assert replay.compare(409, {"error": "STALE_SEQ"}, 409, {"error": "PAYLOAD_MISMATCH"})
