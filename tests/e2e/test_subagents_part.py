"""Scenario 17's helpers (#660), offline: a Claude transcript read for the parent's first
loop, the steer and the notification, and the marked processes listed and ended, against a
fake VM, so that their code runs before a live run."""

from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from claude_recordings import recording
from e2e import test_scenarios_subagents as s17
from e2e.harness import installed, report
from e2e.harness.cleanup import Leftover
from e2e.harness.rig_failure import RigTimeout
from e2e.harness.vm import RemoteError, Result


def record(kind: str, at: str, *blocks, sidechain: bool = False, text: str | None = None):
    content = text if text is not None else list(blocks)
    message = {"role": kind, "content": content}
    return json.dumps(
        {"type": kind, "timestamp": f"2026-11-05T10:00:{at}Z", "isSidechain": sidechain,
         "message": message}
    )  # fmt: skip


AGENT = {"type": "tool_use", "name": "Agent", "input": {"run_in_background": True, "prompt": "x"}}
BASH = {"type": "tool_use", "name": "Bash", "input": {"command": "tail log"}}
RESULT = {"type": "tool_result", "tool_use_id": "t", "content": "Async agent launched"}


def text(words: str) -> dict:
    return {"type": "text", "text": words}


def test_the_first_loop_ends_at_its_last_text_after_the_launch():
    lines = [
        record("user", "00", text="This is a test of the bridge (`S17A-x`)."),
        record("assistant", "02", text("I'll start a sub-agent.")),
        record("assistant", "03", AGENT),
        record("user", "03", RESULT),
        record("assistant", "05", text("Sleeping."), sidechain=True),  # the sub-agent's
        record("assistant", "06", text("Started it.")),
        "not json",
        json.dumps({"type": "queue-operation", "operation": "enqueue"}),
    ]
    entries = s17.transcript("\n".join(lines))
    assert [e.kind for e in entries] == ["user", "assistant", "assistant", "user", "assistant"]
    end = s17.first_loop_end(entries)
    assert end == 4 and entries[end].text == "Started it." and entries[end].at > entries[0].at
    # while it works on (a tool call after its text), the loop isn't over
    working = s17.transcript("\n".join([*lines, record("assistant", "07", BASH)]))
    assert s17.first_loop_end(working) is None
    # no sub-agent yet: none either
    assert s17.first_loop_end(s17.transcript("\n".join(lines[:2]))) is None


def test_a_message_queued_during_a_call_is_a_user_entry_when_taken_in():
    """#922's review, B1: Claude Code 2.1.283 records a message that arrives during a tool call
    as an `attachment` (`queued_command`), written after the call's result and stamped with the
    time it was queued. It is a user entry at the time it was taken in, after the result, and a
    notification's call id is read; the queue's own records are left out. So parts 1 and 2 see
    a notification that ends the first loop during a call, as `first_loop_end` reads one."""
    note = (
        "<task-notification>\n<task-id>a1</task-id>\n<tool-use-id>toolu_1</tool-use-id>\n"
        "<status>completed</status>\n</task-notification>"
    )
    agent = {**AGENT, "id": "toolu_1"}
    attachment = json.dumps({
        "type": "attachment", "timestamp": "2026-11-05T10:00:05Z", "isSidechain": False,
        "attachment": {"type": "queued_command", "prompt": note,
                       "commandMode": "task-notification"},
    })  # fmt: skip
    lines = [
        record("user", "00", text="go S17A-x"),
        record("assistant", "01", agent),
        record("user", "01", RESULT),
        record("assistant", "02", BASH),
        json.dumps({"type": "queue-operation", "operation": "enqueue", "content": note}),
        record("user", "09", RESULT),
        attachment,
        json.dumps({"type": "attachment", "attachment": {"type": "prompt_snapshot"}}),
        record("assistant", "11", text("It finished.")),
    ]
    entries = s17.transcript("\n".join(lines))
    assert [e.kind for e in entries] == ["user", "assistant", "user", "assistant", "user", "user",
                                         "assistant"]  # fmt: skip
    queued = entries[5]
    assert queued.notified == "toolu_1" and queued.text == note and not queued.tool_result
    assert queued.at == entries[4].at  # taken in at the call's end (09), not queued (05)
    assert entries[1].agent_id == "toolu_1" and entries[1].background_agent
    assert all(e.notified is None for e in entries[:5])
    assert s17.first_loop_end(entries) is None  # the loop went on working: no end before it


def test_the_steer_its_answer_and_the_notification_are_found_in_order():
    lines = [
        record("assistant", "03", AGENT),
        record("user", "03", RESULT),
        record("assistant", "06", text("Started it.")),
        record("user", "10", text="What's the status? Reply with `STAT-x` and one sentence."),
        record("assistant", "13", text("STAT-x: it is still sleeping.")),
        record("user", "70", text="<task-notification>…SUB-x…</task-notification>"),
        record("assistant", "72", text("DONE-x SUB-x")),
    ]
    entries = s17.transcript("\n".join(lines))
    assert s17.first_loop_end(entries) == 2  # the steer ends the scan
    steer = s17.message_index(entries, "STAT-x")
    assert steer == 3 and entries[4].at - entries[steer].at == 3
    assert s17.message_index(entries, "SUB-x") == 5  # the notification, as a message
    assert s17.message_index(entries, "launched") is None  # a tool result is no message


def test_the_recorded_transcript_of_part_1_is_read_in_order():
    """#1389, item 7: a session's transcript of part 1 on Claude Code 2.1.311, trimmed and
    scrubbed. The first loop ends with a text, the steer is a `user` record of its own, answered
    before the sub-agent's notification, a `user` record too, which names the Agent's call. A
    reminder of Claude Code's own stands before it, no message of anyone's."""
    entries = s17.transcript(recording("transcripts/subagent_notification").read_text())
    kinds = [(e.kind, e.tool_result, e.background_agent) for e in entries]
    assert kinds == [
        ("user", False, False),  # the prompt
        ("assistant", False, True),
        ("user", True, False),
        ("assistant", False, False),  # "I started the sub-agent …"
        ("user", False, False),  # the steer
        ("assistant", False, False),
        ("user", False, False),  # the reminder
        ("user", False, False),  # the notification
        ("assistant", False, False),
    ]
    assert s17.first_loop_end(entries) == 3 and s17.steer_order(entries, "STAT-") == (4, 5)
    assert s17.notification(entries) == 7 and entries[7].notified == entries[1].agent_id != ""
    assert entries[6].notified is None and entries[7].queued is None  # Claude was idle
    assert entries[8].text.startswith("DONE-") and "SUB-" in entries[8].text


def test_the_notification_is_the_clis_never_a_block_in_claudes_text():
    """#1389 (Dec 7's run): Claude's first reply held a `<task-notification>` block of its own
    writing, which part 1 took for the notification, so that the steer seemed answered after
    the end. The notification is a user record, or a queued one, naming the sub-agent's call or
    none; another task's, naming another call, isn't it either."""
    block = "<task-notification>\n<tool-use-id>toolu_1</tool-use-id>\n</task-notification>"
    other = block.replace("toolu_1", "toolu_9")
    lines = [
        record("user", "00", text="go S17A-x"),
        record("assistant", "03", {**AGENT, "id": "toolu_1"}),
        record("user", "03", RESULT),
        record("assistant", "06", text(f"Started it. It will tell me so: {block}")),
        record("user", "10", text="What's the status? Reply with `STAT-x` and one sentence."),
        record("assistant", "13", text("STAT-x: it is still sleeping.")),
        record("user", "40", text=other),
        record("user", "70", text=block.replace("</task", "SUB-x</task")),
        record("assistant", "72", text("DONE-x SUB-x")),
    ]
    entries = s17.transcript("\n".join(lines))
    # what part 1 read before: the first entry holding the tag, Claude's own reply
    assert next(i for i, e in enumerate(entries) if "<task-notification>" in e.text) == 3
    assert s17.first_loop_end(entries) == 3 and s17.message_index(entries, "STAT-x") == 4
    assert s17.notification(entries) == 7  # after the steer's answer, at 5
    assert s17.notification(entries[:7]) is None
    # part 1's check: the steer and its answer, before the sub-agent's own notification
    assert s17.steer_order(entries, "STAT-x") == (4, 5)
    # with another task's notification alone, nothing shows the sub-agent still ran (round 2)
    unrelated = s17.transcript("\n".join([*lines[:7], lines[-1]]))
    assert s17.steer_order(unrelated, "STAT-x") == (
        "the transcript has no notification of the sub-agent's end"
    )
    early = [*lines[:4], lines[7], *lines[4:7], lines[-1]]  # its notification before the steer
    assert s17.steer_order(s17.transcript("\n".join(early)), "STAT-x") == (
        "the steer was answered after the end"
    )
    # queued at 12 s, while Claude answered the steer (13 s), and written once taken in, after
    # the answer: the answer still came after the end (Codex round 3 on #1438)
    queued = json.dumps({
        "type": "attachment", "timestamp": "2026-11-05T10:00:12Z", "isSidechain": False,
        "attachment": {"type": "queued_command", "prompt": block,
                       "commandMode": "task-notification"},
    })  # fmt: skip
    late = s17.transcript("\n".join([*lines[:6], queued, lines[-1]]))
    assert late[6].queued is not None and late[6].at >= late[5].at > late[6].queued
    assert s17.steer_order(late, "STAT-x") == "the steer was answered after the end"
    in_time = [*late[:6], replace(late[6], queued=late[5].at + 1)]  # queued after the answer
    assert s17.steer_order(in_time, "STAT-x") == (4, 5)
    # the steer before the first loop's end, here before the launch (the review of #1438, 7)
    before = [lines[0], lines[4], *lines[1:4], *lines[5:]]
    assert s17.steer_order(s17.transcript("\n".join(before)), "STAT-x") == (
        "the steer came before the first loop ended"
    )
    bare = [*lines[:3], record("user", "70", text="<task-notification></task-notification>")]
    assert s17.notification(s17.transcript("\n".join(bare))) == 3  # one naming no call
    assert s17.notification(s17.transcript("\n".join(lines[3:]))) is None  # no launch


class Vm:
    """`ps` lists the given lines; `kill` is recorded as (signal, pid), and a process ends on
    a signal in `dies_on`."""

    def __init__(self, listing: list[str], dies_on=("TERM", "KILL")) -> None:
        self.listing, self.dies_on, self.killed = list(listing), dies_on, []

    def run(self, argv, check=True, timeout=120):
        if argv[:1] == ["ps"]:
            return SimpleNamespace(ok=True, stdout="\n".join(self.listing))
        assert argv[:4] == ["sudo", "-u", "agent", "kill"] and argv[5] == "--", argv
        signal, pid = argv[4].removeprefix("-"), int(argv[-1])
        self.killed.append((signal, pid))
        if signal in self.dies_on:
            self.listing = [x for x in self.listing if x.split()[0] != str(pid)]
        return SimpleNamespace(ok=True, stdout="")


def test_marked_lists_the_python_command_not_its_shell_nor_ps():
    vm = Vm(
        [
            "  101 /bin/bash -c python3 -c 'import time; time.sleep(60)' S17A-x",
            "  102 python3 -c import time; time.sleep(60) S17A-x",
            "  103 /usr/bin/python3 -c import time; time.sleep(300) S17A-x",
            "  104 python3 -c import time; time.sleep(60) S17A-y",
            "  105 ps -eo pid=,args=",
            "  106 sudo -u agent grep S17A-x",
        ]
    )
    assert s17.marked(vm, "S17A-x") == [102, 103]
    s17.end_marked(vm, "S17A-x", sleep=lambda _: None)
    assert vm.killed == [("TERM", 102), ("TERM", 103)]  # gone: no SIGKILL
    assert s17.marked(vm, "S17A-x") == [] and "  104 python3" in "\n".join(vm.listing)


def test_end_marked_kills_what_ignores_sigterm_and_says_what_outlives_sigkill():
    line = "  102 python3 -c import time; time.sleep(60) S17A-x"
    vm = Vm([line], dies_on=("KILL",))
    s17.end_marked(vm, "S17A-x", wait=2, sleep=lambda _: None)
    assert vm.killed == [("TERM", 102), ("KILL", 102)]
    stuck = Vm([line], dies_on=())
    with pytest.raises(RuntimeError, match=r"pids \[102\] outlived SIGKILL"):
        s17.end_marked(stuck, "S17A-x", wait=2, sleep=lambda _: None)
    s17.end_marked(Vm([]), "S17A-x")  # nothing left: nothing to do


class Chat:
    """What `clean_up` sends."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.stream = 7
        self.user = SimpleNamespace(send=self.send)

    async def send(self, stream, topic, text):
        self.sent.append((topic, text))


async def test_clean_up_stops_a_running_turn_then_ends_the_command(monkeypatch):
    """N2 of #838's review: `!stop` first while the turn may run, then the kill, as an
    `undo` step whose failure is a `Leftover` after the part's own."""
    monkeypatch.setattr(s17.asyncio, "sleep", _nosleep)
    line = "  102 python3 -c import time; time.sleep(60) S17A-x"
    chat, vm = Chat(), Vm([line])
    await s17.clean_up(chat, vm, "t", "S17A-x", running=True)
    assert chat.sent == [("t", "!stop")] and vm.killed == [("TERM", 102)]
    chat, vm = Chat(), Vm([line])
    await s17.clean_up(chat, vm, "t", "S17A-x", running=False)
    assert chat.sent == [] and vm.killed == [("TERM", 102)]
    monkeypatch.setattr(s17, "end_marked", _outlives)
    with pytest.raises(Leftover) as left:
        try:
            raise AssertionError("the part's own failure")
        finally:
            await s17.clean_up(Chat(), Vm([]), "t", "S17A-x", running=False)
    assert not left.value.stops and "the part's own failure" in left.value.after


def test_codex_compliance_is_told_from_a_missing_note():
    """N1 of #838's review: a Codex that waited for its sub-agent, or stopped it, is reported
    as such, apart from a bridge that gave no note."""
    running = [{"content": "✅ **Done** · 0m 12s · 2 actions\n- ✅ sub-agent /root/c started"}]
    assert s17.codex_left_it_running("STARTED-x", running, "x") is True
    assert "waited" in s17.codex_left_it_running("STARTED-x SUB-x", running, "x")
    for end in ("completed", "interrupted"):
        statuses = [{"content": running[0]["content"] + f"\n- ✅ sub-agent /root/c {end}"}]
        assert s17.codex_left_it_running("STARTED-x", statuses, "x").endswith(
            f"{end} within the turn"
        )


def _outlives(vm, marker, **_):
    raise RuntimeError("pids [102] outlived SIGKILL")


async def _nosleep(_):
    return None


def growing(stages):
    """A VM whose transcript read returns the next stage each time (the last one again)."""
    reads = iter(range(10**6))

    def run(argv, check=True, timeout=120):
        stage = stages[min(next(reads), len(stages) - 1)]
        return SimpleNamespace(ok=True, stdout="\n".join(stage))

    return SimpleNamespace(run=run)


FIRST_LOOP = [
    record("user", "00", text="go S17A-x"),
    record("assistant", "01", AGENT),
    record("user", "01", RESULT),
    record("assistant", "02", text("Started it.")),
]


async def test_first_loop_over_fails_when_claude_goes_on_working(monkeypatch):
    """N5 of #838's review (the reviewer's probe): a tool call within the 3 s check fails
    "went on working"."""
    monkeypatch.setattr(s17.asyncio, "sleep", _nosleep)
    more = [*FIRST_LOOP, record("assistant", "03", BASH)]
    with pytest.raises(pytest.fail.Exception, match="went on working"):
        await s17.first_loop_over(growing([FIRST_LOOP, more]), "S17A-x")


async def test_first_loop_over_takes_a_sidechain_record_for_no_work(monkeypatch):
    monkeypatch.setattr(s17.asyncio, "sleep", _nosleep)
    side = [*FIRST_LOOP, record("assistant", "03", text("sleeping"), sidechain=True)]
    entries = await s17.first_loop_over(growing([FIRST_LOOP, side]), "S17A-x")
    assert s17.first_loop_end(entries) == 3


async def test_poll_returns_the_first_answer_or_times_out(monkeypatch):
    answers = iter([[], [], [7]])
    assert await s17.poll(lambda: next(answers), within=5, every=0.01, what="x") == [7]
    with pytest.raises(TimeoutError, match="no thing within 0 s"):
        await s17.poll(lambda: None, within=0.05, every=0.01, what="thing")


def test_scenario_17_is_listed_with_the_fast_ones():
    assert report.SCENARIOS[17] == ("Sub-agents across a turn's end (#660)", "fast")
    assert 17 in report.select("fast") and 17 not in report.select("slow")


@pytest.mark.parametrize(
    "snippet",
    [
        installed.CLAUDE_SUBAGENT_STDIN,  # #814
        installed.CODEX_SUBAGENT_NOTE,  # #822
        installed.CODEX_SUBAGENT_STOP,  # #825
        installed.CODEX_IDLE_STOP,  # #851
        installed.CODEX_LOADED_STOP,  # #858
    ],
)
def test_the_probes_find_this_build(snippet, capsys):
    """Each probe runs against this checkout, which has all five fixes, and prints `True`,
    as `installed.has` reads it."""
    exec(snippet)  # noqa: S102 - a fixed snippet of `harness/installed.py`
    assert capsys.readouterr().out.strip() == "True"


def test_commands_run_as_agent_start_in_its_home():
    """Scenario 17's first live run: SSH lands in ubuntu's home, which `agent` can't enter,
    and there `find -exec` (`CLAUDE_TRANSCRIPT`) failed before it ran anything, so the part
    waited 180 s for a transcript it never read. Both ways of running as `agent` now start in
    its home."""
    from e2e import test_scenarios_features as features
    from e2e.harness.vm import AGENT_HOME, Vm

    assert AGENT_HOME == "/home/agent"
    assert features.as_agent("true")[4:7] == ["env", "-C", AGENT_HOME]
    machine = Vm("203.0.113.9", key=pathlib.Path("k"), known_hosts=pathlib.Path("h"))
    machine._uid = 1001
    assert machine.as_agent("true")[4:7] == ["env", "-C", AGENT_HOME]


#: Runs `${@:3}` from directory `$1`, closed to its user once there, as ubuntu's home is to
#: `agent` when SSH runs a command as `agent` from it.
FROM_A_CLOSED_DIRECTORY = 'cd "$1" && chmod 000 "$1" && "${@:3}"; s=$?; chmod 700 "$1"; exit $s'


@pytest.mark.skipif(os.geteuid() == 0, reason="root enters a closed directory")
def test_the_transcript_script_needs_a_cwd_it_can_enter_and_gets_one(tmp_path):
    """The live failure reproduced: from a directory its user can't enter, the script's
    `find -exec` fails before it runs anything, and prints nothing; started with `env -C`, as
    `as_agent` now starts it, it finds the transcript."""
    projects = tmp_path / "home/agent/.claude/projects/p"
    projects.mkdir(parents=True)
    (projects / "s.jsonl").write_text('{"type": "user", "message": {"content": "MARK"}}\n')
    script = s17.CLAUDE_TRANSCRIPT.replace("/home/agent", str(tmp_path / "home/agent"))
    closed = tmp_path / "ubuntu"
    closed.mkdir()
    out = {}
    for name, prefix in (("closed", []), ("env -C", ["env", "-C", str(tmp_path)])):
        argv = ["bash", "-c", FROM_A_CLOSED_DIRECTORY, "bash", str(closed), "-", *prefix]
        argv += ["bash", "-c", script, "bash", "MARK"]
        run = subprocess.run(argv, capture_output=True, text=True, check=False)  # noqa: S603
        out[name] = run.stdout
    assert "MARK" not in out["closed"]
    assert "MARK" in out["env -C"]


def test_the_answer_to_a_stop_with_no_turn_is_read_as_the_bridge_words_it():
    """Part 5 (#847) reads the bridge's own answers (`zab.core.commands`): a change of their
    wording fails here, not in a live run."""
    from zab.core import commands as c

    assert [s17.idle_stop_count(c.stopped_subagents(n)) for n in (1, 3)] == [1, 3]
    assert s17.idle_stop_count(c.stopped_subagents(2, unseen=True)) == 2
    assert s17.idle_stop_count(c.stopped_subagents(0, unseen=True)) is None  # unknown, not 0
    assert s17.idle_stop_count(c.NO_TURN_NOR_SUBAGENT) == s17.idle_stop_count(c.NO_TURN) == 0
    for other in (c.SUBAGENTS_UNCHECKED, c.TURN_ELSEWHERE, c.UNKNOWN, "⏹ **Stopped** · 0m 3s"):
        assert s17.idle_stop_count(other) is None, other
    answers = (c.stopped_subagents(1), c.NO_TURN_NOR_SUBAGENT, c.SUBAGENTS_UNCHECKED)
    for answer in (*answers, c.TURN_ELSEWHERE):  # each ends the wait, at once
        assert re.match(s17.IDLE_STOP, answer), answer
    assert not re.match(s17.IDLE_STOP, c.UNKNOWN)


def test_the_loaded_cost_is_the_newest_line_since_the_stop():
    """Parts 5 and 6 note what the read of the loaded threads found and cost, from the line
    `CodexBackend._loaded_subagents` logs; never an earlier stop's, as part 5's is to part 6,
    which would show a sub-agent this stop never looked for (#1524)."""

    def line(msg: str, event: str = "subagent_loaded") -> str:
        return json.dumps({"event": event, "msg": msg})

    lines = [line("Loaded threads read: 3, 1 sub-agents"), "not json", line("x", "zab.bridge")]
    failed = [Result(255, "", "Connection reset by peer")]  # the first read's

    def run(argv, check=True, timeout=120):
        assert "tail" in argv and s17.BRIDGE_LOG in argv, argv
        result = failed.pop() if failed else Result(0, "\n".join(lines), "")
        if check and not result.ok:
            raise RemoteError(argv, result)
        return result

    vm = SimpleNamespace(run=run)
    with pytest.raises(RemoteError):  # unread is not empty: the earlier line would be new
        s17.loaded_lines(vm)
    before = s17.loaded_lines(vm)
    assert before == lines[:1] and s17.loaded_cost(vm, before) is None  # an earlier stop's alone
    lines += [line("Loaded threads read: 4, 1 sub-agents"), line("y", "zab.bridge")]
    assert s17.loaded_cost(vm, before) == "Loaded threads read: 4, 1 sub-agents"


STOP = 1_798_000_000  # Zulip's time of the `!stop`, whole seconds
SPAWNED = '{"type":"session_meta","payload":{"source":{"subagent":"thread_spawn"}}}'
SAID = '{"type":"response_item","payload":{"type":"message","content":"<turn_aborted> at 9:41"}}'


def rollout(*aborted: float) -> str:
    """A sub-agent's rollout: its first line, a message with the word, and a `turn_aborted` event
    stamped each of `aborted` seconds after the `!stop`, by the VM's clock."""
    events = [
        json.dumps({"timestamp": datetime.fromtimestamp(STOP + at, UTC).isoformat(),
                    "type": "event_msg", "payload": {"type": "turn_aborted"}})
        for at in aborted
    ]  # fmt: skip
    return "\n".join([SPAWNED, *events[:1], SAID, *events[1:]])


class Rollouts:
    """The sub-agent's rollout as each read finds it (the last one again), begun so many seconds
    after the `!stop` by the VM's clock, or the read's error; and `ps`."""

    def __init__(self, *reads: tuple[float, str] | Exception, listing: str = "") -> None:
        self.reads, self.listing, self.calls = reads, listing, 0
        self.timeouts: list[float] = []  # each read's own

    def run(self, argv, check=True, timeout=120):
        if argv[:1] == ["ps"]:
            return SimpleNamespace(ok=True, stdout=self.listing)
        assert s17.CODEX_CHILD_ROLLOUT in argv and argv[-1] == "S17E-x", argv
        read = self.reads[min(self.calls, len(self.reads) - 1)]
        self.calls += 1
        self.timeouts.append(timeout)
        if isinstance(read, Exception):
            raise read
        return SimpleNamespace(ok=True, stdout=f"{STOP + read[0]:.9f}\n{read[1]}")


async def stopped(
    monkeypatch, vm: Rollouts, read_s: float = 10, **bound: float
) -> report.ScenarioResult:
    """The parts' two steps around a `!stop`: `aborts_before`, then `turn_aborted`."""
    monkeypatch.setattr(s17.asyncio, "sleep", _nosleep)
    monkeypatch.setattr(s17, "READ_S", read_s)

    async def message(mid):
        return {"id": mid, "timestamp": STOP}

    chat = SimpleNamespace(user=SimpleNamespace(message=message))
    row = report.ScenarioResult(17, "")
    before = await s17.aborts_before(vm, "S17E-x")
    await s17.turn_aborted(chat, vm, row, "S17E-x", stop=5, before=before, who="codex", **bound)
    return row


@pytest.mark.parametrize("survives", [True, False])
async def test_turn_aborted_waits_for_an_abort_after_the_stop(monkeypatch, survives):
    """Parts 4 to 6 (#1524): the rollout is found, with the abort Codex copies in at the spawn;
    then a further one, after the `!stop`, ends the wait. Whether the sub-agent's command survives
    is noted, never asserted."""
    copied = rollout(-4)
    half = copied + '\n{"timestamp":"2026-12-23T04:26:41Z","payload":{"type":"turn_abo'
    line = "  102 python3 -c import time; time.sleep(240) S17E-x"
    reads = [(-3, ""), (-1, copied), (1, copied), (3, half), (5, rollout(-4, 0.07))]
    vm = Rollouts(*reads, listing=line if survives else "")
    row = await stopped(monkeypatch, vm)
    assert vm.calls == 5 and row.timings_ok
    assert [t.text() for t in row.timings] == [
        "codex: the sub-agent's turn aborted 0.1 s (≤ 30 s) ✅"
    ]
    end = "survives !stop, as documented" if survives else "ended with it"
    assert row.notes == [f"codex: the sub-agent's command {end}"]


@pytest.mark.parametrize(
    "later",
    [
        (-4,),  # the copied one alone: what the check took for the stop's before #1524
        (-2,),  # the same with the VM's clock 2 s ahead: its place tells it, not its stamp
        (-4, -9),  # one more, made between the read before the `!stop` and the `!stop`
    ],
)
async def test_an_abort_from_before_the_stop_fails(monkeypatch, later):
    vm = Rollouts((-1, rollout(later[0])), (31, rollout(*later)), (33, rollout(*later)))
    with pytest.raises(AssertionError, match=f"33 s after it, its rollout holds {len(later)} "):
        await stopped(monkeypatch, vm)
    assert vm.calls == 3  # at 31 s it could still be one in time, the clocks 2 s apart


@pytest.mark.parametrize(
    ("read_at", "aborted_at", "shown", "ok"),
    [
        (200, 0.07, 0.1, True),  # a slow read is not a slow abort
        (3, -1.93, 0.0, True),  # 0.07 s after the `!stop`, the VM's clock 2 s behind Zulip's
        (70, 51.6, 51.6, False),  # a slow abort is one, whenever it is read
    ],
)
async def test_the_time_is_the_aborts_own(monkeypatch, read_at, aborted_at, shown, ok):
    vm = Rollouts((-1, rollout(-4)), (read_at, rollout(-4, aborted_at)))
    row = await stopped(monkeypatch, vm)
    assert [t.seconds for t in row.timings] == [shown] and row.timings_ok is ok


async def test_after_a_bridge_restart_the_bound_is_the_answers(monkeypatch):
    late = (-1, rollout(-4)), (33, rollout(-4)), (55, rollout(-4, 51.6))
    row = await stopped(monkeypatch, Rollouts(*late), within=s17.RESTART_ABORT_S)
    assert [t.seconds for t in row.timings] == [51.6] and row.timings_ok
    with pytest.raises(AssertionError, match="63 s after it"):
        missed = Rollouts((-1, rollout(-4)), (61, rollout(-4)), (63, rollout(-4)))
        await stopped(monkeypatch, missed, within=s17.RESTART_ABORT_S)


async def test_reads_that_never_come_back_say_so_not_that_the_abort_was_slow(monkeypatch):
    slow = RemoteError(["bash"], Result(124, "", "timed out after 300 s"))
    vm = Rollouts((-1, rollout(-4)), (1, rollout(-4)), slow)
    with pytest.raises(RigTimeout, match="reads of the sub-agent's rollout were slow"):
        await stopped(monkeypatch, vm)
    assert max(vm.timeouts[1:]) <= 10  # what is left of READ_S, never a read's default
    with pytest.raises(RigTimeout, match="not known if it came"):  # none from late enough
        await stopped(monkeypatch, Rollouts((-1, rollout(-4)), (1, rollout(-4))), read_s=0.1)
    refused = RemoteError(["bash"], Result(255, "", "Permission denied (publickey)."))
    with pytest.raises(RemoteError, match="Permission denied"):
        await stopped(monkeypatch, Rollouts((-1, rollout(-4)), refused))


def test_the_child_rollout_script_prints_the_clock_then_the_rollout(tmp_path, monkeypatch):
    """The clock first: a line written just after it was read is in the rollout. It isn't
    `date`'s, whose `%N` a Mac's doesn't know (#1430)."""
    sessions = tmp_path / ".codex/sessions/2026/12/24"
    sessions.mkdir(parents=True)
    text, child = rollout(-4) + "\nS17E-x\n", sessions / "rollout-child.jsonl"
    child.write_text(text)

    def stand_in(name: str, does: str) -> None:
        (tmp_path / name).write_text(f"#!/bin/sh\n{does}\n")
        (tmp_path / name).chmod(0o700)

    stand_in("date", "echo 1766545200.N")
    stand_in("python3", f'"{sys.executable}" "$@"; echo late >>"{child}"')
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    script = s17.CODEX_CHILD_ROLLOUT.replace("/home/agent", str(tmp_path))

    def run(argv, check=True, timeout=120):
        argv = ["bash", "-c", script, "bash", argv[-1]]
        return subprocess.run(argv, capture_output=True, text=True, check=True)  # noqa: S603

    vm, began = SimpleNamespace(run=run), time.time()
    clock, found = s17.child_rollout(vm, "S17E-x")
    assert abs(clock - began) < 60 and found == text + "late\n"
    assert s17.aborts(found) == [STOP - 4]
    assert s17.child_rollout(vm, "S17E-y")[1] == ""
    stand_in("python3", "exit 127")
    with pytest.raises(subprocess.CalledProcessError, match="status 127"):  # never no clock
        s17.child_rollout(vm, "S17E-x")


def test_the_loaded_counts_are_read_from_the_line():
    """Part 6 reads, from `CodexBackend._loaded_subagents`'s line, that a sub-agent came from
    the loaded threads (review of #861)."""
    assert s17.loaded_counts("Loaded threads read: 4, 1 sub-agents, 0.01 s") == (4, 1)
    assert s17.loaded_counts("Loaded threads read: 0, 0 sub-agents, 0.00 s, 1 failed") == (0, 0)
    assert s17.loaded_counts("") is None
