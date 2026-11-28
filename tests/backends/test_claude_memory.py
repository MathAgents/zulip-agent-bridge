"""Each session's own auto-memory directory (#1113, SPEC §9.1): per topic, the same across a
restart and a resume, and a copy of the parent's for a fork."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid

import pytest

from backends.claude_backend_helpers import calls, drain, make_backend
from zab.backends import claude as cb
from zab.core.types import SessionSpec, UserInput

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform == "win32", reason="fake binary needs a POSIX shebang"),
]


def memory_of(call: dict) -> str:
    argv = call["argv"]
    assert argv.count("--settings") == 1
    return json.loads(argv[argv.index("--settings") + 1])["autoMemoryDirectory"]


def topics(home) -> tuple[str, str]:
    """Two topics' worktrees of one repository, as `prepare` lays them out (§10.1)."""
    base = home["work"] / ".zab" / "worktrees"
    a, b = base / "topic-a-aaaaaa", base / "topic-b-bbbbbb"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    return str(a), str(b)


def write(path: str, text: str) -> None:  # sync helpers: the async tests call them
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def read(path: str) -> str:
    with open(path) as f:
        return f.read()


async def started(home):
    backend = make_backend(home)
    await backend.start()
    await backend._events.get()
    return backend


async def one_turn(backend, native_id: str, client_id: str) -> None:
    await backend.start_turn(native_id, UserInput(text="hello", client_id=client_id))
    await drain(backend)


async def test_two_topics_get_two_directories_kept_across_a_restart_and_resume(home):
    backend = await started(home)
    cwd_a, cwd_b = topics(home)
    zab_a, zab_b = str(uuid.uuid4()), str(uuid.uuid4())
    a = await backend.create_session(SessionSpec(cwd=cwd_a, name="a", session=zab_a))
    b = await backend.create_session(SessionSpec(cwd=cwd_b, name="b", session=zab_b))
    await one_turn(backend, a.native_id, "1")
    first_a = memory_of(calls(home)[-1])
    await one_turn(backend, b.native_id, "2")
    first_b = memory_of(calls(home)[-1])
    account = str(home["account"])
    assert first_a == os.path.join(account, cb.MEMORY_DIR, zab_a)
    assert first_b == os.path.join(account, cb.MEMORY_DIR, zab_b)
    assert os.path.commonpath([first_a, cwd_a]) != cwd_a  # outside the worktree
    await one_turn(backend, a.native_id, "3")  # a resume
    assert "--resume" in calls(home)[-1]["argv"] and memory_of(calls(home)[-1]) == first_a
    await backend.close()

    again = await started(home)  # a bridge restart: the core reopens with the same zab session
    await again.open_session(a.native_id, SessionSpec(cwd=cwd_a, name="a", session=zab_a))
    await one_turn(again, a.native_id, "4")
    assert memory_of(calls(home)[-1]) == first_a


async def test_a_fork_starts_with_a_copy_of_its_parents_memory(home):
    backend = await started(home)
    cwd_a, cwd_fork = topics(home)
    zab_parent, zab_fork = str(uuid.uuid4()), str(uuid.uuid4())
    parent = await backend.create_session(SessionSpec(cwd=cwd_a, name="a", session=zab_parent))
    await one_turn(backend, parent.native_id, "1")
    parent_memory = memory_of(calls(home)[-1])
    await asyncio.to_thread(
        write, os.path.join(parent_memory, "MEMORY.md"), "- the parent's note\n"
    )

    child = await backend.fork_session(
        parent.native_id, SessionSpec(cwd=cwd_fork, name="a ⑂ 1", session=zab_fork)
    )
    await one_turn(backend, child.native_id, "2")
    child_memory = memory_of(calls(home)[-1])
    assert "--fork-session" in calls(home)[-1]["argv"]
    assert child_memory == os.path.join(str(home["account"]), cb.MEMORY_DIR, zab_fork)
    note = os.path.join(child_memory, "MEMORY.md")
    assert await asyncio.to_thread(read, note) == "- the parent's note\n"
