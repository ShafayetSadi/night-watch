"""Offline tests of the compiler pipeline with a fake LLM transport (no network)."""
import asyncio
import json
from pathlib import Path

import pytest

import byte_city.compiler as comp
from byte_city.compiler import core, llm


@pytest.fixture(autouse=True)
def _batched_chunks(monkeypatch):
    """These tests count LLM calls for batched requests; production default is one rule per request."""
    monkeypatch.setenv("COMPILE_CHUNK", "8")


CORPUS = json.loads((Path(__file__).parent / "compiler_corpus.json").read_text(encoding="utf-8"))
BY_TEXT = {c["text"]: c["expected"] for c in CORPUS}


class Fake:
    """Oracle LLM: answers from the corpus; behaviours can be tweaked per test."""

    def __init__(self):
        self.calls = []          # (endpoint name, [texts], has_hint)
        self.mutate = None       # fn(ep, texts, items) -> items
        self.raw = None          # fn(ep, texts) -> raw string, overrides everything
        self.fail = set()        # model slugs that raise
        self.delay = 0.0

    async def __call__(self, ep, messages, timeout):
        user = messages[-1]["content"]
        texts = json.loads(user.split("\n\n")[0])["rules"]
        self.calls.append((ep.model, texts, "\n\n" in user))
        if self.delay:
            await asyncio.sleep(self.delay)
        if ep.model in self.fail:
            raise llm.LLMError("boom")
        if self.raw:
            return self.raw(ep, texts), {}
        items = [{"i": i, **BY_TEXT[t]} for i, t in enumerate(texts)]
        if self.mutate:
            items = self.mutate(ep, texts, items)
        return json.dumps({"rules": items}), {"prompt_tokens": 10, "completion_tokens": 5}


@pytest.fixture(autouse=True)
def _clear_override():
    """tests/conftest.py installs a compiler override for the core tests; these tests use the real compiler."""
    comp.set_compiler_override(None)
    yield
    comp.set_compiler_override(None)


@pytest.fixture
def fake(monkeypatch, tmp_path):
    llm._env_loaded = True  # never read the real .env
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("LLM_ORDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_MODELS", "m1")
    monkeypatch.setenv("COMPILE_MODE", "single")
    monkeypatch.setenv("COMPILE_CACHE", str(tmp_path / "cache.json"))
    for k in ("GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    f = Fake()
    llm.set_transport(f)
    core.reset_cache(str(tmp_path / "cache.json"))
    yield f
    llm.set_transport(None)
    comp.set_compiler_override(None)
    core.reset_cache(None)


def T(i):  # i-th corpus text
    return CORPUS[i]["text"]


def ruleset(items, version="R-1"):
    return {"version": version, "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": rid, "priority": pr, "enabled": en, "text": tx} for rid, pr, en, tx in items]}


def run(coro):
    return asyncio.run(coro)


def test_compile_ruleset_basic_order_and_enabled_only(fake):
    rs = ruleset([("B", 20, True, T(3)), ("A", 20, True, T(4)), ("Z", 5, True, T(5)), ("OFF", 1, False, T(6)),
                  ("a", 20, True, T(7))])
    out = run(comp.compile_ruleset(rs))
    assert [r["id"] for r in out["rules"]] == ["Z", "A", "B", "a"]  # (priority, id) by code point
    assert out["failed"] is False and out["version"] == "R-1" and out["default"] == rs["default"]
    assert all(set(r) == {"id", "priority", "when", "then", "stop"} for r in out["rules"])
    assert len(fake.calls) == 1                       # ONE batched request
    assert T(6) not in fake.calls[0][1]               # disabled rule never compiled
    r = {x["id"]: x for x in out["rules"]}
    assert r["Z"]["when"] == CORPUS[5]["expected"]["when"]
    assert r["Z"]["then"] == CORPUS[5]["expected"]["then"]


def test_cache_hit_no_second_call_and_disk_persistence(fake, tmp_path):
    rs = ruleset([("A", 1, True, T(3)), ("B", 2, True, T(4))])
    run(comp.compile_ruleset(rs))
    assert len(fake.calls) == 1
    run(comp.compile_ruleset(rs))
    assert len(fake.calls) == 1
    data = json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))
    assert set(data["rules"]) == {T(3), T(4)}
    # "restart": fresh cache object loads from disk
    core.reset_cache(str(tmp_path / "cache.json"))
    out = run(comp.compile_ruleset(rs))
    assert len(fake.calls) == 1 and len(out["rules"]) == 2
    assert not list(tmp_path.glob(".cc_*"))           # atomic write leaves no temp files


def test_concurrent_compiles_share_one_inflight_call(fake):
    fake.delay = 0.1
    rs = ruleset([("A", 1, True, T(3)), ("B", 2, True, T(4))])

    async def both():
        return await asyncio.gather(comp.compile_ruleset(rs), comp.compile_ruleset(rs), comp.compile_ruleset(rs))

    outs = run(both())
    assert len(fake.calls) == 1
    assert all(len(o["rules"]) == 2 for o in outs)


def test_only_uncached_texts_are_sent(fake):
    run(comp.compile_ruleset(ruleset([("A", 1, True, T(3))])))
    run(comp.compile_ruleset(ruleset([("A", 1, True, T(3)), ("B", 2, True, T(4))])))
    assert fake.calls[1][1] == [T(4)]


def test_fenced_json_and_prose_is_parsed(fake):
    def raw(ep, texts):
        items = [{"i": i, **BY_TEXT[t]} for i, t in enumerate(texts)]
        return "Sure!\n```json\n" + json.dumps({"rules": items}) + "\n```"
    fake.raw = raw
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(3))])))
    assert len(out["rules"]) == 1


def test_bare_array_response(fake):
    fake.raw = lambda ep, texts: json.dumps([BY_TEXT[t] for t in texts])
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(3)), ("B", 2, True, T(4))])))
    assert len(out["rules"]) == 2


def test_outcome_regex_overrides_wrong_llm_outcome(fake):
    def mutate(ep, texts, items):
        for it in items:
            it["then"] = {"decision": "APPROVE", "reason": "NONE", "freeze": False}
            it["stop"] = not it["stop"]
        return items
    fake.mutate = mutate
    idx = 5  # C06: decline, card testing, freeze, stop
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(idx))])))
    r = out["rules"][0]
    assert r["then"] == {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True} and r["stop"] is True


def test_invalid_item_retried_with_hint_only_for_bad_rules(fake):
    state = {"n": 0}

    def mutate(ep, texts, items):
        state["n"] += 1
        if state["n"] == 1:
            items[1] = {"i": 1, "when": {"fact": "event.amount", "op": "BETWEEN", "value": 1}, "then": {}, "stop": False}
        return items
    fake.mutate = mutate
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(3)), ("B", 2, True, T(4)), ("C", 3, True, T(5))])))
    assert len(out["rules"]) == 3
    assert len(fake.calls) == 2 and fake.calls[1][1] == [T(4)] and fake.calls[1][2] is True


def test_sanity_failure_triggers_retry_then_good_answer_wins(fake):
    text = T(0)  # R1 text: numbers 60, 50000, 1, 10
    good = BY_TEXT[text]
    wrong = json.loads(json.dumps(good))
    wrong["when"]["all"][2]["any"][0]["value"] = 5000      # lost a zero
    seq = [wrong, good]

    def mutate(ep, texts, items):
        items[0] = {"i": 0, **seq.pop(0)}
        return items
    fake.mutate = mutate
    core.reset_cache(None)  # the R1 text is seeded in the default cache; start clean
    out = run(core.compile_texts([text], use_cache=False))
    assert len(fake.calls) == 2
    assert out[text]["when"] == good["when"]


def test_unfixable_sanity_issue_is_accepted_but_not_persisted(fake, tmp_path):
    text = T(3)
    wrong = json.loads(json.dumps(BY_TEXT[text]))
    wrong["when"]["value"] = 999  # "1000" vanishes both times
    fake.mutate = lambda ep, texts, items: [{"i": i, **wrong} for i in range(len(items))]
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, text)])))
    assert len(out["rules"]) == 1 and len(fake.calls) == 2
    assert not (tmp_path / "cache.json").exists() or text not in json.loads((tmp_path / "cache.json").read_text())["rules"]


def test_model_fallback_on_error_and_timeout_chain(fake, monkeypatch):
    monkeypatch.setenv("OPENROUTER_MODELS", "m1,m2")
    fake.fail = {"m1"}
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(3))])))
    assert len(out["rules"]) == 1
    assert [c[0] for c in fake.calls] == ["m1", "m2"]


def test_all_models_fail_is_failed_not_exception(fake, monkeypatch):
    monkeypatch.setenv("OPENROUTER_MODELS", "m1,m2")
    fake.fail = {"m1", "m2"}
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(3))])))
    assert out["failed"] is True and out["rules"] == []


def test_partial_failure_drops_only_bad_rule(fake):
    def mutate(ep, texts, items):
        return [it for it in items if it["i"] != 0]  # model "forgets" rule 0 every time
    fake.mutate = mutate
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(3)), ("B", 2, True, T(4))])))
    assert [r["id"] for r in out["rules"]] == ["B"] and out["failed"] is False


def test_no_key_fails_gracefully(monkeypatch, tmp_path):
    llm._env_loaded = True
    for k in ("OPENROUTER_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    core.reset_cache(None)
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(3))])))
    assert out["failed"] is True and out["rules"] == []


def test_no_enabled_rules_is_not_failed(fake):
    out = run(comp.compile_ruleset(ruleset([("A", 1, False, T(3))])))
    assert out["failed"] is False and out["rules"] == [] and not fake.calls


def test_published_examples_are_seeded(monkeypatch, tmp_path):
    llm._env_loaded = True
    monkeypatch.setenv("COMPILE_SEED", "1")
    for k in ("OPENROUTER_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("COMPILE_CACHE", str(tmp_path / "c.json"))
    core._cache = None
    rs = ruleset([("R-ATO-02", 10, True, CORPUS[1]["text"]), ("R-ATO-03", 20, True, CORPUS[2]["text"])], "R-2")
    out = run(comp.compile_ruleset(rs))
    assert out["failed"] is False
    assert out["rules"][0]["then"] == {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}
    assert out["rules"][1]["when"] == CORPUS[2]["expected"]["when"]
    core.reset_cache(None)


def test_override_interface(fake):
    called = []

    async def ov(rs):
        called.append(rs)
        return {"version": "x", "default": rs["default"], "rules": [], "failed": False}

    comp.set_compiler_override(ov)
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(3))])))
    assert out["version"] == "x" and called and not fake.calls
    comp.set_compiler_override(lambda rs: {"version": "sync", "default": rs["default"], "rules": [], "failed": False})
    assert run(comp.compile_ruleset(ruleset([]))) ["version"] == "sync"
    comp.set_compiler_override(None)
    assert run(comp.compile_ruleset(ruleset([])))["version"] == "R-1"


def test_never_raises_on_garbage(fake):
    out = run(comp.compile_ruleset({"rules": [{"id": "x"}]}))
    assert out["failed"] in (True, False) and isinstance(out["rules"], list)
    out = run(comp.compile_ruleset(None))
    assert out["failed"] is True


# ------------------------------------------------------------------ vote mode

def test_vote_agree_makes_two_calls_no_adjudication(fake, monkeypatch):
    monkeypatch.setenv("COMPILE_MODE", "vote")
    monkeypatch.setenv("OPENROUTER_MODELS", "m1,m2,m3")
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(3)), ("B", 2, True, T(4))])))
    assert sorted(c[0] for c in fake.calls) == ["m1", "m2"] and len(out["rules"]) == 2


def test_vote_disagreement_goes_to_adjudicator_and_majority_wins(fake, monkeypatch):
    monkeypatch.setenv("COMPILE_MODE", "vote")
    monkeypatch.setenv("OPENROUTER_MODELS", "m1,m2,m3")

    def mutate(ep, texts, items):
        if ep.model == "m1":  # m1 snaps to the wrong feature (still passes the sanity checks)
            for it in items:
                if it["when"].get("fact") == "f.card_count_10m":
                    it["when"] = {**it["when"], "fact": "f.card_txn_15m"}
        return items
    fake.mutate = mutate
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(4)), ("B", 2, True, T(3))])))  # C05 uses f.card_count_10m
    assert out["rules"][0]["when"]["fact"] == "f.card_count_10m"
    adj = [c for c in fake.calls if c[0] == "m3"]
    assert len(adj) == 1 and adj[0][1] == [T(4)] and adj[0][2] is True


def test_vote_one_voter_down_trusts_the_other(fake, monkeypatch):
    monkeypatch.setenv("COMPILE_MODE", "vote")
    monkeypatch.setenv("OPENROUTER_MODELS", "m1,m2")
    fake.fail = {"m1"}
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(3))])))
    assert len(out["rules"]) == 1 and len(fake.calls) == 2  # m1 (failed), m2 (answered); no adjudication


# ------------------------------------------------------------------ misc

def test_env_models_parsing_and_effort(monkeypatch):
    llm._env_loaded = True
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("LLM_ORDER", "gemini,openrouter,groq")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("OPENROUTER_MODELS", "openai/gpt-oss-120b@low, b/c")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    eps = llm.endpoints()
    assert [e.name for e in eps] == ["gemini:gemini-2.5-flash", "openrouter:openai/gpt-oss-120b", "openrouter:b/c"]
    assert eps[1].effort == "low" and eps[2].effort == ""
    assert eps[0].base_url.startswith("https://generativelanguage.googleapis.com/v1beta/openai")


def test_extract_json_variants():
    assert llm.extract_json('```json\n{"a":1}\n```') == {"a": 1}
    assert llm.extract_json('text {"a":[1]} tail') == {"a": [1]}
    with pytest.raises(llm.LLMError):
        llm.extract_json("nothing here")


def test_keyword_table_matches_shared_module_if_present():
    kw = pytest.importorskip("byte_city.keywords")
    from byte_city.compiler.validate import KNOWN_FACTS
    theirs = set(kw.KNOWN_FACTS)
    assert {f for f in KNOWN_FACTS if f.startswith("f.")} == {f for f in theirs if f.startswith("f.")}
    assert {f for f in KNOWN_FACTS if not f.startswith("f.")} <= theirs


# ------------------------------------------------------------------ review fixes (2026-12-10 evening)

def _cached_texts(tmp_path):
    p = tmp_path / "cache.json"
    return json.loads(p.read_text())["rules"] if p.exists() else {}


def test_vote_unresolved_disagreement_is_used_but_not_cached(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("COMPILE_MODE", "vote")
    monkeypatch.setenv("OPENROUTER_MODELS", "m1,m2,m3")

    async def no_adjudication(ep, messages, timeout):  # every hinted (adjudication) call fails
        if "\n\n" in messages[-1]["content"]:
            raise llm.LLMError("adjudicator down")
        return await fake(ep, messages, timeout)
    llm.set_transport(no_adjudication)

    def mutate(ep, texts, items):
        if ep.model == "m1":
            for it in items:
                if it["when"].get("fact") == "f.card_count_10m":
                    it["when"] = {**it["when"], "fact": "f.card_txn_15m"}
        return items
    fake.mutate = mutate
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(4))])))
    assert len(out["rules"]) == 1  # still used for this night
    assert T(4) not in _cached_texts(tmp_path)


def test_vote_one_voter_down_answer_is_used_but_not_cached(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("COMPILE_MODE", "vote")
    monkeypatch.setenv("OPENROUTER_MODELS", "m1,m2")
    fake.fail = {"m1"}
    out = run(comp.compile_ruleset(ruleset([("A", 1, True, T(3))])))
    assert len(out["rules"]) == 1
    assert T(3) not in _cached_texts(tmp_path)


def test_vote_agreement_is_cached(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("COMPILE_MODE", "vote")
    monkeypatch.setenv("OPENROUTER_MODELS", "m1,m2,m3")
    run(comp.compile_ruleset(ruleset([("A", 1, True, T(3))])))
    assert T(3) in _cached_texts(tmp_path)


def test_number_as_string_and_bad_enum_are_flagged():
    from byte_city.compiler.validate import sanity_issues
    assert any("is a string" in i for i in sanity_issues(
        "If the amount is more than 500 Taka, decline it", {"fact": "event.amount", "op": "gt", "value": "500"}))
    assert not any("is a string" in i for i in sanity_issues(
        'If the amount equals the string "500", decline it', {"fact": "event.amount", "op": "eq", "value": "500"}))
    assert any("is not one of" in i for i in sanity_issues(
        "If it is sent by RTGS, hold it", {"fact": "event.rail", "op": "eq", "value": "Rtgs"}))
    assert not any("is not one of" in i for i in sanity_issues(
        "If it is sent by RTGS, hold it", {"fact": "event.rail", "op": "eq", "value": "RTGS"}))
    assert not any("is not one of" in i for i in sanity_issues(
        "If the customer is aged 60 or more, hold it", {"fact": "event.customer.age_band", "op": "in", "value": ["60+"]}))


def test_freeze_wording_outside_regex_trusts_model():
    when = {"fact": "event.amount", "op": "gte", "value": 50000}
    item = {"when": when, "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True}
    c = core.build_candidate("If the amount is 50000 or more, decline it as an account takeover, freeze the customer's "
                             "account, and don't check any further rules.", item)
    assert c.rule["then"]["freeze"] is True
    c = core.build_candidate("If the amount is 50000 or more, decline it as an account takeover and don't check any "
                             "further rules.", item)
    assert c.rule["then"]["freeze"] is False  # nothing said about freezing -> false whatever the model says
    c = core.build_candidate("If the amount is 50000 or more, decline it as an account takeover, do not freeze the "
                             "account, and don't check any further rules.", item)
    assert c.rule["then"]["freeze"] is False
    hold = {**item, "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": True}}
    c = core.build_candidate("If the amount is 50000 or more, hold it as an account takeover, freeze the customer's "
                             "account, and don't check any further rules.", hold)
    assert c.rule["then"]["freeze"] is False
