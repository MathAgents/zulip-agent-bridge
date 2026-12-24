"""A10's watcher of a plan's apply (#1239), offline: the scenario's `HOLD`, run here as this
user by `Server.started` through a runner that starts it as late as SSH and sudo may on the
server, and an apply that is over sooner than that. The approval goes out only once the
watcher looks, so the watcher stops even so short an apply."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from e2e.admin.harness import rig as rigs
from e2e.admin.harness import server as server_module
from e2e.admin.harness.server import NotReady, Server
from e2e.admin.test_scenarios_2_deploy_plans import HOLD
from e2e.harness.vm import Result

#: How late the watcher starts, as connecting and sudo may make it on the server; and the whole
#: run of the apply, shorter: approved as the watcher was sent, the apply would be over before
#: the watcher's first look, and the watcher would wait out its time (the bug of #1239).
START_S, APPLY_S = 0.8, 0.4

pytestmark = pytest.mark.skipif(
    not (shutil.which("pgrep") and Path("/proc/self/cmdline").exists()),
    reason="needs pgrep and /proc",
)


def here(tmp_path: Path, start_s: float = START_S, look_s: float = 0) -> Server:
    """A server whose every remote command runs here, without its `sudo`, in the C locale, so
    that bash's messages are its English ones (Codex round 4); the watcher's `bash -c` only
    after `start_s`, and each look for a marker (`test`) after `look_s`."""

    def runner(argv: list[str], timeout: float, input: str | None = None) -> Result:
        remote = shlex.split(argv[-1])
        remote = remote[1:] if remote[0] == "sudo" else remote
        if remote[:2] == ["bash", "-c"]:
            time.sleep(start_s)
        if remote[0] == "test":
            time.sleep(look_s)
        done = subprocess.run(  # noqa: S603 - the harness's own argument list
            remote, input=input, capture_output=True, text=True, timeout=timeout, check=False,
            env={**os.environ, "LC_ALL": "C"},
        )  # fmt: skip
        return Result(done.returncode, done.stdout, done.stderr)

    return Server("192.0.2.7", rigs.load({"HOME": str(tmp_path)}), runner=runner)


async def state_once_stopped(pid: int, within: float = 2.0) -> str:
    """`pid`'s state, from `/proc/<pid>/stat`, read until it is `T` (stopped) or for `within`
    seconds: the last state read. `kill` returns once the signal is sent, before the process has
    taken it: one on a CPU, or one woken from its sleep to take it, still reads `R` until it next
    runs (#1446: `R` once in CI). A process gone meanwhile, never stopped, reads as the state
    before it, then `gone`."""
    deadline, state = time.monotonic() + within, "unread"
    while True:
        try:
            stat = await asyncio.to_thread(Path(f"/proc/{pid}/stat").read_text)
        except (FileNotFoundError, ProcessLookupError):
            return f"{state}, then gone"
        state = stat.rsplit(")", 1)[1].split()[0]
        if state == "T" or time.monotonic() >= deadline:
            return state
        await asyncio.sleep(0.02)


async def test_the_approval_waits_for_the_watcher_which_stops_a_short_apply(tmp_path):
    """#1239: `Server.started` returns once `HOLD` has made its ready file, and only then does
    the scenario approve. So an apply over in APPLY_S, less than the watcher's START_S to
    start, is stopped all the same: its PID comes back, it is stopped, and the ready file is
    gone once the watcher ends. The watcher looks for this user's processes, not zab-admin's,
    and for a word of this test's own, so that it stops no other test's process; the bracket
    keeps the watcher's own command line, which holds its argument, from matching. It takes
    START_S and a little more: the watcher must start later than the apply ends, or the test
    would pass without the wait it tests."""
    server = here(tmp_path)
    hold = HOLD.replace("-u zab-admin", f"-u {os.getuid()}")
    assert hold != HOLD
    word = f"zab-a10-apply-{os.urandom(4).hex()}"
    ready = str(tmp_path / "watching")
    watch = await server.started(
        hold, f"[{word[0]}]{word[1:]}", "10", ready, marker=ready, sudo=True, timeout=30,
        check=False,
    )  # fmt: skip
    code = f"import time; time.sleep({APPLY_S})"
    apply = await asyncio.create_subprocess_exec(sys.executable, "-c", code, word)
    try:
        stopped = await watch
        assert stopped.ok and stopped.stdout.strip() == str(apply.pid), stopped
        state = await state_once_stopped(apply.pid)
        assert state == "T", state  # stopped, as the apply's protect.py is on the server
    finally:
        with contextlib.suppress(ProcessLookupError):  # ended unstopped: the state says so
            apply.kill()
        await apply.wait()
    assert not await asyncio.to_thread(Path(ready).exists)


async def test_a_watcher_that_fails_before_its_ready_file_says_why(tmp_path):
    """No approval goes out when the watcher fails before it looks: `started` raises NotReady,
    with the watcher's stderr, as soon as it has ended; with `check=True` too, the default,
    where `run` raises RemoteError (Codex on #1244)."""
    ready = str(tmp_path / "no" / "such" / "dir" / "watching")
    server = here(tmp_path, start_s=0)
    said = r"^ended, exit 1, before a look found .* while it ran: .*No such file"
    for check in ({"check": False}, {}):
        with pytest.raises(NotReady, match=said) as e:
            await server.started(HOLD, "x", "10", ready, marker=ready, sudo=True, **check)
        assert e.value.result.returncode == 1, check


async def test_a_script_done_before_its_marker_showed_is_not_ready(tmp_path):
    """Codex round 1 on #1244: a script that ends before a look finds its marker isn't ready,
    even with exit status 0: for HOLD, that means it stopped a process before the approval,
    which is no apply of the test's. NotReady holds its output, the PID A10 then resumes."""
    ready = str(tmp_path / "watching")
    server = here(tmp_path, start_s=0)
    with pytest.raises(
        NotReady, match=r"^ended, exit 0, before a look found .* while it ran: 4242"
    ) as e:
        await server.started("echo 4242", marker=ready, check=False)
    assert e.value.result.stdout == "4242\n"


async def test_a_script_with_no_marker_in_time_is_waited_out(tmp_path, monkeypatch):
    """Codex round 1 on #1244: a script still running with no marker after `within` is waited
    out before NotReady, so that nothing of it runs on unseen, as HOLD could have gone on to
    stop a later apply; its last words are in NotReady. However late the loop runs, `started`
    reads the deadline before the script's end (Codex round 3), so what it says is the same.
    The script makes no marker at all, which a late look could otherwise find (round 4)."""
    monkeypatch.setattr(server_module, "STARTED_PAUSE_S", 0.02)
    ready = str(tmp_path / "watching")
    server = here(tmp_path, start_s=0)
    late = "sleep 0.3; echo gone >&2; exit 3"
    with pytest.raises(
        NotReady, match=r"^not seen ready within 0.05 s; it then ended, exit 3: "
    ) as e:
        await server.started(late, marker=ready, within=0.05, check=False)
    assert (e.value.result.returncode, e.value.result.stderr) == (3, "gone\n")


async def test_a_marker_found_after_the_script_ended_is_not_ready(tmp_path):
    """Codex round 2 on #1244: a look that finds the marker counts only if the script still
    runs when the look comes back. Here the script makes its marker, leaves it, and ends
    before the look: HOLD could likewise stop another process and end while a look's answer
    is on its way."""
    ready = str(tmp_path / "watching")
    server = here(tmp_path, start_s=0, look_s=0.3)
    with pytest.raises(NotReady, match=r"^ended, exit 0, before a look found .* while it ran: 7"):
        await server.started(f": >{shlex.quote(ready)}; echo 7", marker=ready, check=False)
    assert await asyncio.to_thread(Path(ready).exists)  # the look found it
