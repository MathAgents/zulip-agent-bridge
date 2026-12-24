#!/usr/bin/env python3
"""The agents' CLIs at the release's pins (SPEC §8.3), on a VM whose image has others.

    sudo -u agent -H /usr/bin/python3 agent_clis.py install --codex VERSION SHA256 \\
        [--codex-bin-sha256 SHA256] --claude VERSION SHA256 [--home HOME] [--deadline-s SECONDS]

An image installs Codex and Claude Code at its build only (`workshop/ami/build.sh` §5, §6), so
every release rollout of `push_config.py` runs this, as agent, with the pins of the release it
installs (its `zab/pins.py`, `read_pins`). A CLI not at its pin, Codex by its program's SHA-256
(`codex_current`) and Claude Code by its link and its file's (`claude_current`), nothing run
(#1413), gets the pinned file downloaded to a staging directory, its SHA-256 checked before
anything reads it, and the staged CLI's `--version` run. Only once every CLI that needs it has
passed does it
change anything, so a failed download or a mismatch changes nothing:

- Codex: the package's members that build.sh extracts (`codex_members`), and every `bin/`
  entry its `codex-package.json` names checked to be an executable file, go to
  `~/.local/lib/codex-<version>`, and `~/.local/bin/codex` links to its `bin/codex`. The
  daemon's unit names that package by its resolved path, so the rollout's `zab service install`
  after this step rewrites the unit and restarts a running daemon onto the new one. The
  package gets `codex-package.sha256`, the hash it was checked against, as build.sh records it;
- Claude Code: the binary becomes `~/.local/share/claude/versions/<version>`, where the native
  installer keeps each version, and `~/.local/bin/claude` links to it, by its absolute path as
  the installer writes it. The bridge resolves that link when it starts (`zab.config`), so turns
  run the new version from its restart on, which the rollout's service install does.

Each link is replaced in one rename (`ln -sfn` on a temporary name, then `mv -T`). The version
it pointed to stays, for a rollback and for what still runs it: a Codex daemon started before
finds its package's helpers there. Only older versions are removed, and never one that a
process of agent's still executes (`/proc/<pid>/exe`, #1072). A Codex package already in
place at the pin that a running program uses is kept and linked again, never renamed away,
where it holds the package as staged, and otherwise the run fails, changing nothing
(`kept_codex`, #1228). One run at a time looks at them
and changes them: every run holds `~/.local/state/zab/agent-clis.lock` (`flock`) from its
look at the links to its last removal, and one that can't take it within `LOCK_WAIT_S`
changes nothing, a run at the pins included: a rollback's run, say, which would otherwise
say `current` while a cut-off run still downloads and then switches. A run push_config
stopped waiting for goes on to its bound, and a second rollout's run meanwhile would read
the first's switch as its previous version, and prune the version before it, the runbook's
rollback copy (#1072). Nothing else is touched:
the sign-ins, `~/.codex/config.toml` and Claude's settings stay as the image and the trust fix
left them.

Every download, hash and unpacking ends within `--deadline-s` of the start, and past it nothing
is switched: push_config waits longer than that, so a run it stopped waiting for can never
switch the links later.

One line on stdout, `agent CLIs: codex 0.157.1 → 0.169.1, claude 2.1.283 → 2.1.311`, with
`codex current` for one at its pin, `claude 2.1.311 (not the pin's file) → 2.1.311` for the pin's
path holding other bytes, `claude ? → 2.1.311` for a link to a path that names no version, or
`agent CLIs: current`. Codex's likewise. Then, when this run replaced
Codex, for each version that zab's Codex daemon (`codex app-server --listen unix://…`, its unit's
command) still runs, `---ZAB-CODEX-DAEMON=<version>`. A failure is one line on stderr, `agent
CLIs: failed: …`, and exit 1. Standard library only: the VM's system Python runs it.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import fcntl
import filecmp
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass

HOME = "/home/agent"
#: build.sh's download (§5), and the native installer's (https://claude.ai/install.sh, read on
#: 2026-11-17: `$DOWNLOAD_BASE_URL/$version/$platform/claude`, checked against its manifest)
CODEX_URL = (
    "https://github.com/openai/codex/releases/download/rust-v{version}/"
    "codex-package-x86_64-unknown-linux-musl.tar.gz"
)
CLAUDE_URL = "https://downloads.claude.ai/claude-code-releases/{version}/linux-x64/claude"
#: build.sh's `codex_members`: the core members, which tar then requires, the first two the
#: programs Codex needs; then the package's other `bin/` members where the archive has them,
#: those its `codex-package.json` names (0.169.1's `execServer`) and `bin/codex-exec-server`
CORE_PROGRAMS = ("bin/codex", "bin/codex-code-mode-host")
CODEX_MEMBERS = (*CORE_PROGRAMS, "codex-package.json", "codex-path", "codex-resources")
EXEC_SERVER = "bin/codex-exec-server"
BIN_ENTRY = re.compile(r"bin/[A-Za-z0-9._-]{1,100}")
CURRENT = "agent CLIs: current"
DAEMON_MARK = "---ZAB-CODEX-DAEMON="
PIN = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}")
SHA256 = re.compile(r"[0-9a-f]{64}")
#: What `--version` may print as a version: a pin, or one with a pre-release or build suffix
REPORTED = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:[-+][0-9A-Za-z.+-]{1,40})?")
#: The staging directory, under ~/.local/lib so that each rename stays on one file system; one
#: left by a run that was killed is removed by a later run after an hour
STAGING = ".zab-agent-clis-"
STALE_S = 3600
#: The step's bound, `--deadline-s`: under push_config's wait for it (`AGENT_CLIS_TIMEOUT_S`)
DEADLINE_S = 720
#: Seconds a run waits for another run's lock, then changes nothing (#1072), and between tries
LOCK_WAIT_S, LOCK_POLL_S = 120.0, 1.0
#: A `--version` check's own bound: a staged CLI's, begun just before `DEADLINE_S`, may hold
#: the lock this long past it, which the resend's `LOCK_WAIT_S` covers (README §2, step 1, #1228)
PROBE_S = 60
_deadline = math.inf  # `install` sets it
_now = time.monotonic


class Failed(Exception):
    """A step that can't go on, said in one line."""


@dataclass(frozen=True, slots=True)
class Pins:
    codex: str
    codex_sha256: str  # the package's
    claude: str
    claude_sha256: str
    codex_bin_sha256: str | None = None  # its bin/codex's; None: a release before #1413's

    def __post_init__(self) -> None:
        for version in (self.codex, self.claude):
            if not PIN.fullmatch(version):
                raise ValueError(f"not a pinned version: {version!r}")
        for digest in (self.codex_sha256, self.claude_sha256, self.codex_bin_sha256):
            if digest is not None and not SHA256.fullmatch(digest):
                raise ValueError(f"not a SHA-256: {digest!r}")


_NAMES = {
    "CODEX_VERSION": "codex",
    "CODEX_PACKAGE_SHA256": "codex_sha256",
    "CLAUDE_VERSION": "claude",
    "CLAUDE_SHA256": "claude_sha256",
}
#: ... and one that releases before v0.2.27 don't have, which a rollback installs (#1413)
_LATER = {"CODEX_BIN_SHA256": "codex_bin_sha256"}


def read_pins(source: str | bytes) -> Pins:
    """The strings of a `zab/pins.py`, by `ast`: the release's file is never imported.
    Its bytes are parsed as Python compiles them (#1364); one that doesn't parse is a
    ValueError, nesting too deep for the parser included, never a traceback (the review of
    #1343, N2)."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ValueError(f"doesn't parse: {exc}") from exc
    except (RecursionError, MemoryError):
        raise ValueError("doesn't parse: too complex") from None
    found, names = {}, _NAMES | _LATER
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in names
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            found[names[node.targets[0].id]] = node.value.value
    # the later one is missing where the file's text has its name in any other form, `= None` or an
    # import: only a file without it is an older release's, whose Codex is asked its version (#1741)
    text = source if isinstance(source, str) else source.decode("latin-1")
    want = _NAMES | {name: field for name, field in _LATER.items() if name in text}
    missing = [name for name, field in want.items() if field not in found]
    if missing:
        raise ValueError(f"has no string {', '.join(missing)}")
    return Pins(**found)


@dataclass(frozen=True, slots=True)
class Layout:
    """Where build.sh and the native installer put the CLIs, under agent's home."""

    home: str = HOME

    @property
    def bin(self) -> str:
        return os.path.join(self.home, ".local", "bin")

    @property
    def lib(self) -> str:
        return os.path.join(self.home, ".local", "lib")

    @property
    def versions(self) -> str:
        return os.path.join(self.home, ".local", "share", "claude", "versions")

    @property
    def lock(self) -> str:
        """The step's lock, in agent's state directory for zab (#1072)."""
        return os.path.join(self.home, ".local", "state", "zab", "agent-clis.lock")


def version_of(program: str) -> str | None:
    """What `program --version` says (`codex-cli 0.157.1`, `2.1.283 (Claude Code)`); None when
    it doesn't run or names no version."""
    try:
        done = subprocess.run(  # noqa: S603 - argument list
            [program, "--version"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=PROBE_S,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    words = done.stdout.split() if done.returncode == 0 else []
    return next((word for word in words if REPORTED.fullmatch(word)), None)


def _left(what: str) -> float:
    """The seconds left of the step's bound; past it, a failure."""
    left = _deadline - _now()
    if left <= 0:
        raise Failed(f"{what}: past the step's {DEADLINE_S} s")
    return left


def _run(argv: list[str], what: str, timeout: float) -> bytes:
    timeout = min(timeout, _left(what))
    done = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)  # noqa: S603
    if done.returncode:
        detail = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise Failed(f"{what}: {detail[0] if detail else f'exit {done.returncode}'}")
    return done.stdout


def fetch(url: str, dest: str) -> None:
    """`url` to `dest` over https, retried as build.sh's `fetch_checked` does, within the step's
    bound; a transfer slower than 100 kB/s for a minute is cut off and retried."""
    left = str(max(1, int(_left(f"download {url}"))))
    argv = ["curl", "-fsSL", "--proto", "=https", "--connect-timeout", "30"]
    argv += ["--speed-limit", "102400", "--speed-time", "60", "--max-time", left]
    argv += ["--retry", "3", "--retry-all-errors", "--retry-delay", "5", "--retry-max-time", left]
    _run([*argv, "-o", dest, url], f"download {url}", float(left))


def sha256_of(path: str) -> str:
    """The file's SHA-256, read within the step's bound: a failure past it, checked before each
    block, so that no file, a huge sparse one say, holds the lock past it (Codex round 4 on
    #1432)."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            _left(f"hash {path}")
            block = f.read(1 << 20)
            if not block:
                return digest.hexdigest()
            digest.update(block)


def verify(path: str, want: str, what: str) -> None:
    got = sha256_of(path)
    if got != want:
        raise Failed(f"{what}: SHA-256 {got}, not the pin's {want}")


def _is_program(launcher: str, digest: str) -> bool:
    """Whether `launcher` is an executable regular file, through its link, with that SHA-256."""
    if not (stat.S_ISREG(os.stat(launcher).st_mode) and os.access(launcher, os.X_OK)):
        return False
    return sha256_of(launcher) == digest


def codex_current(pins: Pins, layout: Layout) -> bool:
    """Whether `~/.local/bin/codex` is the pinned package's `bin/codex`, by its SHA-256, read
    without running it (#1413): `--version` would run whatever the link names, unchecked, and
    believe it. Wherever the link goes, as `--version` was asked before; the package's other
    programs aren't looked at. Not for a release that pins no such hash."""
    try:
        return _is_program(os.path.join(layout.bin, "codex"), pins.codex_bin_sha256 or "")
    except OSError:  # no link, a dangling or looping one, or a file it can't read
        return False


def claude_current(pins: Pins, layout: Layout) -> bool:
    """Whether `~/.local/bin/claude` resolves to the pin's file, `versions/<pin>` under the
    resolved home with no link on the way, an executable regular file whose SHA-256 is the
    pin's: build.sh's `CLAUDE_PINNED`, read without running anything (#1413). `--version` would
    run whatever the link names, unchecked. A `versions/<pin>` that is itself a link fails, as
    on the image: the file it names could go (Codex round 1 on #1432). The file is looked at
    through the launcher, as claude runs it: `realpath` drops a trailing `/` from a link's
    target, which no program can run through (Codex round 3 on #1432)."""
    launcher = os.path.join(layout.bin, "claude")
    try:
        real = os.path.realpath(launcher, strict=True)
        home = os.path.realpath(layout.home, strict=True)
        if real != os.path.join(Layout(home).versions, pins.claude):
            return False
        return _is_program(launcher, pins.claude_sha256)
    except OSError:  # no link, a dangling or looping one, or a file it can't read
        return False


def versions_unlinked(layout: Layout) -> None:
    """A failure unless each of `.local/share/claude/versions` under the resolved home is a
    directory, not a link, or missing (with all below it): where `claude_current` looks, and
    the only place `place_claude` writes and prunes, as build.sh's `CLAUDE_UNLINKED` has it
    (Codex rounds 2 and 3 on #1432; `lstat`, so that a link loop fails too)."""
    path = os.path.realpath(layout.home, strict=True)
    for part in os.path.relpath(layout.versions, layout.home).split(os.sep):
        path = os.path.join(path, part)
        try:
            mode = os.lstat(path).st_mode
        except FileNotFoundError:
            return  # made by place_claude
        if not stat.S_ISDIR(mode):
            what = "a link" if stat.S_ISLNK(mode) else "not a directory"
            raise Failed(f"{path} is {what}, on the way to Claude Code's versions")


def _strings(value: object) -> list[str]:
    """Every string in a JSON value, at any depth (jq's `.. | strings`)."""
    if isinstance(value, str):
        return [value]
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return [s for item in items for s in _strings(item)]


def codex_members(archive: str) -> tuple[list[str], list[str]]:
    """What build.sh's `codex_members` extracts from the package, and the programs that must
    then be executable files, as its check has them: the core ones and every `bin/` entry that
    `codex-package.json` names, and an extra member taken."""
    listing = set(_run(["tar", "-tzf", archive], "tar", 600).decode("utf-8", "replace").split("\n"))
    meta = json.loads(_run(["tar", "-xzOf", archive, "codex-package.json"], "tar", 600))
    named = [s for s in _strings(meta) if s.startswith("bin/")]
    extra = [
        m
        for m in sorted({EXEC_SERVER, *named})
        if m not in CORE_PROGRAMS and BIN_ENTRY.fullmatch(m) and m in listing
    ]
    return [*CODEX_MEMBERS, *extra], list(dict.fromkeys([*CORE_PROGRAMS, *named, *extra]))


def stage_codex(pins: Pins, staging: str) -> str:
    """The pinned package's members, checked, in `staging`; their directory."""
    archive = os.path.join(staging, "codex-package.tar.gz")
    fetch(CODEX_URL.format(version=pins.codex), archive)
    verify(archive, pins.codex_sha256, f"codex {pins.codex}")
    package = os.path.join(staging, f"codex-{pins.codex}")
    os.mkdir(package, 0o755)
    members, programs = codex_members(archive)
    _run(["tar", "-xzf", archive, "-C", package, *members], "tar", 600)
    os.unlink(archive)
    with open(os.path.join(package, "codex-package.sha256"), "w") as f:  # as build.sh's
        f.write(pins.codex_sha256 + "\n")
    for program in programs:  # each one there, and executable, before any change
        path = os.path.join(package, program)
        if not (os.path.isfile(path) and os.access(path, os.X_OK)):
            raise Failed(f"codex {pins.codex}: the package's {program} isn't an executable file")
    if pins.codex_bin_sha256:  # a pin that isn't the package's: every rollout would replace it
        program = os.path.join(package, "bin", "codex")
        verify(program, pins.codex_bin_sha256, f"codex {pins.codex}: its bin/codex")
    said = version_of(os.path.join(package, "bin", "codex"))
    if said != pins.codex:
        raise Failed(f"codex {pins.codex}: its bin/codex says {said or 'no version'}")
    return package


def stage_claude(pins: Pins, staging: str) -> str:
    """The pinned binary, checked, in `staging`; its path."""
    binary = os.path.join(staging, pins.claude)
    fetch(CLAUDE_URL.format(version=pins.claude), binary)
    verify(binary, pins.claude_sha256, f"claude {pins.claude}")
    os.chmod(binary, 0o755)  # noqa: S103 - a program, as the installer leaves it
    said = version_of(binary)
    if said != pins.claude:
        raise Failed(f"claude {pins.claude}: the binary says {said or 'no version'}")
    return binary


def versioned(name: str, prefix: str, suffix: str = "") -> str | None:
    """The version in `<prefix><version><suffix>`; None for any other name."""
    if not (name.startswith(prefix) and name.endswith(suffix)):
        return None
    version = name[len(prefix) : len(name) - len(suffix)]
    return version if PIN.fullmatch(version) else None


def linked_version(link: str, directory: str, prefix: str, suffix: str = "") -> str | None:
    """The version in the path `link` points to, `<directory>/<prefix><version><suffix>`; None
    for any other target, or none."""
    try:
        target = os.path.normpath(os.path.join(os.path.dirname(link), os.readlink(link)))
    except OSError:
        return None
    inside = os.path.join(directory, "")
    return versioned(target[len(inside) :], prefix, suffix) if target.startswith(inside) else None


def linked_codex(layout: Layout) -> str | None:
    link = os.path.join(layout.bin, "codex")
    return linked_version(link, layout.lib, "codex-", "/bin/codex")


def relink(link: str, target: str) -> None:
    """`link` to `target` in one rename: the new link under a temporary name, then renamed over
    the old one, which is replaced and never followed (`ln -sfn`, then `mv -T`)."""
    os.makedirs(os.path.dirname(link), exist_ok=True)
    tmp = os.path.join(os.path.dirname(link), f".{os.path.basename(link)}.zab-{os.getpid()}")
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(target, tmp)
    try:
        os.replace(tmp, link)
    except BaseException:
        os.unlink(tmp)
        raise


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _inside(real: str, busy: frozenset[str]) -> bool:
    """Whether a running program (`running`, as the kernel names it) is `real`, a real path,
    or inside it."""
    return any(exe == real or exe.startswith(real + os.sep) for exe in busy)


def prune(
    directory: str,
    prefix: str,
    previous: str | None,
    keep: str,
    *,
    tree: bool,
    busy: frozenset[str] = frozenset(),
) -> None:
    """Versions older than `previous`, the one the link pointed to, except `keep`, the one it
    points to now: directories `<prefix><version>` (`tree`), or files `<prefix><version>`.
    Never one that a running process executes (`busy`, `running`: a program inside the
    directory, or the file itself, #1072). Nothing when no version was linked, or when `keep`
    was, its files replaced: the version to go back to is then an older one (#1413). And nothing
    that is a link or of another kind."""
    if previous in (None, keep):
        return
    for name in os.listdir(directory):
        version = versioned(name, prefix)
        if version is None or version == keep or _key(version) >= _key(previous):
            continue
        path = os.path.join(directory, name)
        if _inside(os.path.realpath(path), busy):
            continue  # still executed: a daemon not restarted, say
        mode = os.lstat(path).st_mode
        if tree and stat.S_ISDIR(mode):
            shutil.rmtree(path)
        elif not tree and stat.S_ISREG(mode):
            os.unlink(path)


def running(proc: str = "/proc") -> frozenset[str]:
    """The executables that this user's processes run, as the kernel names them
    (`/proc/<pid>/exe`, ` (deleted)` dropped): what `prune` never removes (#1072)."""
    uid, found = os.getuid(), set()
    for pid in os.listdir(proc):
        base = os.path.join(proc, pid)
        try:
            if pid.isdigit() and os.stat(base).st_uid == uid:
                found.add(os.readlink(os.path.join(base, "exe")).removesuffix(" (deleted)"))
        except OSError:  # gone meanwhile, or not ours to read
            continue
    return frozenset(found)


def _holds(tree: str, package: str) -> bool:
    """Whether `tree` holds every entry of `package` alike: a directory as a directory, a
    file with the same bytes and executable bit, a link with the same target."""
    try:
        for name in os.listdir(package):
            want, got = os.path.join(package, name), os.path.join(tree, name)
            a, b = os.lstat(want), os.lstat(got)
            if stat.S_IFMT(a.st_mode) != stat.S_IFMT(b.st_mode):
                return False
            if stat.S_ISDIR(a.st_mode):
                same = _holds(got, want)
            elif stat.S_ISLNK(a.st_mode):
                same = os.readlink(want) == os.readlink(got)
            else:
                same = stat.S_ISREG(a.st_mode) and not (a.st_mode ^ b.st_mode) & 0o111
                same = same and filecmp.cmp(want, got, shallow=False)
            if not same:
                return False
    except OSError:
        return False
    return True


def kept_codex(pins: Pins, layout: Layout, package: str, proc: str = "/proc") -> bool:
    """Whether `~/.local/lib/codex-<pin>`, already there, stays in place of the staged
    `package` (#1228). A running program inside it, such as a Codex daemon that a rollout cut
    off before its service install left on it, would lose its tree if it were renamed away
    and removed, and `zab service install`, the unit's text unchanged, wouldn't restart it.
    It stays where it holds `package` as staged (`_holds`); otherwise a failure, before any
    change, that names both remedies: the rollout that moves zab's daemon off it, or, where the
    link names this version already (its files changed in place, #1413) or none that this script
    places (npm's Codex, a wrapper), so that no such rollout exists, stopping that daemon;
    and closing any other Codex client run from it, such as an editor's app-server, which no
    rollout moves (#1232). Its path names the version: the line, printed after `agent CLIs:
    failed: ` and ending `; nothing changed`, fits push_config's 300-character cut at any pin
    `PIN` takes. False where it isn't a directory, or nothing runs from it."""
    final = os.path.join(layout.lib, f"codex-{pins.codex}")
    try:
        if not stat.S_ISDIR(os.lstat(final).st_mode):
            return False
    except FileNotFoundError:
        return False
    if not _inside(os.path.realpath(final), running(proc)):
        return False
    if not _holds(final, package):
        off = "roll out the release its link names first, which moves the daemon off it"
        if linked_codex(layout) in (None, pins.codex):
            off = "stop the Codex daemon first"
        raise Failed(
            f"a process uses {final}, which differs from the release's package: {off}, and "
            "close any other Codex client using it (workshop/admin/README.md §2, step 1)"
        )
    return True


def place_codex(
    pins: Pins,
    layout: Layout,
    package: str,
    staging: str,
    proc: str = "/proc",
    *,
    kept: bool = False,
) -> None:
    """`package` to `~/.local/lib/codex-<pin>`, linked; or, `kept` (`kept_codex`), that
    directory linked as it is, the staged copy left to go with the staging directory."""
    link, previous = os.path.join(layout.bin, "codex"), linked_codex(layout)
    final = os.path.join(layout.lib, f"codex-{pins.codex}")
    if not kept:
        if os.path.lexists(final):  # from a run that didn't link it, or a broken one
            os.rename(final, os.path.join(staging, "replaced"))
        os.rename(package, final)
    relink(link, os.path.join(final, "bin", "codex"))
    prune(layout.lib, "codex-", previous, pins.codex, tree=True, busy=running(proc))


def place_claude(pins: Pins, layout: Layout, binary: str, proc: str = "/proc") -> None:
    link = os.path.join(layout.bin, "claude")
    previous = linked_version(link, layout.versions, "")
    final = os.path.join(layout.versions, pins.claude)
    os.makedirs(layout.versions, exist_ok=True)
    os.replace(binary, final)
    relink(link, final)
    prune(layout.versions, "", previous, pins.claude, tree=False, busy=running(proc))


def daemon_versions(link: str, proc: str = "/proc") -> list[str]:
    """The versions that this user's Codex daemons, as zab's unit runs them (`codex app-server
    --listen unix://…`), run other than `link`'s: from their executable's path,
    `…/codex-<version>/bin/codex`, or `another binary`. Another client's app-server, such as an
    editor's, isn't one."""
    want, uid, found = os.path.realpath(link), os.getuid(), []
    for pid in sorted(os.listdir(proc)):
        base = os.path.join(proc, pid)
        try:
            if not pid.isdigit() or os.stat(base).st_uid != uid:
                continue
            with open(os.path.join(base, "cmdline"), "rb") as f:
                argv = f.read().split(b"\0")
            exe = os.readlink(os.path.join(base, "exe")).removesuffix(" (deleted)")
        except OSError:  # gone meanwhile
            continue
        if len(argv) < 2 or os.path.basename(argv[0]) != b"codex" or argv[1] != b"app-server":
            continue
        at = argv.index(b"--listen") if b"--listen" in argv else len(argv)
        if at + 1 >= len(argv) or not argv[at + 1].startswith(b"unix://"):
            continue
        if exe != want:  # `…/codex-<version>/bin/codex`, as build.sh and this script install
            package, _, program = exe.rpartition("/bin/")
            version = versioned(os.path.basename(package), "codex-") if program == "codex" else None
            found.append(version or "another binary")
    return list(dict.fromkeys(found))


def _clean_stale(lib: str) -> None:
    for name in os.listdir(lib):
        path = os.path.join(lib, name)
        try:
            st = os.lstat(path)
            if name.startswith(STAGING) and stat.S_ISDIR(st.st_mode):
                if time.time() - st.st_mtime > STALE_S:
                    shutil.rmtree(path)
        except OSError:
            continue


def install(
    pins: Pins, layout: Layout, proc: str = "/proc", deadline_s: float = DEADLINE_S
) -> list[str]:
    """Both CLIs at `pins` (the module docstring), within `deadline_s`; the output lines."""
    global _deadline
    _deadline = _now() + deadline_s
    try:
        # every run, at the pins too: it looks at the links under the lock alone, or a
        # run still downloading could switch them after it said `current` (#1220's review)
        with locked(layout.lock, min(LOCK_WAIT_S, max(0.0, _deadline - _now()))):
            return _install(pins, layout, proc)
    finally:
        _deadline = math.inf


@contextlib.contextmanager
def locked(path: str, wait_s: float):
    """The step's lock (#1072): `flock` on `path`, 0600, tried every `LOCK_POLL_S` for
    `wait_s` seconds, then a failure that changes nothing. It goes with the process, however
    the run ends."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        give_up = time.monotonic() + wait_s
        while True:  # the first try at once, the last within `wait_s` (#1228)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                pass
            left = give_up - time.monotonic()
            if left > 0:
                time.sleep(min(LOCK_POLL_S, left))
            if time.monotonic() >= give_up:
                raise Failed(
                    f"another agent_clis.py run holds {path}, waited {wait_s:.0f} s; "
                    "nothing changed"
                )
        yield
    finally:
        os.close(fd)


def _install(pins: Pins, layout: Layout, proc: str) -> list[str]:
    links = {name: os.path.join(layout.bin, name) for name in ("codex", "claude")}
    # each by its file's SHA-256, never by running it (#1413); its version before, for the line,
    # from the path the link names. Codex by its `--version` for a release that pins no such hash
    by_hash = pins.codex_bin_sha256 is not None
    before = {
        "codex": linked_codex(layout) if by_hash else version_of(links["codex"]),
        "claude": linked_version(links["claude"], layout.versions, ""),
    }
    try:  # before anything is touched, the stale staging's cleanup included (Codex round 4)
        codex = codex_current(pins, layout) if by_hash else before["codex"] == pins.codex
        current = {"codex": codex, "claude": claude_current(pins, layout)}
        if not current["claude"]:
            versions_unlinked(layout)
    except (Failed, OSError) as exc:  # the hash past the bound, or a linked versions/
        raise Failed(f"{exc}; nothing changed") from exc
    behind = [name for name in links if not current[name]]
    linked = {name: os.path.lexists(link) for name, link in links.items()}  # before the switch
    if behind:
        os.makedirs(layout.lib, exist_ok=True)
        _clean_stale(layout.lib)
        staging = tempfile.mkdtemp(prefix=STAGING, dir=layout.lib)
        try:
            try:  # all the network and the checks first: a failure here changes nothing
                package = stage_codex(pins, staging) if "codex" in behind else None
                binary = stage_claude(pins, staging) if "claude" in behind else None
                kept = bool(package) and kept_codex(pins, layout, package, proc)
                _left("the switch")  # never after push_config stopped waiting
            except (Failed, OSError, ValueError, subprocess.SubprocessError) as exc:
                raise Failed(f"{exc}; nothing changed") from exc
            if package:
                place_codex(pins, layout, package, staging, proc, kept=kept)
            try:
                if binary:
                    place_claude(pins, layout, binary, proc)
            except OSError as exc:
                done = f"; codex {pins.codex} installed" if package else ""
                raise Failed(f"claude: {exc}{done}") from exc
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    parts = []
    for name in links:
        was = before[name] or ("?" if linked[name] else "none")
        if was == getattr(pins, name):  # the pin's name on other bytes, or not executable
            was = f"{was} (not the pin's file)"
        parts.append(
            f"{name} {was} → {getattr(pins, name)}" if name in behind else f"{name} current"
        )
    lines = ["agent CLIs: " + ", ".join(parts) if behind else CURRENT]
    if "codex" not in behind:  # nothing changed for the daemon
        return lines
    return lines + [DAEMON_MARK + v for v in daemon_versions(links["codex"], proc)]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="agent_clis.py", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)
    inst = sub.add_parser("install", help="bring Codex and Claude Code to the pins")
    inst.add_argument("--codex", nargs=2, required=True, metavar=("VERSION", "SHA256"))
    inst.add_argument("--codex-bin-sha256", metavar="SHA256", help="of the package's bin/codex")
    inst.add_argument("--claude", nargs=2, required=True, metavar=("VERSION", "SHA256"))
    inst.add_argument("--home", default=HOME)
    inst.add_argument("--deadline-s", type=int, default=DEADLINE_S, metavar="SECONDS")
    args = p.parse_args(argv)
    try:
        pins = Pins(*args.codex, *args.claude, args.codex_bin_sha256)
        print("\n".join(install(pins, Layout(args.home), deadline_s=args.deadline_s)))
    except (Failed, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"agent CLIs: failed: {str(exc)[:300]}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
