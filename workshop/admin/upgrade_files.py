#!/usr/bin/env python3
"""`upgrade_files.py`: the bot's side of `!upgrade-files` (#993; the design's §5, §6; its request
file and Caddy path: docs/ADMIN.md §1.3 and §4).

The admin server's global bot runs it, as `zab-admin`, with every value from the approved
command and admin.toml (`zab.admin.upgradefiles`), never typed text:

    upgrade_files.py --plan P-42 --release v0.2.24 --files-url https://files.example.org \\
      --opt /opt/zab-admin --requests /var/lib/zab-files-request [--dry-run]

It holds no key and reaches the files host by HTTPS alone: it serves a request, which the host's
update helper reads (`workshop/adminserver/files-host/update.py`), and reads the host's status.

- **`--dry-run`, the plan:** the release must be the one this server runs, with the commit and
  `files_tree` its own deploy record names (`/opt/zab-admin/deploys.jsonl`); the host must
  answer `/_zab/update/status.json`, have no update under way, and run another `files_tree`
  (the same: nothing to change, `NOTHING`). It prints both releases, commits and trees and the
  host's last phase, which the plan is hashed on whole: a host that changes before the approval
  makes the plan STALE (the runner runs the dry run again before the apply).
- **The apply:** the request, `request.json` in `--requests` (0644, a hard link, never over
  another plan's; a SIGTERM withdraws it too; ADMIN §1.3), which the admin
  server's Caddy serves at `/_zab/files-host/request.json`: `version`, `host`, `plan`, `nonce`,
  `release`, `commit`, `files_tree`, `expires` (`TTL` ahead; the helper takes 30 minutes at
  most). Then the host's status every `POLL` seconds, at most `WAIT`: each new phase of this
  plan's is printed, a line the runner's progress message shows (`runner.PROGRESS`: an edit a
  minute at most, 19 in all). At the plan's end, for `done`, it checks for itself that the host
  serves `files.css` and that its status names the commit and files_tree. The request is
  withdrawn, whatever happened, when it is still this apply's (its nonce).

What it prints of the host's status has passed a pattern each: a release name, hex, a plan's
name, a phase in the helper's words, or `UNREAD` for one in other words, never refused, so that
no phase locks out the next plan. Each read of the status ends within `STATUS_SECONDS`.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import fcntl
import json
import os
import pathlib
import re
import secrets
import signal
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

NOTHING = 3  # the host runs that files_tree already: the admin bot's `actions.NOTHING` (#708)
POLL, WAIT = 30.0, 1200.0  # the design's §5: every 30 s, for 20 minutes at most
TTL = datetime.timedelta(minutes=25)  # the request's `expires`: within the helper's 30 minutes
STATUS_BYTES, STATUS_SECONDS = 65536, 20
#: The phases a run of the helper says as it goes (switch.IN_PROGRESS, switch.CHECKED).
UNDER_WAY = ("checking the request", "staging", "testing the staged release", "switching",
             "checked; the first checks pending")  # fmt: skip
_PLAN = re.compile(r"P-[1-9][0-9]{0,8}", re.ASCII)
_VERSION = re.compile(r"v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:rc[0-9]{1,6})?", re.ASCII)
_COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", re.ASCII)
_SHA256 = re.compile(r"[0-9a-f]{64}", re.ASCII)
#: A phase it shows: `rolled back: OSError`, `rolled back: the selftest didn't start`. One that
#: fails it is shown as UNREAD, never refused: a phase a later helper writes locks nothing out.
_PHASE = re.compile(r"[a-z][A-Za-z0-9 :;(),._'-]{0,99}", re.ASCII)
UNREAD = "(a phase this server doesn't read)"
_URL = re.compile(r"https?://([A-Za-z0-9.-]{1,253})(?::[0-9]{1,5})?", re.ASCII)


class Failed(Exception):
    """One line: why the plan can't be made, or the apply can't go on."""


def _terminated(signum: int, frame: Any) -> None:
    raise SystemExit(128 + signum)  # the finally clauses run: the request is withdrawn


def running(opt: pathlib.Path) -> str:
    """The release this server runs, as `current` names it."""
    name = os.path.basename(os.path.realpath(opt / "current"))
    if not _VERSION.fullmatch(name):
        raise Failed(f"{opt}/current names no release")
    return name


def deployed(opt: pathlib.Path, version: str) -> tuple[str, str]:
    """The commit and files_tree deploy.sh's record names for `version`: its last bootstrap or
    upgrade to it; Failed when none does, or names no files_tree (an install before #993). Each
    line is read as deploy.sh's `RECORDED_PY` and `zab.admin.upgradehelper.deployed` read it, the
    plan helper's read of the same record (#1462 item 6): UTF-8 alone, a byte that isn't stopping
    the read; lines as a text file splits them; a line holding a `[`, or other than one `{`,
    skipped before any parse, deploy.sh writing none; and one that doesn't parse, a record an
    append cut short or nested too deep among them, skipped."""
    found: dict[str, Any] = {}
    try:
        with (opt / "deploys.jsonl").open(encoding="utf-8") as f:
            for line in f:
                if "[" in line or line.count("{") != 1:
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if (
                    isinstance(record, dict)
                    and record.get("version") == version
                    and record.get("event") in ("bootstrap", "upgrade")
                ):
                    found = record
    except OSError as exc:
        raise Failed(f"{opt}/deploys.jsonl: {exc.strerror}") from None
    commit, tree = found.get("commit"), found.get("files_tree")
    if not (isinstance(commit, str) and _COMMIT.fullmatch(commit)):
        raise Failed(f"this server's deploy record names no commit for {version}")
    if not (isinstance(tree, str) and _SHA256.fullmatch(tree)):
        raise Failed(
            f"this server's deploy record names no files_tree for {version}: it was installed "
            "by a deploy.sh before #993; deploy a release from #993 on first"
        )
    return commit, tree


class _Deadline(BaseException):
    """STATUS_SECONDS ran out: a BaseException, so that no `except` of the read takes it."""


def _late(signum: int, frame: Any) -> None:
    raise _Deadline


def _get(url: str) -> tuple[int, bytes]:
    """A GET with no proxy and no redirect followed: the status and at most STATUS_BYTES, all
    within STATUS_SECONDS (an alarm: a host that trickles its answer holds no poll longer).
    As `update.read_request`: the deadline is caught outside, wherever it fired, an except
    clause included; an alarm set before is put back, less the time spent (#1125's review 2)."""

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    started = time.monotonic()
    previous = signal.signal(signal.SIGALRM, _late)
    before, _interval = signal.setitimer(signal.ITIMER_REAL, STATUS_SECONDS)
    try:
        try:
            with opener.open(url, timeout=STATUS_SECONDS) as answer:
                return answer.status, answer.read(STATUS_BYTES + 1)
        except urllib.error.HTTPError as exc:
            return exc.code, b""
        except Exception:  # no answer, or a malformed one: in no words of the host's
            return 0, b""
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
    except _Deadline:
        return 0, b""
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        if before:
            signal.setitimer(signal.ITIMER_REAL, max(before - (time.monotonic() - started), 1e-3))


def status(files_url: str) -> dict[str, Any]:
    """The files host's status, each value through its pattern; Failed with fixed words."""
    code, body = _get(f"{files_url}/_zab/update/status.json")
    if code == 404:
        raise Failed(
            "the files host has no update helper yet: its one-time bootstrap first "
            "(workshop/files/README.md, The in-band update's bootstrap)"
        )
    if code != 200 or len(body) > STATUS_BYTES:
        raise Failed(f"the files host doesn't answer {files_url}/_zab/update/status.json")
    try:
        found = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        found = None
    run = found.get("running") if isinstance(found, dict) else None
    version = found.get("version") if isinstance(found, dict) else None
    if type(version) is not int or version != 1 or not isinstance(run, dict):
        raise Failed("the files host's status is not one this server reads")
    assert isinstance(found, dict)
    phase = found.get("phase")
    if not (isinstance(phase, str) and _PHASE.fullmatch(phase)):
        phase = UNREAD  # shown, never refused (#1125's review, N1)
    out = {"plan": found.get("plan"), "phase": phase}
    out.update({k: run.get(k) for k in ("release", "commit", "files_tree")})
    checks = {"release": _VERSION, "commit": _COMMIT, "files_tree": _SHA256, "plan": _PLAN}
    for key, pattern in checks.items():
        value = out[key]
        if not (isinstance(value, str) and (value == "" or pattern.fullmatch(value))):
            raise Failed(f"the files host's status has a {key} this server doesn't read")
    return out


def check(args: argparse.Namespace) -> tuple[str, str, dict[str, Any]]:
    """The plan's checks (module doc); the commit, the files_tree and the host's status."""
    opt = pathlib.Path(args.opt)
    runs = running(opt)
    if args.release != runs:
        raise Failed(
            f"{args.release} is not the release this server runs ({runs}): !upgrade-files "
            "installs on the files host what the server runs; !upgrade-server it first"
        )
    commit, tree = deployed(opt, runs)
    host = status(args.files_url)
    if host["phase"] in UNDER_WAY:
        raise Failed(f"an update is under way on the files host ({host['phase']}): wait for it")
    if host["phase"] == "broken":
        raise Failed("the files host says it is broken: break-glass SSH (workshop/files/README.md)")
    return commit, tree, host


def describe(args: argparse.Namespace, commit: str, tree: str, host: dict[str, Any]) -> str:
    last = f"{host['plan']}: {host['phase']}" if host["plan"] else host["phase"]
    return "\n".join([
        f"!upgrade-files {args.release} on {args.files_url}",
        f"the admin server runs {args.release}: commit {commit}, files_tree {tree}",
        f"the files host runs {host['release'] or '(unrecorded)'}: commit "
        f"{host['commit'] or '(unrecorded)'}, files_tree {host['files_tree'] or '(unrecorded)'};"
        f" its last plan: {last}",
        "Once approved, the files host fetches that release from the public repository, checks "
        "its signature against its own allowed_signers, its commit and files_tree against "
        "these, stages and tests it, switches, and rolls back by itself if a check fails.",
    ])  # fmt: skip


def plan(args: argparse.Namespace) -> int:
    commit, tree, host = check(args)
    print(describe(args, commit, tree, host))
    if host["files_tree"] == tree:
        print("The files host runs that files_tree already: nothing to change.")
        return NOTHING
    return 0


def left(target: pathlib.Path) -> bool:
    """Whether a request there is one an apply killed (SIGKILL, a reboot) left: expired, or,
    unreadable, older than TTL. An unexpired one is a live plan's (#1125's Codex review)."""
    try:
        found = json.loads(target.read_text(encoding="utf-8"))
        when = datetime.datetime.strptime(found["expires"], "%Y-%m-%dT%H:%M:%SZ")
        return when.replace(tzinfo=datetime.UTC) < datetime.datetime.now(datetime.UTC)
    except (OSError, ValueError, KeyError, TypeError):
        try:
            return time.time() - target.stat().st_mtime > TTL.total_seconds()
        except OSError:
            return True


@contextlib.contextmanager
def locked(target: pathlib.Path) -> Iterator[None]:
    """`target`'s directory's `.lock`, held: the check, a reclaim and the link of `serve`, and
    the check and unlink of `withdraw`, each one step against another apply's (#1125's Codex,
    round 3). Caddy serves `request.json` alone, never the lock."""
    fd = os.open(target.with_name(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def serve(target: pathlib.Path, body: dict[str, Any]) -> None:
    """The request at `target`, 0644, whole at once: a hard link of a file written beside it,
    which fails when any request is there, so never over another plan's live one, by itself
    (#1125's review, N4). One an apply that was killed left, expired, is withdrawn first, under
    `locked`, so that two applies never both reclaim it."""
    with locked(target):
        _serve(target, body)


def _serve(target: pathlib.Path, body: dict[str, Any]) -> None:
    new = target.with_name(f"request.{os.getpid()}.{secrets.token_hex(4)}.new")
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            os.fchmod(f.fileno(), 0o644)  # Caddy reads it; the bot's UMask=0077 makes it 0600
            json.dump(body, f, ensure_ascii=True)
        try:
            os.link(new, target)
        except FileExistsError:
            if not left(target):
                raise Failed(
                    f"{target} is there already: another plan's request is served"
                ) from None
            target.unlink(missing_ok=True)
            print("an expired request, which an apply that was killed left, is withdrawn")
            os.link(new, target)  # another apply's, linked meanwhile: FileExistsError, refused
    except FileExistsError:
        raise Failed(f"{target} is there already: another plan's request is served") from None
    finally:
        new.unlink(missing_ok=True)


def withdraw(target: pathlib.Path, nonce: str) -> None:
    """The request at `target` removed, when it is this apply's (its nonce): never another's."""
    with locked(target):
        _withdraw(target, nonce)


def _withdraw(target: pathlib.Path, nonce: str) -> None:
    try:
        found = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(found, dict) and found.get("nonce") == nonce:
        target.unlink(missing_ok=True)


def apply(args: argparse.Namespace) -> int:
    commit, tree, host = check(args)
    if host["files_tree"] == tree:
        print("The files host runs that files_tree already: nothing was asked of it.")
        return 0
    name = _URL.fullmatch(args.files_url).group(1)  # main() checked it
    expires = datetime.datetime.now(datetime.UTC) + TTL
    body = {"version": 1, "host": name, "plan": args.plan, "nonce": secrets.token_hex(16),
            "release": args.release, "commit": commit, "files_tree": tree,
            "expires": f"{expires:%Y-%m-%dT%H:%M:%SZ}"}  # fmt: skip
    target = pathlib.Path(args.requests) / "request.json"
    # SIGTERM (the runner's, at a timeout or a stop) withdraws the request too (Codex, #1125);
    # set before the request is, and put back after it is withdrawn (#1125's review, N3)
    previous = signal.signal(signal.SIGTERM, _terminated)
    said, phase = "", ""
    try:
        serve(target, body)
        print(f"the request is served for the files host, {name}; it reads it within a minute")
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            time.sleep(POLL)
            try:
                host = status(args.files_url)
            except Failed as exc:
                said = str(exc)
                continue
            if host["plan"] != args.plan:
                continue
            if host["phase"] != phase:
                phase = host["phase"]
                print(f"the files host: {phase}")
            if phase not in UNDER_WAY:
                break
        else:
            last = f"; it last said: {phase}" if phase else ""  # #1125's review, N5
            print(f"no answer: the files host said no end of {args.plan} within {WAIT:.0f} s"
                  + last + (f" ({said})" if said else ""))  # fmt: skip
            if phase:
                print("it may still be at work: its status says how it ends, and the next "
                      "!upgrade-files waits for it")  # fmt: skip
            return 1
    finally:
        try:
            withdraw(target, body["nonce"])  # whatever happened
        finally:
            signal.signal(signal.SIGTERM, previous)
    if phase == "ready":  # only a broken run's recovery says ready with a plan (#1125, N3)
        print(f"broken: the files host's run of {args.plan} was broken, and its next run found "
              "it whole and checked: it runs its release as before; see its journal "
              "(journalctl -u zab-files-update)")  # fmt: skip
        return 1
    if phase != "done":
        print(f"{phase}: see the files host's journal (journalctl -u zab-files-update)")
        return 1
    code, _ = _get(f"{args.files_url}/_zab/static/files.css")
    if code != 200 or (host["commit"], host["files_tree"]) != (commit, tree):
        print(f"done, says the files host, but files.css answers {code} or its status names "
              "another commit: look before trusting it")  # fmt: skip
        return 1
    print(f"done: the files host runs {args.release}, commit {commit}, files_tree {tree}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="upgrade_files.py", description=__doc__.split("\n\n")[0])
    for flag in ("plan", "release", "files-url", "opt", "requests"):
        p.add_argument(f"--{flag}", required=True)
    p.add_argument("--dry-run", action="store_true", help="the plan: the checks, no request")
    args = p.parse_args(argv)
    args.files_url = args.files_url.rstrip("/")
    checks = ((_PLAN, args.plan), (_VERSION, args.release), (_URL, args.files_url))
    if not all(pattern.fullmatch(value) for pattern, value in checks):
        print("upgrade_files.py: --plan, --release or --files-url is malformed", file=sys.stderr)
        return 2
    try:
        return plan(args) if args.dry_run else apply(args)
    except (Failed, OSError) as exc:
        print(f"upgrade_files.py: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
