"""A configured default model the agent can't use never blocks `!new` (#1074, SPEC §7.9).

The workshops' profile names a default model for each agent (SPEC §5.3). A new session whose
agent can't use it starts on the agent's own default, with a warning, as an unsupported
configured effort already did: Codex, when the model is missing from the connection's catalog;
Claude, when the account can't use it, which a check of one short turn, made once per account
and model in the process, says. An explicit `!new --model` is still refused. A session keeps its
model across restarts, and one created before the default was configured keeps the agent's own.

Each real backend on its fake, through `BotBridge` or the real `Runtime` (`make_rig` and
`restarts`, from the `!fork` tests): Codex on `FakeAppServer`, whose catalog lists `gpt-fake`,
its default, and `gpt-other`, each with the efforts low, medium and high; Claude on
`fake_claude.py`, which answers a model in `ZAB_FAKE_CLAUDE_MISSING_MODELS` as the CLI answers
a model the account can't use, and one in `ZAB_FAKE_CLAUDE_CREDIT_MODELS` as it answers a model
that needs usage credits (#1077)."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest
from test_fork import OWNER, calls, parent
from test_fork import make_rig as make_rig  # the fixtures
from test_fork import restarts as restarts

from zab.config import ProjectConfig

pytestmark = pytest.mark.integration
ASTRA, FABLE = "gpt-6.2-astra", "claude-fable-5-2"
FAKE_HAIKU = "claude-haiku-5-5"  # Claude's own model in the fake's recordings
FELL_BACK = "Configured default model {} unavailable; using the agent's default"
EFFORT_FELL_BACK = "Configured default effort unsupported; using the model default"


def settings(row) -> dict:
    return json.loads(row["settings_json"])


def checks(tmp) -> list[list[str]]:
    """The fake Claude's model checks, by their argv."""
    return [c["argv"] for c in calls(tmp) if "--no-session-persistence" in c["argv"]]


def turns(tmp) -> list[list[str]]:
    """The fake Claude's turns, by their argv."""
    return [
        c["argv"]
        for c in calls(tmp)
        if "-p" in c["argv"] and "--no-session-persistence" not in c["argv"]
    ]


def flag(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv else None


def warnings(rig, topic: str) -> list[str]:
    """The bridge's ⚠️ notes in `topic` (SPEC §4.9): a refused creation's."""
    return [p for p in rig.posts(topic) if p.startswith("⚠️")]


# ------------------------------------------------------------------------------------- Codex


async def test_a_codex_default_model_missing_from_the_catalog_falls_back(make_rig, caplog):
    """A Codex whose catalog lacks the model (0.157.1 and `gpt-6.2-astra`): the session starts
    on Codex's own default at the configured effort; `!new --model` naming it is refused.
    `!model` names the configured default and no command, and `!model` naming it is refused
    there (Codex on #1556)."""
    caplog.set_level(logging.WARNING, "zab.creation")
    rig = await make_rig("codex")
    rig.bridge.config.backends["codex"].defaults = {"model": ASTRA, "effort": "high"}
    row = await parent(rig)
    assert (settings(row)["model"], settings(row)["effort"]) == (None, "high")
    [start] = rig.server.requests("thread/start")
    assert "model" not in start
    turn = rig.server.requests("turn/start")[-1]
    assert (turn["model"], turn["effort"]) == ("gpt-fake", "high")  # Codex's own default
    assert FELL_BACK.format(ASTRA) in caplog.text and EFFORT_FELL_BACK not in caplog.text
    assert await answer(rig, "!model", "topic") == (
        f"model: ` gpt-fake ` (the default for new topics is ` {ASTRA} `)"
    )
    await rig.say(f"!model {ASTRA}")
    await rig.until(lambda: any("Unknown model" in p for p in rig.posts("topic")), "refusal")

    await rig.say(f"@**Test Bot** !new --model {ASTRA} hello", "explicit")
    [refusal] = await rig.until(lambda: warnings(rig, "explicit"), "the refusal")
    assert f"Unknown model ` {ASTRA} `" in refusal
    assert rig.row("explicit") is None and len(rig.server.requests("thread/start")) == 1


async def test_a_codex_default_model_in_the_catalog_is_used(make_rig, caplog):
    caplog.set_level(logging.WARNING, "zab.creation")
    rig = await make_rig("codex")
    rig.bridge.config.backends["codex"].defaults = {"model": "gpt-other", "effort": "high"}
    row = await parent(rig)
    assert (settings(row)["model"], settings(row)["effort"]) == ("gpt-other", "high")
    assert rig.server.requests("thread/start")[0]["model"] == "gpt-other"
    assert rig.server.requests("turn/start")[-1]["model"] == "gpt-other"
    assert "Configured default" not in caplog.text


@pytest.mark.parametrize("explicit", [False, True])
async def test_an_effort_the_fallback_model_refuses_falls_back_too(make_rig, caplog, explicit):
    """The model falls back, and then the configured effort, which Codex's own default doesn't
    take: three tries, one thread. An explicit `--effort` is refused instead."""
    caplog.set_level(logging.WARNING, "zab.creation")
    rig = await make_rig("codex")
    rig.bridge.config.backends["codex"].defaults = {"model": ASTRA, "effort": "max"}
    command = "!new --effort max " if explicit else ""
    await rig.say(f"@**Test Bot** {command}remember orchid")
    if explicit:
        [refusal] = await rig.until(lambda: warnings(rig, "topic"), "the refusal")
        assert "Unknown effort ` max `" in refusal
        assert rig.row() is None and not rig.server.requests("thread/start")
        assert EFFORT_FELL_BACK not in caplog.text
    else:
        await rig.turns(1)
        assert (settings(rig.row())["model"], settings(rig.row())["effort"]) == (None, None)
        assert len(rig.server.requests("thread/start")) == 1
        assert EFFORT_FELL_BACK in caplog.text
    assert FELL_BACK.format(ASTRA) in caplog.text


# ------------------------------------------------------------------------------------ Claude


@pytest.mark.parametrize("answer", ["missing", "credits", "available"])
async def test_a_claude_default_model_is_checked_once_and_kept(
    restarts, monkeypatch, caplog, answer
):
    """Its first new session tries the model with one check; the next session takes the answer
    kept. Unavailable, both sessions run on Claude's own default (no `--model`), the effort
    still configured, and stay so after a restart; `!new --model` naming it is refused. The
    account can't use a model the CLI calls missing, or one that needs usage credits (#1077),
    whose refusal gives the CLI's sentence."""
    caplog.set_level(logging.WARNING, "zab.creation")
    available = answer == "available"
    if answer == "missing":
        monkeypatch.setenv("ZAB_FAKE_CLAUDE_MISSING_MODELS", FABLE)
    elif answer == "credits":
        monkeypatch.setenv("ZAB_FAKE_CLAUDE_CREDIT_MODELS", FABLE)
    rig = await restarts("claude")
    rig.config.backends["claude"].defaults = {"model": FABLE, "effort": "high"}
    await rig.start()
    for topic in ("one", "two"):
        rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", topic)
        await rig.turns(1, topic)
    [check] = checks(rig.tmp)
    assert flag(check, "--model") == FABLE
    model = FABLE if available else None
    for topic, argv in zip(("one", "two"), turns(rig.tmp), strict=True):
        row = rig.store().rows("sessions", topic=topic)[0]
        assert (settings(row)["model"], settings(row)["effort"]) == (model, "high")
        assert (flag(argv, "--model"), flag(argv, "--effort")) == (model, "high")
    assert (FELL_BACK.format(FABLE) in caplog.text) is not available

    await rig.stop()
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** what did I ask?", "one")
    await rig.turns(2, "one")
    assert flag(turns(rig.tmp)[-1], "--model") == model
    if available:
        return
    rig.fake.post_as(OWNER, f"@**Test Bot** !new --model {FABLE} hello", "explicit")
    async with asyncio.timeout(30):
        while not warnings(rig, "explicit"):  # noqa: ASYNC110 - the bridge's own task
            await asyncio.sleep(0.05)
    [refusal] = warnings(rig, "explicit")
    assert f"Model {FABLE} isn't available on this Claude account." in refusal
    assert ("Claude Code said: Fable requires usage credits." in refusal) is (answer == "credits")
    assert not rig.store().rows("sessions", topic="explicit")
    assert len(checks(rig.tmp)) == 2  # a new process checks again


async def test_a_claude_session_from_before_the_default_keeps_its_model(restarts):
    """SPEC §7.2 step 2: the defaults are a new session's. One created before the default model
    was configured keeps Claude's own default after the restart that brings it in."""
    rig = await restarts("claude")
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "old")
    await rig.turns(1, "old")
    await rig.stop()
    rig.config.backends["claude"].defaults = {"model": FABLE, "effort": "high"}
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** what did I ask?", "old")
    await rig.turns(2, "old")
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "new")
    await rig.turns(1, "new")
    *_, old, new = turns(rig.tmp)
    assert (flag(old, "--model"), flag(old, "--effort")) == (None, None)  # the effort: #1588
    assert (flag(new, "--model"), flag(new, "--effort")) == (FABLE, "high")


@pytest.mark.parametrize("kind", ["codex", "claude"])
async def test_the_answers_are_the_same_after_a_restart(restarts, kind):
    """#1588 (SPEC §7.9): `!model` and `!effort` answer the same before and after a restart that
    brings in configured defaults, and after a second, for a topic with no effort set and for
    one with an effort set, each value that differs from its default with the note that names
    the default; the next turn runs on what they say. Claude's reopen took the
    configured effort for one not set, and recovery stored it: `!effort` then answered that,
    bare, and the turns ran on it. Codex's topic with no effort set has no model set either, and
    is asked before a catalog is loaded: with one, `!effort` names its default for the model,
    which a new process doesn't know until something loads it. Claude's topics have their model
    set, by its full name: with none set, `!model` answers `default` after a restart until the
    next turn names it, and an alias reads as typed. About 1.5 s locally on Claude: four turns
    and two model checks, each a run of the fake CLI."""
    rig = await restarts(kind)
    model = "gpt-other" if kind == "codex" else FABLE
    first = "remember orchid" if kind == "codex" else f"!new --model {model} remember orchid"
    prompts = {"unset": first, "set": f"!new --model {model} --effort low remember orchid"}

    async def turn(topic: str, n: int, text: str) -> tuple[str | None, str | None]:
        """Run `topic`'s turn `n`; the model and effort it was given."""
        rig.fake.post_as(OWNER, f"@**Test Bot** {text}", topic)
        await rig.turns(n, topic)
        if kind == "claude":
            argv = turns(rig.tmp)[-1]
            return flag(argv, "--model"), flag(argv, "--effort")
        sent = rig.server.requests("turn/start")[-1]
        return sent.get("model"), sent.get("effort")

    def replies(topic: str, before: int, command: str) -> list[str]:
        return [p for p in rig.posts(topic)[before:] if p.startswith(f"{command[1:]}: ")]

    async def answers(topic: str) -> list[str]:
        said = []
        for command in ("!model", "!effort"):
            before = len(rig.posts(topic))
            rig.fake.post_as(OWNER, command, topic)
            async with asyncio.timeout(30):  # the reply, after any "⏳ Waiting…" for the reopen
                while not (reply := replies(topic, before, command)):  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
            said += reply
        stored = settings(rig.store().rows("sessions", topic=topic)[0])
        return [*said, stored["model"], stored["effort"]]

    own = "` gpt-fake (default) `" if kind == "codex" else f"` {model} `"
    expected = {
        "unset": [f"model: {own}", "effort: ` default `", None if kind == "codex" else model, None],
        "set": [f"model: ` {model} `", "effort: ` low `", model, "low"],
    }
    default = ASTRA if kind == "codex" else "claude-opus-5-5"
    note = " (the default for new topics is ` {} `)"
    shown = {"unset": "gpt-fake" if kind == "codex" else model, "set": model}
    await rig.start()
    for topic, prompt in prompts.items():
        rig.config.backends[kind].defaults = {}
        await turn(topic, 1, prompt)
        assert await answers(topic) == expected[topic]
        rig.config.backends[kind].defaults = {"model": default, "effort": "high"}
        expected[topic][0] = f"model: ` {shown[topic]} `" + note.format(default)
        if topic == "set":
            expected[topic][1] += note.format("high")
        assert await answers(topic) == expected[topic]  # before the restart
    for _ in range(2):
        await rig.stop()
        await rig.start()
        for topic in prompts:
            assert await answers(topic) == expected[topic]
    for topic in prompts:
        assert await turn(topic, 2, "what did I ask?") == (shown[topic], expected[topic][-1])


@pytest.mark.parametrize("configured", [{"model": FABLE}, {"effort": "high"}])
async def test_a_project_that_clears_both_defaults_starts_on_the_agents_own(restarts, configured):
    """#1588, item 10: `backend_defaults` with an empty model and effort (§5.3). The Claude
    backend makes the session with its configured ones, either alone too, which nothing then
    cleared."""
    rig = await restarts("claude")
    rig.config.backends["claude"].defaults = configured
    path, cleared = rig.config.bridge.default_project, {"claude": {"model": "", "effort": ""}}
    rig.config.projects = [ProjectConfig("zab-dev", path, backend_defaults=cleared)]
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    (argv,) = turns(rig.tmp)
    assert (flag(argv, "--model"), flag(argv, "--effort")) == (None, None)
    stored = settings(rig.store().rows("sessions", topic="topic")[0])
    assert (stored["model"], stored["effort"]) == (None, None)


# ------------------------------------------------ what `!model` and `!effort` answer (#1529)


async def answer(rig, command: str, topic: str) -> str:
    """The bot's reply to `command` in `topic`, sent without a mention."""
    before = len(rig.posts(topic))
    await rig.say(command, topic)
    prefix = "**Session details**" if command == "!session" else command[1:].split()[0] + ": "
    replies = await rig.until(
        lambda: [p for p in rig.posts(topic)[before:] if p.startswith(prefix)], command
    )
    return replies[-1]


@pytest.mark.parametrize("kind", ["codex", "claude"])
async def test_a_topic_not_on_a_new_topics_default_says_so(make_rig, kind):
    """#1529 (SPEC §7.9): a topic begun before the config named a model runs on the agent's own,
    Codex's because its thread keeps it, Claude's because its turns pass no `--model`. Not set in
    the topic, `!model` names it, then what new topics are given (no command: Codex on #1556),
    where `(default)` read as if new topics got it too. Where they do, a new topic's above all,
    the answers read as before, byte for byte. A value the topic stores that differs from the
    default has the note too, but not in the reply to the command that sets it, or clears it
    (#1588). Codex's effort differs the same way; Claude's turns pass none here, so it reads
    `default`, as before. About a second locally on Claude: the real backend's two turns and
    three model checks are each a run of the fake CLI, which the old topic, the new one, the
    override and its clearing need."""
    rig = await make_rig(kind)
    own, new = ("gpt-fake", "gpt-other") if kind == "codex" else (FAKE_HAIKU, FABLE)
    await parent(rig)
    rig.bridge.config.backends[kind].defaults = {"model": own}
    assert await answer(rig, "!model", "topic") == f"model: ` {own} (default) `"

    rig.bridge.config.backends[kind].defaults = {"model": new, "effort": "high"}
    await rig.say("@**Test Bot** remember orchid", "new")
    await rig.turns(1, "new")
    assert await answer(rig, "!model", "new") == f"model: ` {new} `"
    assert await answer(rig, "!effort", "new") == "effort: ` high `"

    note = "(the default for new topics is ` {} `)"
    assert await answer(rig, "!model", "topic") == f"model: ` {own} ` " + note.format(new)
    effort = await answer(rig, "!effort", "topic")
    if kind == "codex":  # Codex reports none for the thread: the catalog's for its model
        assert effort == "effort: ` medium ` " + note.format("high")
        rig.bridge.config.backends[kind].defaults["effort"] = "medium"
        assert await answer(rig, "!effort", "topic") == "effort: ` medium (default) `"
    else:
        assert effort == "effort: ` default `"
    details = await answer(rig, "!session", "topic")
    assert f"model: ` {own} ` " + note.format(new) in details
    assert await answer(rig, f"!model {new}", "topic") == f"model: ` {new} `"
    assert await answer(rig, "!effort high", "topic") == "effort: ` high `"
    # A value stored in the topic, where new topics now get another: the note (#1588), as in a
    # topic begun since 0.2.22 on an older default
    rig.bridge.config.backends[kind].defaults = {"model": own, "effort": "low"}
    assert await answer(rig, "!model", "topic") == f"model: ` {new} ` " + note.format(own)
    assert await answer(rig, "!effort", "topic") == "effort: ` high ` " + note.format("low")
    details = await answer(rig, "!session", "topic")
    assert (
        f"\nmodel: ` {new} ` {note.format(own)} · effort: ` high ` {note.format('low')}"
        " · approval: "
    ) in details
    # Not in the reply to a command that sets a value, or clears it
    assert await answer(rig, f"!model {new}", "topic") == f"model: ` {new} `"
    assert await answer(rig, "!effort medium", "topic") == "effort: ` medium `"
    rig.bridge.config.backends[kind].defaults = {"model": new, "effort": "high"}
    # what a reset topic's next turn runs on: on the fake, Claude's `--model default` isn't the
    # model its recordings name without the flag
    reset = own if kind == "codex" else "claude-opus-5-5"
    assert (await answer(rig, '!model ""', "topic")).split(" · ")[0] == f"model: ` {reset} `"
    cleared = "medium" if kind == "codex" else "default"
    assert await answer(rig, '!effort ""', "topic") == f"effort: ` {cleared} `"


async def test_a_terminals_change_in_codex_has_the_note(make_rig):
    """#1588 (SPEC §7.9): Codex reports a terminal's change of a thread's model and effort, and
    `!model` and `!effort` show it, with the note where it isn't what new topics are given: also
    in a topic that stores the default. Back on the default, the value stands alone."""
    rig = await make_rig("codex")
    rig.bridge.config.backends["codex"].defaults = {"model": "gpt-other", "effort": "high"}
    row = await parent(rig)
    note = " (the default for new topics is ` {} `)"

    async def terminal(model: str, effort: str) -> None:
        chosen = {"model": model, "effort": effort}
        params = {"threadId": row["native_id"], "threadSettings": chosen}
        await rig.server._send({"method": "thread/settings/updated", "params": params})
        seen = rig.bridge.backend.observed
        await rig.until(lambda: seen[row["native_id"]].model == model, "the change")

    await terminal("gpt-fake", "low")
    assert settings(rig.row())["model"] == "gpt-other"
    assert await answer(rig, "!model", "topic") == "model: ` gpt-fake `" + note.format("gpt-other")
    assert await answer(rig, "!effort", "topic") == "effort: ` low `" + note.format("high")
    await terminal("gpt-other", "high")
    assert await answer(rig, "!model", "topic") == "model: ` gpt-other `"
    assert await answer(rig, "!effort", "topic") == "effort: ` high `"


async def test_a_configured_alias_puts_no_note_on_claudes_topics(make_rig):
    """#1588 (SPEC §7.9): with `opus` configured, a new topic stores it and shows the full name
    Claude Code resolves it to, alone; so does one that stores that full name, and one that
    stores `opus` once the full name is configured. Another full name configured is named."""
    rig = await make_rig("claude")
    defaults = rig.bridge.config.backends["claude"].defaults = {"model": "opus"}
    await parent(rig)
    assert settings(rig.row())["model"] == "opus"
    bare = "model: ` claude-opus-5-5 `"
    assert await answer(rig, "!model", "topic") == bare
    assert f"\n{bare} · effort: " in await answer(rig, "!session", "topic")
    defaults["model"] = "claude-opus-5-5"
    assert await answer(rig, "!model", "topic") == bare
    defaults["model"] = FABLE
    note = f" (the default for new topics is ` {FABLE} `)"
    assert await answer(rig, "!model", "topic") == bare + note
    await answer(rig, "!model claude-opus-5-5", "topic")
    assert await answer(rig, "!model", "topic") == bare + note
    defaults["model"] = "opus"
    assert await answer(rig, "!model", "topic") == bare


# ------------------------------------------ an effort the created session's model doesn't take


async def test_new_with_a_model_that_takes_no_effort_refuses_an_explicit_effort(make_rig):
    """Codex round 1 on #1075 (SPEC §7.9): the check at creation finds that haiku takes no
    effort; an explicit `!new --effort` is refused, never cleared, and no session starts."""
    rig = await make_rig("claude")
    await rig.say("@**Test Bot** !new --model haiku --effort high hello")
    [refusal] = await rig.until(lambda: warnings(rig, "topic"), "the refusal")
    assert "Unknown effort ` high `" in refusal and "takes no effort level" in refusal
    assert rig.row() is None and not turns(rig.tmp)
    assert [flag(c, "--model") for c in checks(rig.tmp)] == ["haiku"]


async def test_a_configured_effort_the_new_model_doesnt_take_falls_back(make_rig, caplog):
    """The configured effort is cleared with the warning, from the one kept check, and the
    session starts at the model's default. Later, `!model haiku` on a live session still clears
    the inherited effort, and the bot notes the reset."""
    caplog.set_level(logging.WARNING, "zab.creation")
    rig = await make_rig("claude")
    rig.bridge.config.backends["claude"].defaults = {"effort": "high"}
    row = await parent(rig, "@**Test Bot** !new --model haiku remember orchid")
    assert (settings(row)["model"], settings(row)["effort"]) == ("haiku", None)
    assert EFFORT_FELL_BACK in caplog.text and len(checks(rig.tmp)) == 1
    argv = turns(rig.tmp)[-1]
    assert (flag(argv, "--model"), flag(argv, "--effort")) == ("haiku", None)

    await rig.say("@**Test Bot** remember orchid", "second")
    await rig.turns(1, "second")
    assert (settings(rig.row("second"))["model"], settings(rig.row("second"))["effort"]) == (
        None,
        "high",
    )
    await rig.say("!model haiku", "second")
    await rig.until(lambda: any("effort reset" in p for p in rig.posts("second")), "the reset")
    assert (settings(rig.row("second"))["model"], settings(rig.row("second"))["effort"]) == (
        "haiku",
        None,
    )
