"""`usermanager`, through which the tests that run units call `systemctl --user` (#1339), with a
stand-in systemctl on PATH and a runtime directory of the test's own: no real manager."""

from __future__ import annotations

import subprocess
import threading

import pytest

from . import usermanager

#: A systemctl that logs its start and end, sleeps a little between, and fails as told: once
#: (`once`, which it then removes), or always (`always`), saying why on stderr; after one
#: failure (`hang`), it hangs on the next call.
FAKE = """#!/bin/sh
if [ -e "{dir}/hung" ]; then exec sleep 30; fi
echo "start $$" >> "{log}"
sleep 0.05
echo "end $$" >> "{log}"
if [ -e "{dir}/hang" ]; then mv "{dir}/hang" "{dir}/hung"; echo "Failed: first" >&2; exit 1; fi
if [ -e "{dir}/once" ]; then rm "{dir}/once"; echo "Failed to reload daemon: once" >&2; exit 1; fi
if [ -e "{dir}/always" ]; then echo "Failed to reload daemon: always" >&2; exit 1; fi
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    systemctl = bin_dir / "systemctl"
    systemctl.write_text(FAKE.format(log=tmp_path / "log", dir=tmp_path))
    systemctl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(usermanager, "RETRY_AFTER", 0)
    return tmp_path


def test_calls_from_many_workers_never_overlap(fake):
    """Each call holds the lock in the runtime directory while systemctl runs, so that two
    workers never reload the one manager at once: four threads' calls run one after another.
    Without the lock, their starts and ends interleave."""
    threads = [threading.Thread(target=usermanager.systemctl, args=("daemon-reload",))
               for _ in range(4)]  # fmt: skip
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    lines = (fake / "log").read_text().split("\n")[:-1]
    assert len(lines) == 8
    for start, end in zip(lines[::2], lines[1::2], strict=True):
        assert start.startswith("start ") and end == "end " + start.removeprefix("start ")


def test_a_failure_says_what_systemctl_printed(fake):
    """#1339: the runner's failure said only `returned non-zero exit status 1`. Now it names
    the command and systemctl's own words; a reload is tried once more first, its first
    failure in a warning."""
    (fake / "always").touch()
    with pytest.warns(UserWarning, match=r"daemon-reload failed \(exit 1: Failed to reload "
                      r"daemon: always\): trying again"):  # fmt: skip
        with pytest.raises(AssertionError) as failed:
            usermanager.systemctl("daemon-reload", check=True)
    assert str(failed.value) == (
        "systemctl --user daemon-reload: exit 1: Failed to reload daemon: always"
    )
    with pytest.raises(AssertionError, match=r"^systemctl --user start x\.socket: exit 1: Fail"):
        usermanager.systemctl("start", "x.socket", check=True)  # tried once: no reload
    assert (fake / "log").read_text().count("start ") == 3
    assert usermanager.systemctl("stop", "x.socket").returncode == 1  # no check: no raise


def test_a_reload_that_fails_once_is_tried_again(fake):
    """A reload that fails once and then succeeds passes, its first failure kept in a warning,
    where the next occurrence on a runner says why."""
    (fake / "once").touch()
    with pytest.warns(UserWarning, match=r"\(exit 1: Failed to reload daemon: once\): trying "
                      r"again"):  # fmt: skip
        assert usermanager.systemctl("daemon-reload", check=True).returncode == 0
    assert (fake / "log").read_text().count("start ") == 2


def test_a_teardowns_call_gives_a_status_never_an_exception(fake, monkeypatch):
    """Codex round 4 on #1349: `returncode`, which test_service's async teardown calls, gives
    124 for a call that times out and 126 for a systemctl that can't be started, as the
    sentinel's `run_command` did before #1339, so that the teardown goes on to remove its
    unit and reload."""
    (fake / "hung").touch()  # every call hangs
    assert usermanager.returncode("stop", "x.service", timeout=0.3) == 124
    (fake / "hung").unlink()
    assert usermanager.returncode("stop", "x.service") == 0
    empty = fake / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))  # no systemctl at all
    assert usermanager.returncode("stop", "x.service") == 126


def test_a_retry_that_times_out_keeps_the_first_failure(fake):
    """Codex round 2 on #1349: a retry that hangs past its timeout raises `TimeoutExpired`,
    which still carries the first failure's words, as the warning before it did."""
    (fake / "hang").touch()
    with pytest.warns(UserWarning, match=r"\(exit 1: Failed: first\): trying again"):
        with pytest.raises(subprocess.TimeoutExpired) as hung:
            usermanager.systemctl("daemon-reload", check=True, timeout=0.5)
    assert hung.value.__notes__ == [
        "before this try, systemctl --user daemon-reload failed (exit 1: Failed: first)"
    ]


@pytest.fixture
def transient(fake):
    """A systemd-run that hangs (`runs`) or is refused, and a systemctl that logs its call."""
    for name, script in {
        "systemctl": f'echo "$@" >> "{fake}/calls"',
        "systemd-run": f'[ ! -e "{fake}/runs" ] || exec sleep 30\n'
        'echo "Failed to start transient service unit: refused" >&2; exit 1',
    }.items():
        (fake / "bin" / name).write_text(f"#!/bin/sh\n{script}\n")
        (fake / "bin" / name).chmod(0o755)
    usermanager.lacks.cache_clear()
    yield fake
    usermanager.lacks.cache_clear()


def test_a_unit_that_outlives_its_call_is_stopped(transient):
    """#1446 (N1 of #1650's review): after a timeout the unit still runs, and `reset-failed`
    alone does nothing: a unit that failed later stayed loaded."""
    (transient / "runs").touch()
    with pytest.raises(subprocess.TimeoutExpired):
        usermanager.run_transient("/usr/bin/true", timeout=0.3)
    stop, reset = (transient / "calls").read_text().splitlines()
    name = stop.removeprefix("--user stop ")
    assert name.startswith("zab-test-") and reset == f"--user reset-failed {name}"


def test_a_probe_that_is_refused_says_so_where_the_tests_skip(transient):
    """#1446 (N2 of #1650's review): any failure of the probe skipped the tests with the one
    reason, "no user systemd manager with namespaces", without systemd-run's own words."""
    assert usermanager.lacks() == (
        "no user systemd manager with namespaces: exit 1: "
        "Failed to start transient service unit: refused"
    )
