"""The agent CLIs at the release's pins (SPEC §8.3): `workshop/admin/agent_clis.py` on a fake VM's
home, its step in `push_config.py`, and the pins in one place (`src/zab/pins.py`)."""

from __future__ import annotations

import dataclasses
import fcntl
import hashlib
import io
import json
import math
import os
import pathlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile

import agent_clis as clis
import build_ami as ba
import push_config as pc
import pytest

from admin.botkit import record_wheel
from zab import pins as zab_pins
from zab.admin import kept
from zab.admin.bot import Paths
from zab.backends import claude as claude_backend
from zab.backends import codex as codex_backend

from .test_admin_push import (
    ALICE,
    ALICE_ROW,
    DAMAGE,
    KH,
    STAGING,
    FakeRunner,
    StatusRunner,
    _release_is_this_checkout,
    damage,
    on_server,
    out_dir,
    roster,
    wheel_of,
    zab_status,
)

__all__ = ["_release_is_this_checkout", "out_dir", "roster"]  # the fixtures, used by name

ROOT = pathlib.Path(__file__).resolve().parents[2]
REAL_RELEASE_PINS = pc.release_pins  # before the autouse fixture stubs it
REAL_DEPLOYS, REAL_KEPT_DEPLOYS = pc.DEPLOYS, kept.DEPLOYS  # before the autouse fixtures
REAL_RELEASE_MODELS = pc.release_models  # ditto
REAL_FETCH = clis.fetch  # before Vm replaces it
OLD_CODEX, NEW_CODEX, OLD_CLAUDE, NEW_CLAUDE = "0.157.1", "0.169.1", "2.1.283", "2.1.311"


def program(text: str) -> bytes:
    return f"#!/bin/sh\necho '{text}'\n".encode()


def package(
    version: str, *, executor: bool = True, executable: bool = True, codex: bytes | None = None
) -> bytes:
    """A Codex release package as 0.169.1's is laid out (its `codex-package.json` lists the
    executor, `execServer`), whose programs print their version; its `bin/codex` is `codex`."""
    meta = {"layoutVersion": 1, "version": version, "entrypoint": "bin/codex"}
    members = {
        "bin/codex": (codex or program(f"codex-cli {version}"), 0o755),
        "bin/codex-code-mode-host": (program("host"), 0o755),
        "codex-path/rg": (program("rg"), 0o755),
        "codex-resources/bwrap": (program("bwrap"), 0o755),
    }
    if executor:
        meta["execServer"] = "bin/codex-exec-server"
        members["bin/codex-exec-server"] = (program("exec"), 0o755 if executable else 0o644)
    members["codex-package.json"] = (json.dumps(meta).encode(), 0o644)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, (data, mode) in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Vm:
    """agent's home as an image built with the old pins leaves it (build.sh §5, §6): the Codex
    package in ~/.local/lib/codex-<version>, the native installer's ~/.local/share/claude/versions/
    <version>, absolute links in ~/.local/bin; and the release files the step downloads."""

    def __init__(self, tmp: pathlib.Path, monkeypatch):
        self.layout = clis.Layout(str(tmp / "home"))
        self.lib, self.bin = pathlib.Path(self.layout.lib), pathlib.Path(self.layout.bin)
        self.versions = pathlib.Path(self.layout.versions)
        self.proc = tmp / "proc"
        self.proc.mkdir()
        self.codex_package, self.claude_binary = package(NEW_CODEX), program(f"{NEW_CLAUDE} (x)")
        self.pins = clis.Pins(
            *(NEW_CODEX, sha(self.codex_package), NEW_CLAUDE, sha(self.claude_binary)),
            sha(program(f"codex-cli {NEW_CODEX}")),
        )
        self.fetched: list[str] = []
        monkeypatch.setattr(clis, "fetch", self.fetch)

    def fetch(self, url: str, dest: str) -> None:
        self.fetched.append(url)
        if url == clis.CODEX_URL.format(version=NEW_CODEX):
            pathlib.Path(dest).write_bytes(self.codex_package)
        elif url == clis.CLAUDE_URL.format(version=NEW_CLAUDE):
            pathlib.Path(dest).write_bytes(self.claude_binary)
        else:
            raise clis.Failed(f"download {url}: 404")

    def codex(self, version: str, *, linked: bool = True, data: bytes | None = None) -> Vm:
        bin_ = self.lib / f"codex-{version}" / "bin"
        bin_.mkdir(parents=True)
        codex = data or program(f"codex-cli {version}")
        for name, binary in (("codex", codex), ("codex-code-mode-host", program("host"))):
            (bin_ / name).write_bytes(binary)
            (bin_ / name).chmod(0o755)
        if linked:
            self.bin.mkdir(parents=True, exist_ok=True)
            (self.bin / "codex").unlink(missing_ok=True)
            (self.bin / "codex").symlink_to(bin_ / "codex")
        return self

    def claude(self, version: str, *, linked: bool = True, data: bytes | None = None) -> Vm:
        """Claude Code `version` installed, linked: the pin's bytes at the pin (#1413), else
        `data` or a program that says its version."""
        self.versions.mkdir(parents=True, exist_ok=True)
        if data is None:
            pinned = version == self.pins.claude
            data = self.claude_binary if pinned else program(f"{version} (Claude Code)")
        (self.versions / version).write_bytes(data)
        (self.versions / version).chmod(0o755)
        if linked:
            self.bin.mkdir(parents=True, exist_ok=True)
            (self.bin / "claude").unlink(missing_ok=True)
            (self.bin / "claude").symlink_to(self.versions / version)
        return self

    def daemon(self, pid: int, exe: str, *, unit: bool = True) -> None:
        """A Codex app-server of this user's in the fake /proc, run from `exe`: zab's daemon, as
        its unit starts it (`service.py`), or another client's, such as an editor's."""
        (self.proc / str(pid)).mkdir()
        argv = [str(self.bin / "codex").encode(), b"app-server"]
        argv += [b"--listen", b"unix:///home/agent/.codex/app.sock"] if unit else []
        (self.proc / str(pid) / "cmdline").write_bytes(b"\0".join([*argv, b""]))
        (self.proc / str(pid) / "exe").symlink_to(exe)  # canonical, as the kernel gives it

    def install(self) -> list[str]:
        return clis.install(self.pins, self.layout, str(self.proc))

    def state(self) -> dict[str, object]:
        """Every path under the home, with a link's target: what a step may have changed. Not
        the step's lock in agent's state directory, bookkeeping alone (#1072)."""
        out: dict[str, object] = {}
        state = pathlib.Path(self.layout.home, ".local", "state")
        for path in sorted(pathlib.Path(self.layout.home).rglob("*")):
            if path == state or state in path.parents:
                continue
            out[str(path)] = os.readlink(path) if path.is_symlink() else path.is_dir()
        return out


@pytest.fixture
def vm(tmp_path, monkeypatch) -> Vm:
    return Vm(tmp_path, monkeypatch)


# --------------------------------------------------------------------- on the VM (agent_clis.py)


def test_a_vm_behind_gets_both_clis_and_keeps_the_previous_versions(vm):
    vm.codex("0.150.0", linked=False).codex(OLD_CODEX).claude("2.1.200", linked=False)
    vm.claude(OLD_CLAUDE)
    assert vm.install() == [
        f"agent CLIs: codex {OLD_CODEX} → {NEW_CODEX}, claude {OLD_CLAUDE} → {NEW_CLAUDE}"
    ]
    new = vm.lib / f"codex-{NEW_CODEX}"
    assert os.readlink(vm.bin / "codex") == str(new / "bin" / "codex")  # absolute, as build.sh's
    assert os.readlink(vm.bin / "claude") == str(vm.versions / NEW_CLAUDE)  # as the installer's
    assert clis.version_of(str(vm.bin / "codex")) == NEW_CODEX
    assert clis.version_of(str(vm.bin / "claude")) == NEW_CLAUDE
    # build.sh's members, and the executor its codex-package.json lists, executable
    for member in ("bin/codex-code-mode-host", "bin/codex-exec-server", "codex-path/rg"):
        assert os.access(new / member, os.X_OK), member
    assert (new / "codex-package.json").is_file() and (new / "codex-resources" / "bwrap").is_file()
    # the hash it was checked against, as build.sh records it (build_ami.py --smoke reads it)
    assert (new / "codex-package.sha256").read_text() == vm.pins.codex_sha256 + "\n"
    # the version linked before stays, for a rollback and a daemon still running it; older go
    assert sorted(p.name for p in vm.lib.iterdir()) == [f"codex-{OLD_CODEX}", f"codex-{NEW_CODEX}"]
    assert sorted(p.name for p in vm.versions.iterdir()) == [OLD_CLAUDE, NEW_CLAUDE]
    assert not list(vm.bin.glob(".*"))  # no temporary link left
    # the second run finds both at the pins and downloads nothing
    assert vm.install() == [clis.CURRENT] and len(vm.fetched) == 2


def test_current_at_the_pins_changes_nothing(vm):
    vm.codex(NEW_CODEX).claude(NEW_CLAUDE)
    before = vm.state()
    assert vm.install() == ["agent CLIs: current"]
    assert vm.state() == before and not vm.fetched


def test_one_behind_is_the_only_one_replaced(vm):
    vm.codex(NEW_CODEX).claude(OLD_CLAUDE)
    assert vm.install() == [f"agent CLIs: codex current, claude {OLD_CLAUDE} → {NEW_CLAUDE}"]
    assert vm.fetched == [clis.CLAUDE_URL.format(version=NEW_CLAUDE)]


def test_claude_is_current_by_its_link_and_hash_and_never_run(vm, tmp_path):
    """#1413 (1b): Claude Code is at the pin when ~/.local/bin/claude resolves to versions/<pin>,
    an executable regular file with the pin's SHA-256, as build.sh's CLAUDE_PINNED has it; its
    `--version`, which would run whatever the link names, isn't asked. Every binary on the VM
    here leaves a mark when run, the staged one aside, which runs only once checked."""
    mark = tmp_path / "ran"

    def marking(name: str) -> bytes:
        return f"#!/bin/sh\necho {name} >> '{mark}'\necho '{NEW_CLAUDE} (Claude Code)'\n".encode()

    vm.claude_binary = marking("pinned")
    vm.pins = dataclasses.replace(vm.pins, claude_sha256=sha(vm.claude_binary))
    vm.codex(NEW_CODEX).claude(NEW_CLAUDE)
    assert vm.install() == [clis.CURRENT] and not vm.fetched and not mark.exists()
    # the pin's path, the same version said, other bytes: replaced, not run; the staged pin runs
    vm.claude(NEW_CLAUDE, data=marking("other"))
    said = f"agent CLIs: codex current, claude {NEW_CLAUDE} (not the pin's file) → {NEW_CLAUDE}"
    assert vm.install() == [said] and mark.read_text() == "pinned\n"
    assert (vm.versions / NEW_CLAUDE).read_bytes() == vm.claude_binary
    mark.unlink()
    (vm.versions / NEW_CLAUDE).chmod(0o644)  # the pin's bytes, not executable: replaced
    assert (
        vm.install() == [said] and stat.S_IMODE((vm.versions / NEW_CLAUDE).stat().st_mode) == 0o755
    )
    # the pin's bytes elsewhere, the link to them: not the installer's layout
    shutil.copy2(vm.versions / NEW_CLAUDE, tmp_path / "elsewhere")
    (vm.bin / "claude").unlink()
    (vm.bin / "claude").symlink_to(tmp_path / "elsewhere")
    assert vm.install() == [f"agent CLIs: codex current, claude ? → {NEW_CLAUDE}"]
    assert os.readlink(vm.bin / "claude") == str(vm.versions / NEW_CLAUDE)
    # versions/<pin> itself a link to the pin's bytes elsewhere: as on the image, not current,
    # and replaced by the file (Codex round 1 on #1432)
    (vm.versions / NEW_CLAUDE).unlink()
    (vm.versions / NEW_CLAUDE).symlink_to(tmp_path / "elsewhere")
    assert vm.install() == [said] and not (vm.versions / NEW_CLAUDE).is_symlink()
    # a launcher whose target ends in `/`, which no program runs through: relinked (Codex
    # round 3 on #1432), though `realpath` names the pin's file
    (vm.bin / "claude").unlink()
    (vm.bin / "claude").symlink_to(f"{vm.versions / NEW_CLAUDE}/")
    assert vm.install() == [said]
    assert os.readlink(vm.bin / "claude") == str(vm.versions / NEW_CLAUDE)
    # a link that dangles, or none
    (vm.bin / "claude").unlink()
    (vm.bin / "claude").symlink_to(tmp_path / "gone")
    assert vm.install() == [f"agent CLIs: codex current, claude ? → {NEW_CLAUDE}"]
    (vm.bin / "claude").unlink()
    assert vm.install() == [f"agent CLIs: codex current, claude none → {NEW_CLAUDE}"]
    assert vm.install() == [clis.CURRENT]
    # what ran was the staged pin, once checked, once per download of the six above
    assert mark.read_text() == "pinned\n" * 6 and len(vm.fetched) == 7


def test_codex_is_current_by_its_programs_hash_and_never_run(vm, tmp_path):
    """#1413, item 6: Codex is at the pin when ~/.local/bin/codex runs the pinned package's
    `bin/codex`, by its SHA-256. Its `--version`, which would run whatever the link names, isn't
    asked, unless the release pins no such hash, as those before v0.2.27, which a rollback
    installs. Every Codex on the VM here leaves a mark when run, and says the pin's version; the
    staged one runs only once checked."""
    mark, final = tmp_path / "ran", vm.lib / f"codex-{NEW_CODEX}" / "bin" / "codex"

    def marking(name: str) -> bytes:
        return f"#!/bin/sh\necho {name} >> '{mark}'\necho 'codex-cli {NEW_CODEX}'\n".encode()

    def link_to(target: pathlib.Path | None) -> None:
        (vm.bin / "codex").unlink()
        if target:
            (vm.bin / "codex").symlink_to(target)

    pinned = marking("pinned")
    vm.codex_package = package(NEW_CODEX, codex=pinned)
    vm.pins = dataclasses.replace(
        vm.pins, codex_sha256=sha(vm.codex_package), codex_bin_sha256=sha(pinned)
    )
    vm.codex(NEW_CODEX, data=pinned).claude(NEW_CLAUDE)
    assert vm.install() == [clis.CURRENT] and not vm.fetched and not mark.exists()
    # the pin's path, the pin's version said, other bytes: replaced, not run; the staged pin runs
    said = f"agent CLIs: codex {NEW_CODEX} (not the pin's file) → {NEW_CODEX}, claude current"
    final.write_bytes(marking("other"))
    older = dataclasses.replace(vm.pins, codex_bin_sha256=None)
    assert clis.install(older, vm.layout, str(vm.proc)) == [clis.CURRENT]  # as before: it was run
    assert mark.read_text() == "other\n" and not vm.fetched
    mark.unlink()
    assert vm.install() == [said] and mark.read_text() == "pinned\n"
    assert final.read_bytes() == pinned
    final.chmod(0o644)  # the pin's bytes, not executable
    assert vm.install() == [said] and os.access(final, os.X_OK)  # its mode: by the umask, in tar
    # the pin's program elsewhere, linked: current, as by its version; another program there isn't
    elsewhere = tmp_path / "elsewhere"
    shutil.copy2(final, elsewhere)
    link_to(elsewhere)
    assert vm.install() == [clis.CURRENT] and len(vm.fetched) == 2
    elsewhere.write_bytes(marking("other"))
    unknown = f"agent CLIs: codex ? → {NEW_CODEX}, claude current"
    assert vm.install() == [unknown] and os.readlink(vm.bin / "codex") == str(final)
    link_to(tmp_path / "gone")
    assert vm.install() == [unknown]
    link_to(None)
    assert vm.install() == [unknown.replace("?", "none")]
    assert vm.install() == [clis.CURRENT]
    # what ran was the staged pin, once checked, once per download of the five
    assert mark.read_text() == "pinned\n" * 5 and len(vm.fetched) == 5


def test_a_program_pin_that_is_not_the_packages_changes_nothing(vm):
    """#1413: a pin's move that takes the package's hash and not its program's would have every
    rollout replace Codex again. The staged program is held to it before it runs or replaces."""
    vm.codex(OLD_CODEX).claude(NEW_CLAUDE)
    vm.pins = dataclasses.replace(vm.pins, codex_bin_sha256="0" * 64)
    before = vm.state()
    why = rf"^codex {NEW_CODEX}: its bin/codex: SHA-256 .*, not the pin's 0{{64}}; nothing changed$"
    with pytest.raises(clis.Failed, match=why):
        vm.install()
    assert vm.state() == before


def test_claude_s_versions_through_a_link_fails_and_changes_nothing(vm, tmp_path):
    """Codex round 2 on #1432: with ~/.local/share/claude a link, Claude Code is never current
    (its path isn't the image's), and placing it would write and prune in the link's target on
    every rollout. The step fails before any download or change, Codex untouched too. So does
    `versions` a link to itself, which a non-strict `realpath` passed, and a `share` that isn't
    a directory, where the switch would fail after Codex's (Codex round 3)."""
    outside = tmp_path / "outside"
    (outside / "versions").mkdir(parents=True)
    vm.versions.parent.parent.mkdir(parents=True)
    vm.versions.parent.symlink_to(outside)  # ~/.local/share/claude
    vm.codex(OLD_CODEX).claude(OLD_CLAUDE, linked=False).claude(NEW_CLAUDE)
    nothing = r"; nothing changed$"

    def fails(why: str) -> None:
        before = vm.state()
        with pytest.raises(clis.Failed, match=why + nothing):
            vm.install()
        assert vm.state() == before and not vm.fetched
        assert clis.version_of(str(vm.bin / "codex")) == OLD_CODEX

    fails(r"/\.local/share/claude is a link, on the way to Claude Code's versions")
    assert sorted(p.name for p in (outside / "versions").iterdir()) == [OLD_CLAUDE, NEW_CLAUDE]
    vm.versions.parent.unlink()
    vm.versions.parent.mkdir()
    vm.versions.symlink_to("versions")  # a loop
    fails(r"/claude/versions is a link, on the way to Claude Code's versions")
    shutil.rmtree(vm.versions.parent.parent)
    vm.versions.parent.parent.write_text("")  # ~/.local/share, a file
    fails(r"/\.local/share is not a directory, on the way to Claude Code's versions")


def test_a_linked_local_fails_before_the_staging_s_cleanup(vm, tmp_path):
    """Codex round 4 on #1432: the check of versions/ comes before anything is touched, so a
    stale staging directory under a linked ~/.local stays when the step fails."""
    outside = tmp_path / "outside-local"
    stale = outside / "lib" / f"{clis.STAGING}old"
    stale.mkdir(parents=True)
    os.utime(stale, (0, 0))  # older than STALE_S
    pathlib.Path(vm.layout.home).mkdir()
    (pathlib.Path(vm.layout.home) / ".local").symlink_to(outside)
    vm.codex(NEW_CODEX).claude(NEW_CLAUDE)
    with pytest.raises(clis.Failed, match=r"/\.local is a link, .*; nothing changed$"):
        vm.install()
    assert stale.is_dir() and not vm.fetched


def test_the_pin_s_hash_ends_within_the_step_s_bound(vm, monkeypatch):
    """Codex round 4 on #1432: hashing the file at the pin's path, under the lock, checks the
    step's bound before each block, as `--version` had its own: past it, a failure that changes
    nothing, so that no huge or sparse file there holds the lock past push_config's wait. Codex's
    is hashed first, Claude Code's where the release pins none of Codex's (#1413)."""
    vm.codex(NEW_CODEX).claude(NEW_CLAUDE)
    before = vm.state()
    monkeypatch.setattr(clis, "_deadline", clis._now() - 1)  # past it, as `install` would set
    older = dataclasses.replace(vm.pins, codex_bin_sha256=None)
    for name, pins in (("codex", vm.pins), ("claude", older)):
        past = rf"^hash .*/\.local/bin/{name}: past the step's .*; nothing changed$"
        with pytest.raises(clis.Failed, match=past):
            clis._install(pins, vm.layout, str(vm.proc))
    assert vm.state() == before and not vm.fetched


@pytest.mark.parametrize("which", ["codex", "claude"])
def test_a_checksum_mismatch_changes_nothing(vm, which):
    """Either download wrong: neither CLI is touched, and nothing is left of the staging."""
    vm.codex(OLD_CODEX).claude(OLD_CLAUDE)
    if which == "codex":
        vm.codex_package = package(NEW_CODEX, executor=False)
    else:
        vm.claude_binary = program("tampered")
    before = vm.state()
    with pytest.raises(
        clis.Failed, match=r"SHA-256 [0-9a-f]{64}, not the pin's .*; nothing changed"
    ):
        vm.install()
    assert vm.state() == before
    assert clis.version_of(str(vm.bin / "codex")) == OLD_CODEX


def test_a_failed_download_or_a_listed_program_missing_changes_nothing(vm, monkeypatch):
    vm.codex(OLD_CODEX).claude(OLD_CLAUDE)
    before = vm.state()
    vm.pins = clis.Pins("0.170.0", vm.pins.codex_sha256, NEW_CLAUDE, vm.pins.claude_sha256)
    with pytest.raises(clis.Failed, match=r"download .*rust-v0\.170\.0.*: 404; nothing changed"):
        vm.install()
    assert vm.state() == before
    # the executor that codex-package.json lists isn't executable: refused before any change
    vm.codex_package = package(NEW_CODEX, executable=False)
    vm.pins = clis.Pins(NEW_CODEX, sha(vm.codex_package), NEW_CLAUDE, vm.pins.claude_sha256)
    with pytest.raises(clis.Failed, match="bin/codex-exec-server isn't an executable file"):
        vm.install()
    assert vm.state() == before


def test_the_links_are_swapped_by_one_rename(vm, monkeypatch):
    """`ln -sfn` on a temporary name, then `mv -T`: the link is never missing, and a link is
    what is replaced, never what it points to."""
    vm.codex(OLD_CODEX).claude(OLD_CLAUDE)
    renames = []
    real = os.replace

    def replace(src, dst):
        if os.path.basename(dst) in ("codex", "claude"):
            renames.append((os.path.basename(src), os.readlink(src), os.path.islink(dst)))
        return real(src, dst)

    monkeypatch.setattr(clis.os, "replace", replace)
    vm.install()
    pid = os.getpid()
    assert renames == [
        (f".codex.zab-{pid}", str(vm.lib / f"codex-{NEW_CODEX}" / "bin" / "codex"), True),
        (f".claude.zab-{pid}", str(vm.versions / NEW_CLAUDE), True),
    ]
    assert (vm.lib / f"codex-{OLD_CODEX}" / "bin" / "codex").is_file()  # not written through


def test_a_daemon_on_another_binary_is_reported(vm):
    vm.codex(OLD_CODEX).claude(NEW_CLAUDE)
    vm.daemon(4242, os.path.realpath(vm.lib / f"codex-{OLD_CODEX}" / "bin" / "codex"))
    vm.daemon(4343, "/usr/local/bin/codex (deleted)")
    vm.daemon(4444, "/opt/editor/codex", unit=False)  # an editor's app-server isn't zab's
    lines = vm.install()
    assert lines[1:] == [f"{clis.DAEMON_MARK}{OLD_CODEX}", f"{clis.DAEMON_MARK}another binary"]
    # one on the installed binary is not; nor is another program
    shutil.rmtree(vm.proc)
    vm.proc.mkdir()
    vm.daemon(4242, os.path.realpath(vm.lib / f"codex-{NEW_CODEX}" / "bin" / "codex"))
    (vm.proc / "77").mkdir()
    (vm.proc / "77" / "cmdline").write_bytes(b"/usr/bin/python3\0app-server\0")
    (vm.proc / "77" / "exe").symlink_to("/usr/bin/python3")
    assert vm.install() == [clis.CURRENT]


def test_an_editors_app_server_is_not_the_daemon(vm):
    """Review round 2, R2: Codex replaced, and only another client's app-server runs on the
    old package: no mark, so the row says nothing of a daemon and --restart-codex runs."""
    vm.codex(OLD_CODEX).claude(NEW_CLAUDE)
    vm.daemon(4444, os.path.realpath(vm.lib / f"codex-{OLD_CODEX}" / "bin" / "codex"), unit=False)
    assert vm.install() == [f"agent CLIs: codex {OLD_CODEX} → {NEW_CODEX}, claude current"]


def test_a_failure_after_the_codex_switch_says_so(vm, monkeypatch):
    """Review round 2, R1: Claude's placement failing after Codex's switch says that Codex was
    installed, never that nothing changed; and the bound is reset when `install` returns (R3)."""
    vm.codex(OLD_CODEX).claude(OLD_CLAUDE)

    def full(*args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(clis, "place_claude", full)
    with pytest.raises(
        clis.Failed, match=r"^claude: .*No space left.*; codex 0\.169\.1 installed$"
    ):
        vm.install()
    assert clis.version_of(str(vm.bin / "codex")) == NEW_CODEX
    assert clis.version_of(str(vm.bin / "claude")) == OLD_CLAUDE
    assert clis._deadline == math.inf


def test_a_rollout_moves_both_clis_with_updates_disabled(vm, tmp_path):
    """#1413: from the January image, `DISABLE_UPDATES=1` makes `claude update` and `claude
    install` refuse (2.1.311's exit 0 and change nothing). A rollout's step still brings both
    CLIs to newer pins: the script as push_config runs it, a process of its own, with the
    setting in its environment as Claude Code's own processes have it, on fake CLIs that refuse
    so and record each argument list. It links the new versions, by the download and the file's
    place alone: of Claude Code it runs the staged pin's `--version` alone, and of the VM's own
    Codex nothing."""
    ran, served, stubs = tmp_path / "ran", tmp_path / "served", tmp_path / "stubs"

    def cli(says: str) -> bytes:
        text = f'#!/bin/sh\necho "$(basename "$0") $*" >> \'{ran}\'\n'
        text += 'case $1 in update | install) [ -z "$DISABLE_UPDATES" ] || { '
        text += "echo 'Updates are disabled by your administrator.'; exit 0; } ;; esac\n"
        return f"{text}echo '{says}'\n".encode()

    vm.codex(OLD_CODEX, data=cli(f"codex-cli {OLD_CODEX}"))
    vm.claude(OLD_CLAUDE, data=cli(f"{OLD_CLAUDE} (Claude Code)"))
    vm.claude_binary = cli(f"{NEW_CLAUDE} (Claude Code)")
    vm.pins = dataclasses.replace(vm.pins, claude_sha256=sha(vm.claude_binary))
    served.mkdir()
    stubs.mkdir()
    (served / "codex-package-x86_64-unknown-linux-musl.tar.gz").write_bytes(vm.codex_package)
    (served / "claude").write_bytes(vm.claude_binary)
    curl = stubs / "curl"  # `… -o DEST URL`, as `fetch` has it
    curl.write_text(f'#!/bin/bash\nurl=${{@: -1}}\ncp \'{served}\'/"${{url##*/}}" "${{@: -2:1}}"\n')
    curl.chmod(0o755)
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": vm.layout.home}
    env |= {"DISABLE_UPDATES": "1", "DISABLE_AUTOUPDATER": "1"}
    chain = shlex.split(pc.agent_clis_cmd("/staging", vm.pins))[-1]  # `bash -lc 'cd / && …'`
    argv = shlex.split(chain.split(" && ", 1)[1])
    at = argv.index(f"/staging/{pc.AGENT_CLIS_SCRIPT.name}")
    argv = [sys.executable, str(pc.AGENT_CLIS_SCRIPT), *argv[at + 1 :], "--home", vm.layout.home]
    update = [str(vm.bin / "claude"), "update"]
    refused = subprocess.run(update, env=env, capture_output=True, check=True)  # noqa: S603
    assert b"disabled by your administrator" in refused.stdout
    ran.unlink()
    done = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)  # noqa: S603
    assert done.returncode == 0, done.stderr
    said = f"agent CLIs: codex {OLD_CODEX} → {NEW_CODEX}, claude {OLD_CLAUDE} → {NEW_CLAUDE}"
    assert done.stdout.splitlines()[0] == said
    assert os.readlink(vm.bin / "claude") == str(vm.versions / NEW_CLAUDE)
    assert os.readlink(vm.bin / "codex") == str(vm.lib / f"codex-{NEW_CODEX}" / "bin" / "codex")
    assert ran.read_text().splitlines() == [f"{NEW_CLAUDE} --version"]  # nothing else


def test_a_current_vm_reports_no_daemon(vm):
    """Review B1: Codex not replaced, so its unit is as it was and nothing restarts: no mark,
    whatever app-servers run, zab's on an older package or an editor's."""
    vm.codex(NEW_CODEX).claude(OLD_CLAUDE)
    vm.daemon(4242, os.path.realpath(vm.lib / f"codex-{NEW_CODEX}" / "bin" / "codex"))
    vm.daemon(4343, "/opt/editor/codex", unit=False)
    vm.daemon(4444, "/usr/local/bin/codex")
    assert vm.install() == [f"agent CLIs: codex current, claude {OLD_CLAUDE} → {NEW_CLAUDE}"]
    assert vm.install() == [clis.CURRENT]


def test_nothing_is_switched_past_the_bound(vm, monkeypatch):
    """Review N3: past `--deadline-s` the step switches nothing, so a run that push_config
    stopped waiting for (it waits longer) never switches the links later; and each download
    is cut off when it stalls, within the bound."""
    vm.codex(OLD_CODEX).claude(OLD_CLAUDE)
    before, clock = vm.state(), [1000.0]
    monkeypatch.setattr(clis, "_now", lambda: clock[0])
    fetch = vm.fetch

    def slow(url: str, dest: str) -> None:
        fetch(url, dest)
        if "claude" in url:
            clock[0] += clis.DEADLINE_S  # the last download ends at the bound

    monkeypatch.setattr(clis, "fetch", slow)
    # the staged file's hash, bounded since Codex round 4 on #1432, sees it first
    past = r"^hash .*/2\.1\.311: past the step's 720 s; nothing changed$"
    with pytest.raises(clis.Failed, match=past):
        vm.install()
    assert vm.state() == before
    calls = []
    monkeypatch.setattr(clis, "_run", lambda argv, what, timeout: calls.append((argv, timeout)))
    monkeypatch.setattr(clis, "_deadline", clock[0] + 300)
    REAL_FETCH("https://example.org/x", "/tmp/x")  # noqa: S108 - not written: _run is a stub
    argv, timeout = calls[0]
    for flag, value in (("--speed-limit", "102400"), ("--speed-time", "60"),
                        ("--max-time", "300"), ("--retry-max-time", "300"),
                        ("--connect-timeout", "30")):  # fmt: skip
        assert argv[argv.index(flag) + 1] == value, flag
    assert timeout == 300
    assert pc.AGENT_CLIS_DEADLINE_S == clis.DEADLINE_S < pc.AGENT_CLIS_TIMEOUT_S < 1800


def test_a_second_run_waits_for_the_first_then_changes_nothing(vm, monkeypatch):
    """#1072: every run takes the step's lock; one that can't take it within its wait
    changes nothing and says so."""
    vm.codex(OLD_CODEX).claude(OLD_CLAUDE)
    before = vm.state()
    monkeypatch.setattr(clis, "LOCK_WAIT_S", 0.2)
    monkeypatch.setattr(clis, "LOCK_POLL_S", 0.05)
    os.makedirs(os.path.dirname(vm.layout.lock), exist_ok=True)
    with open(vm.layout.lock, "w") as held:  # another run's, as flock sees it
        fcntl.flock(held, fcntl.LOCK_EX)
        held_by = r"another agent_clis\.py run holds .*agent-clis\.lock, waited 0 s; "
        with pytest.raises(clis.Failed, match=held_by + "nothing changed$"):
            vm.install()
        assert vm.state() == before and not vm.fetched
    os.unlink(vm.layout.lock)  # the script makes its own, 0600
    assert vm.install()[0].startswith("agent CLIs: codex ")  # released: it goes on
    assert stat.S_IMODE(os.stat(vm.layout.lock).st_mode) == 0o600


def test_a_run_started_while_another_downloads_switches_nothing(vm, monkeypatch):
    """#1071's review, B5: a second rollout's run starting while the first downloads used to
    switch the links under it, and the first, reading the new pin as its previous version,
    pruned the old ones, the runbook's rollback copies. Now the second waits for the lock,
    changes nothing, and the first keeps the versions it found linked."""
    vm.codex(OLD_CODEX).claude(OLD_CLAUDE)
    monkeypatch.setattr(clis, "LOCK_WAIT_S", 0.0)
    fetch, second = vm.fetch, []

    def downloading(url: str, dest: str) -> None:
        fetch(url, dest)
        if not second:  # the second rollout's run, meanwhile, on the same VM
            with pytest.raises(clis.Failed, match="nothing changed") as caught:
                clis.install(vm.pins, vm.layout, str(vm.proc))
            second.append(caught.value)

    monkeypatch.setattr(clis, "fetch", downloading)
    assert vm.install()[0].startswith(f"agent CLIs: codex {OLD_CODEX} → {NEW_CODEX}")
    assert second and len(vm.fetched) == 2  # the second downloaded nothing
    assert sorted(p.name for p in vm.lib.iterdir()) == [f"codex-{OLD_CODEX}", f"codex-{NEW_CODEX}"]
    assert sorted(p.name for p in vm.versions.iterdir()) == [OLD_CLAUDE, NEW_CLAUDE]


def test_a_rollback_while_a_cut_off_run_downloads_never_says_current(vm, monkeypatch):
    """#1220's review (Codex 1): a rollout cut off by its deadline still downloads when a
    rollback's run starts, with the VM's own pins. It used to say `current` without the lock,
    and the first run then switched the VM: it now waits for the lock, and fails, changing
    nothing."""
    vm.codex(OLD_CODEX).claude(OLD_CLAUDE)
    monkeypatch.setattr(clis, "LOCK_WAIT_S", 0.0)
    back = clis.Pins(OLD_CODEX, "0" * 64, OLD_CLAUDE, "1" * 64)  # the rollback's: the VM's own
    fetch, rollback = vm.fetch, []

    def downloading(url: str, dest: str) -> None:
        fetch(url, dest)
        if not rollback:  # the rollback's run, meanwhile, on the same VM
            with pytest.raises(clis.Failed, match="nothing changed") as caught:
                clis.install(back, vm.layout, str(vm.proc))
            rollback.append(caught.value)

    monkeypatch.setattr(clis, "fetch", downloading)
    assert vm.install()[0].startswith(f"agent CLIs: codex {OLD_CODEX} → {NEW_CODEX}")
    assert rollback  # never `current`: send it again once the first is done


def test_a_version_run_through_a_linked_lib_is_never_pruned(vm, tmp_path):
    """#1220's review (Codex 3): with `~/.local/lib` a link to another directory, the kernel
    names a running program by its real path, which `prune` compares with each version's."""
    (tmp_path / "real-lib").mkdir()
    vm.lib.parent.mkdir(parents=True, exist_ok=True)
    vm.lib.symlink_to(tmp_path / "real-lib")
    vm.codex("0.150.0", linked=False).codex(OLD_CODEX).claude(NEW_CLAUDE)
    host = vm.lib / "codex-0.150.0" / "bin" / "codex-code-mode-host"
    vm.daemon(4242, os.path.realpath(host), unit=False)
    vm.install()
    assert sorted(p.name for p in vm.lib.iterdir()) == [
        "codex-0.150.0", f"codex-{OLD_CODEX}", f"codex-{NEW_CODEX}",
    ]  # fmt: skip


def rolled_back_under_a_daemon(vm) -> pathlib.Path:
    """#1228's VM: at the pins once (its `codex-<pin>` as the step places it), then a rollout to
    0.170.0 cut off before its service install, the link switched and the daemon left on the
    pin's package. The rollback's run, at the pins again, comes next."""
    vm.codex(OLD_CODEX).claude(OLD_CLAUDE)
    vm.install()
    vm.codex("0.170.0")  # the cut-off rollout's switch
    final = vm.lib / f"codex-{NEW_CODEX}"
    vm.daemon(4242, os.path.realpath(final / "bin" / "codex"))
    return final


def test_a_rollback_keeps_the_package_a_daemon_still_runs(vm):
    """#1228 (Codex on #1220): the rollback used to rename the pin's package, which the daemon
    still ran, into the staging directory, and remove it with it. The package stays, the same
    directory, and the link names it again; the staged copy goes."""
    final = rolled_back_under_a_daemon(vm)
    inode = final.stat().st_ino
    assert vm.install() == [f"agent CLIs: codex 0.170.0 → {NEW_CODEX}, claude current"]
    assert final.stat().st_ino == inode and (final / "bin" / "codex-code-mode-host").is_file()
    assert os.readlink(vm.bin / "codex") == str(final / "bin" / "codex")
    assert not [p for p in vm.lib.iterdir() if p.name.startswith(clis.STAGING)]


def test_a_package_a_daemon_runs_that_differs_fails_before_any_change(vm):
    """#1228: where the package the daemon runs isn't the release's as staged, the run neither
    keeps it nor removes it: it fails, and nothing changes. The remedy names what moves the
    daemon off it, and any other Codex client running from it, which a rollout leaves (#1232).
    As agent_clis.py prints it at agent's own home, the line fits push_config's 300-character
    cut, whose end `nothing changed` it reads (`agent_clis_step`), at the longest pin `PIN`
    takes (Codex round 1 on #1240)."""
    final = rolled_back_under_a_daemon(vm)
    (final / "codex-path" / "rg").write_bytes(program("another rg"))
    before = vm.state()
    used = rf"a process uses (.*codex-{re.escape(NEW_CODEX)}), which differs from the"
    then = r" release's package: roll out the release its link names first, which moves the"
    then += r" daemon off it, and close any other Codex client using it"
    then += r" \(workshop/admin/README\.md §2, step 1\); nothing changed"
    with pytest.raises(clis.Failed, match=f"^{used}{then}$") as caught:
        vm.install()
    assert vm.state() == before
    at_home = f"{clis.HOME}/.local/lib/codex-{NEW_CODEX}"
    said = "agent CLIs: failed: " + str(caught.value).replace(str(final), at_home)
    assert at_home in said
    longest = ".".join(["9" * 6] * 3)
    assert clis.PIN.fullmatch(longest) and not clis.PIN.fullmatch(longest + "9")
    assert len(said.replace(NEW_CODEX, longest)) <= 300


def test_a_program_changed_in_place_under_a_daemon_names_the_remedy(vm):
    """#1413: the pin's own `bin/codex` changed in place while zab's daemon runs from the
    directory. The link names this version, so no other release's rollout moves the daemon off
    it: the line says to stop the daemon. Once it is stopped, the package is replaced."""
    vm.codex(NEW_CODEX).claude(NEW_CLAUDE)
    final = vm.lib / f"codex-{NEW_CODEX}"
    changed = final / "bin" / "codex.new"
    changed.write_bytes(program(f"codex-cli {NEW_CODEX}") + b"# changed\n")
    changed.chmod(0o755)
    vm.daemon(4242, f"{os.path.realpath(final / 'bin' / 'codex')} (deleted)")
    changed.rename(final / "bin" / "codex")
    before = vm.state()
    remedy = "stop the Codex daemon first, and close any other Codex client using it ("
    with pytest.raises(clis.Failed, match=re.escape(remedy)) as caught:
        vm.install()
    assert vm.state() == before and str(caught.value).endswith("step 1); nothing changed")
    shutil.rmtree(vm.proc / "4242")
    said = f"agent CLIs: codex {NEW_CODEX} (not the pin's file) → {NEW_CODEX}, claude current"
    assert vm.install() == [said] and vm.install() == [clis.CURRENT]


@pytest.mark.parametrize("kind", ["npm's", "a wrapper"])
def test_no_link_of_ours_names_no_release_to_roll_out(vm, kind):
    """#1413: `~/.local/bin/codex` is npm's link or a wrapper script, while a process runs the
    pin's changed package: the line named "the release its link names", and there is none."""
    final = rolled_back_under_a_daemon(vm)
    (final / "codex-path" / "rg").write_bytes(program("another rg"))
    link = vm.bin / "codex"
    link.unlink()
    if kind == "npm's":
        link.symlink_to("../lib/node_modules/@openai/codex/bin/codex.js")
    else:
        link.write_bytes(program("codex-cli 0.1.0"))
    with pytest.raises(clis.Failed, match="package: stop the Codex daemon first, and close any"):
        vm.install()


def test_a_package_nothing_runs_is_replaced_as_before(vm):
    """#1228: with no program running from it, the pin's directory is replaced by the staged
    copy, as a broken one or one a run didn't link always was."""
    final = rolled_back_under_a_daemon(vm)
    shutil.rmtree(vm.proc)
    vm.proc.mkdir()
    inode = final.stat().st_ino
    assert vm.install()[0] == f"agent CLIs: codex 0.170.0 → {NEW_CODEX}, claude current"
    assert final.stat().st_ino != inode and (final / "bin" / "codex").is_file()


def test_the_lock_is_taken_within_its_wait_or_not_at_all(tmp_path, monkeypatch):
    """#1228 (Codex on #1220): a run that failed to take the lock slept a whole poll before it
    looked at the clock again, so a 0.25 s wait could take the lock at 1 s, past it. The last
    try now comes within the wait; the first, at once."""
    now, free_at = [0.0], [0.75]

    def flock(fd: int, op: int) -> None:
        if now[0] < free_at[0]:
            raise BlockingIOError

    def sleep(seconds: float) -> None:
        now[0] += seconds

    fake = dataclasses.make_dataclass("Fake", ["monotonic", "sleep"])(lambda: now[0], sleep)
    monkeypatch.setattr(clis, "time", fake)
    held = dataclasses.make_dataclass("Flock", ["flock", "LOCK_EX", "LOCK_NB"])
    monkeypatch.setattr(clis, "fcntl", held(flock, fcntl.LOCK_EX, fcntl.LOCK_NB))
    monkeypatch.setattr(clis, "LOCK_POLL_S", 1.0)
    lock = str(tmp_path / "state" / "agent-clis.lock")
    with pytest.raises(clis.Failed, match=r"waited 0 s; nothing changed$"):
        with clis.locked(lock, 0.25):
            pytest.fail("taken past its wait")
    assert now[0] == 0.25
    now[0] = 0.0
    with clis.locked(lock, 2.0):  # free at 0.75: taken at the next try, within the wait
        assert now[0] == 1.0
    now[0], free_at[0] = 0.0, 0.0
    with clis.locked(lock, 0.0):  # free: the first try is at once, whatever the wait
        assert now[0] == 0.0


def test_the_resend_advice_covers_a_hung_version_check():
    """#1228 (Codex on #1220): the run that holds the lock stops downloading by `DEADLINE_S`,
    but a staged CLI's `--version` check begun just before may run its own `PROBE_S` past it,
    and placing takes seconds more. README §2.4 says so, and that the resend's own wait for
    the lock, `LOCK_WAIT_S`, covers that minute."""
    assert clis.DEADLINE_S == 12 * 60 and clis.PROBE_S + 30 <= clis.LOCK_WAIT_S
    readme = " ".join((ROOT / "workshop" / "admin" / "README.md").read_text().split())
    assert "within 12 minutes of its start (`--deadline-s`, 720 s)" in readme
    assert "a CLI's `--version` check hangs to its own 60 s limit" in readme
    assert "the resend's own two-minute wait for the lock covers that minute" in readme


def test_a_version_a_process_runs_is_never_pruned(vm):
    """#1072: an older version than the one linked is removed, unless a process of agent's
    executes it: a program inside a Codex package (a daemon never restarted), or a Claude
    version's file, deleted or not."""
    vm.codex("0.140.0", linked=False).codex("0.150.0", linked=False).codex(OLD_CODEX)
    vm.claude("2.1.100", linked=False).claude("2.1.200", linked=False).claude(OLD_CLAUDE)
    host = vm.lib / "codex-0.150.0" / "bin" / "codex-code-mode-host"
    vm.daemon(4242, os.path.realpath(host), unit=False)
    (vm.proc / "4343").mkdir()
    (vm.proc / "4343" / "exe").symlink_to(f"{vm.versions / '2.1.200'} (deleted)")
    vm.install()
    assert sorted(p.name for p in vm.lib.iterdir()) == [
        "codex-0.150.0", f"codex-{OLD_CODEX}", f"codex-{NEW_CODEX}",
    ]  # fmt: skip
    assert sorted(p.name for p in vm.versions.iterdir()) == ["2.1.200", OLD_CLAUDE, NEW_CLAUDE]


def test_a_repair_at_the_pins_version_keeps_the_previous_one(vm):
    """SPEC §8.3: where the link names the pin's version already, on other bytes (#1413), the
    version before it, a rollback's copy, stays: the one replaced isn't it (Codex round 3 on
    #1741)."""
    vm.codex(OLD_CODEX, linked=False).claude(OLD_CLAUDE, linked=False)
    vm.codex(NEW_CODEX, data=program("other")).claude(NEW_CLAUDE, data=b"other")
    parts = [
        f"{n} {v} (not the pin's file) → {v}"
        for n, v in (("codex", NEW_CODEX), ("claude", NEW_CLAUDE))
    ]
    assert vm.install() == [f"agent CLIs: {', '.join(parts)}"]
    assert sorted(p.name for p in vm.lib.iterdir()) == [f"codex-{OLD_CODEX}", f"codex-{NEW_CODEX}"]
    assert sorted(p.name for p in vm.versions.iterdir()) == [OLD_CLAUDE, NEW_CLAUDE]


def test_main_says_a_failure_in_one_line_and_exits_1(vm, capsys):
    vm.codex(OLD_CODEX).claude(OLD_CLAUDE)
    argv = ["install", "--codex", NEW_CODEX, "0" * 64, "--claude", NEW_CLAUDE, "1" * 64]
    assert clis.main([*argv, "--home", vm.layout.home]) == 1
    out, err = capsys.readouterr()
    assert not out and err.startswith("agent CLIs: failed: codex 0.169.1: SHA-256 ")
    assert err.strip().endswith("; nothing changed") and len(err.strip().splitlines()) == 1
    argv[2] = "latest"
    assert clis.main([*argv, "--home", vm.layout.home]) == 1
    assert capsys.readouterr().err == "agent CLIs: failed: not a pinned version: 'latest'\n"


def test_read_pins_takes_the_five_strings_and_nothing_else():
    source = (ROOT / "src/zab/pins.py").read_text(encoding="utf-8")
    four = clis.Pins(
        zab_pins.CODEX_VERSION, zab_pins.CODEX_PACKAGE_SHA256,
        zab_pins.CLAUDE_VERSION, zab_pins.CLAUDE_SHA256,
    )  # fmt: skip
    five = dataclasses.replace(four, codex_bin_sha256=zab_pins.CODEX_BIN_SHA256)
    assert clis.read_pins(source) == five
    # a release before v0.2.27, which a rollback installs, has no such name (#1413)
    assert clis.read_pins(source.replace("CODEX_BIN_SHA256 =", "OTHER =")) == four
    for bad in (
        source.replace('CLAUDE_SHA256 = "', 'CLAUDE_SHA = "'),
        source.replace(f'"{zab_pins.CODEX_VERSION}"', "'latest'"),
        source.replace(f'"{zab_pins.CODEX_VERSION}"', "VERSION"),  # not a literal
        # named but not read: never taken for an older release's (Codex rounds 1 and 2 on #1741)
        source.replace(f'"{zab_pins.CODEX_BIN_SHA256}"', "None"),
        source.replace("CODEX_BIN_SHA256 =", "CODEX_BIN_SHA256: str ="),
        source.replace(
            f'CODEX_BIN_SHA256 = "{zab_pins.CODEX_BIN_SHA256}"', "from .x import CODEX_BIN_SHA256"
        ),
        "CODEX_VERSION = (",
    ):
        with pytest.raises(ValueError):
            clis.read_pins(bad)
    # #1364 (the review of #1343, N2): nesting too deep for the parser, a MemoryError or a
    # RecursionError, is a ValueError, never a traceback; bytes are read as Python compiles them
    for deep in (source + "x = " + "-" * 200_000 + "1\n", source + "x = " + "1+" * 200_000 + "1\n"):
        with pytest.raises(ValueError, match=r"^doesn't parse: "):
            clis.read_pins(deep)
    latin = b"# coding: latin-1\n# \xe9\n" + source.encode()
    assert clis.read_pins(latin) == clis.read_pins(source)


# ------------------------------------------------------------------- the pins in one place


def test_the_pins_agree_everywhere():
    """src/zab/pins.py is the release's; the doctor's pins, build_ami.py's defaults and build.sh's
    (which runs on the builder without this checkout's Python) are the same."""
    pins = clis.read_pins((ROOT / "src/zab/pins.py").read_text(encoding="utf-8"))
    assert (codex_backend.PIN, claude_backend.PINNED_VERSION) == (pins.codex, pins.claude)
    assert ba.PINS == pins
    source = pathlib.Path(ba.__file__).read_text(encoding="utf-8")
    assert "CODEX_VERSION = PINS.codex\n" in source  # --codex-version's default, #1064's
    assert 'parser.add_argument("--codex-version", default=CODEX_VERSION)' in source
    assert 'parser.add_argument("--claude-version", default=PINS.claude)' in source
    text = ba.BUILD_SH.read_text()
    assert f'CODEX_VERSION="${{CODEX_VERSION:-{pins.codex}}}"' in text
    assert f'CLAUDE_VERSION="${{CLAUDE_VERSION:-{pins.claude}}}"' in text
    assert f'CLAUDE_SHA256="${{CLAUDE_SHA256:-{pins.claude_sha256}}}"' in text  # #1328
    assert f'CODEX_PKG_SHA256="${{CODEX_PKG_SHA256:-{pins.codex_sha256}}}"' in text
    assert f"(default {pins.codex}," in text and f"(default {pins.claude}," in text
    # the same download as build.sh's, from the same release
    url = re.search(r'^CODEX_URL="(.+)"$', text, re.MULTILINE)
    assert url and url.group(1).replace("${CODEX_VERSION}", "{version}") == clis.CODEX_URL
    # build.sh's members, the core ones among them (#1064 adds the listed bin/ programs there)
    assert all(member in text for member in clis.CODEX_MEMBERS)
    decisions = (ROOT / "docs/DECISIONS.md").read_text(encoding="utf-8")
    assert f"| Codex CLI | {pins.codex}, " in decisions
    assert f"| Claude Code | {pins.claude}, " in decisions


#: How a verification row says what it read; a Codex pin's must (docs/verification.d/README.md)
PROGRAM_ROW = re.compile(
    r"The program of Codex (\d+\.\d+\.\d+)'s package `([0-9a-f]{64})`: `([0-9a-f]{64})`"
)


def test_the_programs_hash_was_read_from_the_pinned_package():
    """No test can download the package, so a pin's move that forgets `CODEX_BIN_SHA256` would
    show only in the first rollout, which fails on every VM. This fails until a row of the
    verification log gives the hash read from the pinned package: check the package's own SHA-256,
    then `tar -xzOf PACKAGE bin/codex | sha256sum`, and add the row, with this sentence (#1413)."""
    rows = (ROOT / "docs" / "DECISIONS.md").read_text(encoding="utf-8").splitlines()
    for path in sorted((ROOT / "docs" / "verification.d").glob("*.md")):
        rows += path.read_text(encoding="utf-8").splitlines()
    read = [m.groups() for row in rows if row.startswith("| 20") for m in PROGRAM_ROW.finditer(row)]
    pinned = (zab_pins.CODEX_VERSION, zab_pins.CODEX_PACKAGE_SHA256, zab_pins.CODEX_BIN_SHA256)
    assert pinned in read


# --------------------------------------------------------------------- its step in push_config


PINS = clis.Pins(NEW_CODEX, "a" * 64, NEW_CLAUDE, "b" * 64)
STEP = "agent_clis.py install "
MOVED = f"agent CLIs: codex {OLD_CODEX} → {NEW_CODEX}, claude {OLD_CLAUDE} → {NEW_CLAUDE}\n"


def test_the_step_runs_after_the_release_and_before_the_services(out_dir):
    runner = FakeRunner(answers={STEP: MOVED})
    opts = pc.Options(tag="v0.2.22", out_dir=out_dir, known_hosts=KH, agent_pins=PINS)
    result = pc.rollout_vm(ALICE_ROW, opts, runner)
    assert result.ok and result.notes == [MOVED.strip()]
    remotes = runner.remotes(ALICE)
    step = next(i for i, r in enumerate(remotes) if STEP in r)
    # after the release and its config.toml (#996), which don't depend on the CLIs: a failure
    # here, minutes of downloads, never leaves the new release with the old config
    assert " tool install --force " in remotes[step - 2]
    assert remotes[step - 1] == pc.install_files_cmd(STAGING, ("config.toml",))
    assert remotes[step + 1] == pc.SERVICE_INSTALL_CMD  # before the services and the doctor
    assert remotes[step] == (
        f"sudo chmod 0644 {STAGING}/agent_clis.py && sudo -u agent -H bash -lc "
        f"'cd / && /usr/bin/python3 {STAGING}/agent_clis.py install --codex {NEW_CODEX} "
        f"{'a' * 64} --claude {NEW_CLAUDE} {'b' * 64} --deadline-s 720'"
    )
    five = dataclasses.replace(PINS, codex_bin_sha256="c" * 64)  # since v0.2.27 (#1413)
    assert pc.agent_clis_cmd(STAGING, five) == remotes[step].replace(
        " --deadline-s", f" --codex-bin-sha256 {'c' * 64} --deadline-s"
    )
    scps = [c[-1] for c in runner.calls if c[0] == "scp"]
    assert f"ubuntu@{ALICE}:{STAGING}/agent_clis.py" in scps
    # current: nothing to say
    runner = FakeRunner(answers={STEP: "agent CLIs: current\n"})
    result = pc.rollout_vm(ALICE_ROW, opts, runner)
    assert result.ok and not result.notes


def test_a_release_without_pins_leaves_the_clis_alone(out_dir):
    runner = FakeRunner()
    result = pc.rollout_vm(ALICE_ROW, pc.Options(tag="v0.2.21", out_dir=out_dir), runner)
    assert result.ok and not any(STEP in r for r in runner.remotes(ALICE))
    assert not any(c[-1].endswith("/agent_clis.py") for c in runner.calls if c[0] == "scp")


def test_a_failed_step_fails_the_row_and_the_rollout_goes_on(out_dir):
    why = "agent CLIs: failed: codex 0.169.1: SHA-256 0123, not the pin's aaaa; nothing changed"
    runner = FakeRunner(fail={STEP: f"{why}\n"})
    opts = pc.Options(tag="v0.2.22", out_dir=out_dir, known_hosts=KH, agent_pins=PINS)
    result = pc.rollout_vm(ALICE_ROW, opts, runner)
    assert not result.ok and result.failures == [why] and result.installed
    assert result.notes == [pc.AGENT_CLIS_KEPT]  # the release and its config in, the CLIs kept


def test_a_step_that_failed_partway_claims_nothing(out_dir):
    """Review round 2, R1: a failure after Codex's switch, or an ssh cut while the VM's run
    goes on, may have replaced some: the notes say so, and treat Codex as (maybe) replaced, so
    that --restart-codex's own restart, which would run the old package, is left out."""
    opts = pc.Options(tag="v0.2.22", out_dir=out_dir, known_hosts=KH, agent_pins=PINS)
    restart = dataclasses.replace(opts, restart_codex=True)
    tail = (
        " at the service install, which rewrites its unit to the new package (a Codex turn "
        "running then ends); so --restart-codex's own restart isn't run"
    )
    for stderr, head in (
        (
            f"agent CLIs: failed: claude: [Errno 28] No space left; codex {NEW_CODEX} installed\n",
            f"codex {NEW_CODEX} installed: the daemon, on its previous version, restarts onto it",
        ),
        (
            "timed out after 900 s: ssh\n",
            f"codex {NEW_CODEX} may be installed: if so, the daemon restarts onto it",
        ),
    ):
        runner = StatusRunner(zab_status(("s1", "codex")))
        runner.fail[STEP] = stderr
        result = pc.rollout_vm(ALICE_ROW, restart, runner)
        assert not result.ok and len(result.failures) == 1
        assert result.notes == [pc.AGENT_CLIS_PARTLY, head + tail]
        sent = runner.remotes(ALICE)
        assert pc.SERVICE_INSTALL_CMD in sent and pc.CODEX_RESTART_CMD not in sent
    assert pc.SERVICE_INSTALL_CMD in runner.remotes(ALICE)  # the release's bridge all the same


def test_the_daemon_note_says_the_service_install_restarts_it(out_dir):
    """The daemon's unit names the package by its resolved path, so the service install after
    the step rewrites it and restarts a daemon still on the old one (tests/cli/test_service.py),
    a running Codex turn or not; the row says so. --restart-codex's own restart, which would
    run the old package and whose idle check can't hold, is left out then (review N1)."""
    moved = MOVED + f"{clis.DAEMON_MARK}{OLD_CODEX}\n"
    note = (
        f"codex {NEW_CODEX} installed: the daemon, on {OLD_CODEX}, restarts onto it at the service "
        "install, which rewrites its unit to the new package (a Codex turn running then ends)"
    )
    opts = pc.Options(tag="v0.2.22", out_dir=out_dir, known_hosts=KH, agent_pins=PINS)
    runner = FakeRunner(answers={STEP: moved})
    result = pc.rollout_vm(ALICE_ROW, opts, runner)
    assert result.notes == [MOVED.strip(), note]
    remotes = runner.remotes(ALICE)
    assert remotes.index(pc.SERVICE_INSTALL_CMD) == 1 + next(
        i for i, r in enumerate(remotes) if STEP in r
    )
    restart = dataclasses.replace(opts, restart_codex=True)
    for status in (zab_status(("s1", "codex")), zab_status()):  # busy, idle
        runner = StatusRunner(status)
        runner.answers[STEP] = moved
        result = pc.rollout_vm(ALICE_ROW, restart, runner)
        assert result.notes == [
            MOVED.strip(),
            note + "; so --restart-codex's own restart isn't run",
        ]
        sent = runner.remotes(ALICE)
        assert not {pc.BRIDGE_STOP_CMD, pc.CODEX_STATUS_CMD, pc.CODEX_RESTART_CMD} & set(sent)
    # the pin's version with other bytes, replaced under a daemon on an older package (#1413)
    same = moved.replace(f"codex {OLD_CODEX} →", f"codex {NEW_CODEX} (not the pin's file) →")
    result = pc.rollout_vm(ALICE_ROW, opts, FakeRunner(answers={STEP: same}))
    assert same != moved and result.notes == [same.splitlines()[0], note]
    # no daemon on another binary: nothing to say, and --restart-codex as before
    result = pc.rollout_vm(ALICE_ROW, opts, FakeRunner(answers={STEP: MOVED}))
    assert result.notes == [MOVED.strip()]
    idle = StatusRunner(zab_status())
    idle.answers[STEP] = MOVED
    result = pc.rollout_vm(ALICE_ROW, restart, idle)
    assert result.notes == [MOVED.strip(), pc.CODEX_RESTARTED]
    # review B1: Codex not replaced, a mark or not: no note, and nothing restarts for it
    stray = f"agent CLIs: current\n{clis.DAEMON_MARK}another binary\n"
    result = pc.rollout_vm(ALICE_ROW, opts, FakeRunner(answers={STEP: stray}))
    assert result.ok and result.notes == []


def test_the_dry_run_names_the_step_and_the_pins(roster, out_dir, monkeypatch, capsys):
    monkeypatch.setattr(pc, "release_pins", lambda wheel, tag, runner=None: PINS)
    args = ["--roster", str(roster), "--out-dir", str(out_dir), "--tag", "v0.2.22", "--dry-run"]
    assert pc.main(args) == 0
    out = capsys.readouterr().out.splitlines()
    assert pc.agent_clis_line(PINS) in out
    assert pc.agent_clis_line(PINS).startswith(
        f"agent CLIs: codex {NEW_CODEX}, claude {NEW_CLAUDE}, the release's pins"
    )
    dry = next(line for line in out if line.startswith("dry-run alice"))
    assert (
        "; zab installed; config installed; scp agent_clis.py; agent CLIs; service install" in dry
    )
    assert not any("note: agent CLIs" in line for line in out)  # no VM was looked at
    monkeypatch.setattr(pc, "release_pins", lambda wheel, tag, runner=None: None)
    assert pc.main(args) == 0
    out = capsys.readouterr().out
    assert pc.agent_clis_line(None) in out.splitlines() and "agent CLIs;" not in out


def test_the_pins_are_the_release_s(tmp_path, monkeypatch, capsys):
    """Read from the wheel or the tag being installed, never this checkout: none in an older
    release, and a broken file stops the rollout."""
    monkeypatch.setattr(pc, "release_pins", REAL_RELEASE_PINS)  # not the autouse stub
    source = (ROOT / "src/zab/pins.py").read_text(encoding="utf-8")
    wheel = tmp_path / "zulip_agent_bridge-9.9.9-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as whl:
        whl.writestr("zab/pins.py", source)
    assert pc.release_pins(str(wheel), "") == clis.read_pins(source)
    older = tmp_path / "older.whl"
    with zipfile.ZipFile(older, "w") as whl:
        whl.writestr("zab/config.py", "")
    assert pc.release_pins(str(older), "") is None
    tag = lambda argv, **kw: pc.RunResult(0, source, "")  # noqa: E731
    assert pc.release_pins(None, "v0.2.22", tag) == clis.read_pins(source)
    gone = lambda argv, **kw: pc.RunResult(128, "", "fatal: path does not exist")  # noqa: E731
    assert pc.release_pins(None, "v0.2.21", gone) is None
    broken = tmp_path / "broken.whl"
    with zipfile.ZipFile(broken, "w") as whl:
        whl.writestr("zab/pins.py", source.replace("CLAUDE_SHA256", "CLAUDE_SUM"))
    monkeypatch.setattr(pc, "load_roster", lambda path: [])
    assert pc.main(["--roster", "r.csv", "--wheel", str(broken), "--dry-run"]) == 2
    assert "the release's zab/pins.py: has no string CLAUDE_SHA256" in capsys.readouterr().err


def test_adoptions_read_of_the_pins_is_push_configs(tmp_path):
    """#1218 (review of #1225): `kept.pins_refusal`, which `!adopt-spare`'s check reads before
    the spare is retagged, refuses exactly the wheels push_config refuses for their
    `zab/pins.py`, in its words, and takes the rest."""
    source = (ROOT / "src/zab/pins.py").read_text(encoding="utf-8")
    models = 'CODEX_MODEL = "gpt-6.2-astra"\nCLAUDE_MODEL = "claude-fable-5-2"\n'
    four = source.split("#: The workshops' default models")[0]
    cases = [
        source, four, four + models, "", "\n  \n", None, "CODEX_VERSION = (",
        source.replace("CLAUDE_SHA256", "CLAUDE_SUM"), "CODEX_VERSION = 'x'\n",
        source.replace(f'"{zab_pins.CODEX_VERSION}"', '"latest"'),
        source.replace(f'"{zab_pins.CLAUDE_VERSION}"', "VERSION"),
        source.replace(f'"{zab_pins.CLAUDE_SHA256}"', '"ABC"'),
        source.replace("CODEX_BIN_SHA256 =", "OTHER ="),  # a release before v0.2.27 (#1413)
        source.replace(f'"{zab_pins.CODEX_BIN_SHA256}"', '""'),
        source.replace(f'"{zab_pins.CODEX_BIN_SHA256}"', "None"),
        source.replace("CODEX_BIN_SHA256 =", "CODEX_BIN_SHA256: str ="),
        source.replace(
            f'CODEX_BIN_SHA256 = "{zab_pins.CODEX_BIN_SHA256}"', "from .x import CODEX_BIN_SHA256"
        ),
        source.replace(f'"{zab_pins.CODEX_MODEL}"', '"a model with spaces"'),
        source.replace(f'"{zab_pins.CLAUDE_MODEL}"', "3"), four + "CODEX_MODEL = None\n",
        source + 'CODEX_VERSION = "1.2.3.4"\n', source + "\0",  # the last assignment; a NUL
    ]  # fmt: skip
    refused = 0
    for n, pins in enumerate(cases):
        wheel = tmp_path / f"w{n}.whl"
        with zipfile.ZipFile(wheel, "w") as whl:
            whl.writestr("zab/config.py", "")
            if pins is not None:
                whl.writestr("zab/pins.py", pins)
        record_wheel(wheel)
        try:
            REAL_RELEASE_PINS(str(wheel), "")
            REAL_RELEASE_MODELS(str(wheel), "")
            said = ""
        except pc.ReleaseRefused as exc:  # one that doesn't parse, in its own words (#1364)
            said = str(exc)
        except ValueError as exc:
            said = f"the release's zab/pins.py: {exc}"
        assert kept.pins_refusal(str(wheel)) == said, pins
        refused += bool(said)
    assert refused == 15


def test_a_rollout_bounds_a_wheels_pins_as_an_adoption_does(tmp_path, monkeypatch):
    """#1273 (the review of #1262, N2): push_config reads a wheel's `zab/pins.py` with the
    bounds `kept.pins_refusal` reads it with (#1258), the same cap and methods, which a
    `!rollout` doesn't check first: each refuses an oversized one and an LZMA one, in its own
    words, and neither opens them."""
    assert pc.WHEEL_MEMBER_MAX == kept._CONFIG and pc.BOUNDED_METHODS == kept._BOUNDED
    monkeypatch.setattr(pc, "WHEEL_MEMBER_MAX", 64)
    monkeypatch.setattr(kept, "_CONFIG", 64)
    for n, (method, text) in enumerate([(zipfile.ZIP_DEFLATED, "#" * 999 + "\n"),
                                        (zipfile.ZIP_LZMA, "#\n")]):  # fmt: skip
        wheel = tmp_path / f"{n}" / "zulip_agent_bridge-0.2.27-py3-none-any.whl"
        wheel.parent.mkdir()
        with zipfile.ZipFile(wheel, "w", zipfile.ZIP_STORED) as whl:
            whl.writestr("zab/config.py", "")
        with zipfile.ZipFile(wheel, "a", method) as whl:
            whl.writestr("zab/pins.py", text)
        record_wheel(wheel)
        with monkeypatch.context() as m:
            m.setattr(zipfile.ZipFile, "open", lambda *a, **k: pytest.fail("opened"))
            with pytest.raises(pc.WheelRefused, match=r"its zab/pins\.py"):
                REAL_RELEASE_PINS(str(wheel), "")
            assert "zab/pins.py" in kept.pins_refusal(str(wheel))


@pytest.mark.parametrize("how", list(DAMAGE))
def test_a_rollout_refuses_a_damaged_wheel_as_an_adoption_does(tmp_path, monkeypatch, how):
    """#1286 (the review of #1279, N1): push_config counts a read of a wheel's member as damaged
    where the bot does (`kept._DAMAGED`), a bad CRC included (#1299) and a local header's name
    that claims UTF-8 and isn't (#1335), less LZMA's error, a method refused before the member
    is opened (Codex round 1 on #1288), and a wheel that doesn't open where the bot does
    (`kept._DAMAGED_OPEN`, #1335); and
    refuses a wheel in the server's wheels directory in the bot's words, with its remedy: for
    `zab/config.py`, `kept.lacking`'s; for `zab/pins.py`, `kept.pins_refusal`'s."""
    import lzma

    assert set(pc.DAMAGED_READS) == set(kept._DAMAGED) - {lzma.LZMAError}
    assert pc.DAMAGED_OPENS == kept._DAMAGED_OPEN
    # deploy.sh's record, the module's own, which the autouse fixtures replace (#1364)
    assert str(REAL_DEPLOYS) == REAL_KEPT_DEPLOYS == Paths().deploys
    assert pc.WHEEL_MAX == kept.WHEEL_MAX and pc.PLACED_NAME == kept._WHEEL
    for member in ("zab/config.py", "zab/pins.py"):
        wheel = wheel_of(tmp_path, zipfile.ZIP_DEFLATED, {"zab/config.py": "#\n", member: "#\n"})
        damage(wheel, member, how)
        record_wheel(pathlib.Path(wheel))
        server = pathlib.Path(wheel).parent
        with monkeypatch.context() as m:
            m.setattr(pc, "SERVER_WHEELS", server)
            with pytest.raises(pc.WheelRefused) as refused:
                pc.artifact_file(wheel, "", member.removeprefix("zab/"))
        if member == "zab/config.py":
            with pytest.raises(ValueError) as bot:
                kept.lacking(wheel)
            said = str(bot.value)
        else:
            said = kept.pins_refusal(wheel)
        assert said.startswith("zulip_agent_bridge-0.2.27-py3-none-any.whl is damaged (")
        assert on_server(str(refused.value), server) == said
