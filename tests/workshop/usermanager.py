"""The user's systemd manager, which the tests that run units under it share (#1339): one per
user, so every xdist worker, and any other test run of the same user, reloads it and starts
units in it. Every reload of it the tests make is made here, under one lock in the user's
runtime directory (AGENTS.md §4.4: what tests share they don't touch at once): no two reload
it at once. Other calls made here take the lock too, but not every start, stop or
`reset-failed` of the tests' units is made here, so a reload may overlap one: `run_in_unit`'s
oneshot start, which runs a helper and may take minutes, and the commands of the code a test
runs, as the sentinel's `restart` in test_service (Codex rounds 2 and 3 on #1349). A failure
says what systemctl printed."""

from __future__ import annotations

import fcntl
import functools
import os
import shutil
import subprocess
import tempfile
import time
import uuid
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

#: The lock's file, in `$XDG_RUNTIME_DIR`, which every process of the user shares.
LOCK = "zab-tests-user-manager.lock"
#: How long a `daemon-reload` that failed waits before its one more try.
RETRY_AFTER = 1.0


@contextmanager
def held() -> Iterator[None]:
    """The lock, held: no other test's call through this module runs meanwhile."""
    fd = os.open(os.path.join(os.environ["XDG_RUNTIME_DIR"], LOCK), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def said(done: subprocess.CompletedProcess[str]) -> str:
    """What systemctl printed, its error first, or that it printed nothing."""
    return (done.stderr.strip() or done.stdout.strip() or "nothing printed")[:2000]


def systemctl(
    *args: str, check: bool = False, timeout: float = 60
) -> subprocess.CompletedProcess[str]:
    """`systemctl --user *args`, under the lock. With `check`, an exit status other than 0
    raises, naming the command and what it printed: a `CalledProcessError` named only the
    status, so #1339's one failure on a runner said nothing of why. A `daemon-reload` that
    fails is tried once more, `RETRY_AFTER` later: a reload changes nothing a second one
    doesn't, and the cause was never seen. Its first failure is warned of before the retry,
    and noted on the retry's timeout, so that neither loses its words (Codex round 2)."""
    argv = [shutil.which("systemctl") or "systemctl", "--user", *args]
    with held():
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)  # noqa: S603
        if done.returncode and args[:1] == ("daemon-reload",):
            first = f"systemctl --user daemon-reload failed (exit {done.returncode}: {said(done)})"
            warnings.warn(f"{first}: trying again", stacklevel=2)
            time.sleep(RETRY_AFTER)
            try:
                done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)  # noqa: S603
            except subprocess.TimeoutExpired as exc:
                exc.add_note(f"before this try, {first}")
                raise
    if check and done.returncode:
        raise AssertionError(
            f"systemctl --user {' '.join(args)}: exit {done.returncode}: {said(done)}"
        )
    return done


def returncode(*args: str, timeout: float = 60) -> int:
    """`systemctl(*args)`'s exit status as the sentinel's `run_command` gives one: 124 on a
    timeout, 126 when systemctl can't be started, never an exception, so that a teardown goes
    on to its next command whatever this one did (Codex round 4 on #1349)."""
    try:
        return systemctl(*args, timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        return 124
    except OSError:
        return 126


def run_transient(*args: str, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    """`systemd-run --user --wait --quiet *args` under a unit name of the call's own (#1446).
    systemd-run's own choice, `run-u<N>`, takes N from its connection to the user's bus, whose
    count starts again with the bus: it then meets the names of units that failed before and
    are still loaded, and is refused. So that this call leaves no such unit, one that still runs,
    as after a timeout, is stopped, and one that failed is unloaded."""
    name = f"zab-test-{uuid.uuid4().hex}.service"
    tool = shutil.which("systemd-run") or "systemd-run"
    argv = [tool, "--user", f"--unit={name}", "--wait", "--quiet", *args]
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)  # noqa: S603
    finally:
        for verb in ("stop", "reset-failed"):  # not 0 when the unit is gone already
            returncode(verb, name)


@functools.cache
def lacks() -> str:
    """Why this user has no systemd manager that sets up mount namespaces (unprivileged user
    namespaces), with systemd-run's own words, or "" where there is one. Without them it skips
    ProtectSystem= and the like silently, so the probe is a tmpfs over a file's directory, which
    it must mount or fail (226): the file is gone inside."""
    none = "no user systemd manager with namespaces"
    if not (shutil.which("systemd-run") and os.environ.get("XDG_RUNTIME_DIR")):
        return f"{none}: no systemd-run, or no XDG_RUNTIME_DIR"
    with tempfile.TemporaryDirectory() as tmp:
        marker = Path(tmp) / "marker"
        marker.touch()
        argv = ["-p", f"TemporaryFileSystem={tmp}", "--", "/usr/bin/test", "!", "-e", str(marker)]
        done = run_transient(*argv)
    return f"{none}: exit {done.returncode}: {said(done)}" if done.returncode else ""
