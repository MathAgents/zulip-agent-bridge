"""`ClaudeTurn` and `run_turn` against small stand-in processes (SPEC §9.1, §9.6)."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import time
import types

import pytest

from zab.backends import claude as cb
from zab.backends import claude_shells as cs
from zab.backends.claude import ClaudeTurn, StreamInput, run_turn

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")

INIT = '{"type":"system","subtype":"init","session_id":"s"}'

# A parent that exits on SIGINT, with a child that ignores SIGINT and SIGTERM and keeps the
# inherited stdout open: the shape of a tool process that must not outlive a stop (§9.6). The
# child writes the first line once it ignores both, so a stop after that line finds the group
# ready, however slowly the child started (#548). The parent waits in 10 ms sleeps, never in
# one of 60 s: its handler runs only when the eval loop checks for signals, and `time.sleep`
# makes no check before its syscall, so a SIGINT that lands just before it would wait out the
# sleep, and the SIGTERM a grace later would kill the parent before its handler ran (#910).
STUBBORN_TOOL = (
    "import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); "
    f"signal.signal(signal.SIGTERM, signal.SIG_IGN); print({INIT!r}, flush=True); time.sleep(60)"
)
STUBBORN_CHILD = f"""
import signal, subprocess, sys, time
signal.signal(signal.SIGINT, lambda *_: sys.exit(0))
child = subprocess.Popen([sys.executable, "-c", {STUBBORN_TOOL!r}])
for _ in range(6000):  # 60 s, never in one sleep
    time.sleep(0.01)
"""

SLEEPER = f"""
import sys, time
sys.stdin.read()
print('{INIT}', flush=True)
time.sleep(60)
"""


# Reads the prompt's line, notes its length, then answers: a steerable turn's stand-in.
LINE_READER = f"""
import sys, time
line = sys.stdin.buffer.readline()
open(sys.argv[1], 'w').write(str(len(line)))
print('{INIT}', flush=True)
time.sleep(60)
"""


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    return True


async def first_object(turn: ClaudeTurn) -> dict:
    async for obj in turn.objects():
        return obj
    raise AssertionError("no stdout object")


async def test_interrupt_escalates_until_the_group_is_gone(tmp_path):
    script = tmp_path / "stubborn.py"
    script.write_text(STUBBORN_CHILD)
    turn = ClaudeTurn([sys.executable, str(script)], env=os.environ, cwd=str(tmp_path), prompt="")
    await turn.start()
    assert await first_object(turn) == {"type": "system", "subtype": "init", "session_id": "s"}
    assert turn.pgid is not None and turn.pgid != os.getpgid(0)
    t0 = time.monotonic()
    await turn.interrupt(grace_s=0.3)
    elapsed = time.monotonic() - t0
    assert not group_alive(turn.pgid), "a tool process survived the stop"
    assert elapsed >= 0.6, "SIGINT killed the parent only; escalation must continue to SIGKILL"
    assert await asyncio.wait_for(turn.wait(), 5) == 0


@pytest.mark.parametrize("size", [3 * 1024, 4 * 1024 * 1024])
async def test_the_prompt_is_written_whole_and_the_steers_get_the_default_limits(tmp_path, size):
    """#1340 (Codex at f33fd386 on #1367): the prompt's write waits until all of it is in the
    pipe (a high-water mark of 0, not the default 64 KiB). A few KiB, which the pipe takes at
    once, and 4 MiB are written whole and read whole, and the steers that follow find the
    transport's default limits again."""
    script = tmp_path / "reader.py"
    script.write_text(LINE_READER)
    got = tmp_path / "got"
    stream = StreamInput("x" * size)
    turn = ClaudeTurn(
        [sys.executable, str(script), str(got)],
        env=os.environ,
        cwd=str(tmp_path),
        prompt="x" * size,
        stream_input=stream,
    )
    try:
        await turn.start()
        assert turn.proc is not None and turn.proc.stdin is not None
        transport = turn.proc.stdin.transport
        assert transport.get_write_buffer_size() == 0  # all of it in the pipe at the return
        assert transport.get_write_buffer_limits() == (16 * 1024, 64 * 1024)  # for the steers
        assert await asyncio.wait_for(first_object(turn), 10) == {
            "type": "system",
            "subtype": "init",
            "session_id": "s",
        }
        assert int(got.read_text()) == len(stream.first_line())
    finally:
        await turn.close(grace_s=0.3)


class Transport:
    """The stdin transport's part that `_drained` uses: what it still holds to write, and an
    `abort()` that fails once the transport is lost, as asyncio's does after its
    `connection_lost` (review of #1367); a lost transport holds nothing."""

    def __init__(self, buffered: int) -> None:
        self.buffered, self.lost, self.aborts = buffered, not buffered, 0

    def get_write_buffer_size(self) -> int:
        return self.buffered

    def abort(self) -> None:
        if self.lost:
            raise AttributeError("'NoneType' object has no attribute '_remove_reader'")
        self.buffered, self.lost, self.aborts = 0, True, self.aborts + 1


def stub_turn(transport: Transport, returncode: int | None, drain) -> ClaudeTurn:
    turn = ClaudeTurn(["claude"], env={}, cwd="/", prompt="")
    turn.proc = types.SimpleNamespace(
        pid=1 << 30,
        returncode=returncode,
        stdin=types.SimpleNamespace(transport=transport, drain=drain),
    )
    return turn


async def written() -> None:
    """A `drain()` with nothing to wait for."""


@pytest.mark.parametrize("buffered", [1 << 20, 0])
async def test_a_write_left_by_an_exited_cli_is_dropped_once(buffered):
    """#1389 (review of #1367, N6): once the CLI has exited with its prompt still being written,
    `_drained` drops the rest, the transport aborted, and the turn goes on (Codex round 3 on
    #1367); not when the transport holds nothing, as after a write that failed (EPIPE) before
    the exit was seen, the transport lost, where `abort()` would raise out of `start()`."""
    transport = Transport(buffered)
    turn = stub_turn(transport, 0, asyncio.Event().wait)  # stdin held open by a descendant
    assert await asyncio.wait_for(turn._drained(), 5) is False
    assert transport.aborts == (1 if buffered else 0)


@pytest.mark.parametrize(
    ("buffered", "returncode"),
    [(1 << 20, None), (0, None), (1 << 20, 0)],
    ids=["held", "in", "gone"],
)
async def test_a_cancel_freezes_the_group_only_while_the_prompt_is_not_all_in_the_pipe(
    buffered, returncode
):
    """#1389 (Codex round 1 on #1437): a cancel while the transport still holds part of the
    prompt freezes the CLI's group (SIGSTOP) and drops the rest; one once all of it is in the
    pipe, as at the yield of `_drained`'s wait for a prompt the pipe took at once, freezes
    nothing and drops nothing, so that the turn is stopped from SIGINT, as any started turn.
    `gone` (review of #1437, N3): a cancel that finds the CLI reaped, before `_drained`'s own
    look at its exit, sends nothing, since its pid is no longer held by it, and drops the rest."""
    transport = Transport(buffered)
    turn = stub_turn(transport, returncode, asyncio.Event().wait if buffered else written)
    sent: list[signal.Signals] = []
    turn._signal_group = lambda sig: sent.append(sig) or True
    draining = asyncio.ensure_future(turn._drained())
    await asyncio.sleep(0)  # inside its wait, its drain() not run yet
    draining.cancel()
    with pytest.raises(asyncio.CancelledError):
        await draining
    freezes = bool(buffered) and returncode is None
    assert (sent, turn._frozen) == (([signal.SIGSTOP], True) if freezes else ([], False))
    assert transport.aborts == (1 if buffered else 0)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
@pytest.mark.parametrize("reused", [True, False])
async def test_a_stop_signals_no_group_whose_id_another_process_has_taken(reused):
    """#1389 (review of #1652): the CLI reaped, its group gone and its pid given to the leader of
    another group, as its start time tells: a stop sends that group nothing. With the start time
    read at the spawn, the same group is the turn's, and its SIGINT ends it. The leader sets
    SIGINT to its default itself, since it may inherit it ignored, as from a shell's background
    job, and says when it has (Codex round 3 on #1652)."""
    code = (
        "import signal, time; signal.signal(signal.SIGINT, signal.SIG_DFL); "
        "print('ready', flush=True); time.sleep(30)"
    )
    other = await asyncio.create_subprocess_exec(
        *(sys.executable, "-c", code), stdout=asyncio.subprocess.PIPE, start_new_session=True
    )
    try:
        assert other.stdout is not None
        assert await asyncio.wait_for(other.stdout.readline(), 10) == b"ready\n"
        turn = stub_turn(Transport(0), 0, written)
        start = cs.start_time(other.pid)
        assert start is not None
        turn.pgid, turn._cli_start = other.pid, "1" if reused else start
        assert turn.group_alive() is not reused
        assert turn._signal_group(signal.SIGCONT) is not reused  # harmless to a running one
        await turn.interrupt(grace_s=5)
        if reused:
            assert other.returncode is None and cs.start_time(other.pid) == start
        else:
            assert await asyncio.wait_for(other.wait(), 5) == -signal.SIGINT
    finally:
        if other.returncode is None:
            other.kill()
        await other.wait()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
async def test_a_group_seen_to_be_another_processs_gets_no_signal_once_its_leader_has_gone():
    """Codex round 2 on #1652: the leader of the group that took the id exits after a stop's
    check saw it, its child left in the group: no later signal of the turn reaches the child."""
    leader = await asyncio.create_subprocess_exec(
        *("sh", "-c", "sleep 30 </dev/null >/dev/null 2>&1 & echo $!; read x"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    assert leader.stdin is not None and leader.stdout is not None
    child, start = int(await leader.stdout.readline()), None
    try:
        start = cs.start_time(child)
        turn = stub_turn(Transport(0), 0, written)
        turn.pgid, turn._cli_start = leader.pid, "1"
        await turn.interrupt(grace_s=0.1)  # sees another process there
        leader.stdin.close()
        await asyncio.wait_for(leader.wait(), 10)
        assert cs.start_time(leader.pid) is None and group_alive(leader.pid)  # the child alone
        assert not turn.group_alive()
        assert not turn._signal_group(signal.SIGKILL)
        await turn.interrupt(grace_s=0.1)
        assert group_alive(leader.pid)
    finally:
        if leader.returncode is None:
            leader.kill()
        await leader.wait()
        if start is not None:  # through a pidfd, only while it is the child, in its session
            cs.signal_if_same(cs.PROC, child, leader.pid, start, signal.SIGKILL)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
async def test_a_steerable_turn_whose_cli_exits_during_its_prompts_write_takes_no_steer(tmp_path):
    """#1389 (review of #1367, N6): a CLI that exits while its prompt is still being written,
    with a child of its own holding its stdin, as in `[killed]`: `start()` closes the stream
    input itself, so that no steer is taken between its return and `objects()`' end. The
    stand-in writes the child's pid and start time together, while the child, unreaped, still
    holds its pid, so that the clean-up never takes another process for it (Codex on #1437)."""
    script = tmp_path / "early.py"
    child = tmp_path / "child"
    script.write_text(
        "import subprocess\nfrom zab.backends.claude_shells import start_time\n"
        "c = subprocess.Popen(['sleep', '30'], start_new_session=True,"
        " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        f"open({str(child)!r}, 'w').write(f'{{c.pid}} {{start_time(c.pid)}}')\n"
    )
    prompt = "x" * (4 * 1024 * 1024)
    stream = StreamInput(prompt)
    turn = ClaudeTurn(
        [sys.executable, str(script)],
        env=os.environ,
        cwd=str(tmp_path),
        prompt=prompt,
        stream_input=stream,
    )
    try:
        await asyncio.wait_for(turn.start(), 10)
        assert child.exists()
        assert stream.closed and not stream.open
    finally:
        seen = child.read_text().split() if child.exists() else []
        if len(seen) == 2:  # through a pidfd, only while it is the child, in its session
            pid, start = int(seen[0]), seen[1]
            cs.signal_if_same(cs.PROC, pid, pid, start, signal.SIGKILL)
        await turn.close(grace_s=0.1)


async def test_the_periodic_scans_end_with_the_cli_or_the_cleanup(monkeypatch):
    """#1389 (review of #1367, N6): the periodic scans end at the first tick after the CLI's
    exit, without `run_turn`; and `run_turn`'s cleanup stops them itself, for a CLI that
    `close()` couldn't reap, whose `returncode` stays None: they would go on for good."""
    monkeypatch.setattr(cb, "SCAN_EVERY_S", 0.01)

    def turn() -> ClaudeTurn:
        t = ClaudeTurn(["claude"], env={}, cwd="/", prompt="")
        t.proc = types.SimpleNamespace(pid=1 << 30, returncode=None)  # not reaped
        t.pgid, t._cli_start = t.proc.pid, "1"
        t.shells.note = lambda *_: None
        t._periodic = asyncio.ensure_future(t._scan_periodically())
        return t

    async def nothing(**_) -> None:
        pass

    exits, stuck = turn(), turn()
    await asyncio.sleep(0.05)
    assert not exits._periodic.done() and not stuck._periodic.done()
    exits.proc.returncode = 0
    stuck.close = nothing  # `close()` didn't reap it
    await cb._close_and_end(stuck, True)
    await asyncio.sleep(0.05)
    assert exits._periodic.done() and not exits._periodic.cancelled()
    assert stuck._periodic.cancelled()


async def test_run_turn_cancellation_kills_the_group(tmp_path):
    script = tmp_path / "sleeper.py"
    script.write_text(SLEEPER)
    holder: list[ClaudeTurn] = []
    seen = asyncio.Event()

    def on_object(_obj: dict) -> None:
        seen.set()

    task = asyncio.create_task(
        run_turn(
            [sys.executable, str(script)],
            env=os.environ,
            cwd=str(tmp_path),
            prompt="x",
            on_object=on_object,
            turn_holder=holder,
        )
    )
    await asyncio.wait_for(seen.wait(), 10)
    pgid = holder[0].pgid
    assert pgid is not None and group_alive(pgid)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not group_alive(pgid), "cancelling run_turn must not leave the agent running"
    assert holder[0].proc is not None and holder[0].proc.returncode is not None


async def test_cancel_during_stdin_write_kills_the_group(tmp_path):
    """A prompt larger than the pipe buffer blocks `start()` in `drain()` when the child does
    not read stdin; cancelling there must still kill the process (codex round 2 on PR #15).
    The child records its pid in a file, so the check is portable (no /proc)."""
    script = tmp_path / "deaf.py"
    pid_file = tmp_path / "deaf.pid"
    script.write_text(
        "import os, sys, time\n"
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    holder: list[ClaudeTurn] = []
    task = asyncio.create_task(
        run_turn(
            [sys.executable, str(script)],
            env=os.environ,
            cwd=str(tmp_path),
            prompt="x" * (4 * 1024 * 1024),
            turn_holder=holder,
        )
    )
    for _ in range(100):  # wait for the child to be up while start() is blocked in drain()
        if pid_file.exists() and pid_file.read_text():
            break
        await asyncio.sleep(0.05)
    # start() is still blocked in the stdin write, but the turn is already registered (the
    # spawn-time callback of codex round 4 on PR #24), so a stop could signal it meanwhile.
    assert not task.done() and holder and holder[0].pgid is not None
    pid = int(pid_file.read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(50):  # the loop's child watcher reaps it; then the pid is gone
        await asyncio.sleep(0.05)
        if not _alive(pid):
            break
    assert not _alive(pid), "child survived cancellation"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_run_turn_callback_exception_kills_the_group(tmp_path):
    script = tmp_path / "sleeper.py"
    script.write_text(SLEEPER)
    holder: list[ClaudeTurn] = []

    def boom(_obj: dict) -> None:
        raise RuntimeError("callback failed")

    with pytest.raises(RuntimeError):
        await run_turn(
            [sys.executable, str(script)],
            env=os.environ,
            cwd=str(tmp_path),
            prompt="x",
            on_object=boom,
            turn_holder=holder,
        )
    assert holder[0].pgid is not None and not group_alive(holder[0].pgid)


async def test_non_json_stdout_is_not_logged_verbatim(tmp_path, caplog):
    """Agent text stays out of normal logs (SPEC §14; codex round 6 on PR #15)."""
    script = tmp_path / "leak.py"
    decoy = "sk-ant-" + "x" * 32
    script.write_text(f"import sys\nsys.stdin.read()\nprint('diagnostic {decoy}')\n")
    with caplog.at_level("DEBUG", logger="zab.backends.claude"):
        code, _tail = await run_turn(
            [sys.executable, str(script)], env=os.environ, cwd=str(tmp_path), prompt="x"
        )
    assert code == 0
    assert decoy not in caplog.text and "diagnostic" not in caplog.text
    assert "non-JSON stdout line" in caplog.text


async def test_run_turn_returns_exit_code_and_stderr_tail(tmp_path):
    script = tmp_path / "exit3.py"
    script.write_text(
        "import sys\nsys.stdin.read()\nprint('not json')\nprint('{\"type\":\"result\"}')\n"
        "print('warn 1', file=sys.stderr)\nprint('warn 2', file=sys.stderr)\nsys.exit(3)\n"
    )
    objects: list[dict] = []
    raw: list[tuple[str, str]] = []
    code, tail = await run_turn(
        [sys.executable, str(script)],
        env=os.environ,
        cwd=str(tmp_path),
        prompt="hello",
        on_object=objects.append,
        on_raw=lambda stream, line, _t: raw.append((stream, line)),
    )
    assert code == 3 and objects == [{"type": "result"}]
    assert tail == "warn 1\nwarn 2"
    assert ("stdout-text", "not json") in raw and ("stderr", "warn 2") in raw
