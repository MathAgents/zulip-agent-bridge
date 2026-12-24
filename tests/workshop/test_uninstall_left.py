"""What `zab service uninstall` leaves under a unit's name, and says (#1648; SPEC §13.3): its own
output, and the row that `push_config.py --uninstall` makes of it."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import admin_common as ac
import push_config as pc
import pytest

from zab.commands import service
from zab.config import BackendConfig, BridgeConfig, Config, RenderConfig

from .test_admin_push import ALICE

ROW = {"github": "alice", "repo": "x", "zulip_user_id": "101", "ip": ALICE}
BRIDGE, DAEMON = "zab.service", "codex-app-server.service"
OK = SimpleNamespace(returncode=0, stdout="")


@pytest.fixture
def directory(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(service.sys, "platform", "linux")
    monkeypatch.setattr(service, "control", Mock(return_value=OK))
    service.unit_directory().mkdir(parents=True)
    return service.unit_directory()


def row_of(exit_code: int, shown, tmp_path: Path) -> pc.VmResult:
    """The row, where the VM's `zab service uninstall` ended and printed so."""

    def runner(argv, **kwargs):
        if argv[-1] == pc.SERVICE_UNINSTALL_CMD:
            return ac.RunResult(exit_code, shown.out, shown.err)
        return ac.RunResult(0, "", "")

    return pc.rollout_vm(ROW, pc.Options(out_dir=tmp_path, uninstall=True), runner)


@pytest.mark.timeout(10)  # only an uninstall that opens the FIFO waits for it
@pytest.mark.parametrize(
    "kind", ["unmarked", "fifo", "directory", "socket", "link to /dev/null", "link to nothing"]
)
def test_the_uninstall_names_what_it_leaves_as_the_bridges_unit(directory, tmp_path, capfd, kind):
    """It said nothing and exited 0, so a bridge that ran on did so under the row's `ok`. The file
    is still left, and the rest uninstalled, with exit status 0: someone's own file must not fail
    every uninstall."""
    for name in (DAEMON, service.SENTINEL, service.JOBS_SLICE):
        (directory / name).write_text(service.MARKER)
    bridge = directory / BRIDGE
    if kind == "unmarked":
        bridge.write_text("# mine\n" + service.MARKER)
    elif kind == "directory":
        bridge.mkdir()
    elif kind.startswith("link"):
        bridge.symlink_to("/dev/null" if kind == "link to /dev/null" else tmp_path / "missing")
    else:
        os.mknod(bridge, 0o600 | (stat.S_IFIFO if kind == "fifo" else stat.S_IFSOCK))
    assert service.main(["uninstall"]) == 0
    shown = capfd.readouterr()
    line = (
        "zab.service left: not a unit file zab wrote; its unit, if running, may run on; "
        "to stop it: systemctl --user stop zab.service"
    )
    assert shown == (line + "\n", "")
    assert os.listdir(directory) == [BRIDGE]
    assert not any(BRIDGE in call.args for call in service.control.call_args_list)
    row = row_of(0, shown, tmp_path)
    assert row.ok and row.notes == [line + " (as agent)"]


def test_the_uninstall_names_only_the_names_zab_writes(directory, tmp_path, capfd):
    """Each name an install writes gives its line, with any number of Codex daemons (Codex round 1
    on #1722). Nothing under them gives none. Nor does another `codex-app-server*` file without
    the marker, which zab never wrote, whatever bytes its name holds: `print` couldn't encode one
    that isn't UTF-8. The row notes those of a rollout's config, whose one daemon has no number,
    and of the sentinel the step's own note alone (`SENTINEL_LEFT`)."""
    assert service.main(["uninstall"]) == 0
    assert capfd.readouterr() == ("", "")
    daemons = {f"c{n}": BackendConfig(kind="codex", codex_home=f"/h{n}") for n in range(2)}
    config = Config(tmp_path / "c.toml", BridgeConfig(), [], daemons, [], RenderConfig())
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(service, "binary", lambda name: "/usr/bin/" + name)
        names = sorted([DAEMON, "codex-app-server-1000.service", *service.units(config)])
    assert len(names) == 7
    others = ["codex-app-server-mine.service", "codex-app-server-01.service",
              os.fsdecode(b"codex-app-server-\xff.service")]  # fmt: skip
    for name in [*names, *others]:
        (directory / name).write_text("# mine\n")
    assert service.main(["uninstall"]) == 0
    shown = capfd.readouterr()
    assert shown == ("".join(service.left_note(name) + "\n" for name in names), "")
    assert len(os.listdir(directory)) == 10
    marked = SimpleNamespace(out=shown.out + pc.SENTINEL_LEFT_MARK + "\n", err="")
    assert row_of(0, marked, tmp_path).notes == [
        pc.SENTINEL_LEFT,
        *(f"{service.left_note(name)} (as agent)" for name in (BRIDGE, DAEMON, service.JOBS_SLICE)),
    ]


def test_what_is_left_is_said_whatever_becomes_of_the_uninstall(directory, tmp_path, capfd):
    """A stop that fails hides no line, in the row neither: the sentinel's too, since the step
    prints its mark only after an uninstall that succeeded (Codex round 2 on #1722). A refused
    uninstall changed nothing, and says that alone."""
    left = [service.left_note(name) for name in (BRIDGE, service.SENTINEL)]
    for name in (BRIDGE, service.SENTINEL):
        (directory / name).write_text("# mine\n")
    (directory / service.JOBS_SLICE).write_text(service.MARKER)
    service.control.side_effect = [subprocess.TimeoutExpired(["systemctl"], 45), OK]
    assert service.main(["uninstall"]) == 1
    shown = capfd.readouterr()
    assert sorted(shown.out.splitlines()) == sorted(left) and "stopping zab-jobs" in shown.err
    row = row_of(1, shown, tmp_path)
    assert not row.ok and row.notes == [f"{line} (as agent)" for line in left]
    (tmp_path / "decoy").write_text(service.MARKER)
    (directory / DAEMON).symlink_to(tmp_path / "decoy")
    assert service.main(["uninstall"]) == 1
    shown = capfd.readouterr()
    assert shown.out == "" and "uninstall refused" in shown.err


def test_the_row_takes_the_whole_line_alone(tmp_path):
    """It comes from the VM, whose agent can print anything, and any number of times (Codex round 1
    on #1722)."""
    line = service.left_note(BRIDGE)
    said = [
        service.left_note("mine.service"),
        line.replace("stop zab.service", "stop mine.service"),
        "x " + line,
        line + "; x",
    ]
    assert row_of(0, SimpleNamespace(out="\n".join(said), err=""), tmp_path).notes == []
    many = SimpleNamespace(out="\n".join([line, *said] * 1000), err="")
    assert row_of(0, many, tmp_path).notes == [line + " (as agent)"]
