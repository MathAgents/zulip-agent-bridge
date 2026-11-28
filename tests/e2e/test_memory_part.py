"""Scenario 1's per-topic memory part (#1113), offline: against a fake participant and a fake
VM, so that its code is exercised before a live run."""

from __future__ import annotations

import re
import time

import pytest

from e2e import test_scenarios_basic as basic
from e2e.harness import installed, report
from e2e.harness.flows import Chat
from e2e.harness.vm import Result

STREAM, BOTS = 5, {"claude": 41, "codex": 42}
NAMES = {"claude": "Claude · zab-test", "codex": "Codex · zab-test"}
TOPIC_DIR = f"{basic.CLAUDE_MEMORY}/0f0e0d0c-0b0a-4908-8706-050403020100"


class User:
    """zab-tester; Claude answers the token it was asked for, or, asked for the word, the one
    it knows in that topic: `seen` in the second, `kept` in the first (the control)."""

    def __init__(self, seen: str = "NONE", kept: str = "heron-n") -> None:
        self.seen, self.kept, self.sent = seen, kept, []

    def clock(self) -> float:
        return time.monotonic()

    def blind(self, since: float) -> float:
        return 0.0

    async def send(self, stream: int, topic: str, content: str) -> int:
        self.sent.append((topic, content))
        return 100 + len(self.sent)

    async def wait_reply(self, narrow, *, after_id, senders, pattern, within):
        topic, asked = self.sent[after_id - 101]
        known = self.kept if topic.endswith("memory-a-n") else self.seen
        text = f"WORD: {known}" if "WORD: " in asked else re.findall(r"`([^`]+)`", asked)[-1]
        assert re.search(pattern, text), "the wait would not take the answer"
        return {"id": after_id + 50, "sender_id": senders[0], "content": text}


class Vm:
    """The installed zab's probe, then `grep`'s answers, by the directory it searches."""

    def __init__(self, memory: str, shared: str = "", has: bool = True) -> None:
        self.memory, self.shared, self.has, self.calls = memory, shared, has, []

    def run(self, argv, check=True, timeout=0):
        self.calls.append(argv)
        if "-c" in argv:
            return Result(0, f"{self.has}\n", "")
        out = self.memory if argv[-1] == basic.CLAUDE_MEMORY else self.shared
        return Result(0 if out else 1, out, "")


async def call_part(user: User, vm: Vm) -> report.ScenarioResult:
    row = report.ScenarioResult(1, "Basics, both agents")
    await basic.test_memory_stays_in_its_topic(Chat(user, BOTS, NAMES, STREAM), vm, row, "n")
    return row


async def test_a_note_saved_in_one_topic_is_neither_seen_nor_found_in_another():
    user, vm = User(), Vm(f"{TOPIC_DIR}/heron.md\n{TOPIC_DIR}/MEMORY.md\n")
    row = await call_part(user, vm)
    (a, save), (b, ask), (again, control) = user.sent
    assert (a, b, again) == ("e2e-1-memory-a-n", "e2e-1-memory-b-n", "e2e-1-memory-a-n")
    assert save.startswith("@**Claude · zab-test|41** ") and "`heron-n`" in save
    assert "Don't run any tools" in ask and "heron" not in ask
    assert control == ask and control.startswith("@**Claude · zab-test|41** ")  # mentioned
    greps = [c for c in vm.calls if "grep" in c]
    assert len(greps) == 4 and all(c[:4] == ["sudo", "-u", "agent", "-H"] for c in greps)
    assert len(row.timings) == 3 and row.timings_ok
    assert row.notes == ["claude: the note only in 0f0e0d0c…"]


@pytest.mark.parametrize(
    ("user", "vm", "error"),
    [
        (User("heron-n"), Vm(f"{TOPIC_DIR}/a.md\n"), "a second topic of the repository saw"),
        (User(kept="NONE"), Vm(f"{TOPIC_DIR}/a.md\n"), "the first topic lost its note"),
        (User(), Vm(""), "in 0 of zab's memory directories"),
        (
            User(),
            Vm(
                f"{TOPIC_DIR}/a.md\n{basic.CLAUDE_MEMORY}/1f1e1d1c-1b1a-4918-8716-151413121110/b.md\n"
            ),
            "in 2 of zab's memory directories",
        ),
        (
            User(),
            Vm(f"{TOPIC_DIR}/a.md\n", f"{basic.CLAUDE_PROJECTS}/-home-agent-work-r/memory/a.md\n"),
            "the CLI's shared memory",
        ),
    ],
)
async def test_the_part_fails_when_the_note_leaks_or_is_lost(user, vm, error):
    with pytest.raises(AssertionError, match=re.escape(error)):
        await call_part(user, vm)


async def test_the_part_skips_on_a_build_without_it():
    with pytest.raises(pytest.skip.Exception, match="#1113"):
        await call_part(User(), Vm("", has=False))


def test_the_probe_names_the_backends_helper():
    assert "memory_dir" in installed.CLAUDE_TOPIC_MEMORY
