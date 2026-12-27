"""`workshop/admin/agent_instructions.py`: the agents' standing instructions on a VM (PM on
issue #36, Mon 19:00): a managed block replaced on every push, the participant's section kept."""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys

import agent_instructions as ai
import pytest

from claude_recordings import recording

FILES = pathlib.Path(__file__).resolve().parents[2] / "workshop" / "ami" / "files"
SCRIPT = (
    pathlib.Path(__file__).resolve().parents[2] / "workshop" / "admin" / "agent_instructions.py"
)


def files(home: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    return home / ".codex" / "AGENTS.md", home / ".claude" / "CLAUDE.md"


def test_missing_files_are_created(tmp_path):
    assert ai.install(str(tmp_path), "# Workshop VM\n\nv1\n") == ("created", "created")
    agents, claude = files(tmp_path)
    text = agents.read_text()
    assert text.startswith(ai.START + "\n") and "v1" in text
    assert text.index(ai.END) < text.index(ai.PERSONAL_HEADER)
    assert "Both agents read this file at the start of every session, in every topic." in text
    assert claude.read_text() == "@~/.codex/AGENTS.md\n"
    assert oct(agents.stat().st_mode & 0o777) == "0o644"
    assert oct(claude.stat().st_mode & 0o777) == "0o644"
    # a second run changes nothing
    assert ai.install(str(tmp_path), "# Workshop VM\n\nv1\n") == ("unchanged", "unchanged")


def test_a_rerun_replaces_only_the_block_and_keeps_the_personal_section(tmp_path):
    ai.install(str(tmp_path), "managed v1\n")
    agents, _ = files(tmp_path)
    notes = "\n- Works on modular forms; home page https://example.org/~alice\n"
    agents.write_text("Text before, kept.\n" + agents.read_text() + notes)
    before = agents.read_text()
    assert ai.install(str(tmp_path), "managed v2\n")[0] == "updated"
    after = agents.read_text()
    assert "managed v2" in after and "managed v1" not in after
    # nothing outside the markers changed
    head, tail = before.split(ai.START)[0], before.split(ai.END)[1]
    assert after.startswith(head) and after.endswith(tail)
    assert after.count(ai.PERSONAL_HEADER) == 1 and notes.strip() in after


def test_an_unmarked_file_is_replaced_and_a_missing_personal_section_added(tmp_path):
    agents, claude = files(tmp_path)
    agents.parent.mkdir()
    claude.parent.mkdir()
    old = (FILES / "agent-instructions.md").read_text().replace("the workshop's file server", "x")
    agents.write_text(old)  # the AMI's copy, no markers
    claude.write_text(old)
    assert ai.install(str(tmp_path), "managed\n") == ("updated", "updated")
    assert agents.read_text() == ai.block("managed\n") + "\n" + ai.PERSONAL
    assert claude.read_text() == "@~/.codex/AGENTS.md\n"
    # markers without the personal section's header below: the header goes first, then the
    # intro, then what was there (the participant's notes)
    agents.write_text("intro\n" + ai.block("old") + "extra\n")
    ai.install(str(tmp_path), "new\n")
    assert agents.read_text() == (
        "intro\n"
        + ai.block("new")
        + "\n"
        + ai.PERSONAL_HEADER
        + "\n\n"
        + ai.PERSONAL_INTRO
        + "\nextra\n"
    )


def test_an_unmarked_file_with_the_personal_header_keeps_the_notes(tmp_path):
    """PM on #36 (Mon 22:30, item 3): an agent rewrote the file and dropped the markers; the
    participant's section, from its header on, is kept."""
    agents, _ = files(tmp_path)
    agents.parent.mkdir()
    personal = ai.PERSONAL_HEADER + "\n\n- Works on Shimura curves.\n- Answers in French.\n"
    agents.write_text("# Workshop VM\n\nsome old text\n\n" + personal)
    assert ai.install(str(tmp_path), "managed\n")[0] == "updated"
    assert agents.read_text() == ai.block("managed\n") + "\n" + personal
    # the header must start a line: a mention of it in a sentence is not the section
    agents.write_text(f"see {ai.PERSONAL_HEADER} below\n")
    ai.install(str(tmp_path), "managed\n")
    assert agents.read_text() == ai.block("managed\n") + "\n" + ai.PERSONAL


def test_text_after_the_end_marker_on_its_line_is_kept(tmp_path):
    """PM nit (:64): the rest of the end marker's line was dropped."""
    agents, _ = files(tmp_path)
    agents.parent.mkdir()
    agents.write_text(ai.block("old").rstrip("\n") + " - Prefers Magma.\n\n" + ai.PERSONAL)
    ai.install(str(tmp_path), "new\n")
    assert agents.read_text() == ai.block("new") + "- Prefers Magma.\n\n" + ai.PERSONAL


def test_a_deleted_header_does_not_duplicate_the_intro(tmp_path):
    """PM nit (:67): only the header was deleted; it comes back, the intro is not repeated."""
    agents, _ = files(tmp_path)
    agents.parent.mkdir()
    agents.write_text(ai.block("old") + "\n" + ai.PERSONAL_INTRO + "\n- Likes tables.\n")
    ai.install(str(tmp_path), "new\n")
    text = agents.read_text()
    assert text.count("This section belongs to the participant.") == 1
    assert text == (
        ai.block("new")
        + "\n"
        + ai.PERSONAL_HEADER
        + "\n\n"
        + ai.PERSONAL_INTRO
        + "\n- Likes tables.\n"
    )


def test_a_file_that_is_not_utf8_is_left_alone_and_claude_md_still_installed(tmp_path):
    """PM on #36 (Mon 22:30, item 2): reported, not a crash; the other file still goes in."""
    agents, claude = files(tmp_path)
    agents.parent.mkdir()
    agents.write_bytes(b"notes in latin-1: \xe9\n")
    agents_outcome, claude_outcome = ai.install(str(tmp_path), "managed\n")
    assert agents_outcome.startswith("left alone: not UTF-8") and claude_outcome == "created"
    assert agents.read_bytes() == b"notes in latin-1: \xe9\n"
    assert claude.read_text() == "@~/.codex/AGENTS.md\n"


NOTES = "\n- Works on modular forms.\n- Prefers tables.\n"


@pytest.mark.parametrize("old", ai.OLD_INTROS)
def test_an_intro_zab_wrote_before_becomes_the_current_one(tmp_path, old):
    """#1113: a VM set up before keeps the old intro, which sent every "remember" to this file
    and contradicts the block's "Remembering"; an intro exactly as zab wrote it is replaced,
    the participant's notes below it are kept, and a rerun changes nothing."""
    agents, _ = files(tmp_path)
    agents.parent.mkdir()
    agents.write_text(ai.block("old") + "\n" + ai.PERSONAL_HEADER + "\n\n" + old + NOTES)
    assert ai.install(str(tmp_path), "new\n")[0] == "updated"
    assert agents.read_text() == ai.block("new") + "\n" + ai.PERSONAL + NOTES
    assert ai.install(str(tmp_path), "new\n")[0] == "unchanged"


@pytest.mark.parametrize("old", ai.OLD_INTROS)
def test_an_old_intro_without_markers_or_header_is_replaced_too(tmp_path, old):
    """The paths that keep the section without the markers (an agent rewrote the file) or
    without its header (the header alone was deleted) replace an old intro as well."""
    agents, _ = files(tmp_path)
    agents.parent.mkdir()
    agents.write_text("# rewritten\n\n" + ai.PERSONAL_HEADER + "\n\n" + old + NOTES)
    ai.install(str(tmp_path), "new\n")
    assert agents.read_text() == ai.block("new") + "\n" + ai.PERSONAL + NOTES
    agents.write_text(ai.block("old") + "\n" + old + NOTES)
    ai.install(str(tmp_path), "new\n")
    text = agents.read_text()
    assert text == ai.block("new") + "\n" + ai.PERSONAL_HEADER + "\n\n" + ai.PERSONAL_INTRO + NOTES
    assert old not in text


def test_an_intro_the_participant_edited_stays(tmp_path):
    """Only an intro byte for byte as zab wrote it is replaced: an edited one is theirs, and so
    is an old intro's text quoted inside a line of their notes."""
    agents, _ = files(tmp_path)
    agents.parent.mkdir()
    edited = ai.OLD_INTROS[1].replace("every session.", "every session!")
    quoted = "- Quote: " + ai.OLD_INTROS[1]
    section = ai.PERSONAL_HEADER + "\n\n" + edited + NOTES + quoted
    agents.write_text(ai.block("old") + "\n" + section)
    ai.install(str(tmp_path), "new\n")
    assert agents.read_text() == ai.block("new") + "\n" + section


def test_the_personal_section_names_the_file():
    """#36: agents edit ~/.codex/AGENTS.md for what holds in every topic; #1113: only that, since
    every session of every topic loads it, and a topic's notes stay in the topic."""
    assert "`~/.codex/AGENTS.md`" in ai.PERSONAL_INTRO
    assert "standing instructions for every topic go here" in ai.PERSONAL_INTRO
    assert "Notes about one topic's work stay in that topic." in ai.PERSONAL_INTRO
    assert "memory feature" not in ai.PERSONAL_INTRO


@pytest.mark.parametrize(
    "broken",
    [
        f"{ai.START}\nno end\n",
        f"{ai.END}\n{ai.START}\n",
        f"{ai.START}\n{ai.START}\n{ai.END}\n",
    ],
)
def test_broken_markers_leave_the_file_alone(tmp_path, broken):
    agents, _ = files(tmp_path)
    agents.parent.mkdir()
    agents.write_text(broken + "my notes\n")
    outcome, claude = ai.install(str(tmp_path), "managed\n")
    assert outcome.startswith("left alone: ") and claude == "created"
    assert agents.read_text() == broken + "my notes\n"
    managed = tmp_path / "managed.md"
    managed.write_text("managed\n")
    res = subprocess.run(  # noqa: S603 - argument list, test only
        [sys.executable, str(SCRIPT), str(managed), "--home", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 2 and "~/.codex/AGENTS.md left alone" in res.stderr
    assert "fix it by hand and rerun" in res.stderr


def test_claude_md_keeps_anything_beyond_the_import():
    assert ai.merge_claude(None) == "@~/.codex/AGENTS.md\n"
    assert ai.merge_claude("") == "@~/.codex/AGENTS.md\n"
    assert ai.merge_claude("# Workshop VM\n\nold copy\n") == "@~/.codex/AGENTS.md\n"
    assert ai.merge_claude("@~/.codex/AGENTS.md\n\nmy own note\n") is None  # left as it is
    assert ai.merge_claude("my own note\n") == "@~/.codex/AGENTS.md\n\nmy own note\n"


def test_the_script_runs_as_the_vm_runs_it(tmp_path):
    """The command push_config sends: the system Python, the script, the shipped text; the
    tools section from the VM's list (#475), here one with a tool, then none."""
    listing = tmp_path / "tools.json"
    listing.write_text(
        '{"schema": 1, "image": "img", "built": "2026-10-20", "tools": [{"name": "PARI/GP", '
        '"version": "2.17.4", "area": "Number theory", "call": "gp -q f.gp"}]}'
    )

    def run(*extra: str) -> list[str]:
        argv = [sys.executable, str(SCRIPT), str(FILES / "agent-instructions.md")]
        res = subprocess.run(  # noqa: S603 - argument list, test only
            [*argv, "--home", str(tmp_path), *extra], capture_output=True, text=True, check=True
        )
        return res.stdout.splitlines()

    assert run("--tools", str(listing)) == [
        "AGENTS.md created, CLAUDE.md created",
        f"tools: 1 from {listing}",
    ]
    text = files(tmp_path)[0].read_text()
    assert "the workshop's file server" in text and "only as downloads" not in text
    assert "### Number theory\n- **PARI/GP** 2.17.4: `gp -q f.gp`\n" in text
    assert "zab:tools" not in text
    assert run("--tools", str(tmp_path / "none.json")) == [
        "AGENTS.md updated, CLAUDE.md unchanged",
        f"tools: none in the instructions ({tmp_path / 'none.json'}: missing)",
    ]
    assert "- **PARI/GP**" not in files(tmp_path)[0].read_text()


def test_the_shipped_text_matches_the_pms_items():
    doc = (FILES / "agent-instructions.md").read_text()
    assert "professional research mathematician" in doc
    # any workshop's (#475), no longer "number theory (Oct 9\u201310, 2026)"
    assert "at a workshop on AI agents in\nmathematics. Be precise" in doc
    assert "number theory" not in doc and "Oct 9" not in doc
    assert "separate what is proved from what is observed" in doc
    flat = " ".join(doc.split())
    assert "the workshop's file server" in doc and "for anyone who has the link" in flat
    # PM on #36 (Mon 22:30, #169 item 1): images and PDFs go to Zulip; SVG only inside HTML
    assert "Images (PNG, JPEG, GIF) and PDFs are uploaded to Zulip" in flat
    assert "use SVG only inside HTML pages" in flat
    # #1596, D1: an answer's links open only what it and its diff link; a page's folder
    assert (
        "An answer's links open only the files that answer and its diff link, as they were "
        "when you answered. A linked HTML or Markdown file brings the rest of its folder, "
        "except at the repository's root: keep a page that has files of its own (images, "
        "scripts, data) in a folder of its own, with them, and keep a page at the root "
        "self-contained."
    ) in flat
    assert "open every file of that snapshot" not in flat
    # #1113: the shared section only for what holds in every topic; a topic's notes stay there
    assert "only for facts about the participant and standing instructions meant for every" in flat
    assert (
        "Notes about this topic's work stay in the topic" in flat and "`~/.codex/AGENTS.md`" in flat
    )
    assert "Codex: leave your memories feature off." in flat
    assert "Don't use your own memory feature" not in flat
    assert "Present substantial results as a web page" in doc and "KaTeX" in doc
    # #256, #448: files render on the file server, and a line links as `path:42` or `#L42`
    assert "Markdown renders as on GitHub, with math" in flat
    assert "highlighted with line numbers" in flat
    assert "`src/check.gp:42`, or a link to `src/check.gp#L42`, opens at line 42" in flat
    # a directory's link is a bare file list (workshop/files/server.py): link the README
    assert "link the README itself (a directory's link shows only its file list)" in flat
    assert "linked from the README." in flat
    assert "do not produce HTML or SVG" not in doc  # false since the file server
    assert ai.START not in doc and ai.END not in doc  # the markers come from the script


def test_the_agents_stay_visible_and_responsive_during_a_turn():
    """#653 (Drew, Oct 25): a steer waits for the current tool call, so no call blocks for more
    than about 50 s (the 4-minute loops are gone); the agents say what they do, answer
    mid-turn messages at once, and note progress after each check. Sub-agents run in the
    background, as both agents can (DECISIONS, the 2026-10-25 rows of #653's VERIFY a and b),
    for thinking, one at a time, never nested, and are stopped before a turn ends (the review
    of #659)."""
    doc = (FILES / "agent-instructions.md").read_text()
    flat = " ".join(doc.split())
    for needle in (
        "## During a turn: stay visible and responsive",
        "all the participant sees in Zulip is the bridge's status message",
        # item 1
        "Before a step that may take more than about 10 seconds, write one short sentence: "
        "what you are about to do, and why.",
        "While you wait on a command or a sub-agent, write a note at least once a minute: never "
        "two waiting calls in a row without one.",
        # item 2
        "Answer mid-turn messages at once.",
        "the message reaches you after your current tool call",
        "Never keep the answer to a mid-turn question for the final reply only, and if it still "
        "matters at the end, repeat it there: the status message's notes are gone once the turn "
        "ends.",
        # item 3, and the rules kept from #189
        "never block for more than about 50 seconds in one call",
        # a call that can't be backgrounded (the 2026-10-25 #249 row: 1 min 22 s)
        "the first Lean tool call after the VM starts can take a minute or two), say so before "
        "you make it.",
        "Run a command in the foreground only when it finishes within about 50 seconds.",
        "check it every 30 to 50 seconds, in calls of at most 50 seconds each, so that your notes "
        "come less than a minute apart",
        # 50 s calls: with 60 s ones, the notes came 62-65 s apart (the live check)
        "`for i in $(seq 5); do kill -0 $PID 2>/dev/null || break; sleep 10; done; "
        "tail -n 5 job.log`",
        # Codex: `&` and `nohup` jobs die with the call; a unified-exec session lives on
        "Codex: start it with `exec_command` and a short `yield_time_ms`, with its output also in "
        "a log file (for example `python3 -u run.py 2>&1 | tee job.log`)",
        "`write_stdin` (no input) and a `yield_time_ms` of at most 50000",
        "A command put in the background with `&` or `nohup` is stopped when the call that "
        "started it ends.",
        "After each check, before the next call, write a one-line progress note: the time "
        "elapsed and what is known so far.",
        # the sanity check of the review round: Claude checked a sub-agent's log three times
        # with no note between, 171 s of silence
        "Never make two waiting calls in a row without a note between them, even when little "
        "has changed.",
        "Write the note right after each check's result, before the next check",
        # a command in a turn ends with it; a background job (#655) outlives it
        "So never end a turn waiting for a command, and never promise to report back later, "
        "except on a background job.",
        "continuing needs a new request",
        # item 4, for both agents
        "## Sub-agents",
        "For substantial work that needs thinking (a literature search, a proof attempt, an "
        "independent check of a result)",
        "A long computation is not such work: run it as a command or a background job",
        "the Agent tool with `run_in_background: true`",
        "Never run a long sub-agent in the foreground",
        "`spawn_agent`, then `wait_agent` with a timeout of at most 50 seconds per call",
        "Start one at a time, unless the participant asks for more.",
        "A sub-agent doesn't start sub-agents of its own: say so in its task.",
        "Don't end your turn while a sub-agent runs.",
        "stop it first (Codex: `interrupt_agent`), and say in your reply what it had found.",
        # #660, #847: the bridge stops Codex's sub-agents too, but no command of either (#1808)
        "The participant's `!stop` ends your turn and its sub-agents.",
        "In Codex a command still running goes on, even one you were waiting for.",
        # only when something ran: no search after every `!stop`
        "Codex: if a command or a sub-agent was running when your turn was stopped, begin your "
        "next turn with one look for a command that the stopped turn, or a sub-agent stopped "
        "with it, left running (not a background job).",
        # "even a Lean build's": the Lean section says never to stop a build
        "Unless the participant wants it to go on, stop all its processes, even a Lean build's, "
        "by their PIDs, never by name, check that they are gone, and say so.",
        "may run the same command: go by its start time and directory, and if you can't tell "
        "which is yours, stop nothing and say so.",
        "Sub-agents use up the participant's plan limits faster.",
        "`!usage`",
    ):
        assert needle in flat, needle
    assert "4 minutes" not in flat and "seq 8" not in flat and "60 seconds" not in flat
    assert "a long computation, a literature search" not in flat  # computations aren't delegated
    # the shell loop stays one code span on one line: a wrapped span would break it
    assert "\n    `for i in $(seq 5); do kill -0 $PID" in doc


def test_the_agents_note_progress_while_a_subagent_runs():
    """#668 (Drew, Nov 7: option 1 for both agents): while a background sub-agent runs, the
    agent keeps reading its log and notes progress after every check. Claude Code's launch
    message for a background agent says "You know nothing about its results until that
    notification arrives — do not report, assume, or predict them" (the recording
    `subagent_background.jsonl`), and with v0.2.11's text Claude went 130 s without a note
    (DECISIONS, 2026-10-26): the text says that the warning is about findings, not progress."""
    doc = (FILES / "agent-instructions.md").read_text()
    section = " ".join(doc.split("## Sub-agents")[1].split("\n## ")[0].split())
    for needle in (
        "While it runs, keep checking on it as above, every 30 to 50 seconds until it is done.",
        # the live check at 496b2f58: notes about 42 s apart, but two or three checks in a row
        # without one (88 s and 127 s) in two topics of three
        "Write the note right after each check's result, before the next check: never two "
        "checks in a row without a note between them.",
        "A note is one line: how long it has run and what its log shows.",
        # #922's review, N6: a sub-agent has no PID for the `kill -0` loop
        "Claude Code: check it with a bounded wait and its log's tail, for example "
        "`for i in $(seq 4); do sleep 10; done; tail -n 5 sub.log`.",
        "The message that starts a background sub-agent tells you not to report its results "
        "until you are told that it has finished.",
        "That is about its findings, not its progress: the notes are still due after every "
        "check, and a status question still gets an answer.",
        "Say what its log shows so far, and don't guess at what it will find.",
    ):
        assert needle in section, needle
    # the loop stays one code span on one line
    assert "\n    `for i in $(seq 4); do sleep 10; done; tail -n 5 sub.log`." in doc
    fixture = recording("subagent_background")
    assert "do not report, assume, or predict them" in fixture.read_text()  # what it answers


def test_the_agents_run_long_work_as_background_jobs():
    """#655 (design 6687462623, PR 8; Drew, Nov 7: J1-J4 (a), and only the VM's limits): work
    longer than a few minutes, or that the participant needn't wait for, goes to
    `zab job start` (SPEC §7.14), after which the agent ends its turn; zab posts when it ends
    and starts a report turn. A few minutes' command the participant waits for stays in the
    turn, checked with a note after each check (#653, #668)."""
    doc = (FILES / "agent-instructions.md").read_text()
    section = doc.split("## Long-running commands")[1].split("\n## ")[0]
    flat = " ".join(section.split())
    for needle in (
        # #1065: 2.1.311 holds the turn for a background command until it ends or reaches its
        # time limit, then runs a loop that tells the agent; with steering on, the bridge takes
        # messages meanwhile (SPEC §9.7; the live checks L3 and L3b; Codex on #1266: steering
        # can be off, `push_config.py --no-claude-steer`); #926's review, B2: a Codex exec
        # session runs on until its thread unloads
        # #1291 (Codex on #1266): only a main-thread command holds the turn
        "In Claude Code, a command you started in the background yourself holds the turn open "
        "until it ends, then you are told in the same turn: all that time the turn keeps one of "
        "the VM's turn slots and shows Working, and with zab's steering on, its default, the "
        "participant's messages still reach you meanwhile.",
        # R4b: 30 minutes in stream-json input; L3: 600 s in text input, as with steering off
        "stops such a command at its time limit, the `timeout` you gave it, else 30 minutes by "
        "default (10 with zab's steering off), and tells you so.",
        # the 2.1.311 fixture `subagent_background_quick` (below)
        # #1303's review: Codex has sub-agents too; what to do instead; the next turn may tell
        "In Claude Code, a command that a sub-agent starts in the background doesn't hold the "
        "turn: it is stopped a few seconds after your last reply, and nothing in that turn "
        "tells you. So have a sub-agent run its commands in the foreground, and run what must "
        "outlast the sub-agent as a background job (below).",
        "A Codex command may run on after the turn, and nothing reports its end.",
        "anything longer than a few minutes goes to a background job: `zab job start` is "
        "the only way zab tracks a command past your turn and reports its end, and it frees the "
        "turn's slot.",
        "A command of a few minutes, whose result the participant is waiting for: start it so "
        "that it keeps running between your tool calls",
        "Anything longer (a long computation, a search, a long build), or anything the "
        "participant needn't wait for: run it as a background job, which outlives your turn:",
        "`zab job start --name rank-search -- python3 -u search.py --bound 1e7`.",
        # #932's NAME_RE
        "The name is up to 32 lower-case letters, digits and dashes, starts with a letter or "
        "digit, is not `jobs`, and is not the name of another of your running jobs.",
        "Everything after `--` runs without a shell (a pipeline is `bash -c '...'`), in the "
        "current directory, with no input, its output in a log.",
        # #928's unit: NoNewPrivileges=yes
        "A job can't use `sudo`: install what it needs before you start it.",
        # J1 (a): a report turn by default, `--no-report` per job
        # #926's review, N1: what `start` prints decides what to say
        "Go by what `zab job start` prints.",
        "tell the participant what runs, roughly for how long, and that zab will post when it "
        "ends and you will report (on a job under 2 minutes, once they write again); then end "
        "your turn.",
        "With `--no-report`, zab only posts;",
        # #1097, criterion 3: `--report` whatever the threshold
        "with `--report`, zab starts a report turn however short the job runs: use it only when "
        "the participant waits on a short job's result.",
        # #1097, criterion 4: what a report turn is, when it fires, and what it costs
        "A report turn is a whole turn of yours over this conversation, started by zab when a "
        "job that ran 2 minutes or more ends (or one started with `--report`), at most one in a "
        "row without a message from the participant; after a job longer than an hour, its first "
        "request writes the whole conversation to the prompt cache again, the cost of a long "
        "message.",
        "When it says the job is unattached, nothing will be posted and no turn will start: say "
        "so.",
        "When it exits with 1 (the job failed at once) or 2 (refused: a limit, a full disk), say "
        "what it printed.",
        "Don't check on it in later turns unless the participant asks: `zab job status NAME`",
        "`zab job log NAME`, and `zab job list` (your jobs in this topic).",
        # J3 (a): `!stop` stops the turn only
        "`zab job stop NAME` stops it, and so does the participant's `!stop NAME`; their `!stop` "
        "alone stops your turn, not the job.",
        # #942's prompt (Appendix A.3) and its notes that wait
        "When zab starts a turn because a job ended (its message includes "
        "`[zab: a background job ended]`), read what the job left and report the result "
        "briefly, as the answer to what was asked. Start nothing new unless asked.",
        "notes on jobs that ended meanwhile (a short job, or one past the limit of one report "
        "turn in a row), between `[zab: background jobs]` and `[end of background jobs]`: "
        "report on those too.",
        # #655's VERIFY V4 (6707114729): under `-p` a `Monitor` holds the turn open until its
        # event, unbounded, and `ScheduleWakeup` never fires (the CLI has exited by then)
        # only `ScheduleWakeup` was measured (V4); a `CronCreate` saved to disk might fire in a
        # later turn, so "don't work", not "never fire" (#926's approval, 6711824077)
        "Claude Code: never use `ScheduleWakeup` or `CronCreate`: they don't work under zab, "
        "since Claude Code exits when your turn ends.",
        "Never use `Monitor` to wait: for a few minutes, use the bounded checks above, with a "
        "note after each; for longer, a background job.",
        "A `Monitor` wait keeps your turn open, holding one of the VM's turn slots, for as long "
        "as it lasts. zab's post and report turn are how you wait for a job.",
        # #926's review, N6
        "Write results and checkpoints to files, and copy what matters into the repository: a "
        "VM stop cuts a job off, nothing restarts it, and its log is deleted 14 days after it "
        "ends.",
        # #928's unit: KillMode=control-group, TimeoutStopSec=15, the wrapper ignoring TERM; at
        # a VM shutdown, Ubuntu's `user@.service` gives 5 s (#926's review, B1)
        "A job gets exactly one SIGTERM when it is stopped (`zab job stop NAME`, `!stop NAME`), "
        "at its time limit, or when the VM shuts down, and SIGKILL 15 seconds later, or about 5 "
        "seconds later when the VM shuts down.",
        "A long job should save its progress within a few seconds of SIGTERM, for example with a "
        "`trap` in bash or a signal handler in Python.",
        # J2 (a), and the VM's limits only: no limit per topic
        "The limits, which `zab job start` prints: 4 jobs at once on this VM, 12 hours each, "
        "after which a job is stopped, and at most 75% of the memory for all of them together.",
        "A report turn uses the participant's plan as a message does: say so when you start a job.",
        "Never use `nohup`, `setsid` or `&` for work that should outlive your turn: "
        "`zab job start` is the only way zab tracks it and reports its end.",
    ):
        assert needle in flat, needle
    assert "per topic" not in flat and "2 jobs" not in flat  # Drew, Nov 7: the VM's limits only
    # the example stays one code span on one line, as the shell loop does
    assert "\n    `zab job start --name rank-search -- python3 -u search.py --bound 1e7`." in doc


def test_a_subagents_background_command_is_stopped_after_the_last_reply():
    """#1291 (Codex on #1266): what the instructions say of a sub-agent's command is what the
    2.1.311 recording `subagent_background_quick` shows. The command (`owned_by_subagent`) is
    stopped about 5 s after the last `result`, and no loop follows to tell the agent; only the
    main thread's commands hold the turn (SPEC §7.14, §9.7)."""
    fixture = recording("subagent_background_quick", "2.1.311")
    out = []
    for line in fixture.read_text().splitlines():
        rec = json.loads(line)
        if rec.get("kind") == "stdout":
            out.append((rec["t"], rec["data"]))
    owned = {d["task_id"] for _, d in out if d.get("subtype") == "task_started"} & {
        d["task_id"] for _, d in out if d.get("owned_by_subagent")
    }
    assert len(owned) == 1
    results = [t for t, d in out if d.get("type") == "result"]
    stopped = [
        t
        for t, d in out
        if d.get("subtype") == "task_notification"
        and d["task_id"] in owned
        and d["status"] == "stopped"
    ]
    assert len(stopped) == 1 and 4 < stopped[0] - results[-1] < 6  # after the last reply


def test_the_agents_write_times_as_zulip_times():
    """#673 (Drew, Oct 27): a time goes in Zulip's `<time:…>`, in UTC, which each reader sees in
    their own time zone; Claude's answer had said "The job started at 01:08:38", in UTC with no
    zone, and quoted epoch seconds. Inside backticks it would not render."""
    sharing = (FILES / "agent-instructions.md").read_text().split("## Sharing results in Zulip")[1]
    flat = " ".join(sharing.split("\n## ")[0].split())
    for needle in (
        "Write a time of day or a date and time, in your notes and your reply, as Zulip's "
        "`<time:2026-10-27T01:08:38Z>`, in UTC and not in backticks: each reader sees it in "
        "their own time zone.",
        "Never a bare clock time (`01:08:38`), and no epoch seconds in prose.",
        # a time quoted from a log or code is quoted as it is (the review of #676)
        "Durations stay plain (`3 min 0 s`), and times inside quoted logs, command output or "
        "code stay exactly as they are.",
    ):
        assert needle in flat, needle


def test_every_language_the_instructions_name_is_rendered_with_line_numbers():
    """Reviewer on #449: the instructions name only languages the file server highlights with
    line numbers, which the bridge links lines of (`SERVED_LINE_EXT`, kept equal to the
    server's list by tests/workshop/files/test_render.py)."""
    from zab.render.links import SERVED_LINE_EXT

    flat = " ".join((FILES / "agent-instructions.md").read_text().split())
    named = flat.split("source files (", 1)[1].split(")", 1)[0].split(", ")
    extensions = {
        "Python/Sage": {"py", "sage"}, "Lean": {"lean"}, "PARI/GP": {"gp"}, "Magma": {"m"},
        "GAP": {"g", "gd", "gi"}, "Macaulay2": {"m2"}, "Julia": {"jl"}, "C/C++": {"c", "cpp"},
        "Rust": {"rs"}, "TeX": {"tex"}, "shell": {"sh"}, "JSON": {"json"}, "YAML": {"yaml"},
    }  # fmt: skip
    assert set(named) == set(extensions)
    for name in named:
        assert extensions[name] <= SERVED_LINE_EXT, name


def test_the_agents_share_files_with_zab_share_never_with_an_answers_link():
    """#710 criterion 6: a share link from `zab share`, what it opens, that it lasts until
    revoked, and how to revoke it; never an answer's own link, which opens every file that
    answer and its diff link, for 30 days (#1596)."""
    sharing = (FILES / "agent-instructions.md").read_text().split("## Sharing results in Zulip")[1]
    flat = " ".join(sharing.split("\n## ")[0].split())
    for needle in (
        "Never offer an answer's own link to the file server for sharing: it opens every file "
        "that answer and its diff link, and ends after 30 days.",
        "run `zab share PATH…` (see `zab share --help`) in the topic's checkout, and give the "
        "link it prints",
        "the link opens only what was shared, for anyone who has it",
        "it keeps working until it is revoked (after the VM ends, and even if the repository is "
        "deleted)",
        "ask an agent while the VM runs (`zab share --revoke NAME`), or the organizers after.",
    ):
        assert needle in flat, needle


def test_the_agents_make_a_live_link_for_a_page_that_changes():
    """#1109 criterion 4: `zab share --live NAME`, run again with the same name after each
    update, keeps one URL; revoked with every version shared under it."""
    sharing = (FILES / "agent-instructions.md").read_text().split("## Sharing results in Zulip")[1]
    flat = " ".join(sharing.split("\n## ")[0].split())
    for needle in (
        "When the participant wants a link that keeps the same URL while the work changes (a "
        "dashboard, the newest draft), run `zab share --live NAME PATH…`",
        "Run the same command with the same NAME after each update they should see: the URL "
        "stays the same, and opens the newest version.",
        "`zab share --revoke NAME` revokes it with every version shared under it.",
    ):
        assert needle in flat, needle


def test_a_share_or_live_link_is_the_answers_link_to_click():
    """#1180: on Dec 4 a live-link answer linked the file's name to the answer's snapshot (the
    bridge links a path in backticks or a markdown link to it), and gave the live link as a bare
    URL in bold, which Zulip doesn't autolink: its URL pattern wants a space or one of a few
    characters before a URL, and `*` isn't one; inside the bold, Zulip doesn't look for URLs
    again. The share or live link is a markdown link with the file's name as its text; the file
    is named in plain text; any snapshot link says what it is."""
    sharing = (FILES / "agent-instructions.md").read_text().split("## Sharing results in Zulip")[1]
    flat = " ".join(sharing.split("\n## ")[0].split())
    for needle in (
        "In an answer that gives a share link or a live link, make that link the one to click: a "
        "markdown link whose text says what it opens, `[dash.html](<the link it printed>)`: the "
        "file's name for one file, the folder's for a folder, and words such as \"the shared "
        'files" for several, whose link opens a listing of them.',  # Codex round 2 on #1192
        # #1199: an updated live link's URL keeps its first run's path (Codex on #1216)
        "A live link's URL keeps the path its first run gave it: the one file or folder that run "
        "shared, which each update must share again, or, if it shared several, the listing of "
        "the newest version's files. Label it by that: the first run's file or folder, or \"the "
        'shared files".',
        "Never give it as a bare URL in bold: Zulip doesn't make a URL inside `**…**` clickable.",
        # #1199: an image or a PDF uploads first (`zab.render.links._render`), else falls
        # back to the snapshot (Codex on #1216)
        "name the files in plain text, without backticks or a link to their paths. Those become "
        "links of the answer's own, which a reader takes for the share: a Zulip upload for an "
        "image or a PDF it can upload, else an answer's link, as for any other file.",
        "say that link is this version in the repository, not for sharing.",
    ):
        assert needle in flat, needle


def test_the_bridge_leaves_a_share_link_as_written_and_links_a_named_path():
    """#1180: what the instructions rest on. The bridge rewrites a path in backticks or a
    markdown link to its file (a snapshot link), but never a markdown link to a URL, nor a
    file named in plain text (`zab.render.links.find_candidates`)."""
    from zab.render.code import protect_code
    from zab.render.links import find_candidates

    url = "https" + "://files.example.org/repo/live/0123abcd/dash.html"
    for text, paths in (
        (f"I made [dash.html]({url}), a live link to dash.html.", []),
        ("See `dash.html`, or [dash.html](dash.html).", ["dash.html", "dash.html"]),
    ):
        protected, table = protect_code(text)
        assert sorted(c.path for c in find_candidates(protected, table)) == paths, text


def test_the_instructions_name_no_host_or_organization():
    """#693 criterion 3: every deployment's VMs get this text, the AMI's copy included, which
    is built before any file server is known: so it says "the workshop's file server", and
    names neither a host nor an organization."""
    doc = (FILES / "agent-instructions.md").read_text()
    assert "mathagents" not in doc.lower()
    assert "://" not in doc and not re.search(r"\b[a-z0-9-]+\.(?:org|com|net|io)\b", doc)
    flat = " ".join(doc.split())
    assert "open in the browser from the workshop's file server, for anyone who has" in flat


def test_the_agents_revoke_an_answers_link_when_asked():
    """#1596 (PR 2), D1's bullet: an answer's link, or every one of the repository, revoked by
    `zab share`, in the topic's checkout; what it printed told; another answer's link stays."""
    sharing = (FILES / "agent-instructions.md").read_text().split("## Sharing results in Zulip")[1]
    flat = " ".join(sharing.split("\n## ")[0].split())
    assert (
        "When the participant wants an answer's link to stop working, run `zab share --revoke "
        "<the link>` in the topic's checkout: it revokes every link of that answer, which the "
        "file server stops serving at its next fetch of the repository, and asks it for one. For "
        "every answer's link of this repository so far, run `zab share --revoke-answers`. Tell "
        "them what it printed, and that they can open the link to see `Not found` once it has "
        "stopped. Another answer's link to the same file is another link, and keeps working."
    ) in flat
