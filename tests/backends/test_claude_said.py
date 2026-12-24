"""Which of a transcript's records a person said (#1772, SPEC §9.8): `!attach` shows the last of
them, its list the first, and never a record that Claude Code wrote itself.

The records are those of recorded sessions, trimmed to the fields that tell and to short texts:
2.1.283's and 2.1.311's headless ones (`sdk-cli`, as zab runs the CLI), and a terminal's."""

from __future__ import annotations

import json

import pytest

from zab.backends import claude as cb

PROMPT, STATUS = "Start a sub-agent in the background.", "What's the status?"
NOTE = (
    "<task-notification>\n<task-id>a1</task-id>\n<tool-use-id>toolu_1</tool-use-id>\n"
    "<output-file>/tmp/x/tasks/a1.output</output-file>\n<status>completed</status>\n"
    '<summary>Agent "check" finished</summary>\n</task-notification>'
)
REMINDER = (
    "<system-reminder>\n<tools-used-before-summary>Bash</tools-used-before-summary>\n"
    "</system-reminder>"
)
COMMAND = (
    "<command-name>/compact</command-name>\n            <command-message>compact"
    "</command-message>\n            <command-args></command-args>"
)
SDK = {"promptSource": "sdk"}
#: a notification's fields between two loops, by version
SYSTEM = {
    "2.1.283": {"promptSource": "system", "origin": {"kind": "task-notification"}},
    "2.1.311": {
        "promptSource": "system",
        "origin": {"kind": "task-notification", "producer": "session-task", "runId": "0m-1"},
    },
}


def user(content, **fields) -> dict:
    return {"type": "user", "isSidechain": False, **fields, "message": {"content": content}}


def queued(prompt, mode: str, **fields) -> dict:
    """A message that came during a tool call, written after the call's result."""
    inner = {"type": "queued_command", "prompt": prompt, "commandMode": mode, **fields}
    return {"type": "attachment", "isSidechain": False, "attachment": inner}


def answer(text: str) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def read(tmp_path, *records) -> tuple[str | None, str | None, str | None]:
    """A person's first and last messages and the last answer; the head's first is the same."""
    path = tmp_path / "s.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    summary = cb.read_transcript_summary(str(path))
    assert cb.read_transcript_head(str(path))["first_user"] == summary["first_user"]
    return summary["first_user"], summary["last_user"], summary["last_assistant"]


@pytest.mark.parametrize("version", SYSTEM)
@pytest.mark.parametrize("during_a_call", [False, True])
def test_a_notification_is_no_message_of_a_person(tmp_path, version, during_a_call):
    """Between two loops it is a `user` record; during a tool call, a queued one."""
    note = queued(NOTE, "task-notification") if during_a_call else user(NOTE, **SYSTEM[version])
    records = [user(PROMPT, **SDK), answer("Started."), note, answer("It finished.")]
    assert read(tmp_path, *records) == (PROMPT, PROMPT, "It finished.")


def test_the_recorded_sub_agents_session(tmp_path):
    """2.1.311's transcript of e2e scenario 17's part 1, whose copy has none of the fields: a
    steer between two loops, then a reminder and the notification, both Claude Code's."""
    records = [user(PROMPT), answer("Started."), user(STATUS), answer("Still running.")]
    assert read(tmp_path, *records, user(REMINDER), user(NOTE), answer("DONE")) == (
        PROMPT, STATUS, "DONE",
    )  # fmt: skip
    # nor is it with its field, alone or first
    assert read(tmp_path, user(REMINDER, isMeta=True), user("x", isMeta=True)) == (None,) * 3


def test_a_steer_taken_in_during_a_tool_call_is_the_last_message(tmp_path):
    """It is in no `user` record. An agent's message to Claude Code, queued the same way, isn't a
    person's."""
    start = [user(PROMPT, **SDK), answer("Working.")]
    assert read(tmp_path, *start, queued(STATUS, "prompt"))[1] == STATUS
    peer = {"isMeta": True, "origin": {"kind": "peer", "name": "x"}}
    assert read(tmp_path, *start, queued("from an agent", "prompt", **peer))[1] == PROMPT


def test_a_compactions_records_are_no_messages(tmp_path):
    """`/compact`, recorded on 2.1.283: the summary and the caveat have fields that say so, the
    command and its output none."""
    compaction = [
        user("This session is being continued from …", isCompactSummary=True),
        user("<local-command-caveat>Caveat: …</local-command-caveat>", isMeta=True),
        user(COMMAND),
        user("<local-command-stdout>Compacted </local-command-stdout>"),
    ]
    assert read(tmp_path, user(PROMPT, **SDK), *compaction)[:2] == (PROMPT, PROMPT)
    assert read(tmp_path, *compaction, user(STATUS, **SDK))[:2] == (STATUS, STATUS)


@pytest.mark.parametrize("fields", [{}, {"origin": {"kind": "human"}}])
def test_a_slash_command_that_starts_a_loop_is_shown_as_typed(tmp_path, fields):
    """`/review …`, from a topic, or at a terminal, where the record may name its origin. It is a
    person's prompt, which Claude Code writes in blocks (the CLI's own text, 2.1.337)."""
    bare = "<command-message>review</command-message>\n<command-name>/review</command-name>"
    full = f"{bare}\n<command-args>Lemma 2 in\nmain.tex</command-args>"
    typed = "/review Lemma 2 in\nmain.tex"
    assert read(tmp_path, user(PROMPT, **SDK), user(full, **fields))[:2] == (PROMPT, typed)
    assert read(tmp_path, user(bare, **fields))[:2] == ("/review", "/review")
    quoted = f"{full}\nWhat is this?"
    assert read(tmp_path, user(PROMPT, **SDK), user(quoted, **fields))[1] == quoted


@pytest.mark.parametrize(
    "said",
    [
        user(NOTE, **SDK),  # the block alone, in a zab session: its field says who sent it
        user(NOTE, promptSource="typed", origin={"kind": "human"}),  # at a terminal
        user(NOTE, origin={"kind": "human"}),
        queued(NOTE, "prompt"),
        user(f"What is this?\n{NOTE}"),  # an older CLI's record, with no field
        user(f"{NOTE}\nWhat is this?"),
        user(f"{NOTE}\nWhy did I get this twice?\n{NOTE}"),
        user(f"{NOTE}\n<system-reminder>"),  # a block that doesn't end is a person's words
    ],
)
def test_a_person_may_quote_a_block(tmp_path, said):
    text = said["message"]["content"] if said["type"] == "user" else NOTE
    assert read(tmp_path, user(PROMPT, **SDK), said)[1] == text


def test_a_terminals_shell_command_is_no_message(tmp_path):
    """`!ls` at a terminal: the command, then its output, in one record (the CLI's own text)."""
    records = [
        user("<bash-input>ls</bash-input>"),
        user("<bash-stdout>README.md</bash-stdout><bash-stderr></bash-stderr>"),
    ]
    assert read(tmp_path, user(PROMPT), *records)[1] == PROMPT


def test_a_message_typed_with_a_picture_shows_its_words(tmp_path):
    """A terminal's: a list, as a tool's result and Claude Code's own "[Request interrupted …]"
    are, which name no person."""
    human = {"promptSource": "queued", "origin": {"kind": "human"}}
    picture = [{"type": "image", "source": {}}, {"type": "text", "text": STATUS}]
    interrupted = [{"type": "text", "text": "[Request interrupted by user]"}]
    result = [{"type": "tool_result", "tool_use_id": "t", "content": "x"}]
    records = [user(PROMPT), user(picture, **human), user(result), user(interrupted)]
    assert read(tmp_path, *records)[1] == STATUS
    assert read(tmp_path, user(PROMPT), user(picture[:1], **human))[1] == PROMPT  # no words


def test_a_transcript_without_a_persons_message_has_none(tmp_path):
    side = {**user("the sub-agent's task"), "isSidechain": True}
    records = [user(NOTE, **SYSTEM["2.1.311"]), side, answer("It finished.")]
    assert read(tmp_path, *records) == (None, None, "It finished.")
