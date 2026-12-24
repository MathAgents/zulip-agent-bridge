"""The participants' bots' commands and the white space between their words (#1533, #1543;
SPEC §4.6).

Each reads a run of spaces as one space, as it reads one, and any other white space there (a
tab, a no-break space, a line break) as a space too. Those without a word after the verb
(`!stop`, `!status`, `!help`, …) are compared whole after their text is stripped (`actor_text`),
and have no space between words to read. `!queue clear` was compared whole too, and answered a
doubled space with "Unknown command"; it now reads its words, as the others do. Until #1543,
`!stop NAME`, `!file` and `!attach` read only a space after the verb, and `!new` its options
only after a space or a line break. Until #1560, those two and a tab alone separated the options of
`!new` and `!fork`. `!login cancel` is tested in `test_login` (review of #725)
and `!restart codex` in `test_sentinel_handoff`.
"""

import json
import sys

import pytest
from test_bridge import bridge as bridge
from test_bridge import user_message
from test_session import actor as actor

from zab.core import unmentioned
from zab.core.btw import is_btw
from zab.core.commands import has_verb, is_new
from zab.core.creation import WHITE_SPACE, new_options
from zab.core.fork import fork_options, is_fork
from zab.core.jobcontrol import stop_target
from zab.core.store import Store
from zab.tools.sentinel import command_text
from zab.workspace.manager import LocalWorkspaceManager

pytestmark = pytest.mark.integration
#: White space between a command's verb and its next word, other than a run of spaces (#1543).
OTHER_GAPS = ["\t", "\u00a0", "\n", "\u3000", " \t"]


def test_the_parsers_read_a_run_of_spaces_as_one(tmp_path):
    """A prompt after the options is the participant's text, kept as typed (SPEC §4.7)."""
    assert stop_target("!stop   jobs") == stop_target("!stop jobs") == "jobs"
    assert stop_target("!stop  build ") == "build"
    assert is_new("!new   --model m go") and is_fork("!fork   go") and is_btw("!btw   why?")
    options, prompt = new_options("!new   --model  m   --effort  high   go  on")
    assert (options.model, options.effort, prompt) == ("m", "high", "go  on")
    assert fork_options("!fork   --name   side   try  it") == ("side", "try  it")
    store = Store(tmp_path)
    try:
        assert unmentioned.command(store, "last", "!unmentioned   all").startswith("Done.")
        assert unmentioned.rule(store, "last") == "all"
    finally:
        store.close()


async def test_the_session_commands_read_a_run_of_spaces_as_one(actor):
    a, fake, backend = actor
    backend.update_settings.side_effect = lambda sid, settings: settings
    await a.command("!model   next")
    await a.command("!effort  high")
    settings = json.loads(a.row["settings_json"])
    assert (settings["model"], settings["effort"]) == ("next", "high")
    await a.command("!queue   clear")
    assert list(fake.messages.values())[-1]["content"] == "Queue cleared."
    await a.command("!file   notes.md")
    assert a.manager.check_upload.await_args.args[1] == "notes.md"


async def test_attach_reads_a_run_of_spaces_as_one(bridge):
    b, fake, backend = bridge
    info = backend.create_session.return_value
    backend.list_sessions.return_value = [info]
    backend.open_session.return_value = info
    await user_message(b, fake, "@**Test Bot** !attach   native")
    assert backend.open_session.await_args.args[0] == "native"


def test_the_parsers_read_any_white_space_between_the_words(tmp_path):
    """#1543: every two-word command reads its words as `str.split` does. Until then `!stop
    NAME` (`partition(" ")`), `!file` and `!attach` (`startswith("!file ")`) and `!new`'s
    options (`startswith("!new ")`, or a line break) read only a space after the verb."""
    store = Store(tmp_path)
    try:
        for gap in OTHER_GAPS:
            assert stop_target(f"!stop{gap}jobs") == "jobs", repr(gap)
            assert stop_target(f"!stop{gap}build") == "build", repr(gap)
            assert has_verb(f"!file{gap}notes.md", "!file"), repr(gap)
            assert has_verb(f"!attach{gap}native", "!attach"), repr(gap)
            options, prompt = new_options(f"!new{gap}--model m go")
            assert (options.model, prompt) == ("m", "go"), repr(gap)
            assert is_new(f"!new{gap}go") and is_fork(f"!fork{gap}go"), repr(gap)
            assert is_btw(f"!btw{gap}why?") and fork_options(f"!fork{gap}go") == (None, "go")
            assert unmentioned.command(store, "last", f"!unmentioned{gap}all").startswith("Done.")
            assert command_text(f"!restart{gap}codex") == "!restart codex", repr(gap)
    finally:
        store.close()
    assert stop_target("!stop\tbuild now") is None  # two words after it: unknown, as spaced
    assert not any(has_verb(text, "!file") for text in ("!filex", "!file\u200bx", " !file x"))


def test_the_options_are_split_at_any_white_space():
    """#1560: an option, its value and the prompt are read apart at any white space, as after
    the verb. Until then only a space, a tab and a line break split them: `--effort high<U+00A0>go`
    was an effort `high<U+00A0>go` with no prompt, `--effort<U+00A0>high` an unknown option, and
    `!fork --name<U+00A0>X go` named the fork `--name X`."""
    assert WHITE_SPACE == "".join(c for c in map(chr, range(sys.maxunicode + 1)) if c.isspace())
    for gap in ("\t", "\n", "\u00a0", "\u3000", "\x0b", "\x85", "\u00a0 ", " \u00a0"):
        for flag, value in (
            ("model", "m"), ("effort", "high"), ("approval", "never"), ("account", "a"),
            ("subdir", "d"),
        ):  # fmt: skip
            for text in (f"--{flag}{gap}{value}{gap}go", f"--{flag}={value}{gap}go"):
                options, prompt = new_options(f"!new {text}")
                assert (getattr(options, flag), prompt) == (value, "go"), repr(text)
        for flag in ("worktree", "shared"):
            options, prompt = new_options(f"!new --{flag}{gap}--model m{gap}go")
            assert (getattr(options, flag), options.model, prompt) == (True, "m", "go"), repr(gap)
        assert new_options(f"!new --{gap}--model m")[1] == "--model m", repr(gap)
        for text in (f"--name{gap}X{gap}go", f"--name=X{gap}go", f"--name X{gap}--{gap}go"):
            assert fork_options(f"!fork {text}") == ("X", "go"), repr(text)


def test_white_space_in_a_quoted_value_or_a_prompt_stays():
    """#1560: quotes and a backslash keep white space in a value, as they keep a space, and a
    prompt is the participant's text, its quotes and white space as typed (SPEC §4.7). A
    prompt's lone quote right after a no-break space was read as the value's, and refused."""
    prompt = "don't\u00a0split \u3000 this\tor --model x \u00a0\n"
    for gap in OTHER_GAPS:
        for value in ("'my dir'", "'my\u00a0dir'", "my\\\u00a0dir"):
            options, rest = new_options(f"!new --subdir {value}{gap}{prompt}")
            assert options.subdir in ("my dir", "my\u00a0dir") and rest == prompt, repr(gap)
        assert fork_options(f"!fork --name 'a b'{gap}{prompt}") == ("a b", prompt), repr(gap)
    options, rest = new_options("!new --model m\u200bgo")  # no white space: not split
    assert (options.model, rest) == ("m\u200bgo", "")


async def test_the_session_commands_read_a_tab_or_a_no_break_space(actor):
    a, fake, backend = actor
    backend.update_settings.side_effect = lambda sid, settings: settings
    for gap in ("\t", "\u00a0"):
        await a.command(f"!queue{gap}clear")
        assert list(fake.messages.values())[-1]["content"] == "Queue cleared.", repr(gap)
        await a.command(f"!model{gap}next{len(gap)}")
        assert json.loads(a.row["settings_json"])["model"] == f"next{len(gap)}", repr(gap)
        a.manager.check_upload.reset_mock()
        await a.command(f"!file{gap}notes.md")
        assert a.manager.check_upload.await_args.args[1] == "notes.md", repr(gap)
        await a.command(f"!attach{gap}native")
        last = list(fake.messages.values())[-1]["content"]
        assert last == "This topic already has a session; use !detach first.", repr(gap)


async def test_the_bridge_reads_a_tab_after_new_stop_and_attach(bridge):
    """With a tab after `!new`, its options were the prompt: the session started with the
    default model, and the agent's first prompt was the command itself, tab and all. With one
    after `!stop` or after `!attach` in a topic without a session, the bridge answered
    "Unknown command"; `!attach` now reaches the attach, whose own refusal comes back."""
    b, fake, backend = bridge
    await user_message(b, fake, "@**Test Bot** !new\t--model m go")
    assert backend.create_session.await_args.args[0].settings.model == "m"
    assert backend.start_turn.await_args.args[1].text == "go"
    await user_message(b, fake, "@**Test Bot** !stop\tjobs")
    assert list(fake.messages.values())[-1]["content"] == "No background job is running here."
    await user_message(b, fake, "@**Test Bot** !attach\tnative", topic="another")
    last = list(fake.messages.values())[-1]["content"]
    assert last.startswith("Attach failed: Session is already attached"), last


async def test_the_bridge_reads_no_break_spaces_between_news_options(bridge):
    """#1560: the session starts with the model named, and the agent gets the prompt as typed."""
    b, fake, backend = bridge
    text = "@**Test Bot** !new --model\u00a0m\u00a0don't\u00a0go"
    await user_message(b, fake, text)
    assert backend.create_session.await_args.args[0].settings.model == "m"
    assert backend.start_turn.await_args.args[1].text == "don't\u00a0go"


async def test_file_refuses_after_any_white_space_what_it_refuses_after_a_space(actor, tmp_path):
    """#1543: the path after a tab, a no-break space or a line break is the one after a space
    (`removeprefix("!file").strip()`), so it meets the same checks (SPEC §11.4): the denylist
    and the workspace root, here by a real `LocalWorkspaceManager`, not the fixture's mock."""
    a, fake, _ = actor
    a.manager = LocalWorkspaceManager()
    (tmp_path / ".env").write_text("decoy\n")
    for path, reason in ((".env", "never uploaded"), ("../outside.txt", "outside the workspace")):
        answers = []
        for gap in (" ", *OTHER_GAPS):
            await a.command(f"!file{gap}{path}")
            answers.append(list(fake.messages.values())[-1]["content"])
        assert answers[0].startswith("Upload refused: ") and reason in answers[0], answers[0]
        assert answers == answers[:1] * len(answers), answers


async def test_attach_refuses_after_any_white_space_what_it_refuses_after_a_space(bridge):
    """#1543: the ID after any white space meets the check it meets after a space: one with
    white space in it is refused, and no session is opened."""
    b, fake, backend = bridge
    answers = []
    for n, gap in enumerate((" ", *OTHER_GAPS)):
        await user_message(b, fake, f"@**Test Bot** !attach{gap}two words", topic=f"t{n}")
        answers.append(list(fake.messages.values())[-1]["content"])
    assert answers == ["Attach failed: Usage: !attach ID"] * len(answers), answers
    backend.open_session.assert_not_awaited()
