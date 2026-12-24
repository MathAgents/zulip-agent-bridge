"""What a Claude turn's CLI started outside its process group (#1276, SPEC §9.6): recorded while
the CLI runs, and ended once a signal has killed it. Real processes, read from `/proc`: a shell
in a session of its own, as Claude Code 2.1.311 runs a background command, started by
`fake_claude.py`'s `background` record."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor

import pytest

from backends.claude_backend_helpers import FAKE, make_backend
from claude_recordings import recording
from zab.backends import claude as cb
from zab.backends import claude_shells as cs
from zab.core.types import SessionSettings

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc"),
]
SID = "11111111-2222-4333-8444-555555555555"
#: A stand-in for the CLI: the fake's background shell, then a wait for its end
STAND_IN = (
    "import time; from zab.testing import fake_claude; fake_claude._background(30); time.sleep(30)"
)


def alive(pid: int) -> bool:
    """Whether `pid` runs: a zombie has ended."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            return f.read().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
    except OSError:
        return False


def started(path: pathlib.Path) -> dict[int, str | None]:
    """The background shell's two pids, once both are written, with their start times."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        pids = [int(x) for x in path.read_text().split()] if path.exists() else []
        if len(pids) == 2:
            return {pid: cs.start_time(pid) for pid in pids}
        time.sleep(0.02)
    raise AssertionError("the background shell never started")


def stop(shell: dict[int, str | None]) -> None:
    """SIGKILL what a test started and still runs: each process through a pidfd, and only while
    it has the start time recorded, never a bare pid after the fact (review of #1315, N6)."""
    for pid, start in shell.items():
        now = cs._stat(cs.PROC, pid)
        if start is not None and now is not None and now.start == start:
            cs.signal_if_same(cs.PROC, pid, now.sid, start, signal.SIGKILL)


def test_a_shell_in_a_session_of_its_own_outlives_the_groups_sigkill_and_is_ended(
    tmp_path, monkeypatch
):
    """The issue, and `Shells` on it: the group's SIGKILL leaves the shell's two processes
    running; `end` ends both, the one started after `note` too, and nothing once they are gone.
    A process recorded with another start time, as a pid taken again would have, is left, and
    so is one whose start time no longer matches once a pidfd pins it (Codex on #1315). One that
    can't be signalled is reported as still running, not as ended, and so is a process of a
    session none of whose recorded processes is left, as when the recorded one forked a worker
    and exited (Codex round 2)."""
    monkeypatch.setattr(cs, "KILL_WAIT_S", 0.2)
    path = tmp_path / "pids"
    cli = subprocess.Popen(  # noqa: S603 - a fixed argv
        [sys.executable, "-c", STAND_IN],
        env={**os.environ, "ZAB_FAKE_CLAUDE_BACKGROUND_PIDS": str(path)},
        start_new_session=True,
    )
    shell: dict[int, str | None] = {}
    try:
        shell = started(path)
        shells = cs.Shells()
        other = cs.Shells()  # a root that isn't the process seen at the spawn (Codex round 3)
        other.note(cli.pid, cli.pid, "0")
        other.note(cli.pid, cli.pid, None)
        assert other.sessions == {}
        shells.note(cli.pid, cli.pid, cs.start_time(cli.pid))
        (session,) = shells.sessions
        assert session in shell and set(shells.sessions[session]) == set(shell)
        (child,) = set(shell) - {session}
        os.killpg(cli.pid, signal.SIGKILL)
        cli.wait()
        assert all(alive(pid) for pid in shell)  # #1276
        stranger = cs.Shells()
        stranger.sessions = {session: {session: "0"}}  # not the start time it has
        assert stranger.end(grace_s=0.2) == (0, 0, 2) and all(alive(pid) for pid in shell)
        assert not cs.signal_if_same(cs.PROC, session, session, "0", signal.SIGKILL)
        refused = cs.Shells()
        refused.sessions = {s: dict(seen) for s, seen in shells.sessions.items()}
        with monkeypatch.context() as m:
            m.setattr(cs, "pidfd_send_signal", fail)
            assert refused.end(grace_s=0.2) == (2, 1, 2) and all(alive(pid) for pid in shell)
        handoff = cs.Shells()
        handoff.sessions = {session: {session: shells.sessions[session][session]}}
        os.kill(session, signal.SIGKILL)  # the recorded one gone, its child left in the session
        deadline = time.monotonic() + 5
        while alive(session) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert handoff.end(grace_s=0.2) == (0, 0, 1) and alive(child)
        assert shells.end(grace_s=0.5) == (1, 1, 0)  # `note` recorded the child too
        assert not any(alive(pid) for pid in shell)
        assert shells.end(grace_s=0.5) == (0, 0, 0)
    finally:
        if cli.poll() is None:  # not reaped, so its pid is still its own
            os.killpg(cli.pid, signal.SIGKILL)
            cli.wait()
        stop(shell)


@pytest.mark.parametrize("cancelled", ["none", "scan", "cleanup"])
async def test_the_cleanup_waits_for_a_scan_still_running(cancelled):
    """Codex round 2 on #1315: a stop's scan may still run in its thread when a signal from
    elsewhere kills the CLI and the turn reaches `end_shells`. The cleanup waits for the scan,
    and so ends what it found. Round 3: also when the scan's caller is cancelled meanwhile,
    since its thread runs on. Round 4: also when the cleanup's caller is cancelled while it
    waits for the scan, as at shutdown. A cancellation still reaches its caller."""
    turn = cb.ClaudeTurn(["claude"], env={}, cwd="/", prompt="")
    turn.proc = types.SimpleNamespace(pid=1 << 30, returncode=None)  # the CLI, still running
    turn.pgid, turn._cli_start = turn.proc.pid, "1"  # its start time, read from /proc
    entered, release, order = threading.Event(), threading.Event(), []

    def note(root: int, sid: int, start: str | None) -> None:
        entered.set()
        release.wait(5)
        turn.shells.sessions[7] = {7: "1"}
        order.append("note")

    def end(grace_s: float | None = None) -> tuple[int, int, int]:
        order.append(("end", dict(turn.shells.sessions)))
        return 1, 1, 0

    turn.shells.note, turn.shells.end = note, end
    scan = asyncio.create_task(turn._note_shells())
    await asyncio.to_thread(entered.wait, 5)
    turn.proc.returncode = -signal.SIGKILL  # killed meanwhile
    if cancelled == "scan":
        scan.cancel()
    ending = asyncio.create_task(turn.end_shells())
    await asyncio.sleep(0.05)
    assert not ending.done() and not scan.done() and order == []
    if cancelled == "cleanup":
        ending.cancel()
        await asyncio.sleep(0.05)
        assert not ending.done()
    release.set()
    for task, stopped in ((ending, cancelled == "cleanup"), (scan, cancelled == "scan")):
        if stopped:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
        else:
            await asyncio.wait_for(task, 5)
    assert order == ["note", ("end", {7: {7: "1"}})]


async def test_without_proc_a_scan_takes_neither_the_lock_nor_a_worker():
    """#1340 (Codex at 7d50cf6f on #1315): without `/proc`, as on macOS, the CLI's start time is
    None and `Shells.note` records nothing, so `_note_shells` returns at once, taking neither the
    lock nor a worker of the shared executor: the stream's scans and a stop's never wait for a
    busy executor, nor for one another, for nothing."""
    turn = cb.ClaudeTurn(["claude"], env={}, cwd="/", prompt="")
    turn.proc = types.SimpleNamespace(pid=1 << 30, returncode=None)  # the CLI, still running
    turn.pgid = turn.proc.pid  # and no start time, as without /proc
    calls: list[tuple] = []
    turn.shells.note = lambda *a: calls.append(a)
    async with turn._shells_lock:  # held, as by a scan still waiting for a worker
        await asyncio.wait_for(turn._note_shells(), 0.5)
        await asyncio.wait_for(turn._scan_bounded(), 0.5)
        assert not turn._scans
    assert calls == []


async def test_a_second_cancellation_during_close_still_ends_the_shells(tmp_path, monkeypatch):
    """Codex round 5 on #1315: a cancelled `run_turn` closes the turn, and a second cancellation
    during `close()`'s graces skipped the rest of the close, and the cleanup of the shells. Now
    both run to their end, and the cancellation still reaches the caller. The stubborn fake
    ignores SIGINT and SIGTERM, so the close takes its graces, made short here."""
    monkeypatch.setattr(cs, "SHELL_GRACE_S", 0.2)
    monkeypatch.setattr(cb.ClaudeTurn.close, "__kwdefaults__", {"grace_s": 0.2})
    path = tmp_path / "pids"
    argv = cb.build_argv(
        cb.ClaudeConfig(binary=str(FAKE)), SessionSettings(), session_id=SID, resume=False
    )
    env = cb.turn_env(str(tmp_path / "account"), {"PATH": os.environ["PATH"]})
    env |= {
        "ZAB_FAKE_CLAUDE_FIXTURE": str(fixture(tmp_path / "background.jsonl")),
        "ZAB_FAKE_CLAUDE_NO_TRANSCRIPT": "1",
        "ZAB_FAKE_CLAUDE_BACKGROUND_PIDS": str(path),
        "ZAB_FAKE_CLAUDE_HANG": "stubborn",
    }
    noted = asyncio.Event()

    def on_object(obj: dict) -> None:
        if obj.get("subtype") == "task_started":
            noted.set()

    holder: list[cb.ClaudeTurn] = []
    turn = asyncio.create_task(
        cb.run_turn(
            argv, env=env, cwd=str(tmp_path), prompt="go", on_object=on_object, turn_holder=holder
        )
    )
    shell: dict[int, str | None] = {}
    try:
        await asyncio.wait_for(noted.wait(), 10)
        shell = await asyncio.to_thread(started, path)
        turn.cancel()  # the first: `run_turn` closes the turn
        await asyncio.sleep(0.05)  # within `close()`'s first grace
        turn.cancel()  # the second
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(turn, 15)
        assert holder[0].proc.returncode == -signal.SIGKILL
        assert not any(alive(pid) for pid in shell)
    finally:
        if holder and holder[0].proc is not None:  # never an IndexError over the real failure
            stop({holder[0].proc.pid: holder[0]._cli_start})
        stop(shell)


async def test_the_cleanup_is_bounded_and_keeps_a_cancellation():
    """Codex round 5 on #1315: `run_turn`'s cleanup is awaited through cancellations, but at
    most `limit_s` (`CLEANUP_LIMIT_S`), so that it can't hold up a turn's end; a cancellation
    that came meanwhile is raised then, not swallowed. Codex at 24f3137c: past the limit the
    cleanup is never cancelled, but kept (`_DETACHED`) and run to its end."""
    finished: list[str] = []
    release = asyncio.Event()

    async def cleanup(name: str) -> None:
        await release.wait()
        finished.append(name)

    assert await cb._to_its_end(cleanup("waited"), limit_s=0.1) is None
    assert finished == [] and len(cb._DETACHED) == 1
    waiting = asyncio.create_task(cb._to_its_end(cleanup("cancelled"), limit_s=0.15))
    await asyncio.sleep(0.05)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(waiting, 5)
    assert finished == [] and len(cb._DETACHED) == 2  # neither was cancelled
    release.set()
    await asyncio.wait_for(asyncio.wait(set(cb._DETACHED)), 5)
    assert sorted(finished) == ["cancelled", "waited"] and not cb._DETACHED
    assert cb.CLEANUP_LIMIT_S == 15.0


def background_turn(tmp_path: pathlib.Path, hang: str) -> tuple[list[str], dict[str, str]]:
    """The argv and environment of a turn on the fake that starts a background shell."""
    argv = cb.build_argv(
        cb.ClaudeConfig(binary=str(FAKE)), SessionSettings(), session_id=SID, resume=False
    )
    env = cb.turn_env(str(tmp_path / "account"), {"PATH": os.environ["PATH"]})
    env |= {
        "ZAB_FAKE_CLAUDE_FIXTURE": str(fixture(tmp_path / "background.jsonl")),
        "ZAB_FAKE_CLAUDE_NO_TRANSCRIPT": "1",
        "ZAB_FAKE_CLAUDE_BACKGROUND_PIDS": str(tmp_path / "pids"),
        "ZAB_FAKE_CLAUDE_HANG": hang,
    }
    return argv, env


async def test_a_stop_signals_without_waiting_for_a_queued_scan(tmp_path, monkeypatch):
    """Review of #1315, B1 (Codex at 78782785): the scan before a stop's signal runs in asyncio's
    shared default executor. One that can't run, as behind busy workers, holds the SIGINT up at
    most `STOP_SCAN_WAIT_S`, then finishes in the background (`_scans`)."""
    monkeypatch.setattr(cb, "STOP_SCAN_WAIT_S", 0.1)
    argv, env = background_turn(tmp_path, "1")  # the fake exits 130 on SIGINT
    holder: list[cb.ClaudeTurn] = []
    noted = asyncio.Event()

    def on_object(obj: dict) -> None:
        if obj.get("subtype") == "task_started":
            noted.set()

    turn = asyncio.create_task(
        cb.run_turn(
            argv, env=env, cwd=str(tmp_path), prompt="go", on_object=on_object, turn_holder=holder
        )
    )
    shell: dict[int, str | None] = {}
    release = threading.Event()
    try:
        await asyncio.wait_for(noted.wait(), 10)  # the stream's scans are done
        shell = await asyncio.to_thread(started, tmp_path / "pids")
        holder[0].shells.note = lambda *_: release.wait(10)  # a scan that can't run
        began = time.monotonic()
        stopping = asyncio.create_task(holder[0].interrupt(grace_s=5))
        code, _ = await asyncio.wait_for(asyncio.shield(turn), 10)
        assert code == 130 and time.monotonic() - began < 2  # the SIGINT went at the bound
        assert holder[0]._scans  # the scan, still waiting
        release.set()
        await asyncio.wait_for(stopping, 5)
        async with asyncio.timeout(5):
            while holder[0]._scans:  # noqa: ASYNC110 - it finishes in the background
                await asyncio.sleep(0.02)
    finally:
        release.set()
        if not turn.done():
            turn.cancel()
            with contextlib.suppress(BaseException):
                await turn
        if holder and holder[0].proc is not None:
            stop({holder[0].proc.pid: holder[0]._cli_start})
        stop(shell)


async def test_a_stop_records_a_shell_while_the_default_executor_is_busy(tmp_path, monkeypatch):
    """#1389 (Codex at 6932d33d on #1367, as its reviewer's probe had it): the scans run on
    threads of their own (`_PROC_READS`). A stop of a CLI that outlives SIGINT and SIGTERM, with
    every worker of asyncio's default executor busy through it, still records the shell that no
    stream event announced, and the shell is ended once the SIGKILL has killed the CLI. In the
    default executor, each scan stayed queued until the CLI's death, recorded nothing, and the
    shell ran on. About a second: the stubborn fake's start and the stop's two graces."""
    monkeypatch.setattr(cs, "SHELL_GRACE_S", 0.2)
    monkeypatch.setattr(cb, "STOP_SCAN_WAIT_S", 0.2)
    monkeypatch.setattr(cb, "SCAN_EVERY_S", 60.0)  # the stop's scans alone
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(2))
    path = tmp_path / "pids"
    argv = cb.build_argv(
        cb.ClaudeConfig(binary=str(FAKE)), SessionSettings(), session_id=SID, resume=False
    )
    env = cb.turn_env(str(tmp_path / "account"), {"PATH": os.environ["PATH"]})
    env |= {
        "ZAB_FAKE_CLAUDE_FIXTURE": str(fixture(tmp_path / "bg.jsonl", announced=False)),
        "ZAB_FAKE_CLAUDE_NO_TRANSCRIPT": "1",
        "ZAB_FAKE_CLAUDE_BACKGROUND_PIDS": str(path),
        "ZAB_FAKE_CLAUDE_HANG": "stubborn",
    }
    holder: list[cb.ClaudeTurn] = []
    turn = asyncio.create_task(
        cb.run_turn(argv, env=env, cwd=str(tmp_path), prompt="go", turn_holder=holder)
    )
    shell: dict[int, str | None] = {}
    release = threading.Event()
    try:
        shell = await asyncio.to_thread(started, path)
        assert holder[0].shells.sessions == {}  # no stream event announced it
        busy = [loop.run_in_executor(None, release.wait, 30) for _ in range(2)]
        await holder[0].interrupt(grace_s=0.2)
        assert holder[0].shells.sessions  # recorded before the SIGKILL
        release.set()
        await asyncio.wait_for(asyncio.gather(*busy), 5)
        code, _ = await asyncio.wait_for(turn, 15)  # `end_shells` ran in the default executor
        assert code == -signal.SIGKILL and not any(alive(pid) for pid in shell)
    finally:
        release.set()
        if not turn.done():
            turn.cancel()
            with contextlib.suppress(BaseException):
                await turn
        if holder and holder[0].proc is not None:
            stop({holder[0].proc.pid: holder[0]._cli_start})
        stop(shell)


async def test_the_streams_scans_hold_up_neither_its_events_nor_a_cancel(tmp_path, monkeypatch):
    """Review of #1315, B3 (Codex at 9a85cf88): a scan the stream triggers that can't run, as
    behind a busy default executor, holds the next event up at most `STOP_SCAN_WAIT_S`, and a
    cancellation of `run_turn` reaches its cleanup at once; the scans finish in the background.
    #1340: nor does the stream add its periodic scan while one waits."""
    monkeypatch.setattr(cb, "STOP_SCAN_WAIT_S", 0.1)
    monkeypatch.setattr(cb, "SCAN_EVERY_S", 0.05)
    release = threading.Event()
    monkeypatch.setattr(cs.Shells, "note", lambda self, *_: release.wait(10))
    argv, env = background_turn(tmp_path, "1")  # the fake exits 130 on SIGINT
    holder: list[cb.ClaudeTurn] = []
    noted = asyncio.Event()

    def on_object(obj: dict) -> None:
        if obj.get("subtype") == "task_started":
            noted.set()

    turn = asyncio.create_task(
        cb.run_turn(
            argv, env=env, cwd=str(tmp_path), prompt="go", on_object=on_object, turn_holder=holder
        )
    )
    try:
        await asyncio.wait_for(noted.wait(), 2)  # past `init`'s scan, which can't run
        # the stream's scans, `init`'s and `task_started`'s, and a periodic one if it came first
        pending = set(holder[0]._scans)
        assert len(pending) >= 2
        await asyncio.sleep(0.3)  # six periods: no scan more while those wait (Codex on #1367)
        assert holder[0]._scans == pending
        cancelled_at = time.monotonic()
        turn.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(turn, 5)
        assert time.monotonic() - cancelled_at < 2 and holder[0].proc.returncode == 130
        release.set()
        async with asyncio.timeout(5):
            while holder[0]._scans:  # noqa: ASYNC110 - they finish in the background
                await asyncio.sleep(0.02)
    finally:
        release.set()
        if not turn.done():
            turn.cancel()
            with contextlib.suppress(BaseException):
                await turn
        if holder and holder[0].proc is not None:
            stop({holder[0].proc.pid: holder[0]._cli_start})
        with contextlib.suppress(AssertionError):
            stop(started(tmp_path / "pids"))


async def test_a_cleanup_past_its_limit_still_kills_the_cli(tmp_path, monkeypatch):
    """Review of #1315, B2 (Codex at 78782785): a turn cancelled while its CLI ignores SIGINT
    and SIGTERM. `close()` is waited for to its end, so that `run_turn` returns with the CLI
    SIGKILLed, and the session is released only then; the limit bounds the shells' cleanup
    alone, which runs on in the background (`_DETACHED`, Codex at 24f3137c) and ends them. The
    shells inherited the stubborn fake's ignored SIGTERM, so their cleanup takes its grace and
    outlasts the limit: about 1 s in all."""
    monkeypatch.setattr(cs, "SHELL_GRACE_S", 0.5)
    monkeypatch.setattr(cb, "CLEANUP_LIMIT_S", 0.1)
    monkeypatch.setattr(cb.ClaudeTurn.close, "__kwdefaults__", {"grace_s": 0.2})
    path = tmp_path / "pids"
    argv = cb.build_argv(
        cb.ClaudeConfig(binary=str(FAKE)), SessionSettings(), session_id=SID, resume=False
    )
    env = cb.turn_env(str(tmp_path / "account"), {"PATH": os.environ["PATH"]})
    env |= {
        "ZAB_FAKE_CLAUDE_FIXTURE": str(fixture(tmp_path / "background.jsonl")),
        "ZAB_FAKE_CLAUDE_NO_TRANSCRIPT": "1",
        "ZAB_FAKE_CLAUDE_BACKGROUND_PIDS": str(path),
        "ZAB_FAKE_CLAUDE_HANG": "stubborn",
    }
    holder: list[cb.ClaudeTurn] = []
    turn = asyncio.create_task(
        cb.run_turn(argv, env=env, cwd=str(tmp_path), prompt="go", turn_holder=holder)
    )
    shell: dict[int, str | None] = {}
    try:
        shell = await asyncio.to_thread(started, path)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(turn, 5)
        assert holder[0].proc.returncode == -signal.SIGKILL  # `close()` was waited for
        assert cb._DETACHED and all(alive(pid) for pid in shell)  # the shells' cleanup let go
        async with asyncio.timeout(10):  # which runs on, to its end
            while cb._DETACHED:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
        assert not any(alive(pid) for pid in shell)
    finally:
        if holder and holder[0].proc is not None:
            stop({holder[0].proc.pid: holder[0]._cli_start})
        stop(shell)


async def test_close_waits_once_more_for_a_cleanup_past_its_limit(home, monkeypatch, caplog):
    """Codex at 24f3137c on #1315: a cleanup that `run_turn` stopped waiting for doesn't end
    silently with the event loop: `ClaudeBackend.close` waits for it once more, at most
    `CLEANUP_LIMIT_S`, and logs it if it still runs."""
    monkeypatch.setattr(cb, "CLEANUP_LIMIT_S", 0.1)
    slow = asyncio.ensure_future(asyncio.sleep(5))
    monkeypatch.setattr(cb, "_DETACHED", {slow})
    try:
        await asyncio.wait_for(make_backend(home).close(), 5)
        assert "1 turn cleanup(s) still running at close" in caplog.text
    finally:
        slow.cancel()


def fake_stat(proc: pathlib.Path, pid: int, ppid: int, sid: int, start: str) -> cs._Proc:
    """`/proc/<pid>/stat` in a fake `/proc`, and the row a scan reads from it."""
    (proc / str(pid)).mkdir(parents=True, exist_ok=True)
    fields = ["S", str(ppid), str(sid), str(sid), *["0"] * 15, start]
    (proc / str(pid) / "stat").write_text(f"{pid} (x) {' '.join(fields)}\n")
    return cs._Proc(ppid=ppid, sid=sid, start=start)


def test_a_scan_trusts_no_pid_that_changed_hands(tmp_path, monkeypatch):
    """Codex round 4 on #1315, on a fake `/proc`, the rows as a scan read them and the files as
    they are after it. A process whose parent's pid has since named another process isn't
    joined to the CLI's tree. A session whose witness, its recorded process found by the scan,
    has gone since isn't signalled, its processes counted as still running."""
    proc = tmp_path / "proc"
    table = {
        10: fake_stat(proc, 10, 1, 10, "100"),  # the CLI
        20: fake_stat(proc, 20, 10, 20, "200"),  # its shell, in a session of its own
        30: fake_stat(proc, 30, 20, 20, "300"),  # the shell's child
    }
    shells = cs.Shells(str(proc))
    shells.note(10, 10, "100")
    assert shells.sessions == {20: {20: "200", 30: "300"}}
    with monkeypatch.context() as m:  # `note` goes by `_chain_holds` (review, N4)
        m.setattr(cs.Shells, "_chain_holds", lambda *_: False)
        broken = cs.Shells(str(proc))
        broken.note(10, 10, "100")
        assert broken.sessions == {}
    assert shells._chain_holds(table, 30, {10})
    fake_stat(proc, 20, 1, 20, "250")  # the shell gone, its pid another process's
    assert not shells._chain_holds(table, 30, {10})
    shells.sessions = {20: {30: "300"}}
    assert shells._live(table) == ({20: {20: "200", 30: "300"}}, 0)
    shells.sessions = {20: {30: "300"}}
    (proc / "30" / "stat").unlink()  # the witness gone since the scan
    assert shells._live(table) == ({}, 2)
    # Codex at 24f3137c: a worker forked after the listing, its recorded parent gone before its
    # read, is in neither of a stale scan's rows; a fresh scan counts it as still running
    (proc / "20" / "stat").unlink()
    fake_stat(proc, 31, 1, 20, "310")
    handoff = cs.Shells(str(proc))
    handoff.sessions = {20: {20: "200"}}
    real, scans = cs.processes, []

    def stale_once(where: str = cs.PROC) -> dict[int, cs._Proc]:
        scans.append(where)
        return {} if len(scans) == 1 else real(where)

    monkeypatch.setattr(cs, "processes", stale_once)
    assert handoff.end(grace_s=0.1) == (0, 0, 1) and len(scans) == 2


class CountedItems(dict):
    """A scan's table that counts its walks through `items()`."""

    walks = 0

    def items(self):
        self.walks += 1
        return super().items()


def test_one_scan_reads_each_process_once_more_and_records_the_turns_alone(tmp_path, monkeypatch):
    """#1389 (review of #1367, N4), on a fake `/proc`: `note` reads each process again at most
    once, not once per descendant below it (here 305 reads, 45,757 on main), and `_live` walks
    the table once, not once per recorded session. What is recorded is the turn's alone,
    as the review's probes had it: not a `setsid` job, a `systemd-run` unit, a tmux server or
    its pane, another topic's CLI or shell, a double-forked daemon, nor a process that left the
    CLI's session by `setpgid` alone. Nor, with the listing stale, a process whose pid changed
    hands after it, or one below it, whose parent's check failed before its own walk: a failed
    check is never taken for a passed one, nor is a process below it whose own check passed
    (review of #1437, N1). Nothing once the CLI's pid has changed hands."""
    proc = tmp_path / "proc"
    rows = [
        (1, 0, 1, "1"),  # init
        (2, 1, 2, "2"),  # the bridge
        (5, 1, 5, "5"),  # the user manager
        (10, 2, 10, "100"),  # the CLI
        (11, 10, 10, "110"),  # its child, in its session (`setpgid` alone)
        (20, 10, 20, "200"),  # a shell in a session of its own
        (21, 20, 20, "210"),  # its command
        (40, 1, 40, "400"),  # the participant's `setsid` job
        (50, 5, 50, "500"),  # a `systemd-run --user` unit's process
        (60, 1, 60, "600"),  # a tmux server
        (61, 60, 61, "610"),  # its pane
        (70, 2, 70, "700"),  # another topic's CLI
        (71, 70, 71, "710"),  # and its shell
        (80, 1, 80, "800"),  # a daemon of the agent's, double-forked before any scan
        (90, 21, 90, "900"),  # a command, gone after the listing, its pid taken
        (94, 20, 20, "940"),  # a command, gone after the listing, its pid taken
        (95, 94, 95, "950"),  # its child, in a session of its own (its row unchanged, below)
        (96, 95, 96, "960"),  # that one's child, in a session of its own, its row unchanged too
    ]
    chain = [(1000 + i, 21 if i == 0 else 999 + i, 1000 + i, str(10000 + i)) for i in range(300)]
    listed = CountedItems((pid, fake_stat(proc, pid, *rest)) for pid, *rest in rows + chain)
    fake_stat(proc, 90, 1, 90, "901")  # the participant's new session leader
    fake_stat(proc, 94, 70, 71, "941")  # another topic's process
    fresh = cs.processes
    monkeypatch.setattr(cs, "processes", lambda where=cs.PROC: listed)  # the stale listing
    real, reads = cs._stat, []

    def counted(where: str, pid: int) -> cs._Proc | None:
        reads.append(pid)
        return real(where, pid)

    monkeypatch.setattr(cs, "_stat", counted)
    shells = cs.Shells(str(proc))
    shells.note(10, 10, "100")
    turns = {20: {20: "200", 21: "210"}} | {pid: {pid: start} for pid, _, _, start in chain}
    assert shells.sessions == turns
    assert len(reads) <= len(listed)  # each read again about once: 94 and 95 again, a check failed
    now = CountedItems(fresh(str(proc)))
    with monkeypatch.context() as m:  # `_live` leaves out its own pid: the bridge's, here
        m.setattr(cs.os, "getpid", lambda: 2)  # not one of the chain's (Codex round 4 on #1437)
        assert shells._live(now) == (turns, 0) and now.walks == 1  # 301 sessions, one walk
    fake_stat(proc, 10, 1, 10, "101")  # the CLI reaped, its pid another process's
    late = cs.Shells(str(proc))
    late.note(10, 10, "100")
    assert late.sessions == {}


def test_a_scan_records_nothing_once_the_clis_pid_changed_hands_during_it(tmp_path, monkeypatch):
    """#1389 (review of #1437, N2; Codex round 3 on #1315), on a fake `/proc`: `note` reads the
    CLI's start time again after the scan. The CLI is reaped, its pid another process's, just
    after the listing: the rows below it, each unchanged, may be the new process's children, and
    nothing is recorded."""
    proc = tmp_path / "proc"
    fake_stat(proc, 10, 2, 10, "100")  # the CLI
    fake_stat(proc, 20, 10, 20, "200")  # a process below that pid, in a session of its own
    real = cs.processes

    def then_reused(where: str = cs.PROC) -> dict[int, cs._Proc]:
        table = real(where)
        fake_stat(proc, 10, 1, 10, "101")
        return table

    shells = cs.Shells(str(proc))
    with monkeypatch.context() as m:
        m.setattr(cs, "processes", then_reused)
        shells.note(10, 10, "100")
    assert shells.sessions == {}
    shells.note(10, 10, "101")  # the rows alone would have been recorded
    assert shells.sessions == {20: {20: "200"}}


def test_a_scan_without_a_start_time_records_nothing(tmp_path):
    """#1389: with no start time of the CLI's and its pid gone, the look after the scan would
    find None alike, and what still names that pid as its parent would be recorded. A known start
    time needs no look before the scan: a pid that changed hands never gets the old one back, so
    the look after it refuses every case that one would have."""
    proc = tmp_path / "proc"
    fake_stat(proc, 1, 0, 1, "1")
    fake_stat(proc, 20, 10, 20, "200")
    shells = cs.Shells(str(proc))
    shells.note(10, 10, None)
    assert shells.sessions == {}


def test_a_read_that_fails_for_a_moment_fails_no_other_walk(tmp_path, monkeypatch):
    """Codex round 2 on #1437: `_stat` gives None for any error, one of the moment (`EMFILE`)
    too. The walk that met it fails, but the next walk through that process reads it again: the
    shell's first read again failing leaves its command, in a session of its own, recorded."""
    proc = tmp_path / "proc"
    fake_stat(proc, 10, 2, 10, "100")  # the CLI
    fake_stat(proc, 20, 10, 20, "200")  # a shell in a session of its own
    fake_stat(proc, 30, 20, 30, "300")  # its command, in a session of its own
    real, reads = cs._stat, []

    def flaky(where: str, pid: int) -> cs._Proc | None:
        reads.append(pid)
        first_again = pid == 20 and reads.count(20) == 2  # the shell's first read again
        return None if first_again else real(where, pid)

    monkeypatch.setattr(cs, "_stat", flaky)
    shells = cs.Shells(str(proc))
    shells.note(10, 10, "100")
    assert shells.sessions == {30: {30: "300"}} and reads.count(20) == 3


async def test_run_turn_waits_for_its_cleanup_at_most_the_limit(tmp_path, monkeypatch):
    """Review of #1315, N4: `run_turn` passes `CLEANUP_LIMIT_S` to its cleanup's wait, so that a
    cleanup that never ends holds a turn's end up that long and no longer."""

    async def forever(self: cb.ClaudeTurn) -> None:
        await asyncio.sleep(30)

    monkeypatch.setattr(cb, "CLEANUP_LIMIT_S", 0.2)
    monkeypatch.setattr(cb.ClaudeTurn, "end_shells", forever)
    argv = cb.build_argv(
        cb.ClaudeConfig(binary=str(FAKE)), SessionSettings(), session_id=SID, resume=False
    )
    env = cb.turn_env(str(tmp_path / "account"), {"PATH": os.environ["PATH"]})
    env |= {"ZAB_FAKE_CLAUDE_FIXTURE": str(recording("simple"))}
    env["ZAB_FAKE_CLAUDE_NO_TRANSCRIPT"] = "1"
    code, _ = await asyncio.wait_for(cb.run_turn(argv, env=env, cwd=str(tmp_path), prompt="go"), 10)
    assert code == 0


def fail(fd: int, sig: int) -> None:
    raise PermissionError(1, "Operation not permitted")


def fixture(path: pathlib.Path, *, announced: bool = True, talking: bool = False) -> pathlib.Path:
    """A turn that starts a background command, then (with `ZAB_FAKE_CLAUDE_HANG`) waits at its
    answer's `result` for a signal. Not `announced`: no `init` or `task_started`, so that no
    scan of the stream's sees the shell, only a stop's (review of #1315, N4). `talking`: from
    the shell's start, a line every 20 ms for 4 s (with `ZAB_FAKE_CLAUDE_REALTIME`), none of
    them announcing it."""

    def out(t: float, data: dict) -> dict:
        return {"kind": "stdout", "t": t, "data": {"session_id": "", **data}}

    chatter = [out(0.15 + 0.02 * i, {"type": "rate_limit_event"}) for i in range(1, 200 * talking)]
    records = [
        {"kind": "meta", "fixture": 1, "version": "2.1.311", "scenario": "background (synthetic)"},
        out(0.1, {"type": "system", "subtype": "init", "model": "m"}),
        out(0.15, {"type": "system", "subtype": []}),  # never fails the turn (Codex on #1315)
        {"kind": "background", "seconds": 30},
        out(0.2, {"type": "system", "subtype": "task_started", "task_id": "b1"}),
        *chatter,
        out(0.3, {"type": "result", "subtype": "success", "num_turns": 1, "result": "Started."}),
        {"kind": "exit", "t": 0.4, "code": 0},
    ]
    if not announced:
        records = [r for r in records if (r.get("data") or {}).get("subtype") not in NOTED]
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return path


NOTED = ("init", "task_started")


PERIODIC = ("quiet", "talking")


@pytest.mark.parametrize("how", ["stopped", "unannounced", "killed", *PERIODIC, "exited"])
async def test_a_turn_ends_what_its_cli_left_when_a_signal_killed_it(tmp_path, monkeypatch, how):
    """`run_turn`: the shell is recorded at the stream's `task_started`, and again before each
    signal of a stop. `stopped`: a stop the CLI ignores until SIGKILL (`!stop`'s escalation,
    §9.6). `killed`: a SIGKILL from elsewhere, as the kernel's OOM killer's, with the record from
    the stream alone. Either way the shell is ended once the CLI has gone; it inherited the
    stubborn fake's ignored SIGTERM, so it takes the SIGKILL after the grace. `unannounced`: the
    same stop, of a shell that no stream event announced, which only the stop's own scans see
    (review, N4). `quiet` and `talking`: the same SIGKILL from elsewhere, of a shell that no
    event announced, as a foreground command runs in a session of its own (#1340): the stream's
    periodic scan records it, also while lines keep coming (`talking`, Codex on #1367), before
    they stop. `exited`: a CLI that exits on SIGINT has done its own cleanup (the real one
    stops its background commands, #1065's L7), so the turn leaves what it left, as before."""
    monkeypatch.setattr(cs, "SHELL_GRACE_S", 0.2)
    # the periodic scan for `quiet` and `talking` alone, so that the others test the stream's
    # scans (`killed`) and a stop's (`unannounced`) by themselves (Codex round 4 on #1367)
    monkeypatch.setattr(cb, "SCAN_EVERY_S", 0.1 if how in PERIODIC else 60.0)
    path = tmp_path / "pids"
    argv = cb.build_argv(
        cb.ClaudeConfig(binary=str(FAKE)), SessionSettings(), session_id=SID, resume=False
    )
    env = cb.turn_env(str(tmp_path / "account"), {"PATH": os.environ["PATH"]})
    announced = how not in ("unannounced", *PERIODIC)
    env |= {
        "ZAB_FAKE_CLAUDE_FIXTURE": str(
            fixture(tmp_path / "bg.jsonl", announced=announced, talking=how == "talking")
        ),
        "ZAB_FAKE_CLAUDE_NO_TRANSCRIPT": "1",
        "ZAB_FAKE_CLAUDE_BACKGROUND_PIDS": str(path),
        "ZAB_FAKE_CLAUDE_HANG": "1" if how == "exited" else "stubborn",
        "ZAB_FAKE_CLAUDE_REALTIME": "1" if how == "talking" else "",
    }
    noted = asyncio.Event()

    def on_object(obj: dict) -> None:
        if obj.get("subtype") == "task_started":
            noted.set()

    holder: list[cb.ClaudeTurn] = []
    turn = asyncio.create_task(
        cb.run_turn(
            argv, env=env, cwd=str(tmp_path), prompt="go", on_object=on_object, turn_holder=holder
        )
    )
    shell: dict[int, str | None] = {}
    try:
        if announced:
            await asyncio.wait_for(noted.wait(), 10)
        shell = await asyncio.to_thread(started, path)
        if how == "unannounced":
            assert holder[0].shells.sessions == {}  # no scan of the stream's saw it
        if how in PERIODIC:
            async with asyncio.timeout(2):  # a periodic scan, while `talking`'s lines still come
                while not holder[0].shells.sessions:  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
        if how in ("killed", *PERIODIC):
            os.kill(holder[0].pgid, signal.SIGKILL)
        else:
            await holder[0].interrupt(grace_s=0.2)
        code, _ = await asyncio.wait_for(turn, 15)
        if how == "exited":
            assert code == 130 and all(alive(pid) for pid in shell)
        else:
            assert code == -signal.SIGKILL and not any(alive(pid) for pid in shell)
    finally:
        if not turn.done():
            turn.cancel()
            with contextlib.suppress(BaseException):
                await turn
        stop(shell)
