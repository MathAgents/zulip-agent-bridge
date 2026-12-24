"""`deploy.sh`'s EXIT traps (#1374): what decides in them is read first, in a `|| :` list.

With bash 5.2, a signal that ends the shell (a lost connection, Ctrl-C) can be acted on just
after the shell forks a command, before it waits for it: the EXIT trap then runs at once, and
its first simple command to complete waits for the cut command and takes its status. A test
there could go either way, and under `set -e`, which deploy.sh runs with, a command alone given
a status not 0 ends the trap. Each trap function's first line is therefore `local … || :`, whose
status nothing reads. The shape is checked; each clean-up is run as deploy.sh defines it, on
both halves' paths; and again with the race forced on every run (`slowfork`, #1388), where it
needs a C compiler. Both halves are deploy.sh's bash, so the module is `deploy_rig` (§4.4).
"""

import pathlib
import re
import signal
import subprocess

import pytest

pytestmark = pytest.mark.deploy_rig  # deploy.sh's two halves (AGENTS.md §4.4; #1388)
ROOT = pathlib.Path(__file__).resolve().parents[2]
TEXT = (ROOT / "workshop" / "adminserver" / "deploy.sh").read_text()
TRAPS = re.findall(r"^\s*trap (\w+) EXIT$", TEXT, re.M)


def function(name: str) -> str:
    (body,) = re.findall(rf"^{name}\(\) \{{\n.*?^\}}\n", TEXT, re.S | re.M)
    return body


def test_each_trap_reads_its_state_first_in_a_list_that_ends_with_a_no_op():
    """Each trap is its function alone, and the function's first line the `|| :` list: anything
    put before the function in the trap (`trap 'x; server_cleanup' EXIT` is no `TRAPS` entry),
    or before that line, or that line without its `|| :`, fails here, as the comment at `trap
    server_cleanup EXIT` says (#1462 item 17, from #1467's review, N1)."""
    assert TRAPS == ["laptop_cleanup", "server_cleanup"]
    for name in TRAPS:
        first = function(name).split("\n")[1].split("#")[0].rstrip()
        assert re.fullmatch(r"  local( \w+=\S+)+ \|\| :", first), (name, first)


STUBS = """set -euo pipefail
inflight() { echo "inflight $*"; }
end_build_processes() { echo "builds ended"; }
wheel_left() { echo "wheel notes"; }
remote_cleanup() { echo "remote cleaned"; }
rm() { echo "rm $*"; }  # named, never run (Codex round 2 on #1378)
WORK=w TMP=t
"""


CASES = [
    ("server_cleanup", {"HELD": "abc", "BUILDING": "b"},
     "inflight --withdraw abc\nbuilds ended\nrm -rf -- b /nonexistent\nrm -rf -- w\n"),
    ("server_cleanup", {"HELD": "", "WHEEL_BUILD": "wb"},
     "builds ended\nrm -rf -- /nonexistent wb\nrm -rf -- w\n"),
    ("server_cleanup", {}, "builds ended\nrm -rf -- w\n"),  # on every exit (#1464's review, F1)
    ("laptop_cleanup", {"WHEEL_DUE": "1"}, "wheel notes\nremote cleaned\nrm -rf -- t\n"),
    ("laptop_cleanup", {}, "remote cleaned\nrm -rf -- t\n"),
]  # fmt: skip


@pytest.mark.parametrize(("name", "env", "said"), CASES)
def test_each_clean_up_does_what_its_state_says(name, env, said):
    """The hold's withdrawal (#1337) where a hold was asked for, and only there; the end of
    zab-build's processes on every exit, since admin_config and a finished release's checks run
    as zab-build after its marker (#1464); the wheel's notes where it was due; each removal,
    named, and a build's only where one ran."""
    script = STUBS + function(name) + f"{name}\n"
    done = subprocess.run(["/bin/bash", "-c", script], env={"PATH": "/usr/bin:/bin", **env},  # noqa: S603
                          capture_output=True, text=True, check=False)  # fmt: skip
    assert (done.returncode, done.stdout, done.stderr) == (0, said, "")


@pytest.mark.parametrize("cut", [0, 1])
@pytest.mark.parametrize(("name", "env", "said"), CASES)
def test_each_clean_up_does_what_its_state_says_with_the_race_forced(
    slowfork, name, env, said, cut
):
    """#1388, from #1378's review: the same, as the trap of a shell that a hangup ends just
    after it forked a command that exits `cut`, the race forced on every run. main's clean-ups
    before #1378, whose first command was a test, went wrong wherever that status turned the
    test: a hold not withdrawn (cut 0), `inflight --withdraw ""` (cut 1), the wheel's notes
    where none was due (cut 1), none where one was (cut 0)."""
    script = (STUBS + function(name) + f"trap {name} EXIT\n"
              f"sh -c 'kill -HUP \"$PPID\"; exit {cut}'\necho went on\n")  # fmt: skip
    argv = ["/usr/bin/env", "--default-signal=HUP", "/bin/bash", "-c", script]
    done = subprocess.run(argv, env={"PATH": "/usr/bin:/bin", **env, **slowfork},  # noqa: S603
                          capture_output=True, text=True, check=False, timeout=60)  # fmt: skip
    ended = done.returncode in (129, -signal.SIGHUP)  # bash ends by its signal, the trap run
    assert (ended, done.stdout, done.stderr) == (True, said, ""), done.returncode
