"""Linux user services and their explicit environment (SPEC §13.1, §13.3)."""

from __future__ import annotations

import argparse
import contextlib
import errno
import hashlib
import json
import os
import pwd
import re
import shlex
import shutil
import stat
import subprocess
import sys
from collections.abc import Iterator, Sequence
from dataclasses import asdict
from pathlib import Path

from zab.config import Config, load_config

MARKER = "# Managed by zab service install\n"
#: `zab sentinel`'s unit (#204; SPEC §13.3): `!vm` and `!restart` in a DM, also while the bridge
#: is down. No tie to `zab.service`, so that it keeps running while the bridge doesn't.
SENTINEL = "zab-sentinel.service"
#: The slice of the background jobs (#655; SPEC §7.14, §13.3): `zab job start` runs each job as
#: a transient service in it, so that their memory together stays within `[jobs]
#: max_memory_percent`, their CPU weight under the bridge's and the agents', and their tasks
#: bounded. Nothing enables or starts it: a job's unit starts it, and no install restarts it,
#: which would stop every running job; the manager's reload is meant to hand it a changed
#: limit (not checked yet: VERIFY #655 V2, open). `uninstall` stops it last, and the jobs with
#: it. `MemorySwapMax=0`: with `MemoryMax` alone, a job
#: past it on a VM with swap (the test VM's 8 GB) was swapped out, not killed: at a 256 MB limit
#: it sat at 267 MB resident and 825 MB of swap until stopped a minute later; with no swap it was
#: oom-killed in 0.3 s, `SERVICE_RESULT=oom-kill` (the #655 probe, DECISIONS' verification log).
JOBS_SLICE = "zab-jobs.slice"
JOBS_CPU_WEIGHT = 50
JOBS_TASKS_MAX = 4096
#: The bridge's restarts back off (#806; SPEC §13.3): `RestartSteps` and `RestartMaxDelaySec`.
#: A bridge that dies at every start, as one killed while delivering an answer, started again
#: every 5 s (`RestartSec`), each start with its Zulip requests. Now the delay grows from 5 s to
#: 120 s in 5 steps (5, 9.4, 18, 34, 64, then 120 s), and stays there. systemd never gives up,
#: so a bridge that failed to start in a Zulip outage starts again once it ends, at most 2
#: minutes later; a start limit would stop it until `!restart` (review round 1 of #813). One
#: exception is systemd's own: a blocking `systemctl --user start` typed while the unit waits
#: trips its default start limit and leaves it `failed`; `restart` and `!restart` don't. Only
#: a manual start or restart of a bridge running or stopped, the sentinel's `!restart` (its
#: `reset-failed`, even mid-wait) or a boot sets the delay back to 5 s, not a run that lasted,
#: nor a `restart` during the wait (systemd 255, DECISIONS' verification log). So 2 minutes is
#: also the most a later automatic restart in the same boot, the watchdog's say, waits beyond
#: `RestartSec`.
RESTART_BACKOFF = (5, 120)  # RestartSteps, RestartMaxDelaySec
#: The Codex app-server's open files (#664). Each Codex thread it has loaded keeps a
#: `lean-lsp-mcp` child (#632) and its pipes: on the test VM, 109 of them held 967 of the default
#: soft limit, 1024, a minute after boot, and a shell there failed with "No file descriptors
#: available". `nofile_limit` keeps it within the user manager's hard limit.
CODEX_NOFILE = 65536
_NOFILE_LINE = re.compile(r"^LimitNOFILE=.*\n", re.MULTILINE)
#: The agents' commands run in their backend's unit: a Claude turn's under `zab.service`, whose
#: process starts each `claude`, and a Codex turn's under the daemon's. systemd's default,
#: `OOMPolicy=stop`, stops a whole unit when the kernel's OOM killer kills any one of its
#: processes: an agent's Magma or Sage job killed for memory took the bridge and every Claude
#: turn with it, or the daemon and every Codex turn. With `continue` the job alone ends, and its
#: turn sees it killed (#997; SPEC §13.3). The manager reads it from the unit at its reload, so a
#: running daemon needs no restart for it (systemd 255, DECISIONS, 2026-11-08).
OOM_POLICY = "OOMPolicy=continue\n"
_RELOADED_LINE = re.compile(r"^(?:LimitNOFILE|OOMPolicy)=.*\n", re.MULTILINE)
#: `install --keep-codex` (#1350; `push_config.py --if-idle`, SPEC §13.3): the line it prints when
#: it left every Codex daemon's unit as it was, since this install would have restarted or stopped
#: one. `push_config.py` holds a copy (`CODEX_KEPT`), which a test holds to this one.
CODEX_KEPT = (
    "zab service: the Codex daemon runs on under its old unit: this install would have "
    "restarted or stopped it"
)
#: The Codex daemons' units' names begin so (`units`, `managed_units`)
DAEMON_UNITS = "codex-app-server"
#: The names an install of any release writes (`units`): `uninstall` names what it leaves there
WRITTEN = re.compile(
    r"(?:zab|zab-sentinel|codex-app-server(?:-(?:0|[1-9][0-9]*))?)\.service|zab-jobs\.slice"
)
#: What `zab doctor --service-env` says where it takes no environment from `zab.service`
#: (`service_environment`): fixed, and whole in a rollout's row, which cuts it at 80 characters
UNIT_NOT_READ = "zab.service is linked or not zab's: not read, no other check was run"
UNIT_MISSING = "there is no zab.service: run zab service install"
SCRUB = (
    "OPENAI_API_KEY",
    "CODEX_ACCESS_TOKEN",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
)


def unit_directory() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "systemd/user"


def quote(value: str, *, command: bool = False) -> str:
    if any(ord(char) < 32 for char in value):
        raise ValueError("control characters are not allowed in service settings")
    value = value.replace("%", "%%")
    return json.dumps(value.replace("$", "$$") if command else value, ensure_ascii=False)


def service_path(prepend: Sequence[str] = ()) -> str:
    standard = [str(Path.home() / ".local/bin"), "/usr/local/bin", "/usr/bin", "/bin"]
    directories = [
        str(Path(found).parent)
        for name in ("codex", "claude", "uv", "git", "gp")
        if (found := shutil.which(name)) and str(Path(found).parent) not in standard
    ]
    return ":".join(
        dict.fromkeys(
            [
                *[str(Path(p).expanduser()) for p in prepend],
                *directories,
                *standard,
            ]
        )
    )


def binary(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise ValueError(f"required executable not found: {name}")
    return str(Path(found).absolute())


def nofile_limit() -> int:
    """`CODEX_NOFILE`, or the user manager's `DefaultLimitNOFILE` where that is less (#664;
    1048576 on the AMI). systemd would clamp a unit's value to the manager's hard limit itself;
    the cap is for `raise_limit`: a daemon started from a unit without the line has that hard
    limit, and an unprivileged `prlimit` can't raise a hard limit. The installing process's own
    limit binds neither, and is not read."""
    caps = [CODEX_NOFILE]
    with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
        shown = run(
            [binary("systemctl"), "--user", "show", "-p", "DefaultLimitNOFILE", "--value"],
            check=False,
        )
        if shown.returncode == 0 and shown.stdout.strip().isdigit():
            caps.append(int(shown.stdout.strip()))
    return min(caps)


def reload_only(old: str, new: str) -> bool:
    """Whether a unit's text changed only in lines that a running daemon gets without a restart:
    its `LimitNOFILE=` (`raise_limit`, #664) and its `OOMPolicy=` (the reload, #997)."""
    return old != new and _RELOADED_LINE.sub("", old) == _RELOADED_LINE.sub("", new)


def limit_changed(old: str, new: str) -> bool:
    """Whether a unit's `LimitNOFILE=` line changed (#664)."""
    return _NOFILE_LINE.findall(old) != _NOFILE_LINE.findall(new)


def limit_note(name: str, nofile: int) -> str:
    """The line install prints when `raise_limit` couldn't: `push_config.py` puts it in the
    row's notes (`LIMIT_NOTE_RE`)."""
    return f"{name}: its open-file limit ({nofile}) applies at its next start"


def raise_limit(name: str, nofile: int) -> bool:
    """Give the running daemon of `name` its unit's new open-file limit now, with `prlimit`
    (#664), instead of a restart that would end its running Codex turns. Its next start reads
    it from the unit. False when it couldn't: the limit then applies at that start."""
    with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
        shown = run(
            [binary("systemctl"), "--user", "show", "-p", "MainPID", "--value", name], check=False
        )
        pid = shown.stdout.strip()
        if shown.returncode == 0 and pid.isdigit() and pid != "0":
            done = run(
                [binary("prlimit"), f"--pid={pid}", f"--nofile={nofile}:{nofile}"], check=False
            )
            return done.returncode == 0
    return False


def units(config: Config, *, nofile: int = CODEX_NOFILE) -> dict[str, str]:
    path = service_path(config.bridge.service_path_prepend)
    environment = f"Environment={quote('PATH=' + path)}\nUnsetEnvironment={' '.join(SCRUB)}\n"
    for key, value in config.bridge.service_env.items():
        if key not in SCRUB:
            if key == "VIRTUAL_ENV":
                value = str(Path(value).expanduser())
            environment += f"Environment={quote(key + '=' + value)}\n"
    daemons = dict.fromkeys(
        (
            binary(c.binary or "codex"),
            str(Path(c.codex_home or os.environ.get("CODEX_HOME", "~/.codex")).expanduser()),
            c.socket,
        )
        for c in config.backends.values()
        if c.kind == "codex" and c.connect == "daemon"
    )
    result = {}
    for index, (executable, home, socket) in enumerate(daemons):
        name = (
            "codex-app-server.service" if len(daemons) == 1 else f"codex-app-server-{index}.service"
        )
        argv = [executable, "app-server", "--listen", "unix://" + socket]
        result[name] = (
            MARKER
            + "[Unit]\nDescription=Codex app-server daemon for zab\n[Service]\n"
            + "ExecStart="
            + " ".join(quote(arg, command=True) for arg in argv)
            + "\n"
            + environment
            + f"Environment={quote('CODEX_HOME=' + home)}\n"
            + OOM_POLICY
            + f"LimitNOFILE={nofile}\n"
            + "Restart=on-failure\nRestartSec=5\n[Install]\nWantedBy=default.target\n"
        )
    dependencies = " ".join(result)
    fingerprint = hashlib.sha256(
        json.dumps(asdict(config), sort_keys=True, default=str).encode()
    ).hexdigest()
    bridge_environment = environment
    if any(c.kind == "codex" for c in config.backends.values()):
        fallback_home = str(Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser())
        bridge_environment += f"Environment={quote('CODEX_HOME=' + fallback_home)}\n"
    result["zab.service"] = (
        MARKER
        + f"# Configuration: {fingerprint}\n"
        + "[Unit]\nDescription=zab Zulip agent bridge\n"
        + (f"After={dependencies}\nWants={dependencies}\n" if dependencies else "")
        + "[Service]\nType=notify\nNotifyAccess=main\nTimeoutStartSec=1800\n"
        + "WatchdogSec=300\nExecStart="
        + " ".join(
            quote(arg, command=True) for arg in [binary("zab"), "run", "--config", str(config.path)]
        )
        + "\n"
        + bridge_environment
        + OOM_POLICY
        + "Restart=on-failure\nRestartSec=5\n"
        + "RestartSteps={}\nRestartMaxDelaySec={}\n".format(*RESTART_BACKOFF)
        + "KillMode=mixed\nTimeoutStopSec=30\n"
        + "[Install]\nWantedBy=default.target\n"
    )
    result[JOBS_SLICE] = (
        MARKER
        + "[Unit]\nDescription=zab background jobs\n[Slice]\n"
        + f"MemoryMax={config.jobs.max_memory_percent}%\nMemorySwapMax=0\n"
        + f"CPUWeight={JOBS_CPU_WEIGHT}\nTasksMax={JOBS_TASKS_MAX}\n"
    )
    result[SENTINEL] = (
        MARKER
        + "[Unit]\nDescription=zab sentinel: !vm and !restart in direct messages\n[Service]\n"
        + "ExecStart="
        + " ".join(
            quote(arg, command=True)
            for arg in [binary("zab"), "sentinel", "--config", str(config.path)]
        )
        + "\n"
        + environment
        + "Restart=always\nRestartSec=10\n[Install]\nWantedBy=default.target\n"
    )
    return result


def unit_text(path: Path) -> str | None:
    """The unit at `path` as an install wrote it, or None for anything else (#1435). An install
    writes a regular file with one link that begins with `MARKER`; the VM's agent can plant
    something else under a unit's name. So a link is not followed (`O_NOFOLLOW`), a FIFO doesn't
    hang the open, a hard link to another file is not read, and of any other file only the
    marker's length is, compared as bytes. The rest is decoded with nothing refused
    (`surrogateescape`): no byte of a file reaches an error's text, which `push_config.py` shows."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ELOOP, errno.ENXIO):  # none, a link, a socket
            return None
        raise
    try:
        info, marker = os.fstat(fd), MARKER.encode()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return None
        if os.read(fd, len(marker)) != marker:
            return None
        with open(fd, "rb", closefd=False) as file:  # from where the marker ends
            return MARKER + file.read().decode("utf-8", "surrogateescape")
    finally:
        os.close(fd)


def unit_files(directory: Path) -> list[Path]:
    """What is there under the names of the units an install writes, or a release's once wrote."""
    return sorted(
        p
        for p in [*directory.glob("*.service"), directory / JOBS_SLICE]
        if p.name in ("zab.service", SENTINEL, JOBS_SLICE) or p.name.startswith(DAEMON_UNITS)
    )


def managed_units(directory: Path) -> list[Path]:
    return [p for p in unit_files(directory) if unit_text(p) is not None]


def linked_units(directory: Path) -> list[Path]:
    """The links to a file, and the files with another link, under the units' names: systemd may
    run them, and no install or uninstall reads or removes them (`unit_text`)."""
    return [
        p
        for p in unit_files(directory)
        if p.is_file() and (p.is_symlink() or p.stat().st_nlink > 1)
    ]


def left_note(name: str) -> str:
    """The line `uninstall` prints for what it leaves under a name of `WRITTEN` (#1648): a FIFO,
    a link to /dev/null, someone's own file. A unit that runs outlives its file, as the Codex
    daemon's does. The bridge's does while systemd takes its watchdog's pings: once the manager
    reloads, as `uninstall` has it do, no file, or one with none of `Type=notify`, `WatchdogSec=`
    and `NotifyAccess=` (either of the first two lets the pings in by itself), ends that, and
    systemd kills the bridge within `WatchdogSec`, 5 minutes (systemd 255).
    `push_config.py` puts the line in the row's notes (`LEFT_LINE`)."""
    return (
        f"{name} left: not a unit file zab wrote; its unit, if running, may run on; "
        f"to stop it: systemctl --user stop {name}"
    )


def services(names: Sequence[str]) -> list[str]:
    """The units that are enabled, started and restarted: every one but the jobs' slice."""
    return [name for name in names if name != JOBS_SLICE]


def run(argv: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(argv, check=check, capture_output=True, text=True, timeout=45)  # noqa: S603 - fixed commands with argv, no shell


def control(*args: str) -> subprocess.CompletedProcess:
    return run([binary("systemctl"), "--user", *args])


@contextlib.contextmanager
def service_environment() -> Iterator[None]:
    """The bridge's own environment, from its unit, for `zab doctor --service-env`. Only a unit
    the install would manage is read (`unit_text`, #1648): a rollout runs the doctor after an
    install refused for a linked unit too, and a link's target would choose the programs the
    doctor runs, or a FIFO hang it."""
    path = unit_directory() / "zab.service"
    unit = unit_text(path)
    if unit is None:
        raise ValueError(UNIT_NOT_READ if os.path.lexists(path) else UNIT_MISSING)
    # `replace`: a byte that isn't UTF-8 never reaches the doctor's text (#1435)
    text = unit.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    assignments = [
        part
        for line in text.splitlines()
        if line.startswith("Environment=")
        for part in shlex.split(line.removeprefix("Environment="))
    ]
    values = dict(part.replace("%%", "%").split("=", 1) for part in assignments)
    if "PATH" not in values:
        raise ValueError("zab.service has no explicit PATH; run zab service install")
    old = {key: os.environ.get(key) for key in (*values, *SCRUB)}
    try:
        os.environ.update(values)
        for key in SCRUB:
            os.environ.pop(key, None)
        yield
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="zab service")
    parser.add_argument("action", choices=("install", "uninstall", "status"))
    parser.add_argument("--config")
    parser.add_argument(
        "--keep-codex",
        action="store_true",
        help="install: leave every Codex daemon's unit as it is where this install would restart "
        "or stop one (push_config.py --if-idle)",
    )
    args = parser.parse_args(argv)
    if args.keep_codex and args.action != "install":  # `uninstall` stops every unit, the
        parser.error("--keep-codex goes with install alone")  # daemon's too (Codex round 1)
    try:
        if sys.platform != "linux":
            raise ValueError("user services require Linux; run zab run in a terminal on macOS")
        directory = unit_directory()
        existing = managed_units(directory)
        if args.action == "install":
            nofile = nofile_limit()
            rendered = units(load_config(args.config), nofile=nofile)
            changed_active, limited = [], []
            for name in rendered:
                path = directory / name
                old = unit_text(path)
                if old is None and os.path.lexists(path):  # a link to nothing too
                    raise ValueError(f"refusing to overwrite unmanaged unit: {path}")
                if name == JOBS_SLICE:
                    # never restarted, which would stop its jobs; the reload is meant to
                    # update a running one (VERIFY #655 V2, open)
                    continue
                if old is not None and old != rendered[name]:
                    # inactive only where systemd says so (#1435): `activating` is a unit that
                    # runs or is about to, and no answer says nothing. `try-restart` leaves an
                    # inactive unit alone, and `--keep-codex` keeps a daemon that may run
                    state = run([binary("systemctl"), "--user", "is-active", name], check=False)
                    if state.stdout.strip() in ("inactive", "failed"):
                        continue
                    # a Codex daemon whose unit changed only in its open-file limit or its OOM
                    # policy is not restarted, which would end its running turns: `prlimit`
                    # gives it the limit (#664), the reload below the policy (#997)
                    if name.startswith("codex-app-server") and reload_only(old, rendered[name]):
                        if limit_changed(old, rendered[name]):
                            limited.append(name)
                    else:
                        changed_active.append(name)
            # `--keep-codex` (#1350): `changed_active` (`try-restart`) and the managed units it
            # doesn't render (`disable --now`) are this install's only ways to stop or restart
            # a unit. Where they name a Codex daemon's unit, no `codex-app-server*` unit is
            # written, removed, restarted, enabled or `prlimit`ed: a daemon may run a sub-agent
            # no check sees (SPEC §8.4), which a restart would end
            touched = [n for n in changed_active if n.startswith(DAEMON_UNITS)] + [
                p.name for p in existing
                if p.name.startswith(DAEMON_UNITS) and p.name not in rendered
            ]  # fmt: skip
            if args.keep_codex and touched:
                rendered = {n: b for n, b in rendered.items() if not n.startswith(DAEMON_UNITS)}
                existing = [p for p in existing if not p.name.startswith(DAEMON_UNITS)]
                changed_active = [n for n in changed_active if n in rendered]
                limited = [n for n in limited if n in rendered]
                print(CODEX_KEPT)
            directory.mkdir(parents=True, exist_ok=True)
            for path in existing:
                if path.name not in rendered:
                    control("disable", "--now", path.name)
                    path.unlink()
            for name, body in rendered.items():
                target = directory / name
                temporary = target.with_suffix(".tmp")
                # a new file, never one planted under that name: a link there would be written
                # through, then renamed to be the unit, and a FIFO would hang (#1648)
                temporary.unlink(missing_ok=True)
                with temporary.open("x") as file:
                    file.write(body)
                temporary.replace(target)
            control("daemon-reload")
            # The sentinel reads the configuration and its code only when it starts, and keeps
            # no state: restarted on every install, so an upgrade or a new owner takes effect.
            control("try-restart", "--no-block", *dict.fromkeys([*changed_active, SENTINEL]))
            for name in limited:
                if not raise_limit(name, nofile):
                    print(limit_note(name, nofile))
            control("enable", "--now", "--no-block", *services(list(rendered)))
            user = pwd.getpwuid(os.getuid()).pw_name
            linger = run([binary("loginctl"), "enable-linger", user], check=False)
            if linger.returncode:
                print(
                    "To start services before login, run: "
                    + shlex.join(["sudo", "loginctl", "enable-linger", user])
                )
            print(
                "Installed user services; startup/restart queued and may still be pending. "
                "Run zab service status, then zab doctor --service-env once active."
            )
        elif args.action == "uninstall":
            # A link isn't read, so not known as zab's, and its unit may run: refused whole
            # (#1435). Removing the rest would take the slice, and its limits, from under it.
            if linked := linked_units(directory):
                raise ValueError(  # the remedy first: a rollout's row shows 160 characters
                    "uninstall refused, this unit's file is linked: stop it, remove the file, "
                    f"retry: {shlex.join(map(str, linked))}"
                )
            # Said before anything stops, so also where a stop below fails (#1648)
            for path in unit_files(directory):
                if path not in existing and WRITTEN.fullmatch(path.name) and os.path.lexists(path):
                    print(left_note(path.name))
            # The services first, the slice last: while the bridge stops (up to its 30 s), a
            # turn can still `zab job start`, which would start the slice again, from no file
            # and with no limit, and leave that job running. A failed stop of the slice is
            # said, and leaves the services stopped all the same (§13.3).
            jobs = [path for path in existing if path.name == JOBS_SLICE]
            for path in existing:
                if path.name != JOBS_SLICE:
                    control("disable", "--now", path.name)
                    path.unlink()
            failed = ""
            for path in jobs:
                try:
                    control("stop", JOBS_SLICE)  # every running job with it
                except (OSError, subprocess.SubprocessError) as exc:
                    # Its file stays: the jobs still run under its limits, and another
                    # `uninstall` stops them, as the command printed below does.
                    failed = f"{type(exc).__name__}: {exc}"
                else:
                    path.unlink()
            control("daemon-reload")
            if failed:
                print(
                    f"zab service: the services are stopped, but stopping {JOBS_SLICE} failed "
                    f"({failed}): background jobs may still run; stop them with "
                    + shlex.join(["systemctl", "--user", "stop", JOBS_SLICE]),
                    file=sys.stderr,
                )
                return 1
        else:
            # Not the jobs' slice: it is inactive until a job runs, and `systemctl status` exits
            # 3 for an inactive unit, whatever the others' states, which would fail a healthy
            # machine's status (#655).
            shown = services([p.name for p in existing]) or ["zab.service"]
            result = run(
                [binary("systemctl"), "--user", "status", "--no-pager", *shown], check=False
            )
            print(result.stdout, end="")
            return result.returncode
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"zab service failed: {exc}", file=sys.stderr)
        return 1
    return 0
