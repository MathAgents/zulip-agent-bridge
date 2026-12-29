"""A Claude turn that another model answered than the one it began with (#1941, SPEC §9.4).

The records have the form of the types that Claude Code 2.1.358's Agent SDK publishes and of
2.1.337's code: no run has shown a flagged message, and no test may cause one."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from backends.claude_backend_helpers import calls, drain, make_backend
from backends.test_claude_settings import held_turn
from claude_recordings import recording
from zab.backends import claude_stream as cs
from zab.core.settings import RESET, with_resets
from zab.core.types import (
    SessionChanged,
    SessionSettings,
    SessionSpec,
    TurnStarted,
    TurnStatus,
    UserInput,
)

FABLE, OLDER = "claude-fable-5-2", "claude-fable-5-1"
STORED = SessionSettings(approval="bypassPermissions", account="test")
SPEC = SessionSpec(cwd="", name="t", settings=STORED)  # no model of its own
FLAGGED = "ZAB_FAKE_CLAUDE_FLAGGED"


@pytest.mark.parametrize(
    ("name", "version"),
    [
        ("claude-fable-5-1", "fable-5-1"),
        ("claude-opus-5-5[1m]", "opus-5-5"),
        ("claude-haiku-4-5-20251001", "haiku-4-5"),
        ("claude-opus-4-20250514", "opus-4"),
        ("claude-opus-4-0", "opus-4"),  # the same model's alias
        ("us.anthropic.claude-opus-5-5-v1:0", "opus-5-5"),
        ("claude-opus-5@20260101", "opus-5"),
        *((other, None) for other in ("<synthetic>", "opus", "gateway-model", "", None, 5)),
    ],
)
def test_names_of_one_model_compare_equal(name, version):
    assert cs.model_version(name) == version


def init(model: object = FABLE) -> dict:
    return {"type": "system", "subtype": "init", "session_id": "s", "model": model}


def answer(model: object, **more: object) -> dict:
    content = [{"type": "text", "text": "The answer."}]
    message = {"id": "m", "model": model, "content": content}
    return {"type": "assistant", "message": message, "parent_tool_use_id": None, **more}


def flagged(category: object = "cryptanalysis", to: object = OLDER, **more: object) -> dict:
    names = {"original_model": FABLE, "fallback_model": to, "api_refusal_category": category}
    kind = {"type": "system", "subtype": "model_refusal_fallback", "scope": "session"}
    return kind | names | more


def moves(*records: dict) -> list[str]:
    """What the turn adds to its status's model, each time that it changes."""
    parser = cs.StreamParser("s", "s:1", multi_result=True)
    events = [event for record in records for event in parser.feed(record)]
    started = [e for e in events if isinstance(e, TurnStarted)]
    assert {e.model for e in started if not e.moved} <= {records[0]["model"], None}
    assert all(e.model is e.effort is e.effort_supported is None for e in started if e.moved)
    return [e.moved for e in started if e.moved]


BY = f"changed by Claude Code to ` {OLDER} `"
CRYPTANALYSIS = f"{BY} (flagged by safeguards as ` cryptanalysis `)"
NOTHING = {
    "the model asked for": [init(), answer(FABLE)],
    "its name with [1m] and dated": [
        init("claude-opus-5-5[1m]"),
        answer("claude-opus-5-5-20260901"),
    ],
    "the CLI's own message": [init(), answer("<synthetic>", error="rate_limit")],
    "a sub-agent's": [init(), answer("claude-haiku-5-5", parent_tool_use_id="t"), answer(FABLE)],
    "a sub-agent that was flagged": [
        init(),
        flagged(scope="local"),
        answer(OLDER, parent_tool_use_id="t"),
        answer(FABLE),
    ],
    "flagged, and stopped or failed before an answer": [init(), flagged()],
    "names that can't be compared": [init("gateway-model"), answer("another-model")],
    "no model named": [init(None), answer(OLDER)],
    "odd shapes": [init(), flagged(to=["x"]), answer(["x"]), {"type": "assistant", "message": 3}],
}
SAID = {
    "with the reason": ([init(), flagged(), answer(OLDER), answer(OLDER)], [CRYPTANALYSIS]),
    "in the middle of the turn": (
        [init(), answer(FABLE), flagged(), answer(OLDER)],
        [CRYPTANALYSIS],
    ),
    "no category": ([init(), flagged(None), answer(OLDER)], [f"{BY} (flagged by safeguards)"]),
    "no reason given": ([init(), answer(OLDER)], [BY]),
    "the reason after the answer": ([init(), answer(OLDER), flagged()], [BY, CRYPTANALYSIS]),
    "a sub-agent's reason isn't the turn's": (
        [init(), flagged(scope="local"), answer(OLDER)],
        [BY],
    ),
    "back on the model asked for": ([init(), answer(OLDER), answer(FABLE)], [BY]),
    "a later loop, which begins on the other": (
        [init(), flagged(), answer(OLDER), init(OLDER), answer(OLDER)],
        [CRYPTANALYSIS],
    ),
    "only its init tells": ([init(), flagged(), init(OLDER)], [CRYPTANALYSIS]),
    "two, one after the other": (
        [
            init(),
            flagged(),
            answer(OLDER),
            flagged("cyber", "claude-opus-4-8"),
            answer("claude-opus-4-8"),
        ],
        [
            CRYPTANALYSIS,
            f"{CRYPTANALYSIS}, then ` claude-opus-4-8 ` (flagged by safeguards as ` cyber `)",
        ],
    ),
}


@pytest.mark.parametrize("records", NOTHING.values(), ids=NOTHING)
def test_nothing_is_said_of(records):
    assert moves(*records) == []


@pytest.mark.parametrize(("records", "said"), SAID.values(), ids=SAID)
def test_the_turn_says_which_model_answered(records, said):
    """`moves` also checks that the turn's own model stays the one it began with."""
    assert moves(*records) == said


@pytest.mark.parametrize(("later", "supported"), [(OLDER, True), (FABLE, False), (None, True)])
def test_the_effort_is_of_the_model_that_is_named(later, supported):
    """A later loop's `init` can be the other model's, which may take no effort: the first one's
    `!effort` isn't refused for that (Codex on #1950)."""
    parser = cs.StreamParser("s", "s:1", multi_result=True)
    records = [init() | {"per_turn_effort_active": True}, flagged(), answer(OLDER)]
    records.append(init(later) | {"per_turn_effort_active": False})
    events = [event for record in records for event in parser.feed(record)]
    last = [e for e in events if isinstance(e, TurnStarted) and e.model][-1]
    assert (last.model, last.effort_supported) == (FABLE, supported)
    assert (parser.info.model, parser.info.effort_supported) == (FABLE, supported)


async def session(home, model: str | None):
    backend = make_backend(home)
    backend.config.defaults = SessionSettings(model=model, approval="bypassPermissions")
    await backend.start()
    await backend._events.get()  # BackendStatus
    spec = replace(SPEC, cwd=str(home["work"]), settings=replace(STORED, model=model))
    return backend, (await backend.create_session(spec)).native_id


async def turn(backend, sid) -> list:
    await backend.start_turn(sid, UserInput(text="Reply with pong.", client_id="c"))
    return await drain(backend)


def asked(home) -> str | None:
    """The last run's `--model`."""
    argv = calls(home)[-1]["argv"]
    return argv[argv.index("--model") + 1] if "--model" in argv else None


def model(events: list) -> str | None:
    return [e.model for e in events if isinstance(e, TurnStarted) and e.model][-1]


@pytest.mark.parametrize("quiet", ["", "quiet:"])
async def test_the_next_turn_asks_for_the_model_again(home, monkeypatch, quiet):
    """A session with no model of its own resumes, without `--model`, on the one its transcript
    was saved with, the other. So its next turn asks for the first by name, until one has
    completed on it; a restart, another command and `!btw` in between keep that."""
    backend, sid = await session(home, None)
    first = model(await turn(backend, sid))
    assert asked(home) is None
    monkeypatch.setenv(FLAGGED, f"{quiet}{OLDER}:cryptanalysis")
    for flag in (None, first):  # flagged again: asked for again
        events = await turn(backend, sid)
        assert (model(events), asked(home)) == (first, flag)
        assert [e.moved for e in events if isinstance(e, TurnStarted) and e.moved]
        (told,) = [e for e in events if isinstance(e, SessionChanged)]
        assert told.settings.extra == {RESET: {"model": first}}
        assert backend.effective_settings(sid).model == first
    monkeypatch.delenv(FLAGGED)
    settings = await backend.update_settings(sid, told.settings)  # as every command sends them
    assert settings == told.settings and len(calls(home)) == 3  # and no check of the model
    assert await backend.side_question(sid, "Why?", timeout_s=20) == "pong"
    assert asked(home) == first
    again = make_backend(home)  # the bridge starts again, with the settings it stored
    await again.start()
    await again._events.get()
    await again.open_session(sid, replace(SPEC, cwd=str(home["work"]), settings=settings))
    for flag in (first, None):  # the transcript names it again
        assert (model(await turn(again, sid)), asked(home)) == (first, flag)
    assert not again._sessions[sid].settings.extra
    await again.close()
    await backend.close()


async def test_a_model_set_for_the_topic_stays_asked_for(home, monkeypatch):
    """No mark is needed then, and a turn that is stopped after another model answered, in a
    session with none, leaves a `!model` sent meanwhile as it is."""
    backend, sid = await session(home, FABLE)
    monkeypatch.setenv(FLAGGED, f"{OLDER}:cryptanalysis")
    await turn(backend, sid)
    assert backend._sessions[sid].settings.extra == {}
    await backend.close()
    backend, sid = await session(home, None)
    for chosen in (with_resets(STORED, {"model": None}), None):
        with monkeypatch.context() as held:
            held.setenv("ZAB_FAKE_CLAUDE_HANG", "graceful")  # answers, then runs until stopped
            await backend.start_turn(sid, UserInput(text="Go on.", client_id="c"))
            while not getattr(await backend._events.get(), "moved", None):
                pass
            if chosen:
                held.delenv("ZAB_FAKE_CLAUDE_HANG")  # the model check's process
                held.delenv(FLAGGED)
                await backend.update_settings(sid, chosen)
        await backend.interrupt(sid)
        await drain(backend)
        kept = backend._sessions[sid].settings.extra[RESET]
        assert kept == {"model": None if chosen else "claude-opus-5-5"}
    await backend.close()


def ending(name: str | None, **more: object) -> list[dict]:
    """The `simple` recording's turn with its answer from `name`; none for None, `/compact`'s."""
    records = [json.loads(line) for line in recording("simple").read_text().splitlines()]
    for record in records:
        if (data := record.get("data", {})).get("type") == "assistant":
            data["message"]["model"] = name
            data |= more
        elif data.get("type") == "result" and name is None:
            data |= {"num_turns": 0, "result": ""}
    return [r for r in records if name or r.get("data", {}).get("type") != "assistant"]


@pytest.mark.parametrize("reset", [False, True])
@pytest.mark.parametrize(
    ("records", "ends"),
    [
        (ending(None), False),
        (ending("<synthetic>"), False),
        (ending("claude-haiku-5-5", parent_tool_use_id="t"), False),
        (ending("gateway-model"), True),  # no name that a version can be read from
    ],
    ids=["compact", "the CLI's own message", "a sub-agent's", "another provider's name"],
)
async def test_only_an_answer_ends_the_mark(home, tmp_path, monkeypatch, reset, records, ends):
    """The transcript's last answer is the other model's still after a turn that completes
    without one of the main loop's: the next turn asks by name again (Codex on #1950). The same
    of a `!model ""` (#1588)."""
    backend, sid = await session(home, None)
    first = model(await turn(backend, sid))
    if reset:
        await backend.update_settings(sid, with_resets(STORED, {"model": None}))
    else:
        with monkeypatch.context() as other:
            other.setenv(FLAGGED, f"{OLDER}:cryptanalysis")
            await turn(backend, sid)
    marked = backend._sessions[sid].settings
    (path := tmp_path / "ending.jsonl").write_text("\n".join(map(json.dumps, records)) + "\n")
    with monkeypatch.context() as other:
        other.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(path))
        assert (await turn(backend, sid))[-1].status is TurnStatus.COMPLETED
    assert backend._sessions[sid].settings == (with_resets(marked, {}) if ends else marked)
    await turn(backend, sid)
    assert asked(home) == (None if ends else "default" if reset else first)
    assert not backend._sessions[sid].settings.extra
    await backend.close()


async def test_a_reset_during_the_turn_after_it_is_for_the_next_one(home, monkeypatch):
    """That turn asks for the first model by name, and its end takes back its own mark, not the
    one of a `!model ""` sent meanwhile: without it the next turn would go on with the
    transcript's model, not the default (Codex on #1950)."""
    backend, sid = await session(home, None)
    first = model(await turn(backend, sid))
    with monkeypatch.context() as other:
        other.setenv(FLAGGED, f"{OLDER}:cryptanalysis")
        await turn(backend, sid)
    gate = await held_turn(backend, sid, monkeypatch)
    reset = await backend.update_settings(sid, with_resets(STORED, {"model": None}))
    gate.set()
    await drain(backend)
    assert asked(home) == first
    assert backend._sessions[sid].settings == reset  # marked still
    for flag in ("default", None):
        await turn(backend, sid)
        assert asked(home) == flag
    await backend.close()


async def test_a_command_that_overtakes_the_mark_keeps_it(home, monkeypatch):
    """An `!effort` sent as the turn ends is handled before the core has read the turn's mark,
    so its settings have none: the next turn still asks for the first model. A `!model` sent
    then is taken as it is."""
    backend, sid = await session(home, None)
    first = model(await turn(backend, sid))
    with monkeypatch.context() as other:
        other.setenv(FLAGGED, f"{OLDER}:cryptanalysis")
        await turn(backend, sid)
    settings = await backend.update_settings(sid, replace(STORED, effort="low"))
    assert (settings.effort, settings.extra) == ("low", {RESET: {"model": first}})
    assert len(calls(home)) == 2  # and no check of the model
    told = (await drain(backend, SessionChanged))[-1]  # after the turn's own announcement
    assert told.settings == settings
    await turn(backend, sid)
    assert asked(home) == first
    for chosen in (replace(STORED, model="sonnet"), with_resets(STORED, {"model": None})):
        with monkeypatch.context() as other:
            other.setenv(FLAGGED, f"{OLDER}:cryptanalysis")
            await turn(backend, sid)
        settings = await backend.update_settings(sid, chosen)
        assert (settings.model, settings.extra) == (chosen.model, chosen.extra)
    await backend.close()


async def test_a_first_model_that_is_gone_gives_way_to_the_default(home, monkeypatch):
    """The turn that asks for it by name fails; the next runs on the default, not each one on
    the model that can't be had. Nor is that one named meanwhile, or an `!effort` judged by it
    (Codex on #1950)."""
    backend, sid = await session(home, None)
    first = model(await turn(backend, sid))
    monkeypatch.setenv(FLAGGED, f"{OLDER}:cryptanalysis")
    await turn(backend, sid)
    monkeypatch.delenv(FLAGGED)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_MISSING_MODELS", first)
    events = await turn(backend, sid)
    assert asked(home) == first
    (told,) = [e for e in events if isinstance(e, SessionChanged)]
    assert told.settings.extra == {RESET: {"model": None}}
    kept = backend._sessions[sid]
    assert (kept.resolved_model, kept.turn_model, kept.effort_supported) == (None, None, None)
    assert backend.effective_settings(sid) is None
    await turn(backend, sid)
    assert asked(home) == "default"
    assert not backend._sessions[sid].settings.extra
    await backend.close()


async def test_a_side_questions_answer_says_it_too(home, monkeypatch):
    backend, sid = await session(home, FABLE)
    await turn(backend, sid)
    monkeypatch.setenv(FLAGGED, f"{OLDER}:cryptanalysis")
    text, note = (await backend.side_question(sid, "Why?", timeout_s=20)).split("\n\n")
    assert text == "pong"
    assert note == (
        f"🔧 **Bridge** (not Claude): The model of this answer, ` {FABLE} `, was {CRYPTANALYSIS}."
    )
    await backend.close()
