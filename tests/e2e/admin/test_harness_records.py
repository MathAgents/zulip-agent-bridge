"""The harness's reset of the test workshops (`Server.reset_workshops`, #1430, #1559): its script
run here by bash on a copy of the server's directories, with `chattr`, `systemctl` and `install`
faked, since the real ones need root."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from e2e.admin.harness.server import RESET, Server
from e2e.harness.vm import RemoteError, Result

#: `chattr` marks a file append-only beside it (`<file>.+a`), and `mv` refuses a marked one, as
#: the kernel does; `install` drops the owner, which only root may set.
FAKES = {
    "systemctl": 'echo "$BOT_STATE"; [ "$BOT_STATE" = active ]',
    "chattr": """[ -e "$2" ] || { echo "chattr: No such file: $2" >&2; exit 1; }
case $1 in +a) : >"$2.+a" ;; -a) rm -f -- "$2.+a" ;; *) exit 2 ;; esac""",
    "mv": """[ ! -e "$2.+a" ] || { echo "mv: $2: Operation not permitted" >&2; exit 1; }
exec /usr/bin/mv "$@\"""",
    "install": """args=()
while [ $# -gt 0 ]; do case $1 in -o|-g) shift 2 ;; *) args+=("$1"); shift ;; esac; done
exec /usr/bin/install "${args[@]}\"""",
}
NAME = re.compile(r"e2e-records-\d{8}T\d{6}Z")


class Here:
    """A server's `/var/lib` in `root`, and `Server` with a runner that runs `RESET` on it."""

    def __init__(self, root: Path) -> None:
        self.lib, self.bin, self.state = root / "lib", root / "bin", "inactive"
        self.admin, self.starts = self.lib / "zab-admin", self.lib / "zab-starter" / "log"
        self.audit = self.admin / "audit.jsonl"
        self.append_only = self.admin / "audit.jsonl.+a"
        for directory in (self.admin / "ws" / "zab-admin-e2e", self.starts, self.bin):
            directory.mkdir(parents=True)
        for name, body in FAKES.items():
            (self.bin / name).write_text(f"#!/bin/bash\n{body}\n")
            (self.bin / name).chmod(0o755)
        rig = SimpleNamespace(ssh_key=Path("/k/key.pem"), known_hosts=Path("/k/kh"))
        self.server = Server("192.0.2.7", rig, runner=self.run, log=lambda line: None)

    def run(self, argv, timeout, input=None):
        sent = shlex.split(argv[-1])
        assert sent == ["sudo", "bash", "-c", RESET, "bash", "zab-admin-e2e", "zab-admin-e2e2"]
        script = RESET.replace("/var/lib/", f"{self.lib}/")
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "BOT_STATE": self.state}
        done = subprocess.run(["bash", "-c", script, *sent[4:]], env=env, capture_output=True,  # noqa: S603, S607
                              text=True, timeout=30, check=False)  # fmt: skip
        return Result(done.returncode, done.stdout, done.stderr)

    def log(self, text: str) -> None:
        self.audit.write_text(text)
        self.append_only.touch()

    def copies(self) -> list[str]:
        return sorted(p.name for p in self.admin.glob("e2e-records-*"))


@pytest.fixture
def here(tmp_path) -> Here:
    return Here(tmp_path)


def test_the_records_are_set_aside_and_a_new_log_begins(here):
    here.log("old audit\n")
    (here.starts / "starts.jsonl").write_text("starts\n")
    (here.starts / "starts.jsonl.1").write_text("older starts\n")
    (here.admin / "ws" / "zab-admin-e2e" / "roster.csv").write_text("slug\n")
    name = here.server.reset_workshops()
    assert NAME.fullmatch(name) and here.copies() == [name]
    kept = {p.name: p.read_text() for p in (here.admin / name).iterdir()}
    assert kept == {"audit.jsonl": "old audit\n", "starts.jsonl": "starts\n",
                    "starts.jsonl.1": "older starts\n"}  # fmt: skip
    assert here.audit.read_text() == "" and here.audit.stat().st_mode & 0o777 == 0o600
    assert here.append_only.exists()  # as tmpfiles.conf makes it
    assert list(here.starts.iterdir()) == []  # the starter makes its own
    for ws in ("zab-admin-e2e", "zab-admin-e2e2"):
        assert [p.name for p in (here.admin / "ws" / ws).iterdir()] == ["out"]


def test_a_missing_log_is_no_error(here):
    name = here.server.reset_workshops()
    assert list((here.admin / name).iterdir()) == []
    assert here.audit.read_text() == "" and here.append_only.exists()


def test_the_newest_ten_copies_stay(here):
    old = [f"e2e-records-20250101T0000{n:02d}Z" for n in range(12)]
    for name in old:
        (here.admin / name).mkdir()
        (here.admin / name / "audit.jsonl").write_text(name)
    here.log("the last session's\n")
    name = here.server.reset_workshops()
    assert here.copies() == [*old[-9:], name]
    assert (here.admin / name / "audit.jsonl").read_text() == "the last session's\n"


@pytest.mark.parametrize("fails", ["chattr", "mv", "install"])
def test_a_failed_step_raises(here, fails):
    here.log("old audit\n")
    (here.bin / fails).write_text(f"#!/bin/bash\necho '{fails}: refused' >&2\nexit 1\n")
    with pytest.raises(RemoteError, match=f"{fails}: refused"):
        here.server.reset_workshops()


@pytest.mark.parametrize("state", ["active", "deactivating", ""])
def test_nothing_is_moved_under_a_running_bot(here, state):
    here.log("old audit\n")
    here.state = state
    with pytest.raises(RemoteError, match="refused: the bot is"):
        here.server.reset_workshops()
    assert here.audit.read_text() == "old audit\n" and here.copies() == []
