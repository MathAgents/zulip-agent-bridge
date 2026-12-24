"""Helper II: the staged checks (#993; the design's §4 steps 2 and 3; README *Updating a running
server*, steps 4 and 5, unattended). Root runs them on `/opt/zab-files.new`, once Helper I has
staged it, through `host.System`; a failure is a `Refused` naming the check, and leaves the
running service untouched.

1. **The venv** (step 4): `python3 -m venv`, then pip with `--require-hashes --no-deps
   --only-binary :all:` from the release's `requirements.txt`: exactly the pinned wheels, and
   nothing built as root.
2. **The import and render check** (step 4), as `zab-files`: the staged `server.py` loaded with
   the staged venv and `src/`, and a page of Markdown with math rendered.
3. **The staged server** (step 5): the release's own unit (`files-host/zab-files.service`, a
   privileged file), as `zab-files-staged`, on port 8081
   with a cache and a share store of its own, its first gone check 10 seconds after a start, in
   `/run/systemd/system`, never enabled. It must answer `files.css` and say it serves the
   organization `zab-files.env` names.
4. **The selftest** (`workshop/files/selftest.sh` of the staged release), as
   `zab-files-selftest`, through that server, its push over SSH to the scratch repository
   (`update.toml`'s `scratch`) with the deploy key the bootstrap made for that user alone
   (`/etc/zab-files/selftest/id_ed25519`), trusting GitHub's host keys as the running release
   pins them.
5. **The gone check** (#714): a copy of one of the staged server's mirrors under a name no
   repository has, which its first check after a restart removes, with `0 unknown`.
6. **A share's round trip** (#710): a parentless commit pushed to `refs/zab/shares/probe-<time>`
   of the scratch repository, as `zab share` pushes one, as `zab-files-selftest`; opened through
   the staged server, its root listing its file alone; its ref deleted; the recheck says
   `revoked`; then a 404.

Root never follows a path under a directory that the release's code, run as `zab-files` or
`zab-files-selftest`, could have changed: what it makes there it makes first, and what is done
there after, that user does (#1120's review, B1).

The staged server is stopped and removed, with its cache and store, whatever the results.
"""

from __future__ import annotations

import contextlib
import os
import pwd
import re
import secrets
import shutil
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from host import Paths, Refused, System, tail

STAGED = "zab-files-staged"
PORT = 8081
LOOPBACK = f"http://127.0.0.1:{PORT}"
FILES_USER, SELFTEST_USER = "zab-files", "zab-files-selftest"
#: README step 5's sed, made here: the staged server's port, cache, store and first check.
STAGED_ARGS = (
    f" --port {PORT} --cache /var/cache/{STAGED} --shares /var/lib/{STAGED}/shares --check-delay 10"
)
KNOWN_HOSTS = "workshop/adminserver/github-known-hosts"
#: The service's unit, privileged (D31; design §3): root starts what it says, so Drew reads it at
#: signing. Not workshop/files', which no one reads as privileged (#1120's review, B2).
UNIT_FILE = "workshop/adminserver/files-host/zab-files.service"
#: The import and render check (README step 4); its argument, the staged server.py.
RENDER_CHECK = """import importlib.util, sys
spec = importlib.util.spec_from_file_location("staged", sys.argv[1])
server = sys.modules["staged"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
page = server.RENDER and server.RENDER.render("a.md", b"$x^2$\\n", base="/r/0")
print("rendering on" if page and b'class="math inline"' in page else "RENDERING OFF")
"""
#: What a path in the ssh command may be: git hands GIT_SSH_COMMAND to a shell.
#: (A segment may start with a dot or a hyphen, as a checkout's `.claude/…` or `/tmp/…/-home-…`
#: does: after a slash, neither makes a shell word or an option; #1120's review, N2.)
_PLAIN_PATH = re.compile(r"(?:/[A-Za-z0-9_.-][A-Za-z0-9._-]*)++", re.ASCII)
_ORG = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", re.ASCII)
_MIRROR = re.compile(r"[a-z0-9._-]{1,100}\.git", re.ASCII)
#: What the server says as it stops for a `ZAB_FILES_SNAPSHOT_DAYS` it can't take.
BAD_DAYS = "not a number of days: "
START_SECONDS, GONE_SECONDS, TRIES, PAUSE = 30, 120, 6, 10


@dataclass(frozen=True, slots=True)
class Probe:
    """What the selftest and the share probe push with: the organization, the scratch
    repository, a directory `zab-files-selftest` alone owns, and their environment."""

    org: str
    scratch: str
    work: str
    env: dict[str, str]


def venv(paths: Paths, system: System) -> None:
    """Check 1 (module doc)."""
    staged = paths.staged
    env = {"HOME": f"{paths.state}/work/home", "PIP_CONFIG_FILE": os.devnull, "PIP_NO_INPUT": "1"}
    # 022, not the unit's 0077: zab-files runs the venv, as `sudo python3 -m venv` made it
    system.run([paths.python, "-m", "venv", f"{staged}/venv"], "the venv", env=env, umask=0o022)
    pip = [f"{staged}/venv/bin/python", "-m", "pip", "install", "-q",
           "--disable-pip-version-check", "--root-user-action=ignore", "--require-hashes",
           "--no-deps", "--only-binary", ":all:", *paths.pip_args,
           "-r", f"{staged}/workshop/files/requirements.txt"]  # fmt: skip
    system.run(pip, "pip's install of requirements.txt", env=env, timeout=600, umask=0o022)


def render_check(paths: Paths, system: System) -> None:
    """Check 2 (module doc)."""
    staged = paths.staged
    server = f"{staged}/workshop/files/server.py"
    argv = [f"{staged}/venv/bin/python", "-B", "-c", RENDER_CHECK, server]  # -B: nothing written
    env = {"PYTHONPATH": f"{staged}/src"}
    out = system.run(argv, "the import check", user=FILES_USER, env=env)
    if out.splitlines()[-1:] != ["rendering on"]:
        raise Refused("the import check: RENDERING OFF, so the venv lacks a library")


def staged_unit(text: str) -> str:
    """README step 5's sed of the release's unit: the staged server's."""
    out, changed = [], []
    for line in text.splitlines():
        new = line.replace("/opt/zab-files/", "/opt/zab-files.new/")
        if new.endswith("/server.py"):
            new += STAGED_ARGS
            changed.append(new.partition("=")[0])
        if new in ("CacheDirectory=zab-files", "StateDirectory=zab-files"):
            new += "-staged"
            changed.append(new.partition("=")[0])
        out.append(new)
    if sorted(changed) != ["CacheDirectory", "ExecStart", "StateDirectory"]:
        raise Refused("the release's zab-files.service is not one the staged server is made from")
    return "\n".join(out) + "\n"


def organization(paths: Paths) -> str:
    """The organization the server serves, as `zab-files.env` names it (README §3)."""
    try:
        with open(f"{paths.etc}/zab-files.env", encoding="utf-8") as f:
            found = [line.removeprefix("ZAB_FILES_ORG=").strip() for line in f
                     if line.startswith("ZAB_FILES_ORG=")]  # fmt: skip
    except OSError:
        found = []
    if len(found) != 1 or not _ORG.fullmatch(found[0]):
        raise Refused(f"{paths.etc}/zab-files.env names no organization (README §3)")
    return found[0]


def selftest_key(paths: Paths) -> str:
    """The selftest's private key: the one file its ssh is given (`ssh_command`), and the one
    a first install loads before it lays a refusal to GitHub (first.py, `key_loads`)."""
    return f"{paths.etc}/selftest/id_ed25519"


def ssh_command(paths: Paths, release: str) -> str:
    """The selftest's ssh: its key alone, no agent or configuration, GitHub's pinned host keys,
    no prompt. A string git hands to a shell, so it is built from plain paths only."""
    key, hosts = selftest_key(paths), f"{release}/{KNOWN_HOSTS}"
    for path in (key, hosts):
        if not _PLAIN_PATH.fullmatch(path):
            raise Refused(f"{path}: not a plain path")
    if not os.path.isfile(key):
        raise Refused(f"no selftest key at {key}: the bootstrap makes it, for {SELFTEST_USER}")
    if not os.path.isfile(hosts):
        raise Refused(f"no {KNOWN_HOSTS} in the running release")
    options = ("IdentitiesOnly=yes", "IdentityAgent=none", f"UserKnownHostsFile={hosts}",
               "GlobalKnownHostsFile=/dev/null", "StrictHostKeyChecking=yes", "BatchMode=yes",
               "ConnectTimeout=30")  # fmt: skip
    return " ".join(["/usr/bin/ssh", "-F", "/dev/null", "-i", key, *(f"-o {o}" for o in options)])


@contextlib.contextmanager
def probing(paths: Paths, scratch: str, release: str) -> Iterator[Probe]:
    """A `Probe` for the time of the checks, its directory removed after them. `release` is the
    running release's directory, whose GitHub host keys the pushes trust."""
    org = organization(paths)
    env = {"GIT_SSH_COMMAND": ssh_command(paths, release), "GIT_TERMINAL_PROMPT": "0",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}  # fmt: skip
    # in the unit's PrivateTmp, a first install's too (first.py runs it in a unit of its own,
    # #1148); 0700, made root's by mkdtemp, then given to zab-files-selftest (below)
    work = tempfile.mkdtemp(prefix="zab-files-probe-")
    try:
        # Everything root makes here, it makes before the chown, while no code of the
        # release's has run in it; after, that user empties it and root removes it, and
        # never follows a path its user could have changed (#1120's review, B1).
        os.mkdir(f"{work}/probe", 0o700)
        with open(f"{work}/probe/probe.txt", "x", encoding="ascii") as f:
            f.write("probe\n")
        if not paths.prefix:
            user = pwd.getpwnam(SELFTEST_USER)
            for path in (f"{work}/probe/probe.txt", f"{work}/probe", work):
                os.chown(path, user.pw_uid, user.pw_gid, follow_symlinks=False)
        yield Probe(org, scratch, work, {**env, "HOME": work, "TMPDIR": work})
    finally:  # emptied by its user, then root's rmdir in its own /tmp (#1123's review, N4)
        if paths.prefix:
            shutil.rmtree(work, ignore_errors=True)
        else:
            empty = ["/usr/bin/find", work, "-mindepth", "1", "-delete"]
            with contextlib.suppress(Refused, OSError):
                System(paths).run(empty, "emptying the probe's directory", user=SELFTEST_USER)
                os.rmdir(work)


def wait_for(system: System, ready: Callable[[], bool], seconds: float, why: str) -> None:
    """`ready()` within `seconds`, asked every 2; Refused with `why` otherwise."""
    deadline = system.now() + seconds
    while not ready():
        if system.now() >= deadline:
            raise Refused(why)
        system.sleep(2)


def start(paths: Paths, system: System, org: str) -> None:
    """Check 3 (module doc): the staged server started, answering, serving `org`."""
    with open(f"{paths.staged}/{UNIT_FILE}", encoding="utf-8") as f:
        unit = staged_unit(f.read())
    os.makedirs(paths.runtime_units, mode=0o755, exist_ok=True)
    path = f"{paths.runtime_units}/{STAGED}.service"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        os.fchmod(f.fileno(), 0o644)
        f.write(unit)
    if not (system.systemctl("daemon-reload") and system.systemctl("restart", STAGED)):
        raise Refused("the staged server didn't start")
    try:
        wait_for(system, lambda: system.http(f"{LOOPBACK}/_zab/static/files.css")[0] == 200,
                 START_SECONDS, "the staged server doesn't answer files.css")  # fmt: skip
    except Refused as exc:  # zab-files.env's bad line stops it, status 78 (README §3, #1599)
        said = [line for line in system.journal(STAGED) if line.startswith(BAD_DAYS)]
        if not said:
            raise
        raise Refused(f"{exc}: it says {tail(said[-1])}") from None
    if not system.systemctl("is-active", STAGED):  # files.css could be another process's
        raise Refused("the staged server isn't active (README step 5)")
    if f"serving the repositories of {org}" not in system.journal(STAGED):
        raise Refused(f"the staged server doesn't say it serves {org} (README step 5)")


def push_url(paths: Paths, probe: Probe) -> str:
    """Where the selftest and the share probe push: the scratch repository, over SSH."""
    return paths.push_url or f"git@github.com:{probe.org}/{probe.scratch}.git"


def selftest(paths: Paths, system: System, probe: Probe, url: str, tree: str) -> None:
    """Check 4 (module doc), against `url`, with the selftest of the release in `tree`: the
    staged one through the staged server, here; the running one after the switch (Helper III)."""
    argv = ["/bin/sh", f"{tree}/workshop/files/selftest.sh", probe.scratch, "--org", probe.org,
            "--url", url, "--push-url", push_url(paths, probe)]  # fmt: skip
    system.run(argv, "the selftest", user=SELFTEST_USER, env=probe.env, cwd=probe.work,
               timeout=600)  # fmt: skip


def gone_check(paths: Paths, system: System) -> None:
    """Check 5 (module doc)."""
    mirrors = sorted(n for n in os.listdir(paths.staged_cache) if _MIRROR.fullmatch(n))
    if not mirrors:
        raise Refused("the gone check: the staged server has no mirror to copy")
    # zab-files owns the cache and the staged release's code ran there: the copy is that
    # user's, to a name no one can guess, never over one that is there (#1120's review, B1).
    probe = f"zab-gone-probe-{secrets.token_hex(8)}"
    target = f"{paths.staged_cache}/{probe}.git"
    if os.path.lexists(target):
        raise Refused("the gone check: its probe's name is taken")
    copy = ["/usr/bin/cp", "-a", "-T", f"{paths.staged_cache}/{mirrors[0]}", target]
    system.run(copy, "the gone check's copy", user=FILES_USER)
    if not system.systemctl("restart", STAGED):
        raise Refused("the gone check: the staged server didn't restart")

    def checked() -> list[str]:
        return [line for line in system.journal(STAGED) if line.startswith("gone check:")]

    wait_for(system, lambda: bool(checked()), GONE_SECONDS, "the gone check never ran")
    line = checked()[-1]
    left = os.path.exists(f"{paths.staged_cache}/{probe}.git")
    if " 0 unknown;" not in line or probe not in line or left:
        raise Refused(f"the gone check didn't remove its probe: {line[:300]!r} (README step 5)")


def probe_git(system: System, probe: Probe, *args: str) -> str:
    """git in the probe's repository, as `zab-files-selftest`."""
    argv = ["/usr/bin/git", "-C", f"{probe.work}/probe", "-c", "user.name=probe",
            "-c", "user.email=probe@example.invalid", "-c", "core.hooksPath=/dev/null",
            *args]  # fmt: skip
    return system.run(argv, f"the share probe's git {args[0]}", user=SELFTEST_USER, env=probe.env)


def probe_commit(system: System, probe: Probe) -> str:
    """A parentless commit of the probe's file, as `zab share` makes one: its ID."""
    probe_git(system, probe, "init", "-q", "--initial-branch=main", "--template=")
    probe_git(system, probe, "add", "probe.txt")  # probing() made its file
    tree = probe_git(system, probe, "write-tree").strip()
    message = f"zab share probe\n\nPath: probe.txt\n\nNonce: {secrets.token_hex(32)}\n"
    return probe_git(system, probe, "commit-tree", tree, "-m", message).strip()


def share_round_trip(paths: Paths, system: System, probe: Probe) -> None:
    """Check 6 (module doc)."""
    scratch, push = probe.scratch.lower(), push_url(paths, probe)

    def git(*args: str) -> str:
        return probe_git(system, probe, *args)

    sha = probe_commit(system, probe)
    ref = f"refs/zab/shares/probe-{int(system.now())}"
    git("push", "-q", push, f"{sha}:{ref}")
    link = f"{LOOPBACK}/{scratch}/{sha}/probe.txt"
    try:
        for _ in range(TRIES):  # the first fetch's cooldown: a 404 or a 503 at first
            status, body = system.http(link)
            if status == 200:
                break
            system.sleep(PAUSE)
        if (status, body) != (200, b"probe\n"):
            raise Refused(f"the share probe: its file answered {status} (README step 5)")
        listed = re.findall(rb'href="([^"]*)"', system.http(link.removesuffix("probe.txt"))[1])
        if listed != [f"/{scratch}/{sha}/probe.txt".encode()]:  # README step 5: that line alone
            raise Refused("the share probe: its root doesn't list its file alone")
    finally:
        git("push", "-q", push, f":{ref}")
    for _ in range(TRIES):  # `Busy; retry shortly`: GitHub isn't answering the token
        status, body = system.http(f"{LOOPBACK}/_zab/recheck/{scratch}/{sha}", method="POST")
        if body.strip() != b"Busy; retry shortly":
            break
        system.sleep(PAUSE)
    if body.strip() != b"revoked":
        raise Refused(f"the share probe: its recheck answered {status} {body[:80]!r}")
    if system.http(link)[0] != 404:
        raise Refused("the share probe: its file is still served after the recheck")


def stop(paths: Paths, system: System) -> None:
    """The staged server stopped and removed, its cache and store emptied: whatever happened.
    The two directories stay (the bootstrap's tmpfiles.d makes them, so that the helper's sandbox
    can write them, zab-files-update.conf); zab-files, their owner, empties them, so that root
    acts on nothing the staged release's code left there (#1120's review, B1)."""
    system.systemctl("stop", STAGED)
    path = f"{paths.runtime_units}/{STAGED}.service"
    if os.path.lexists(path):
        os.unlink(path)
    system.systemctl("reset-failed", STAGED)  # a failed start isn't listed as failed after
    system.systemctl("daemon-reload")
    for directory in (paths.staged_cache, paths.staged_shares):
        if os.path.isdir(directory):
            empty = ["/usr/bin/find", directory, "-mindepth", "1", "-delete"]
            with contextlib.suppress(Refused):  # what stays is the next staged server's to meet
                system.run(empty, "emptying the staged server's files", user=FILES_USER)


def check(paths: Paths, system: System, scratch: str, release: str) -> None:
    """Checks 1 to 6 (module doc), in order; the first failure refuses. `release` is the running
    release's directory, the helper's own."""
    venv(paths, system)
    render_check(paths, system)
    with probing(paths, scratch, release) as probe:
        try:
            start(paths, system, probe.org)
            selftest(paths, system, probe, LOOPBACK, paths.staged)
            gone_check(paths, system)
            share_round_trip(paths, system, probe)
        finally:
            stop(paths, system)
