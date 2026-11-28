"""`!usage`'s per-session totals add up each turn's own counts per model (#1105): a result's
`modelUsage` starts from what the CLI restored on `--resume`, which the parser leaves out
(`StreamParser._restored`), and `UsageStore.record_turn` adds what is left."""

from __future__ import annotations

import json
import sys

import pytest

from backends.claude_backend_helpers import FAKE, FIXTURES, drain
from zab.backends import claude as cb
from zab.backends import claude_stream as cs
from zab.backends import claude_usage as cu
from zab.core.types import SessionSettings, SessionSpec, UserInput

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform == "win32", reason="fake binary needs a POSIX shebang"),
]

HAIKU = "claude-haiku-4-5-20251001"
#: Recorded turns of one process with one real result and no sub-agent, `--resume`d or not
OWN_FIXTURES = ("simple", "tool_use", "resume", "background_resume", "steer_resume")
NONE = [0] * len(cu.MODEL_COUNTS)


def stdout(name: str) -> list[dict]:
    lines = (FIXTURES / f"{name}.jsonl").read_text().splitlines()
    return [r["data"] for r in map(json.loads, lines) if r.get("kind") == "stdout"]


def results(objects: list[dict]) -> list[dict]:
    return [o for o in objects if o["type"] == "result"]


def own_of(objects: list[dict]) -> list[int]:
    """A recorded turn's own counts, as `MODEL_COUNTS`, read apart from the parser: the inputs
    of its API calls (each `assistant` record's, by message id), the output and thinking of its
    last result's `usage`, its one loop's."""
    calls = {o["message"]["id"]: o["message"]["usage"] for o in objects if o["type"] == "assistant"}
    usage = results(objects)[-1]["usage"]
    return [
        sum(c["input_tokens"] for c in calls.values()),
        usage["output_tokens"],
        sum(c["cache_read_input_tokens"] for c in calls.values()),
        sum(c["cache_creation_input_tokens"] for c in calls.values()),
        usage["output_tokens_details"]["thinking_tokens"],
    ]


def shifted(objects: list[dict], by: list[int]) -> list[dict]:
    """The objects with `by` added to each result's `modelUsage` counts (negative: taken)."""
    out = []
    for o in objects:
        if o["type"] == "result":
            mu = dict(o["modelUsage"][HAIKU])
            for key, d in zip(cu.MODEL_COUNTS, by, strict=True):
                mu[key] = mu.get(key, 0) + d
            o = {**o, "modelUsage": {HAIKU: mu}}
        out.append(o)
    return out


def rebased(objects: list[dict], prior: list[int]) -> list[dict]:
    """The recorded turn as a `--resume` of a session whose earlier turns counted `prior`:
    each result's `modelUsage` less what the recording's CLI restored, plus `prior`."""
    last = cu.model_counts(results(objects)[-1])[HAIKU]
    restored = [a - b for a, b in zip(last, own_of(objects), strict=True)]
    return shifted(objects, [p - r for p, r in zip(prior, restored, strict=True)])


def parse(objects: list[dict], *, multi: bool = True) -> cs.StreamParser:
    sid = "11111111-2222-4333-8444-555555555555"
    parser = cs.StreamParser(sid, cb.new_turn_id(sid), multi_result=multi)
    for obj in objects:
        parser.feed(obj)
    parser.finish(0, "")
    return parser


@pytest.mark.parametrize("name", OWN_FIXTURES)
def test_a_recorded_turn_counts_its_own_tokens_per_model(name):
    """The parser's counts per model are the turn's own, as its calls and `usage` give them,
    whatever the CLI restored: `resume` restored the earlier turn's 11,523 cache writes, and
    `background_resume` and `steer_resume` a preamble result with no API call (held)."""
    objects = stdout(name)
    parser = parse(objects, multi=name.startswith("steer"))
    assert parser.info.model_counts == {HAIKU: own_of(objects)}
    restored = [
        a - b
        for a, b in zip(cu.model_counts(results(objects)[-1])[HAIKU], own_of(objects), strict=True)
    ]
    assert any(restored) == (name not in ("simple", "tool_use"))  # those were new sessions


def test_totals_after_resumed_turns_are_the_sum_of_their_own():
    """#1105: a session of nine turns, the recorded ones each `--resume`d after the turns
    before it: `!usage`'s totals are the sum of the turns' own counts. Adding each result's
    `modelUsage`, as before, counted every earlier turn again in each turn."""
    store, raw = cu.UsageStore(None), cu.UsageStore(None)
    total = list(NONE)
    turns = ["simple", *OWN_FIXTURES[1:], *OWN_FIXTURES[2:]]
    for i, name in enumerate(turns):
        objects = stdout(name) if i == 0 else rebased(stdout(name), total)
        parser = parse(objects, multi=name.startswith("steer"))
        own = own_of(objects)
        assert parser.info.model_counts == {HAIKU: own}
        info = parser.info
        store.record_turn("s", info.result, HAIKU, float(i), models=info.model_counts)
        raw.record_turn("s", info.result, HAIKU, float(i))
        total = [a + b for a, b in zip(total, own, strict=True)]
    (tokens,) = store.usage("s", "acct").models
    counts = [tokens.input_tokens, tokens.output_tokens, tokens.cache_read_tokens]
    assert [*counts, tokens.cache_write_tokens, tokens.reasoning_tokens] == total
    (inflated,) = raw.usage("s", "acct").models
    assert inflated.cache_read_tokens > 3 * tokens.cache_read_tokens  # the bug: quadratic


def test_a_resumed_steered_turn_with_two_results_counts_both_loops_once():
    """`steer_after_result`: a steer too late for the first loop gets a second loop and result.
    `--resume`d, both results' `modelUsage` start from what was restored; the turn's own are
    the last one's less that, both loops' calls."""
    objects = stdout("steer_after_result")
    own = cu.model_counts(results(objects)[-1])[HAIKU]  # a new session: nothing restored
    for objs in (objects, shifted(objects, [5, 50, 30_000, 20_000, 7])):
        parser = parse(objs)
        assert parser.info.model_counts == {HAIKU: own}
        calls = own_of(objects)  # the inputs of both loops' calls
        assert (own[0], own[2], own[3]) == (calls[0], calls[2], calls[3])
        usage = parser.info.usage
        assert (usage.cache_write_tokens, usage.cache_read_tokens) == (own[3], own[2])
        assert usage.output_tokens == own[1] == 45 + 26


def test_a_held_preamble_alone_or_no_api_call_counts_nothing_restored():
    """A resumed process that ends with its held preamble result (no API call), or fails
    before any call: what its `modelUsage` holds was all restored."""
    objects = stdout("background_resume")
    preamble = next(i for i, o in enumerate(objects) if o["type"] == "result")
    parser = parse(objects[: preamble + 1])
    assert parser.info.model_counts == {HAIKU: NONE}
    assert parser.info.usage.input_tokens == 0 and parser.info.usage.output_tokens == 0
    failed = {**objects[preamble], "is_error": True, "subtype": "error_during_execution"}
    parser = parse([*objects[:preamble], failed])
    assert parser.info.model_counts == {HAIKU: NONE}


def call(mid: str, model: str, counts: tuple[int, int, int, int], *, sub: bool = False) -> dict:
    """An `assistant` record: counts as `MODEL_COUNTS` but thinking."""
    usage = dict(zip(cs._CALL_COUNTS, counts, strict=True))
    message = {"id": mid, "model": model, "role": "assistant", "content": [], "usage": usage}
    return {
        "type": "assistant",
        "parent_tool_use_id": "toolu_1" if sub else None,
        "message": message,
    }


def result(model_usage: dict, output: int, thinking: int = 0) -> dict:
    return {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "num_turns": 1,
        "result": "done",
        "usage": {"output_tokens": output, "output_tokens_details": {"thinking_tokens": thinking}},
        "modelUsage": {
            name: dict(zip(cu.MODEL_COUNTS, counts, strict=True))
            for name, counts in model_usage.items()
        },
    }


def test_a_model_switch_and_a_sub_agent_of_another_model_count_per_model():
    """A session resumed on another model (`!model`): the earlier model's restored counts are
    none of the turn's, and the new model's are all its own. A sub-agent's model with no input
    restored had nothing restored. When the main loop's model has restored input too, its
    output restored is its `modelUsage`'s less the result's own loop's."""
    opus = "claude-opus-5-5"
    objects = [
        call("m1", opus, (10, 3, 1000, 200)),
        call("s1", HAIKU, (5, 2, 0, 900), sub=True),
        call("m1", opus, (10, 3, 1000, 200)),  # a call's records repeat
        result(
            {
                "claude-sonnet-5-5": [7, 70, 7000, 700, 17],  # the earlier model's: restored
                HAIKU: [5, 40, 0, 900, 0],  # the sub-agent's
                opus: [10, 30, 1000, 200, 4],  # new in this session
            },
            output=30,
            thinking=4,
        ),
    ]
    parser = parse(objects, multi=False)
    assert parser.info.model_counts == {
        "claude-sonnet-5-5": NONE,
        HAIKU: [5, 40, 0, 900, 0],
        opus: [10, 30, 1000, 200, 4],
    }
    assert parser.info.usage.output_tokens == 30 + 40
    # the main loop's model had a turn before: 3 input, 12 output and 2 thinking restored, …
    objects[-1]["modelUsage"][opus] = dict(
        zip(cu.MODEL_COUNTS, [13, 42, 1500, 260, 6], strict=True)
    )
    parser = parse(objects, multi=False)
    assert parser.info.model_counts[opus] == [10, 30, 1000, 200, 4]
    # … and so had the sub-agent's: its output restored is all but what its calls streamed
    objects[-1]["modelUsage"][HAIKU] = dict(zip(cu.MODEL_COUNTS, [6, 50, 100, 900, 3], strict=True))
    parser = parse(objects, multi=False)
    assert parser.info.model_counts[HAIKU] == [5, 2, 0, 900, 0]


def test_a_main_loop_that_changes_models_is_never_overcounted():
    """Review of #1107: resumed on sonnet, the main loop calls opus (output 300, thinking 50)
    and then sonnet (200 and 40) before its first result. The result's `usage` is the whole
    loop's, 500 and 90, so it is no single model's: sonnet's output restored is its
    `modelUsage`'s less what its calls streamed, and the turn's error is an undercount."""
    opus, sonnet = "claude-opus-5-5", "claude-sonnet-5-5"
    restored = [7, 70, 7000, 700, 17]
    sonnet_own = [8, 200, 2000, 100, 40]
    objects = [
        call("m1", opus, (10, 3, 1000, 200)),
        call("m2", sonnet, (8, 2, 2000, 100)),
        result(
            {
                opus: [10, 300, 1000, 200, 50],  # new in this session
                sonnet: [a + b for a, b in zip(restored, sonnet_own, strict=True)],
            },
            output=500,
            thinking=90,
        ),
    ]
    counts = parse(objects, multi=False).info.model_counts
    assert counts[opus] == [10, 300, 1000, 200, 50]
    assert counts[sonnet] == [8, 2, 2000, 100, 0]  # the output streamed, no thinking
    out, thinking = (sum(c[i] for c in counts.values()) for i in (1, 4))
    assert (out, thinking) == (302, 50) and out <= 500 and thinking <= 90


def test_a_call_finds_its_model_usage_entry():
    """The entry of a `[1m]` model, or by its `canonicalModel`; the only entry otherwise."""
    usage = {
        "claude-opus-5-5[1m]": {},
        "claude-haiku-4-5-20251001": {"canonicalModel": "claude-haiku-4-5"},
    }
    assert cs._usage_key("claude-opus-5-5", usage, usage) == "claude-opus-5-5[1m]"
    assert cs._usage_key("claude-haiku-4-5", usage, usage) == "claude-haiku-4-5-20251001"
    assert cs._usage_key("claude-fable-5-2", usage, usage) is None
    assert cs._usage_key(None, {"x": {}}, ["x"]) == "x"


async def test_usage_totals_after_a_resumed_turn_end_to_end(home, monkeypatch):
    """Through the fake CLI: a new session's turn (`simple`), then a `--resume`d one (`resume`,
    whose `modelUsage` holds an earlier turn's counts too). The totals are the two turns' own."""
    config = cb.ClaudeConfig(
        binary=str(FAKE),
        accounts={"test": str(home["account"])},
        default_account="test",
        defaults=SessionSettings(model="haiku"),
    )
    backend = cb.ClaudeBackend("claude", config)
    await backend.start()
    await backend._events.get()  # BackendStatus
    sid = (await backend.create_session(SessionSpec(cwd=str(home["work"]), name="t"))).native_id
    for fixture in ("simple", "resume"):
        monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(FIXTURES / f"{fixture}.jsonl"))
        await backend.start_turn(sid, UserInput(text="Reply with pong.", client_id=fixture))
        await drain(backend, extra=1)  # through UsageUpdated: the turn's bookkeeping is done
    (tokens,) = (await backend.usage(sid)).models
    first, second = own_of(stdout("simple")), own_of(stdout("resume"))
    assert tokens.cache_write_tokens == first[3] + second[3] == 11_511 + 104
    assert tokens.output_tokens == first[1] + second[1]
    assert tokens.reasoning_tokens == first[4] + second[4]
    await backend.close()
