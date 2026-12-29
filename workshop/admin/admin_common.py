"""Shared pieces of the admin scripts (README.md).

The admin scripts are standalone, not part of the `zab` package: Drew runs them from a checkout
with `uv run python workshop/admin/<script>.py …`. The roster helpers come from `workshop/aws/`
(unchanged). Everything that reaches a VM goes through a `Runner` (an argument-list subprocess
seam, never a shell string built from roster text; CONTRIBUTING.md, rule 3), and everything that
reaches Zulip goes through `zulip_provision.ZulipAdmin`; tests replace both with fakes.
No API key is ever printed or logged (CONTRIBUTING.md, rule 1).
"""

from __future__ import annotations

import base64
import configparser
import datetime
import hashlib
import io
import ipaddress
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from itertools import dropwhile, takewhile
from typing import Any, Protocol, TypeVar

AWS_DIR = pathlib.Path(__file__).resolve().parents[1] / "aws"
if str(AWS_DIR) not in sys.path:
    sys.path.insert(0, str(AWS_DIR))

from aws_common import (  # noqa: E402  - path set up above
    INSTANCE_RE,
    ROSTER_COLUMNS,
    Vms,
    claims,
    column_snapshot,
    git_identity,
    instance_ips,
    instance_of,
    merge_roster_changes,
    named_vms,
    owner_problem,
    owner_record,
    participants,
    reachable_at,
    read_roster,
    repo_name,
    roster_changes,
    save_roster_changes,
    slug_of,
    validate_row,
    work_repo,
    write_roster,
)

__all__ = [
    "ALLOWLIST_PENDING",
    "CONNECT_RETRY_WAITS_S",
    "DEFAULT_KNOWN_HOSTS",
    "INSTANCE_RE",
    "IN_USE_CMD",
    "KEEP_UNTIL_HOUR",
    "READY_CMD",
    "REFSERVE_URL",
    "ROSTER_COLUMNS",
    "Addresses",
    "ConnectRetry",
    "Host",
    "Misnamed",
    "Placeholders",
    "Refused",
    "RunResult",
    "Runner",
    "Shared",
    "Unchecked",
    "add_lookup",
    "add_start_stopped",
    "allowlist_pending",
    "check_duplicates",
    "column_snapshot",
    "connect_failure",
    "first_line",
    "format_table",
    "found",
    "git_identity",
    "host_key_fingerprint",
    "host_of",
    "instance_of",
    "keep_until_value",
    "keys_dir",
    "lets_in",
    "load_roster",
    "load_zuliprc",
    "lookup",
    "merge_roster_changes",
    "move_legacy_keys",
    "noting",
    "owner_record",
    "pending_label",
    "read_roster",
    "redact",
    "remote_chain",
    "repo_name",
    "roster_changes",
    "run_parallel",
    "save_roster_changes",
    "scp_argv",
    "select_rows",
    "sign_in_check",
    "sign_in_pending",
    "slug_of",
    "ssh_argv",
    "ssh_host",
    "ssh_options",
    "start_stop",
    "start_stopped_line",
    "stderr_line",
    "subprocess_runner",
    "uv_said",
    "validate_row",
    "vm_in_use",
    "work_repo",
    "write_roster",
]

T = TypeVar("T")
R = TypeVar("R")


# ---------------------------------------------------------------------------------- subprocess


@dataclass(frozen=True, slots=True)
class RunResult:
    exit_code: int  # -1 when the command timed out or could not be started
    stdout: str
    stderr: str
    note: str = ""  # `ConnectRetry`'s, when the connect took more than one try (#1009)

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


class Runner(Protocol):
    def __call__(
        self,
        argv: list[str],
        *,
        timeout_s: float = 120.0,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
    ) -> RunResult: ...


def subprocess_runner(
    argv: list[str],
    *,
    timeout_s: float = 120.0,
    env: Mapping[str, str] | None = None,
    stdin: str | None = None,
) -> RunResult:
    """Run an argument vector; a timeout or a missing program is reported, never raised."""
    try:
        proc = subprocess.run(  # noqa: S603 - argument list from our own code, no shell
            argv,
            env=dict(env) if env is not None else None,
            input=stdin,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return RunResult(-1, "", f"timed out after {timeout_s:g} s: {argv[0]}")
    except FileNotFoundError:
        return RunResult(-1, "", f"not found: {argv[0]}")
    except OSError as exc:
        return RunResult(-1, "", f"cannot run {argv[0]}: {exc}")
    return RunResult(proc.returncode, proc.stdout, proc.stderr)


# ------------------------------------------------------------------------------------------ SSH

#: The VMs' host keys, recorded once by `scan_hosts.py` after the launch and pinned ever after
#: (README.md §0). Public data, kept next to the other per-workshop state in the git-ignored `out/`.
DEFAULT_KNOWN_HOSTS = pathlib.Path(__file__).resolve().parent / "out" / "known_hosts"
#: The central file server that serves the turn snapshots (SPEC §10.7; Drew, issue #36, Mon Oct 5):
#: `push_config.py` writes it as `[render] refserve_url`, and "Start here" names its host, where
#: the agents' file links go (`zulip_provision.py`, #709). No secret in it. `--refserve-url ""`
#: leaves it out (links off).
REFSERVE_URL = "https://files.mathagents.org"
#: The GitHub organization whose repositories that server serves, the workshop's `github_org`
#: (#693): `push_config.py --refserve-owner` writes it as `[render] refserve_owner`, and the
#: bridge publishes a turn's snapshot only for a checkout in it (SPEC §10.7). Like
#: `REFSERVE_URL`, a hand run's default, the MathAgents workshops'; the admin bot passes both.
REFSERVE_OWNER = "MathAgents"
#: A GitHub user or organization name, as GitHub allows one.
GITHUB_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", re.ASCII)


#: What keeps a session open while its command prints nothing (#1445), for up to 30 minutes in
#: `push_config.py`: a NAT or a firewall on the way may forget a connection silent for some
#: minutes. ssh asks the VM for an answer after each 30 s of silence, and gives up once 10 in a
#: row have none, after 5 minutes: a busy VM keeps its session, and one gone in the middle of a
#: command doesn't hold the script for the command's whole time. `build_ami.py`'s values. Without
#: them ssh never asks, or, as Debian and Ubuntu build it, every 300 s (with `BatchMode=yes`).
KEEP_ALIVE = ("-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=10")

#: An EC2 instance ID: a host key's name in `known_hosts` for a VM found by its instance (#917).


def ssh_options(
    known_hosts: str | os.PathLike[str] = DEFAULT_KNOWN_HOSTS,
    *,
    identity: str | None = None,
    alias: str = "",
) -> list[str]:
    """Non-interactive SSH with the host key pinned (README.md §0; PM review of PR #47).

    `StrictHostKeyChecking=yes` with only our own `known_hosts` file consulted: a VM whose key is
    not recorded, or has changed, is refused instead of receiving a participant's zuliprc files.
    With `alias`, a VM's instance ID (#917), the key is the one recorded under that name
    (`HostKeyAlias`), whatever address the VM has now: an address AWS assigns changes at each
    start, and goes to another VM once this one stops, whose key is never this one's. Without,
    the one recorded under the address, the Elastic IP of a VM launched before #917.
    `CheckHostIP=no` (OpenSSH's default since 8.5, made explicit) so that no record by address
    is ever consulted or written beside it; `UpdateHostKeys=no` (the default with our own file,
    made explicit) so that a VM never adds a key of its choice to the
    record under its instance (the review of #1322, N2).
    No forwarding of any kind, so a compromised VM can reach neither the admin's keys nor the
    admin's display: `ForwardAgent=no` (`-a`), `ForwardX11=no` (`-x`), and `ClearAllForwardings`
    for the port forwardings an ssh config may add (`ssh -G` shows that it clears only those;
    codex round 4 on PR #47).
    No ssh config file is read, neither the user's nor the system's (`-F /dev/null`, first here
    for ssh and for scp, which hands it to its ssh; #1445): one could send a session to another
    host (`HostName`, `ProxyJump`), offer another key, trust another source of host keys
    (`KnownHostsCommand`) or run a command (`Match exec`). The key is `identity`'s, or else the
    agent's (`SSH_AUTH_SOCK`) and the user's default key files. Every ssh and scp to a VM takes
    its options here.
    `KEEP_ALIVE` keeps a session open while its command is silent.
    """
    path = os.fspath(known_hosts)
    if '"' in path or "\n" in path or "\r" in path:
        raise ValueError("known_hosts path must not contain quotes or newlines")
    if alias and not INSTANCE_RE.fullmatch(alias):
        raise ValueError(f"not an instance ID to pin a host key under: {alias[:40]!r}")
    pin = ["-o", f"HostKeyAlias={alias}"] if alias else []
    # `ZAB_SSH_IDENTITY=<private key>`: that key only, for a VM whose key pair is not the
    # admin's default identity (the test VM of issue #263; tests/e2e/run.py sets it). An
    # explicit `identity` wins (join_server.py's break-glass key, docs/ADMIN.md §8.4).
    identity = os.environ.get("ZAB_SSH_IDENTITY", "") if identity is None else identity
    if any(c in identity for c in '"\r\n'):
        raise ValueError("the SSH identity path must not contain quotes or newlines")
    key = ["-i", identity, "-o", "IdentitiesOnly=yes"] if identity else []
    return [
        "-F",
        "/dev/null",
        *key,
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=15",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f'UserKnownHostsFile="{path}"',
        "-o",
        "GlobalKnownHostsFile=/dev/null",
        *pin,
        "-o",
        "CheckHostIP=no",
        "-o",
        "UpdateHostKeys=no",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ForwardX11=no",
        "-o",
        "ClearAllForwardings=yes",
        *KEEP_ALIVE,
    ]


def found(path: pathlib.Path) -> bool:
    """Whether `path` exists, for a reader that must fail closed: False for a missing path
    alone, and any other error raises, where `Path.exists` and `Path.is_dir` read no (a
    symbolic-link loop, a file where a directory goes, and from Python 3.14 a directory they
    can't search; #1561, #1587)."""
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


def keys_dir(
    out_dir: pathlib.Path, row: Mapping[str, str], *, strict: bool = False
) -> tuple[pathlib.Path, str]:
    """Where `zulip_provision.py` keeps the row's bot zuliprcs, and a note when it is legacy.

    `out/<slug>/` normally. When that is missing, the legacy `out/<github>/` that the rc3 script
    wrote, named after the login with its capitals: paths are case-sensitive, so a login such as
    `AndrewVSutherland` is not found under its slug (Drew's rc4 push, issue #36).

    Only a name that differs from the slug **by case alone** is taken. Slugs are lower case
    (`validate_row`), so such a name is never another row's `out/<slug>/`, even with `--only`:
    a `github` that names another participant can never hand that participant's keys to this
    row (codex review on #114).

    `strict`, for the records' reading (`roster_import.on_zulip`, #1587): both paths are tested
    by `found`, so a path that can't be read raises where it read as missing, and the legacy
    one is taken whatever is there, so that a file there raises at its keys.
    """
    slug = slug_of(dict(row))
    path = out_dir / slug
    login = (row.get("github") or "").strip()
    if (found(path) if strict else path.exists()) or login == slug or login.lower() != slug:
        return path, ""
    legacy = out_dir / login
    if not (found(legacy) if strict else legacy.is_dir()):
        return path, ""
    return (
        legacy,
        f"keys from the legacy out/{login}/ (zulip_provision.py moves them to out/{slug}/)",
    )


def move_legacy_keys(out_dir: pathlib.Path, row: Mapping[str, str], *, dry_run: bool) -> str:
    """Rename the legacy `out/<github>/` to `out/<slug>/` (`keys_dir`); what was done, or ''."""
    path, note = keys_dir(out_dir, row)
    if not note:
        return ""
    target = out_dir / slug_of(dict(row))
    if dry_run:
        return f"would move out/{path.name}/ to out/{target.name}/"
    path.rename(target)
    return f"moved out/{path.name}/ to out/{target.name}/"


def host_of(row: Mapping[str, str], addresses: Addresses | Placeholders | None = None) -> str:
    """Where to reach the row's VM. A row with an `instance` (#917): the address EC2 shows for it
    now, read by the run's `addresses` (`Addresses`), as a `Host` whose host key is pinned under
    the instance; ValueError without them. A row without one, launched before: the roster's
    `ip`, its Elastic IP (filled in by launch.py; README.md §4).

    The `host` column is the alias `ws-<slug>`, which resolves only through the admin's own
    `~/.ssh/config`; a stale or mistyped alias would send a participant's files wherever that
    name happens to resolve, so it is never used for connections (PM review of PR #47). Nor is
    the `ip` of a row with an `instance`: only the address its VM had (#917).
    """
    if iid := instance_of(row):
        if addresses is None:
            raise ValueError(
                f"{slug_of(dict(row))}'s VM {iid}: its address is read from EC2, which this run "
                "doesn't"
            )
        return addresses.host(row)
    ip = (row.get("ip") or "").strip()
    try:
        ip = str(ipaddress.ip_address(ip))
    except ValueError:
        raise ValueError(
            f"no IP address for {slug_of(dict(row))!r} in the roster "
            f"(launch.py fills in `ip`): {ip!r}"
        ) from None
    # at an address EC2 shows on a VM that another row names by its instance: refused, as that
    # row is; and, with an `instance` in the roster, a row whose VM EC2 can't show is refused
    # too, never reached at its stored address (`Addresses.shared`, README.md §4's "One VM, one
    # row"; Codex rounds 6 and 7 on #1322)
    if isinstance(addresses, Addresses):
        slug = slug_of(dict(row))
        try:
            why = addresses.shared(row)
        except Misnamed as exc:  # the roster's to fix: another region, no VM there, another's
            raise Misnamed(
                f"{slug} not reached: {exc}; the roster names a VM by its instance, so which VM "
                f'its ip {ip} reaches is read from EC2 first (README.md §4, "One VM, one row")'
            ) from None
        except ValueError as exc:
            raise Unchecked(
                f"{slug} not reached: {exc}; the roster names a VM by its instance, so which VM "
                f'its ip {ip} reaches is read from EC2 first (README.md §4, "One VM, one row")'
            ) from None
        if why:
            raise Shared(f"{slug}'s {why}: fix the roster")
    return ip


class Refused(ValueError):
    """A row a script refuses before connecting (#917; README.md §4's "One VM, one row"): its VM
    another row's too (`Shared`), the roster naming the wrong VM (`Misnamed`), or one that can't
    be told now (`Unchecked`). The script goes on with the other rows; `!status` shows the row
    `unreachable`, with this as its last error. `push_config.py --auto-result` tells them
    apart (`refusal_kind`): `Unchecked` is `skipped`, `unread` (try again later); `Shared` and
    `Misnamed` are `refused`, `roster` (the roster's to fix)."""


class Shared(Refused):
    """A row whose VM another row of the roster names too, one by its instance and the other at
    an address EC2 shows on it (README.md §4, "One VM, one row"): every script refuses both
    rows, whichever its run takes, and goes on with the others."""


class Unchecked(Refused):
    """A row whose VM can't be told now: EC2's read failed, or its region's; or, for a row
    named by its instance, its VM is stopped or pending, or runs with no public address. Refused,
    never reached at a stored address (Codex round 7 on #1322); a later run may reach it."""


class Misnamed(Refused):
    """A row whose roster cells name the wrong VM: in another region, not a live VM of the
    workshop's scope, or another participant's (its tag); for a row named by its address, in a
    roster that names a VM by its instance, the VM EC2 shows at that address. Refused until the
    roster is fixed."""


class Host(str):
    """An address to connect to, and `alias`, the name its host key is recorded under in
    `known_hosts` (#917): the VM's instance ID (`ssh_options`); "" for a VM whose key is recorded
    under its address, its Elastic IP. `ssh_argv` and `scp_argv` pin it so. `again`, where
    `Addresses` gave it: the same VM's address by a new read, every check made again, or None
    when it is still this one or the row is refused now (`ConnectRetry`, #1410). `moved`: that
    address once a command was sent there, which every later `ssh_argv` and `scp_argv` for this
    `Host` takes, a printed one too (Codex round 1 on #1667)."""

    alias: str
    moved: Host | None
    again: Callable[[], Host | None] | None

    def __new__(
        cls, address: str, alias: str = "", again: Callable[[], Host | None] | None = None
    ) -> Host:
        made = super().__new__(cls, address)
        made.alias, made.again, made.moved = alias, again, None
        return made


class HostArgv(list[str]):
    """An `ssh_argv` or `scp_argv` command line, and the `Host` it goes to (#1410)."""

    host: Host

    def at(self, new: Host) -> HostArgv:
        """The same command to the same VM, its key pinned as here, at the address `new`."""
        out = HostArgv(self)
        where = -3 if self[0] == "ssh" else -1  # `user@host`, or `user@host:<path>`
        out[where] = self[where].replace(f"@{self.host}", f"@{new}", 1)
        out.host = new
        return out


def _to(host: str, argv: list[str]) -> list[str]:
    if not isinstance(host, Host):
        return argv
    made = HostArgv(argv)
    made.host = host
    return made


def ssh_argv(
    host: str,
    remote: str,
    *,
    user: str = "ubuntu",
    known_hosts: str | os.PathLike[str] = DEFAULT_KNOWN_HOSTS,
) -> list[str]:
    """`ssh … user@host -- <remote>`; `remote` is one shell command the VM's shell parses. A
    `Host`'s key is pinned under its `alias`.

    Build it with `remote_chain` (every value `shlex.quote`d) or use a fixed literal; never
    interpolate roster text into it unquoted.
    """
    host = getattr(host, "moved", None) or host
    options = ssh_options(known_hosts, alias=getattr(host, "alias", ""))
    return _to(host, ["ssh", *options, f"{user}@{host}", "--", remote])


def scp_argv(
    local: str,
    host: str,
    remote_path: str,
    *,
    user: str = "ubuntu",
    known_hosts: str | os.PathLike[str] = DEFAULT_KNOWN_HOSTS,
) -> list[str]:
    host = getattr(host, "moved", None) or host
    options = ssh_options(known_hosts, alias=getattr(host, "alias", ""))
    return _to(host, ["scp", *options, "--", local, f"{user}@{host}:{remote_path}"])


# ------------------------------------------------------------ the VMs' addresses (#917)


#: A read older than this, in seconds, is taken again at a VM's next need: a run takes minutes,
#: in which a VM not running then may have been started by someone else (the waker, a `!start`;
#: the review of #1322, N1), and one running stopped and started at another address (#1410). At
#: most one read a minute by age, then, whatever the fleet.
STALE_READ_S = 60.0


class Addresses:
    """Where each VM the roster names by its instance answers now (#917): its public address,
    which AWS assigns at each start, read from EC2, never kept across runs. `read` lists the
    workshop's live VMs (one DescribeInstances of its scope, `lookup`): once, at the first row
    that needs it, whose read every row takes at its first need; then again at a row's later
    need when that read had its VM not running, as it may have started since (the waker), at
    any need when it is older than `STALE_READ_S` (`clock`'s; #1410), or after `forget`
    (`power.StartStop` started it, or found it up; a connection to it failed before the
    login, `again`). So a pass over a stopped fleet reads it once a minute at
    most, not once a VM (Codex on #1322). A VM is a row's when the roster's `instance` names it, it
    carries every scope tag and a `participant` tag, no `zab-admin` tag (`read`'s), and its tag
    is the row's (`aws_common.owner_problem`): a mistyped `instance` that names another
    participant's VM is refused before anything reaches it; so is a VM that another row names
    too (`shared`, from `named`: how every row of the roster names its VM, `--only` or not). A
    first read that fails is not tried again in the run: each row that needs one fails with its
    error (ValueError), rather than each worker in turn waiting out EC2's timeout (Codex round 2
    on #1322). A later one that fails is not the run's: a VM the read before had running keeps
    that read, its address then refused by its pin if it lost it, and any other's need fails;
    by age, the next is tried a minute later (#1410). Thread-safe: a script's workers share
    one."""

    def __init__(
        self,
        read: Callable[[], Iterable[Mapping[str, Any]]],
        region: str,
        named: Mapping[str, str] | None = None,
        *,
        unread: Mapping[str, str] | None = None,
        refused: str = "",
        default_region: str = "",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`unread`: regions whose read failed → why (status.py reads several); `refused`: why
        no read is made at all (`--no-ec2`), every need failing with it; `default_region`: a
        row's without one (status.py's `UNRECORDED_REGION`)."""
        self.read, self.region, self.named = read, region, dict(named or {})
        self.unread, self.default_region = dict(unread or {}), default_region
        # a roster that names a VM by its instance (`named`): a row named by its address is
        # then read in EC2 too, and refused when it can't be (`shared`); one that names none
        # keeps main's behaviour, the check of shared VMs alone (Codex round 7 on #1322)
        self.strict = any(key.startswith("i-") for key in self.named)
        self._vms: dict[str, Mapping[str, Any]] | None = None
        self._seen: set[str] = set()  # the VMs taken from the latest read already
        self._stale: set[str] = set()  # forgotten since it: read again at their next need
        self._failed = refused  # why a read failed: every later need fails with it
        self.clock, self._read_at = clock, 0.0  # when the latest read was begun, failed or not
        self._index: Vms | None = None  # the latest read's, by instance and by address
        self._owners: dict[str, list[str]] = {}  # its instances → the rows that name each
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Mapping[str, Any]]:
        """A new read (under the lock), or ValueError, which every later need gets too when no
        read worked before it (class doc)."""
        self._read_at = self.clock()
        try:
            listed = list(self.read())
        except Exception as exc:  # botocore's or the network's: the run's, not one row's
            why = f"EC2's read of the workshop's VMs failed: {exc}"
            if self._vms is None:
                self._failed = why
            raise ValueError(why) from None
        self._vms = {str(i.get("InstanceId")): i for i in listed}
        self._seen, self._stale, self._index = set(), set(), None
        return self._vms

    def vm(self, iid: str, *, fresh: bool = False) -> Mapping[str, Any] | None:
        """The live VM `iid` as EC2 shows it (class doc); `fresh`, by a new read or ValueError."""
        with self._lock:
            if self._failed:
                raise ValueError(self._failed)
            known = (self._vms or {}).get(iid)
            running = (known or {}).get("State", {}).get("Name") == "running"
            old = self.clock() - self._read_at > STALE_READ_S
            vms, again = self._vms, iid in self._stale or (not running and iid in self._seen)
            if vms is None or fresh or old or again:
                try:
                    vms = self._load()
                except ValueError:
                    if vms is None or fresh or not running:
                        raise  # else: where the read before had it, as its pin still holds
            self._seen.add(iid)
            return vms.get(iid)

    def shared(self, row: Mapping[str, str]) -> str:
        """Why the row's VM is another row's too, or "": its VM, by its `instance`, or for a row
        named by its address, the VM of the scope that EC2 shows at that address, in the latest
        read (one at most, which every row shares, and which no row's later need is counted
        against); then every row that names that VM (`aws_common.claims` over `named`). A row
        whose VM isn't in the read has none to share (README.md §4, "One VM, one row"; Codex
        round 6 on #1322); but in a roster that names a VM by its instance (`strict`), a row
        named by its address whose VM the read can't show, or that read failed, gets ValueError:
        which VM it reaches can't be told, and it is never reached at its stored address (Codex
        round 7); one with no VM at all, no `ip` either, `Misnamed` saying so, with its region
        when it records another, never "its VM is in" it (#1550). A row named by its instance
        that the read lacks gets "": `host` says why; one recorded for another region gets
        `host`'s `Misnamed`, so that `--start-stopped` never starts its VM (#1410)."""
        slug, iid, ip = slug_of(dict(row)), instance_of(row), (row.get("ip") or "").strip()
        self._elsewhere(row)
        with self._lock:
            if self._failed:
                if not self.strict and not iid:  # main's behaviour, for a fleet named by IPs
                    return ""
                raise ValueError(self._failed)
            try:
                vms = self._vms if self._vms is not None else self._load()
            except ValueError:
                if not self.strict and not iid:
                    return ""
                raise
            if self._index is None:
                self._index = Vms(vms.values())
                self._owners = claims(self._index, self.named)
            inst = self._index.of(iid, ip)
            found = str(inst.get("InstanceId")) if inst is not None else ""
            others = [s for s in self._owners.get(found, []) if s != slug]
        if others:
            return f"VM {found} is also {', '.join(others)}'s in the roster"
        if iid or not self.strict:
            return ""
        if not ip:  # no VM at all (#1550): none in any region, so never "its VM is in …"
            recorded = (row.get("region") or "").strip()
            elsewhere = recorded and self.region and recorded != self.region
            said = f", recorded for {recorded}" if elsewhere else ""
            raise Misnamed(f"no VM in the roster (no ip or instance){said}")
        where = (row.get("region") or "").strip() or self.default_region
        if where and self.region and where != self.region:
            raise Misnamed(f"its VM is in {where}, not {self.region}: run with --region {where}")
        if inst is None:
            if why := self.unread.get(where):
                raise ValueError(f"EC2's read of {where} failed ({why})")
            raise Misnamed(f"no VM of the workshop's scope has its address {ip} in EC2")
        if why := owner_problem(slug, inst, host=row.get("host", "")):
            raise Misnamed(f"the VM at its address {ip}, {found}, is {why}")
        return ""

    def _elsewhere(self, row: Mapping[str, str]) -> None:
        """`Misnamed` for a row named by its instance and recorded for another region."""
        iid, where = instance_of(row), (row.get("region") or "").strip()
        if iid and where and self.region and where != self.region:  # "": every row's region read
            raise Misnamed(f"{slug_of(dict(row))}'s VM {iid} is in {where}, not {self.region}")

    def forget(self, iid: str) -> None:
        """`iid` was, or may have been, started since the last read (`start_stop`'s): read it
        again when needed, even if that read had it running, at an address it has lost since."""
        with self._lock:
            self._stale.add(iid)

    def still_at(self, iid: str, address: str) -> bool:
        """Whether a fresh read has `iid` running with `address` still among its public ones: a
        key scanned there is its (`scan_hosts.py`'s first pin; Codex on #1322)."""
        inst = self.vm(iid, fresh=True)
        running = (inst or {}).get("State", {}).get("Name") == "running"
        return running and address in instance_ips(inst or {})

    def again(self, row: Mapping[str, str], address: str) -> Host | None:
        """The row's VM by a new read, once a connection to it at `address` failed before the
        login (#1410): `host`'s, with every check of it, or None when it is refused now, or
        still at `address`."""
        self.forget(instance_of(row))
        try:
            now = self.host(row)
        except ValueError:
            return None
        return now if now != address else None

    def host(self, row: Mapping[str, str]) -> Host:
        """The row's VM's address now, its key pinned under its instance; ValueError when the
        row's VM can't be reached: in another region, gone, another's, or not running. A VM
        launched before #917 that `scan_hosts.py --rekey` named by its instance is reached at
        the roster's `ip`, its Elastic IP, while EC2 lists that on it, on whichever interface
        (`aws_common.reachable_at`; Codex round 2 on #1322); any other, at its public address."""
        slug, iid = slug_of(dict(row)), instance_of(row)
        where = (row.get("region") or "").strip()
        self._elsewhere(row)
        try:
            inst = self.vm(iid)
        except ValueError as exc:  # EC2's read failed: the run's, for every row
            raise Unchecked(str(exc)) from None
        if inst is None and (why := self.unread.get(where or self.default_region)):
            raise Unchecked(f"{slug}'s VM {iid}: EC2's read of its region failed ({why})")
        if inst is None:
            raise Misnamed(f"{slug}'s VM {iid} is not a live VM of the workshop's scope")
        if why := self.shared(row):  # README.md §4, "One VM, one row" (Codex round 6)
            raise Shared(f"{slug}'s {why}: fix the roster")
        if why := owner_problem(slug, inst, host=row.get("host", "")):
            raise Misnamed(f"{slug}'s VM {iid} is {why}: fix the roster's instance")
        state = str(inst.get("State", {}).get("Name"))
        if state != "running":
            raise Unchecked(f"{slug}'s VM {iid} is {state}: it has an address only while it runs")
        if not (address := reachable_at(inst, (row.get("ip") or "").strip())):
            raise Unchecked(f"{slug}'s VM {iid} is running, with no public address")
        try:  # an address, never a name, as a row's `ip` (the review of #1322, N2)
            address = str(ipaddress.ip_address(address))
        except ValueError:
            raise ValueError(
                f"{slug}'s VM {iid}: EC2 gave {address[:40]!r}, not an address"
            ) from None
        kept = dict(row)  # as it was checked here
        return Host(address, alias=iid, again=lambda: self.again(kept, address))


class Placeholders:
    """A dry run's `Addresses`, for a script whose dry run connects to nothing: each row's
    instance stands for its address, and EC2 isn't read."""

    def host(self, row: Mapping[str, str]) -> Host:
        return Host(instance_of(row), alias=instance_of(row))


def add_lookup(parser: Any) -> None:
    """`--region` and `--scope-tag` (#917): where a row named by its `instance` is looked up for
    its address (`lookup`), and the scope its VM must carry. The admin bot passes both."""
    parser.add_argument(
        "--region", help="the workshop's region, where a VM named by its instance is looked up"
    )
    parser.add_argument(
        "--scope-tag", action="append", default=[], metavar="KEY=VALUE",
        help="repeatable: the fleet's scope, as the aws/ scripts' --tag; with --region",
    )  # fmt: skip


def lookup(
    opts: Any, rows: Iterable[Mapping[str, str]], *, always: bool = False
) -> Addresses | None:
    """The run's `Addresses` (#917), with how every row of the roster names its VM (`named`):
    the whole roster's, at `opts.roster`, `--only` or not, else `rows`. None when no row of it
    has an `instance` and not `always`, so that a fleet launched before needs neither boto3 nor
    a credential; with one, EC2 is read for every row the run takes, one named by its address
    too, so that no row reaches a VM another row names (README.md §4, "One VM, one row"; Codex
    round 6 on #1322). ValueError when the run then has no `--region` and `--scope-tag`
    (`add_lookup`), or no boto3."""
    everyone = list(rows)
    if path := getattr(opts, "roster", None):
        try:
            everyone = read_roster(str(path))
        except (OSError, ValueError) as exc:  # never the `--only` rows alone (Codex round 7)
            raise ValueError(
                f"the roster doesn't read again ({exc}): which VM each row reaches is told from "
                "the whole roster, so nothing runs"
            ) from None
    if not always and not any(instance_of(row) for row in everyone):
        return None
    region, tags = getattr(opts, "region", None), getattr(opts, "scope_tag", None)
    if not region or not tags:  # one line says it all (the review of #1322, N6)
        raise ValueError(
            "the roster names a VM by its instance (#917): every row's VM is read from EC2: add "
            "--region <the workshop's region> and a --scope-tag KEY=VALUE for each of its scope "
            "tags, and run it with boto3 (uv run --with boto3 …)"
        )
    from aws_common import Ec2, has_participant, parse_tags
    from power import EC2_CONFIG, LIVE_STATES

    scope = parse_tags(tags)
    try:
        ec2 = Ec2(region, config=EC2_CONFIG)
    except ImportError:
        raise ValueError("reading the VMs' addresses needs boto3 (uv run --with boto3 …)") from None

    def read() -> list[Mapping[str, Any]]:
        return [i for i in ec2.find_instances(scope, LIVE_STATES) if has_participant(i)]

    return Addresses(read, region, named=named_vms(everyone))


# ---------------------------------------------------------------- SSH connect retries (#1009)

#: The pauses before an SSH connect's second and third tries (#1009). With `ConnectTimeout=15`
#: (`ssh_options`), the third try begins about 50 s after the first: a VM that answered a moment
#: ago, and then sent no SYN-ACK for 7 to 15 s some 30 to 40 s after its boot (seen twice, cause
#: unknown), answers one of them.
CONNECT_RETRY_WAITS_S: tuple[float, ...] = (5.0, 15.0)
#: ssh's exit status for its own errors, a failed connect among them (scp's too, OpenSSH 9).
SSH_EXIT = 255
#: The line ssh prints when its TCP connect fails, and nothing else (`ssh_connect_direct`,
#: OpenSSH's sshconnect.c): strerror of ETIMEDOUT (macOS: "Operation timed out"), ECONNREFUSED
#: or EHOSTUNREACH.
_CONNECT_FAILED = re.compile(
    r"ssh: connect to host (?P<host>\S+) port [0-9]+: "
    r"(?P<why>Connection timed out|Operation timed out|Connection refused|No route to host)"
)
#: The line scp prints after its ssh's failed connect (OpenSSH 9's SFTP mode).
_SCP_CLOSED = "scp: Connection closed"


def ssh_host(argv: list[str]) -> str:
    """The host of an `ssh_argv` or `scp_argv` command line; "" for any other command."""
    if argv[:1] == ["ssh"] and "--" in argv and argv.index("--") == len(argv) - 2:
        dest = argv[-3]  # `ssh <options> user@host -- <remote>`
    elif argv[:1] == ["scp"] and len(argv) >= 4 and argv[-3] == "--":
        dest = argv[-1].partition(":")[0]  # `scp <options> -- <local> user@host:<path>`
    else:
        return ""
    user, at, host = dest.rpartition("@")
    return host if user and at and host else ""


def connect_failure(argv: list[str], res: RunResult) -> str:
    """Why `argv`'s ssh or scp failed to connect, from `res`; "" if that isn't what it did.

    Strict, since a command retried must never have run (#1009): ssh's own exit status, nothing
    on stdout, and a stderr that is ssh's connect line for this very host and nothing else,
    scp's line after it aside. Once the connection is up, the remote command's stderr comes back
    on ssh's, and its exit status can be 255 too, ssh's for a connection cut mid-command or the
    command's own: neither is taken for a connect failure, unless the command itself prints
    that very line, for this host, as all its stderr, exits 255 and prints nothing on stdout.
    None of these scripts' commands runs ssh on the VM, so none does.
    """
    host = ssh_host(argv)
    if not host or res.exit_code != SSH_EXIT or res.stdout:
        return ""
    lines = [line for line in res.stderr.splitlines() if line.strip()]
    if argv[0] == "scp" and lines[1:] == [_SCP_CLOSED]:
        lines = lines[:1]
    match = _CONNECT_FAILED.fullmatch(lines[0]) if len(lines) == 1 else None
    return match["why"] if match and match["host"] == host else ""


def key_refused(argv: list[str], res: RunResult) -> bool:
    """Whether `argv`'s ssh refused the host key it was shown (its pin), before any login: at an
    address its VM lost, another VM answers (#1410)."""
    lines = [line.strip() for line in res.stderr.splitlines() if line.strip()]
    refused = lines[-1:] == ["Host key verification failed."]
    return argv[:1] == ["ssh"] and res.exit_code == SSH_EXIT and not res.stdout and refused


class ConnectRetry:
    """A `Runner` that tries ssh and scp again after a failed connect, to a VM that answered
    earlier in this run (#1009; README.md, "Either way").

    A connect that fails (`connect_failure`) is tried again after each of `waits`, but only
    for a host this runner has seen answer: an ssh whose remote command ran there, whatever its
    exit status but 255, or an scp that worked. A VM that is stopped, or an address that is
    wrong, fails at its first try as before, with no wait, and so does a VM whose tries have all
    failed, until it answers again. Nothing else is ever retried. A success after a retry has a
    `note` (`ssh: connected on try 2 (…)`); a failed connect's line says when its first try
    began, UTC, to match with the VM's journal.

    A VM named by its instance (`Host.again`, #1410) whose connection fails before the login, its
    address refusing it or showing another key, is read in EC2 again: at another address now, with
    every check of `Addresses.host` passed again, it is tried there, its key pinned under the same
    instance, and so are its row's later commands. Only a VM that no command of this run may have
    logged in to at the first address (one cut or timed out among them): one restarted in the
    middle of its row's work fails, as before.

    One per script run, made in `main()` and shared by its parallel per-VM threads, so what
    answered is the run's alone. `waits` defaults to `CONNECT_RETRY_WAITS_S`, `sleep` to
    `time.sleep`.
    """

    def __init__(
        self,
        runner: Runner,
        *,
        waits: Iterable[float] | None = None,
        sleep: Callable[[float], None] | None = None,
        now: Callable[[], datetime.datetime] | None = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.runner = runner
        self.waits = tuple(CONNECT_RETRY_WAITS_S if waits is None else waits)
        self.sleep = sleep or time.sleep
        self.now = now or (lambda: datetime.datetime.now(datetime.UTC))
        self.log = log  # each note, as `<host>: <note>`, for a script without a notes column
        self._answered: set[str] = set()
        self._logged_in: set[tuple[str, str]] = set()  # (alias, address): never followed since
        self._lock = threading.Lock()

    def answered(self, host: str) -> bool:
        with self._lock:
            return host in self._answered

    def _follow(self, argv: list[str]) -> list[str] | None:
        """`argv` where its VM is now, once its connection failed before the login; None when it
        is not to be followed (class doc), a second time among them (`Host.moved` has no
        `again`)."""
        at = argv.host if isinstance(argv, HostArgv) else None
        if at is None or at.again is None:
            return None
        key = (at.alias, str(at))
        with self._lock:
            if key in self._logged_in:
                return None
        now = at.again()  # EC2's read: never under the lock
        if now is None:
            return None
        at.moved = Host(now, alias=now.alias)
        return argv.at(at.moved)

    def __call__(self, argv: list[str], **kwargs: Any) -> RunResult:
        host, followed = ssh_host(argv), ""
        failed: list[tuple[str, str]] = []  # (began, why) of each try that didn't connect
        waits = iter(self.waits)
        while True:
            began = self.now().strftime("%H:%M:%SZ")
            res = self.runner(argv, **kwargs)
            why = connect_failure(argv, res) if host else ""
            if (why or key_refused(argv, res)) and (there := self._follow(argv)) is not None:
                followed = f"{argv[0]}: its VM is at {ssh_host(there)} now, no longer at {host}"
                argv, host = there, ssh_host(there)
                continue
            if not why:
                break
            failed.append((began, why))
            wait = next(waits, None) if self.answered(host) else None
            if wait is None:
                with self._lock:  # gone for longer than the waits cover: fail fast from now on
                    self._answered.discard(host)
                return _stamped(res, failed)
            self.sleep(wait)
        if isinstance(argv, HostArgv) and not key_refused(argv, res):  # a login, or perhaps one
            with self._lock:
                self._logged_in.add((argv.host.alias, host))
        if host and (res.ok or (argv[0] == "ssh" and 0 < res.exit_code < SSH_EXIT)):
            with self._lock:
                self._answered.add(host)
        if not failed and not followed:
            return res
        whys = " / ".join(dict.fromkeys(why for _, why in failed))
        note = followed or (
            f"{argv[0]}: connected on try {len(failed) + 1} ({_began(failed)}: {whys})"
        )
        if self.log is not None:
            self.log(f"{host}: {note}")
        return replace(res, note=note)


def _began(failed: list[tuple[str, str]]) -> str:
    times = ", ".join(began for began, _ in failed)
    return f"try 1 began {times}" if len(failed) == 1 else f"tries 1-{len(failed)} began {times}"


def _stamped(res: RunResult, failed: list[tuple[str, str]]) -> RunResult:
    """`res` with when its first try began, after ssh's connect line (#1009). Only the first:
    the waits between the tries are fixed, and the line fits the scripts' 100-character cells."""
    line = next(line for line in res.stderr.splitlines() if line.strip())
    first = failed[0][0]
    said = f"began {first}" if len(failed) == 1 else f"{len(failed)} tries from {first}"
    return replace(res, stderr=res.stderr.replace(line, f"{line} ({said})", 1))


def stderr_line(line: str) -> None:
    """`line` on stderr at once: `ConnectRetry`'s `log` where a VM's row has no notes."""
    print(line, file=sys.stderr, flush=True)


def noting(runner: Runner, notes: list[str]) -> Runner:
    """`runner`, appending each result's `note` to `notes`: a step's result says so (#1009)."""

    def run(argv: list[str], **kwargs: Any) -> RunResult:
        res = runner(argv, **kwargs)
        if res.note:
            notes.append(res.note)
        return res

    return run


def host_key_fingerprint(key_line: str) -> str:
    """`SHA256:…` of a `known_hosts` or `ssh-keyscan` line, as `ssh-keygen -l` prints it."""
    parts = key_line.split()
    if len(parts) < 3 or not parts[1].startswith(("ssh-", "ecdsa-")):
        raise ValueError("expected `<host> <key type> <base64 key>`")
    try:
        blob = base64.b64decode(parts[2], validate=True)
    except ValueError as exc:
        raise ValueError("bad base64 in host key") from exc
    digest = base64.b64encode(hashlib.sha256(blob).digest()).rstrip(b"=").decode("ascii")
    return f"SHA256:{digest}"


#: The doctor checks that only say an agent is not signed in yet (PM on issue #36, Mon 07:35):
#: Codex's `codex:login` (backends/codex.py) and Claude's `claude account <name>`, one per
#: account (backends/claude.py). Matched by name, never by message text. Until the gifts
#: arrive on Friday nobody can sign in, so a VM whose only failing checks are these is
#: `ok (sign-in pending)`, not a failure (push_config.py, status.py).
#: `claude account <name>` is the sign-in answer alone: the Claude doctor names a missing
#: config directory `claude config <name>` and a failed `auth status` `claude auth <name>`, and
#: those stay failures (codex on #152).
SIGN_IN_CHECKS = frozenset({"codex:login"})
SIGN_IN_PREFIXES = ("claude account ",)


def sign_in_check(name: str) -> bool:
    """Whether a doctor check is an agent's sign-in check (`SIGN_IN_CHECKS`)."""
    return name in SIGN_IN_CHECKS or name.startswith(SIGN_IN_PREFIXES)


def sign_in_pending(failing: list[Mapping[str, object]]) -> bool:
    """Whether failing doctor checks are all sign-in checks, and there is at least one."""
    return bool(failing) and all(sign_in_check(str(c.get("name", ""))) for c in failing)


#: `zab doctor`'s `<bot>:allowlist` check fails while the bot has the roster e-mail to allow, no
#: user ID, and no Zulip user it can see has that e-mail: the profile allows the participant's
#: Zulip ID only once `zulip_provision.py` has bound their row, after they joined
#: (push_config.render_config_toml), and the bots (members) can read an address only when it is
#: visible to members. On an **unbound** row (no `zulip_user_id`) that is pending, not a
#: failure, like a sign-in: the participant hasn't joined, or the next provisioning (a
#: Moderator) records their ID and the rollout after it writes it (#401). From #401 on the
#: doctor resolves the e-mails as the bridge does (SPEC §5.2) and its detail starts with this (a
#: copy of `zab.commands.doctor.ALLOWLIST_PENDING`: these scripts import nothing from zab); a
#: doctor before #401 (0.2.3) leaves it empty, so the row decides. Any other detail ("nobody
#: allowed: …"), and the check on a bound row, stay failures: a bound row's rollout writes the
#: ID, and a VM rolled out before its row was bound, whose bots can't see the address, needs one.
ALLOWLIST_PENDING = "no allowed user yet"


def allowlist_pending(check: Mapping[str, object], row: Mapping[str, str]) -> bool:
    """Whether a failing doctor check is an unbound row's allowlist, waiting for its
    participant to join Zulip (`ALLOWLIST_PENDING`)."""
    name, detail = str(check.get("name", "")), str(check.get("detail") or "")
    if check.get("ok") or not name.endswith(":allowlist"):
        return False
    if (row.get("zulip_user_id") or "").strip() or not (row.get("email") or "").strip():
        return False  # bound, or no e-mail to wait for: a real failure
    return not detail or detail.startswith(ALLOWLIST_PENDING)


def pending_label(*, owner: bool, sign_in: bool, project: bool = False) -> str:
    """`owner+sign-in pending`, `owner pending`, `sign-in pending`, or empty; short enough
    that `active, ` and it fit the admin plan's status cell (32 characters, `planning._cell`).
    `project` comes first (`project+owner+sign-in pending`): only push_config.py's own table
    shows it, for a hand-over's checkout that provision_repos.py makes next (#458)."""
    which = [w for w, on in (("project", project), ("owner", owner), ("sign-in", sign_in)) if on]
    return f"{'+'.join(which)} pending" if which else ""


def remote_chain(*argvs: Iterable[str]) -> str:
    """Join argument vectors into one `a && b && c` remote command, each value quoted."""
    return " && ".join(shlex.join(list(a)) for a in argvs)


#: The idle-stop hold (`idle_stop.py`'s `HOLD`): an expiry an hour ahead, by the VM's clock, so
#: that no tick of idle stop powers the VM off while an admin script works on it; removed at
#: the end. `push_config.py` holds it around a rollout (PM on #218), `final_sync.py` around a
#: sync (#370). One file, not counted: whichever run ends first removes it. A run killed before
#: its end leaves it, and idle stop then ignores it from its expiry; /run is cleared at boot.
#: Fixed literals; harmless on a VM without idle stop.
IDLE_HOLD_ON_CMD = "echo $(( $(date +%s) + 3600 )) | sudo tee /run/zab-idle-stop.hold >/dev/null"
IDLE_HOLD_OFF_CMD = "sudo rm -f /run/zab-idle-stop.hold"


# ------------------------------------------------------------- a stopped VM for its row (#995)

#: `idle_stop.py --in-use`, sent on stdin and run as root: what says whether anyone used the VM
#: since its boot (`idle_stop.use_facts`). A fixed literal.
IN_USE_CMD = "cd / && sudo /usr/bin/python3 -I - --in-use"
IDLE_STOP_SCRIPT = pathlib.Path(__file__).resolve().parent / "idle_stop.py"
#: A VM just started lets a login in (`lets_in`). A fixed literal.
READY_CMD = "true"
#: push_config.py's and trust_fix.py's exits when their own `--start-stopped` halted its starts
#: (`power.StartStop.tripped`, #1031): every row done all the same, or not. The admin bot's plan
#: of every workshop then gives its later workshops' runs `--halted-in`, so that they start no
#: VM either; with the first, it still reads the targets' status, and the ledger records the
#: rollout's release, as for an exit 0 (`zab.admin.actions`'s `STARTS_HALTED` and
#: `STARTS_HALTED_FAILED`, which a test holds equal).
HALTED_EXIT, HALTED_FAILED_EXIT = 3, 4
#: `--halted-in`'s workshop, as admin.toml names one (`zab.admin.config`), printed in the rows.
HALTED_IN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?", re.ASCII)


def add_start_stopped(parser: Any) -> None:
    """`--start-stopped N`, with `--region` and `--scope-tag` (#995): `power.StartStop`; the two
    also read the addresses of the VMs named by their instance (`add_lookup`, #917)."""
    parser.add_argument(
        "--start-stopped", type=int, metavar="N", help="start each row's stopped VM for its "
        "row, at most N at a time, and stop it again once its row is done, unless someone used "
        "it since its start (#995); needs --region and --scope-tag",
    )  # fmt: skip
    add_lookup(parser)
    parser.add_argument(
        "--halted-in", metavar="WORKSHOP", help="with --start-stopped: start no VM, since the "
        "run of the same plan in WORKSHOP halted its starts (#1031; the admin bot passes it)",
    )  # fmt: skip


def start_stopped_line(n: int) -> str:
    """The line that a run with `--start-stopped N` prints first, in its dry run too."""
    return (
        f"stopped VMs: each started for its row, at most {n} at a time, and stopped again once "
        "its row is done, unless someone used it since its start (--start-stopped)"
    )


def lets_in(runner: Runner, host: str, known_hosts: str) -> bool:
    """Whether the VM at `host` lets an SSH login in (`READY_CMD`): port 22 answers before a
    boot allows logins (Ubuntu 24.04's socket-activated sshd, `/run/nologin`), so a VM just
    started is tried until it does (`power.StartStop`, review of #1026)."""
    return runner(ssh_argv(host, READY_CMD, known_hosts=known_hosts), timeout_s=30).ok


def vm_in_use(runner: Runner, host: str, known_hosts: str, idle: int | None = None) -> list[str]:
    """Why the VM at `host` was used since its boot (`idle_stop.in_use`), or isn't idle over the
    last `idle` minutes (`idle_stop.not_idle`, #996): its answer to
    `IN_USE_CMD`, read here. A read that fails is a reason too (`power.UNREAD_PREFIX`)."""
    from idle_stop import USE_UNREAD, in_use, not_idle  # the module that runs on the VM

    res = runner(ssh_argv(host, IN_USE_CMD, known_hosts=known_hosts), timeout_s=120,
                 stdin=IDLE_STOP_SCRIPT.read_text(encoding="utf-8"))  # fmt: skip
    if not res.ok:
        why = first_line(res.stderr or res.stdout, 80) or f"exit {res.exit_code}"
        return [f"{USE_UNREAD}: {why}"]
    lines = res.stdout.strip().splitlines()
    try:
        facts = json.loads(lines[-1]) if lines else None
    except ValueError:
        facts = None
    return in_use(facts) if idle is None else not_idle(facts, idle)


def start_stop(
    opts: Any, rows: list[dict[str, str]], runner: Runner, *, log: Callable[[str], None],
    cancelled: Callable[[], bool] | None = None, sleep: Callable[[float], Any] | None = None,
    addresses: Addresses | None = None,
) -> Any:  # fmt: skip
    """The `power.StartStop` of a run with `--start-stopped` (`opts`, `add_start_stopped`), or
    None without; ValueError, for the script to print, when it can't be made. `cancelled` and
    `sleep`: the run's end, and a sleep it interrupts (push_config.py's SIGTERM, #996).
    `addresses`: the run's (`lookup`), where a VM it started answers now (#917)."""
    if opts.start_stopped is None:
        return None
    if opts.start_stopped < 1 or not opts.region or not opts.scope_tag:
        raise ValueError("--start-stopped takes N ≥ 1, with --region and --scope-tag")
    where = getattr(opts, "halted_in", None) or ""
    if where and not HALTED_IN.fullmatch(where):
        raise ValueError("--halted-in takes a workshop's name")
    from aws_common import Ec2, parse_tags  # boto3 only with the flag
    from idle_stop import UNREAD
    from power import EC2_CONFIG, StartStop

    scope = parse_tags(opts.scope_tag)
    try:
        ec2 = Ec2(opts.region, config=EC2_CONFIG)
    except ImportError:
        raise ValueError("--start-stopped needs boto3 (uv run --with boto3 python …)") from None
    kh = str(opts.known_hosts)

    def taken(row: dict[str, str]) -> str:
        if addresses is not None:  # just started, or starting: at its new address (#917)
            addresses.forget(instance_of(row))
        try:
            host_of(row, addresses)
        except Shared as exc:  # at its new address, another row's too: no wait cures it (#1410)
            return str(exc)
        except Exception:  # its read failed, say: `ready` finds the same, and tries again
            return ""
        return ""

    def ready(row: dict[str, str]) -> bool:  # `taken` has just read where it is
        return lets_in(runner, host_of(row, addresses), kh)

    # a VM another row names too is never started, nor worked on, for this one: the run's
    # `Addresses.shared`, as every script's `host_of` refuses it (README.md §4, "One VM, one
    # row"; Codex rounds 5 and 6 on #1311 and #1322). A roster that names no VM by its
    # instance has no lookup: its own, then, of the scope it starts VMs in, which keeps #1311's
    # check of two rows at two Elastic IPs of one VM (Codex round 7)
    checker = addresses if addresses is not None else lookup(opts, rows, always=True)
    shared = checker.shared if checker is not None else None
    named = checker.named if checker is not None else {}  # its own read's check too (round 8)
    return StartStop(ec2, scope, rows, at_once=opts.start_stopped, log=log, shared=shared,
                     named=named, taken=taken,
                     in_use=lambda row: vm_in_use(runner, host_of(row, addresses), kh),
                     forget=addresses.forget if addresses is not None else None,
                     unread_reasons=UNREAD, halted_in=where, ready=ready,
                     cancelled=cancelled or (lambda: False),
                     sleep=sleep or time.sleep)  # fmt: skip


# -------------------------------------------------------------------------------------- hygiene

#: The rest of a token, and a JWT glued behind it: the parts of `zab.render.redact`'s patterns.
_WORD = "[A-Za-z0-9_-]"
_CHAR = rf"(?:(?!ZULIP_API_KEY[ \t]*=|-u[ \t]|--user[ \t]){_WORD})"
_GLUED_JWT = rf"(?:\.eyJ{_CHAR}++(?:\.{_CHAR}*+)++)?"
_TAIL = _CHAR + "*+" + _GLUED_JWT
#: What `redact` masks, group 1 kept. The bots' rules (`zab.render.redact`, `zab.admin.scrub`)
#: that know a secret by what stands before or around it, and their JWT and AWS rules, are copied
#: word for word, a test holds it: VM text reaches status.py's cells (`first_line`), and these
#: scripts import nothing from `zab` (the review of #380). Those first, as there, since a rule that
#: knows a token by its form could leave its rest (`Bearer sk-….rest`). Not copied: the zuliprc
#: line's, which the last rule here covers.
_SECRET_RES = (
    re.compile(
        r"-----BEGIN (?P<kind>[A-Z ]*)PRIVATE KEY-----"
        r".*?(?:-----END (?P=kind)PRIVATE KEY-----|\Z)",
        re.DOTALL,
    ),
    re.compile(
        r"-----BEGIN PGP PRIVATE KEY BLOCK-----.*?(?:-----END PGP PRIVATE KEY BLOCK-----|\Z)",
        re.DOTALL,
    ),
    re.compile(r"(ZULIP_API_KEY[ \t]*=[ \t]*)[\"']?[A-Za-z0-9]{32}" + _TAIL + "[\"']?"),
    re.compile(r"((?:-u|--user)[ \t]+[\"']?[^\s\"':]+:)[A-Za-z0-9]{32}" + _TAIL),
    re.compile(
        r"((?i:bearer|authorization[^A-Za-z0-9]+(?:b[\\\"']+)?basic)[ \t]+)"
        r"(?=[a-z._~+/=\\-]*[A-Z0-9])"
        r"(?:[A-Za-z0-9._~+/=-]|\\++(?:/|u00(?:2[Bb]|2[Ff]|3[Dd]))){20,}+"
    ),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    re.compile(r"sk-(?:proj-)?[A-Za-z0-9_-]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{50,}"),
    re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}" + _TAIL),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(
        r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?![A-Za-z0-9_-])"
    ),
    re.compile(
        r"((?i:aws_secret_access_key|secretaccesskey|secret_key|sessiontoken)"
        r"[\"']?[ \t]*[:=][ \t]*[\"']?)[A-Za-z0-9/+=]{16,}"
    ),
    re.compile(r"(?<![A-Za-z0-9])((?i:token)[\"']?[ \t]*[:=][ \t]*[\"']?)[A-Za-z0-9/+=]{16,}"),
    # The `key` rules after the AWS ones: they would take 32 characters of an
    # `aws_secret_access_key=` and leave the rest.
    re.compile(r"(?i)(key[\"']?[ \t]*[:=][ \t]*[\"']?)[A-Za-z0-9]{32}(?![A-Za-z0-9])"),
    re.compile(r"(?i)(key\s*=\s*)[A-Za-z0-9]{32}"),
)


#: docs/ADMIN.md §2.7 item 0's characters, as Unicode 15.0 has them: Cc but newline and tab;
#: Cf (bidi controls, zero-width characters, BOM, soft hyphen); Zl and Zp; surrogates; the
#: variation selectors. The admin bots' table (`zab.admin.scrub._INVISIBLE_RANGES`), copied,
#: since these scripts import nothing from `zab`; a test keeps the two equal.
_INVISIBLE_RANGES = (
    (0x0000, 0x0008), (0x000B, 0x001F), (0x007F, 0x009F), (0x00AD, 0x00AD), (0x034F, 0x034F),
    (0x0600, 0x0605), (0x061C, 0x061C), (0x06DD, 0x06DD), (0x070F, 0x070F), (0x0890, 0x0891),
    (0x08E2, 0x08E2), (0x180B, 0x180F), (0x200B, 0x200F), (0x2028, 0x202E), (0x2060, 0x2064),
    (0x2066, 0x206F), (0xD800, 0xDFFF), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFF9, 0xFFFB),
    (0x110BD, 0x110BD), (0x110CD, 0x110CD), (0x13430, 0x1343F), (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A), (0xE0001, 0xE0001), (0xE0020, 0xE007F), (0xE0100, 0xE01EF),
)  # fmt: skip
_INVISIBLE = dict.fromkeys(c for a, b in _INVISIBLE_RANGES for c in range(a, b + 1) if c < 128)
_INVISIBLE_RE = re.compile(
    "[" + "".join(f"{re.escape(chr(a))}-{re.escape(chr(b))}" for a, b in _INVISIBLE_RANGES) + "]+"
)


def strip_invisible(text: str) -> str:
    """§2.7 item 0's strip: each of its characters deleted (`_INVISIBLE_RANGES`). A token one
    of them splits is whole again, so that a pattern can match it before a cut leaves only its
    head. In C either way: `str.translate` for ASCII (2 ms for 4M characters), a class
    otherwise (65 ms, where a loop over characters took 0.43 s)."""
    return text.translate(_INVISIBLE) if text.isascii() else _INVISIBLE_RE.sub("", text)


def redact(text: str) -> str:
    """The SPEC §11.6 patterns, so no VM output or error can echo a token; on the text with
    its invisible characters stripped (`strip_invisible`), as the admin bots' scrubber does."""
    text = strip_invisible(text)
    for pattern in _SECRET_RES:
        text = pattern.sub(lambda m: (m.group(1) if m.lastindex else "") + "[redacted]", text)
    return text


def first_line(text: str, limit: int = 160) -> str:
    """The first non-empty line, for a table cell: stripped of invisible characters and
    redacted (`redact`), and only then shortened, so no cut splits a token they would join. Nor
    does a character among them that `splitlines` takes for a line's end, U+2028 say (#1934)."""
    for line in text.split("\n"):
        line = redact(line).strip()
        if line:
            return line if len(line) <= limit else line[: limit - 1] + "…"
    return ""


def uv_said(text: str) -> str:
    """What a failed uv says in `text` (#1934): its lines from the first that starts `error:`, its
    causes among them, to a `hint:`, joined in one of at most 280 characters (within
    `--auto-result`'s 300 with `uv tool install: `); "" without such a line. Redacted first, as uv
    wrote it: choosing, joining and cutting lines can each part a secret from the label or the end
    that `redact` knows it by. Cut in its middle, as the last cause names the reason."""
    lines = dropwhile(lambda x: not x.startswith("error:"), redact(text).split("\n"))
    said = takewhile(lambda x: not x.startswith("hint:"), map(str.strip, lines))
    line = "; ".join(filter(None, said))
    return line if len(line) <= 280 else f"{line[:93]}…{line[-186:]}"


# ---------------------------------------------------------------------------------- roster etc.


def select_rows(rows: list[dict[str, str]], only: list[str] | None) -> list[dict[str, str]]:
    """The participants (rows with a slug, README.md §4); `--only SLUG` (repeatable) narrows them,
    and an unknown slug is an error."""
    rows = participants(rows)
    if not only:
        return rows
    wanted = {o.lower() for o in only}
    known = {slug_of(r) for r in rows}
    missing = sorted(wanted - known)
    if missing:
        raise ValueError(f"not in the roster: {', '.join(missing)}")
    return [r for r in rows if slug_of(r) in wanted]


#: A kept VM's end in the roster's `keep_until` (docs/ADMIN.md §11.5): a date, at `KEEP_UNTIL_HOUR`
#: UTC that day, or a date and a time in UTC; `t` is read as `T`. The admin bot's grammar reads
#: `!keep-until`'s the same way (`zab.admin.grammar.keep_until_value`, `END_HOUR`): a test keeps
#: the two equal.
KEEP_UNTIL_HOUR = 15
_KEEP_UNTIL_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})(?:[Tt]([0-9]{2}):([0-9]{2}))?", re.ASCII
)


def keep_until_value(text: str) -> str | None:
    """`text` as the roster's `keep_until` holds it, `2026-11-30` or `2026-11-30T15:00`, when it
    names a real date and time; None otherwise."""
    match = _KEEP_UNTIL_RE.fullmatch(text)
    if match is None:
        return None
    year, month, day, hour, minute = match.groups()
    try:
        datetime.datetime(int(year), int(month), int(day), int(hour or 0), int(minute or 0))
    except ValueError:
        return None
    return f"{year}-{month}-{day}" + (f"T{hour}:{minute}" if hour else "")


def read_keep(path: str) -> list[str]:
    """A kept-slugs file (`keep.txt`, docs/ADMIN.md §8.4): one slug per line, `#` comments,
    at least one, none twice."""
    with open(path, encoding="utf-8") as f:
        slugs = [line.split("#", 1)[0].strip().lower() for line in f]
    slugs = [slug for slug in slugs if slug]
    if not slugs or len(set(slugs)) != len(slugs):
        raise ValueError(f"{path}: expected distinct slugs, one per line")
    return slugs


def _id_key(value: str) -> str:
    """A Zulip id as a number when it is ASCII digits, so that `0101` and `101` collide."""
    return str(int(value)) if value.isascii() and value.isdigit() and len(value) <= 18 else value


#: Columns that identify one participant, one VM or one Zulip user: a value shared by two rows
#: would put one person's keys and allowlist on another's VM (PM review of PR #47).
_UNIQUE_COLUMNS: tuple[tuple[str, Callable[[str], str]], ...] = (
    ("slug", str.casefold),
    ("github", str.casefold),
    ("email", str.casefold),
    ("host", str.casefold),
    ("ip", str),  # among the rows reached at it alone: the others', the address they had (#917)
    ("instance", str),  # #917
    ("zulip_user_id", _id_key),
    ("zulip_channel_id", str),
)


#: What two rows with one `ip` usually are, and the fix (#604): EC2 gave an Elastic IP released
#: with one row's VM (a teardown before `teardown.py --roster` cleared it) to another row's.
#: `launch.py --only <that row>` clears the other's, and so does the bot's `!launch <that row>`.
STALE_IP = (
    ". One of them kept an address released with its VM, which EC2 has given to the other's: "
    "launch.py --only <the row whose VM has it> (the bot's !launch) clears the stale one; if both "
    "rows keep it, a deployer corrects the roster"
)


def check_duplicates(rows: list[dict[str, str]]) -> None:
    """Refuse a roster in which two rows share a slug, login, e-mail, host, instance (#917),
    Zulip id or sandbox channel id, or an IP that one of them is reached at: a row with an
    `instance` is reached where EC2 says its instance is (`host_of`), and its `ip` is only the
    address its VM had, which AWS may give another; but a row without one is reached at its
    `ip`, where another's VM may still answer, with its key pinned there too (Codex round 2
    on #1322). So only rows that all have an `instance` may share an `ip`."""
    for column, normalize in _UNIQUE_COLUMNS:
        seen: dict[str, tuple[str, bool]] = {}  # the first row's slug, and whether it has one
        for row in rows:
            value = (row.get(column) or "").strip()
            if not value:
                continue
            key, named = normalize(value), column == "ip" and bool(instance_of(row))
            if key in seen and not (named and seen[key][1]):
                raise ValueError(
                    f"duplicate {column} {value!r}: rows {seen[key][0]} and "
                    f"{slug_of(row) or '?'}" + (STALE_IP if column == "ip" else "")
                )
            seen.setdefault(key, (slug_of(row) or "?", named))


def load_roster(path: str) -> list[dict[str, str]]:
    """`read_roster` plus the duplicate checks: what every admin script starts from."""
    rows = read_roster(path)
    check_duplicates(rows)
    return rows


def load_zuliprc(path: str, data: bytes | None = None) -> tuple[str, str, str]:
    """(site, email, key) from a zuliprc; the key is returned, never logged. `data`: what the
    caller read of the file, and will copy; the file isn't read again.

    A file that doesn't parse, isn't UTF-8 or lacks `[api]`'s site, email or key is a
    ValueError that names the file and says what failed in words of this function's own: a
    parse error by its exception's type, never its text, since configparser's messages quote
    the offending line, which may be `key=…` (#523). It is raised outside the handler, so no
    traceback chains the original. A file that can't be opened is the OSError, which names
    only the path.
    A file that no client can use is a ValueError too (#1489), the scripts' client or that of the
    waker, which gets a copy: its e-mail or key blank or with a space in it, or its site one that
    no request can go to (`_no_site`). Any other is read as it was: a site with a `/` at its end,
    a port, a path, whatever its host's name. An e-mail or a key that starts on the next line
    is one of those, since Zulip strips both; it is returned without that line's end."""
    if data is None:
        data = pathlib.Path(path).expanduser().read_bytes()
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read_file(io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))
    except (configparser.Error, UnicodeDecodeError) as exc:
        why = type(exc).__name__
    else:
        missing = [name for name in ("site", "email", "key") if not cp.has_option("api", name)]
        if missing:
            why = f"no {missing[0]} in [api]" if cp.has_section("api") else "no [api] section"
        else:
            site = cp.get("api", "site").rstrip("/")
            email, key = cp.get("api", "email").strip(), cp.get("api", "key").strip()
            if not site.startswith("https://"):
                why = "the Zulip site must use HTTPS"
            elif _no_site(site):
                why = "the Zulip site is not the address of one"
            elif len(email.split()) != 1:
                why = "the email in [api] is blank, or holds a space"
            elif len(key.split()) != 1:
                why = "the key in [api] is blank, or holds a space"
            else:
                return site, email, key
    raise ValueError(f"{path}: {why}") from None


def _no_site(site: str) -> bool:
    """Whether no request can go to the API of a Zulip at `site`. It is read as the clients read
    it (`ZulipAdmin`, `ZulipClient`), by httpx in the base URL that both make of it. None can go
    when httpx refuses that URL or finds no host in it, when it can't decode the host's name (an
    `xn--` one, which every request does), when the host holds what no host's name may (a space,
    a `<`), when the port is out of range, and when a `?` takes the API's path into the query or
    a `#` cuts it off."""
    import httpx  # lazy: only the scripts that read a zuliprc need it, for their client too

    try:
        url = httpx.URL(site + "/api/v1/")
        host = url.host
    except (httpx.InvalidURL, UnicodeError):  # idna's is the second; both quote the site
        return True
    port = url.port or 443  # as httpx connects: `:0` goes to 443 too
    named = bool(host) and "%" not in host  # httpx escapes what no host may hold
    path = url.raw_path  # with its query: what the clients put a request's path after
    api = path.removesuffix(b"/").endswith(b"/api/v1") and b"?" not in path
    return not (named and 0 < port < 65536 and api)


def run_parallel(
    items: list[T],
    fn: Callable[[T], R],
    *,
    parallel: int,
    on_error: Callable[[T, BaseException], R],
) -> list[R]:
    """Apply `fn` to every item, `parallel` at a time; an exception becomes `on_error(...)`.

    Results keep the input order, so one VM's failure never hides another's row (README.md §2, §3).
    """

    def guarded(item: T) -> R:
        try:
            return fn(item)
        except Exception as exc:  # per-row isolation is the point
            return on_error(item, exc)

    if parallel <= 1 or len(items) <= 1:
        return [guarded(item) for item in items]
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        return list(pool.map(guarded, items))


def save_changes(path: str, text: str) -> None:
    """What a dry run found, for its plan's apply to read (`approved`): `roster_sync.py`'s list
    of changes, `zulip_provision.py`'s refused rows; in the plan's own `runs/P-n/` (0700), 0600,
    replaced atomically, never through a link."""
    target = pathlib.Path(path)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, target)


def approved(path: str) -> str:
    """What the last dry run of this plan wrote (`save_changes`): for a verb hashed on its dry
    run, the apply's recheck's, which the runner checked against the approved plan's hash."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, encoding="utf-8") as f:
        return f.read()


def format_table(headers: list[str], rows: list[list[str]]) -> str:
    """A plain fixed-width table for the terminal (and for pasting into Zulip as code). No line
    ends in blanks: they would make each as long as the longest, and a post, which shows a
    result's end alone when it is long, holds fewer rows for them (#1648)."""
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    line = "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    sep = "  ".join("-" * w for w in widths)
    body = ["  ".join(c.ljust(widths[i]) for i, c in enumerate(r)) for r in rows]
    return "\n".join(text.rstrip() for text in [line, sep, *body])
