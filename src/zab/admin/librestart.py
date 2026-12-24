"""Library updates into the zab units, at the bots' quiet moment (docs/ADMIN.md §1.9; #1186).

needrestart restarts no zab unit itself (`workshop/adminserver/needrestart.conf`, which deploy.sh
installs). The bots take an update up instead, with no privilege of their own:

- **Due** (`due`): apt's newest run that upgraded, reinstalled, downgraded or removed a package
  ended (`/var/log/apt/history.log`, 0644, and the month before, `history.log.1.gz`: `upgraded`;
  a library replaced by another package is the old one's removal, #1226) after
  the oldest start of the long-running zab units that run (`systemctl show`'s
  `ActiveEnterTimestamp`, which any user may read: `units`). An upgrade that touched none of
  their libraries costs one restart at a quiet moment, which is harmless. While apt runs (a
  `Start-Date` with no `End-Date` yet), nothing is due.
- **A look** every `EVERY`, the first `FIRST` after the bots' start; while one is due, a round at
  the first quiet moment, at most once in `GAP`, unattended-upgrades' own pace:
- **Quiet** (`Planning.hold_round`): no plan being planned, approved or applying, none handed to
  the runner, no task of the planner's (a request or a `!status` until its answer is posted),
  no tick (a month-end warning DM), no disk growing. Under the hold, apt's history is read
  again: an apt run under way, or `apt-daily-upgrade.service` active (unattended-upgrades runs
  its upgrades as several apt runs), or no answer on whether it is, defers the round, and units
  all started since skip it.
  The round then holds every
  workshop, as `!upgrade-server`'s apply does (§2.4 step 5): an approval is answered `busy:`, and
  no month-end run or disk growth starts. A plan may still be requested and planned.
- **The others:** the bot rewrites `restart-request` in its state, which starts
  `zab-admin-restart.service` (root, one fixed `systemctl try-restart` of the collector, the
  console, the waker and the starter's service). Each of them that ran before and is active
  under another `InvocationID` after was restarted (the waker catches up on what it missed
  meanwhile, §1.2). The bot waits until each has, `RUN_WAIT` at most; one that hasn't by then
  wasn't. It
  never reads the oneshot's own state: a oneshot that ended well may be unloaded, its
  properties gone.
- **The record:** a `lib_restart` audit record (§2.8), with when apt last upgraded, the units
  that ran from before it, those restarted and those not, `bots`, whether the bots restart, and
  `at`, the round's time; and the log's line.
- **The bots:** when the bot itself started before that upgrade, it restarts itself (SIGTERM,
  then systemd's `Restart=always`), as after a `!new-workshop` (§2.9), still holding every
  workshop, once quiet again (a request or a `!status` made during the round, which the restart
  would cut), `SETTLE` at most. Past it, the hold ends, and the bots restart at the next quiet
  moment (`bots_due`), with no round. Otherwise the hold ends with the round.

A round whose units didn't all restart within `RUN_WAIT` is recorded so (`incomplete`), and
counts for `GAP` as any. Each round's record is read back at the bots' start (`observe`), so a
restart keeps `GAP`.
"""

from __future__ import annotations

import asyncio
import fcntl
import gzip
import json
import logging
import os
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zab.admin.runner import TIMEOUT

if TYPE_CHECKING:
    from zab.admin.bot import AdminServer
    from zab.admin.planning import Planning

LOG = logging.getLogger(__name__)
EVENT = "lib_restart"
SYSTEMCTL = "/usr/bin/systemctl"
BOT = "zab-admin-bot.service"
#: What `zab-admin-restart.service` restarts (its ExecStart, which a test keeps equal).
OTHERS = (
    "zab-admin-collector.service",
    "zab-console.service",
    "zab-waker.service",
    "zab-admin-starter.service",
)
UNITS = (BOT, *OTHERS)
#: unattended-upgrades' own unit: its upgrades are several apt runs, with gaps between them.
APT_UNIT = "apt-daily-upgrade.service"
HISTORY = Path("/var/log/apt/history.log")  # and its month before, `.1.gz` (logrotate's)
REQUEST = "restart-request"  # in the bots' state; tmpfiles.conf makes it
FIRST, EVERY, POLL = 300.0, 1800.0, 30.0  # seconds: the first look, between looks, between tries
GAP = 86400.0  # at most one round a day
#: The bots' restart waits this long at most for quiet: past `!status`'s timeout, 15 minutes
#: (`runner.TIMEOUT`), with room for its answer.
SETTLE = TIMEOUT + 60.0
RUN_WAIT = 300.0  # for the others' restarts: four at once, each a stop and a start
RUN_POLL = 1.0
STALE_RUN = 3600.0  # an apt run with no End-Date this old was cut: counted as ended
SHOW_SECONDS = 30.0
#: The changes in an apt run that replace or remove a package's files: a library replaced by
#: another package is the new one's `Install:` and, when the old package is removed, the old
#: one's `Remove:` or `Purge:` (#1226). A package installed anew that takes over another's files
#: with `Replaces:`, and leaves the other installed, can log only its `Install:`, not counted
#: (Codex on #1245); an upgrade that does so logs `Upgrade:`, which is.
CHANGES = ("Upgrade:", "Reinstall:", "Downgrade:", "Remove:", "Purge:")
RUNNING = ("active", "activating", "reloading")
#: A unit's ActiveState once it has restarted: not `activating`, which a unit waiting to retry
#: a failed start (`auto-restart`) shows too (Codex round 1 on #1211).
RESTARTED = ("active", "reloading")
APT_RUNS = "apt runs"  # `upgraded`'s answer while an apt run has no End-Date yet

Run = Callable[..., subprocess.CompletedProcess]


def _apt_time(text: str) -> float | None:
    """apt's `2026-12-04  06:14:52`, in the server's local time, as apt writes it."""
    try:
        return time.mktime(time.strptime(" ".join(text.split()), "%Y-%m-%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return None


def upgraded(history: Path = HISTORY, now: float | None = None) -> float | str | None:
    """When apt's newest run that changed a package's files (`CHANGES`) ended, from the history
    and its month before; `APT_RUNS` while the newest run has no end yet, unless it started
    `STALE_RUN` ago (cut: counted as ended at its start); None for none."""
    texts = []
    for path in (Path(f"{history}.1.gz"), history):  # the older first
        try:
            data = path.read_bytes()
            texts.append((gzip.decompress(data) if path.suffix == ".gz" else data).decode())
        except (OSError, EOFError, gzip.BadGzipFile, UnicodeDecodeError):
            continue
    newest: float | None = None
    start: float | None = None  # the start of a run with no end yet
    changed = False
    for line in "\n".join(texts).splitlines():
        if line.startswith("Start-Date:"):
            start, changed = _apt_time(line.removeprefix("Start-Date:")) or 0.0, False
        elif line.startswith(CHANGES):
            changed = True
        elif line.startswith("End-Date:"):
            at = _apt_time(line.removeprefix("End-Date:")) or start
            if changed and at is not None and (newest is None or at > newest):
                newest = at
            start = None
    if start is not None:  # the newest run has no end
        if (time.time() if now is None else now) - start < STALE_RUN:
            return APT_RUNS
        if changed and (newest is None or start > newest):
            newest = start
    return newest


def units(
    run: Run = subprocess.run, names: tuple[str, ...] = UNITS
) -> dict[str, tuple[str, float, str]]:
    """Each unit's ActiveState, ActiveEnterTimestamp (Unix seconds, 0 for none) and InvocationID,
    as `systemctl show` gives them to any user; {} when it can't say."""
    argv = [SYSTEMCTL, "show", "--timestamp=unix", "-p", "ActiveState",
            "-p", "ActiveEnterTimestamp", "-p", "InvocationID", *names]  # fmt: skip
    try:
        done = run(argv, capture_output=True, text=True, timeout=SHOW_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    blocks = done.stdout.strip("\n").split("\n\n")
    if done.returncode != 0 or len(blocks) != len(names):
        return {}
    found = {}
    for name, block in zip(names, blocks, strict=True):
        fields = dict(line.partition("=")[::2] for line in block.splitlines())
        entered = fields.get("ActiveEnterTimestamp", "").removeprefix("@")
        try:
            at = float(entered) if entered else 0.0
        except ValueError:
            at = 0.0
        found[name] = (fields.get("ActiveState", ""), at, fields.get("InvocationID", ""))
    return found


def outdated(states: dict[str, tuple[str, float, str]], upgrade: float) -> list[str]:
    """The units that run, and started before `upgrade`."""
    return [u for u, (state, at, _) in states.items() if state in RUNNING and at < upgrade]


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _epoch(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return None


class Rounds:
    """The bots' look at apt's history and the units' starts, and their round (module doc)."""

    def __init__(
        self, server: AdminServer, *, history: Path = HISTORY, command: Run = subprocess.run
    ) -> None:
        self.server, self.history, self.command = server, history, command
        self.request = Path(server.paths.state, REQUEST)
        self.last: float | None = None  # the last round's time, from the audit log at start
        self.upgrade: float | None = None  # the upgrade a look found due
        self.bots_due = False  # a round's bots' restart that found no quiet within SETTLE
        self.apt_unknown = False  # systemctl gave no state of `APT_UNIT`: said once (#1226)

    def observe(self, record: dict[str, Any]) -> None:
        """A `lib_restart` record: a round, whatever its outcome, at its `at`."""
        at = _epoch(record.get("at"))
        if record.get("event") == EVENT and at is not None:
            self.last = at if self.last is None else max(self.last, at)

    async def run(self) -> None:
        """A look every `EVERY`, the first `FIRST` after the start, none within `GAP` of the
        last round; while one is due, a round at the first quiet moment. A failure is logged,
        and the next try comes `POLL` later."""
        await asyncio.sleep(FIRST)
        look_at = 0.0
        while True:
            try:
                now = self.server.clock()
                due = now >= look_at or now < look_at - EVERY  # a clock set back looks at once
                if due and self.may(now):
                    look_at = now + EVERY
                    self.upgrade = await self.look()
                planner = self.server.planner
                if self.bots_due and planner is not None and planner.restart is not None:
                    if planner.hold_round():  # quiet: nothing to wait for any more
                        LOG.info("library updates: the bots restart to load theirs")
                        self.bots_due = False
                        planner.restart()
                if self.upgrade is not None and self.may(now) and planner is not None:
                    if planner.hold_round():
                        upgrade, self.upgrade = self.upgrade, None
                        await self.round(upgrade)
            except Exception as exc:
                LOG.warning("library updates: a look failed (%s)", type(exc).__name__)
            await asyncio.sleep(POLL)

    def may(self, now: float) -> bool:
        """No round within `GAP` of the last, unless the clock was set back past it."""
        return self.last is None or not 0 <= now - self.last < GAP

    async def look(self) -> float | None:
        """The upgrade that a running unit started before, if any (`due`)."""
        upgrade = await asyncio.to_thread(upgraded, self.history, self.server.clock())
        if not isinstance(upgrade, float) or await self.apt_runs():
            return None
        states = await asyncio.to_thread(units, self.command)
        if not states:
            LOG.warning("library updates: systemctl can't say when the units started")
            return None
        return upgrade if outdated(states, upgrade) else None

    async def round(self, upgrade: float) -> None:
        """The round, holding every workshop (module doc): the oneshot's restart, the record,
        then the bots' own restart or the hold's end."""
        planner = self.server.planner
        assert planner is not None
        restarting = False
        try:
            # afresh, under the hold (Codex round 1 on #1211): the look may be half an hour old
            fresh = await asyncio.to_thread(upgraded, self.history, self.server.clock())
            if fresh == APT_RUNS or await self.apt_runs():  # the round waits for apt's end
                self.upgrade = upgrade
                return
            if isinstance(fresh, float):
                upgrade = max(upgrade, fresh)
            before = await asyncio.to_thread(units, self.command)
            if not before:  # nothing to tell restarts by: no round, and the next look decides
                LOG.warning("library updates: systemctl can't say when the units started")
                return
            if not outdated(before, upgrade):  # restarted since, each: nothing to do
                return
            fields: dict[str, Any] = {"upgraded": _iso(upgrade)}
            fields["outdated"] = outdated(before, upgrade)
            ran = [u for u in OTHERS if before.get(u, ("",))[0] in RUNNING]
            restarted = await self.restart(ran, before)
            bots = BOT in fields["outdated"]
            outcome = "restarted" if len(restarted) == len(ran) else "incomplete"
            fields |= {"outcome": outcome, "restarted": restarted}
            fields |= {"unchanged": [u for u in ran if u not in restarted], "bots": bots}
            self.last = self.server.clock()
            fields["at"] = _iso(self.last)
            await self.server.audit(EVENT, **fields)
            LOG.info("library updates: %s", _said(fields))
            if not bots:
                return
            if planner.restart is None:
                LOG.warning("library updates: restart the bots to load theirs")
                return
            deadline = time.monotonic() + SETTLE
            while not planner.quiet(holding=True):  # a request made meanwhile, a `!status`
                if time.monotonic() >= deadline:  # left for the next quiet moment
                    LOG.info("library updates: the bots restart at the next quiet moment")
                    self.bots_due = True
                    return
                await asyncio.sleep(RUN_POLL)
            LOG.info("library updates: the bots restart to load theirs")
            restarting = True
            planner.restart()
        finally:
            if not restarting:
                planner.release_round()

    async def restart(self, ran: list[str], before: dict[str, tuple[str, float, str]]) -> list[str]:
        """The others' restart, asked by a rewrite of the request: those of `ran` that run under
        another InvocationID than `before`, once all of them do, or `RUN_WAIT` on."""
        await asyncio.to_thread(self._ask)
        deadline, restarted = time.monotonic() + RUN_WAIT, []
        while len(restarted) < len(ran) and time.monotonic() < deadline:
            await asyncio.sleep(RUN_POLL)
            after = await asyncio.to_thread(units, self.command, OTHERS)
            restarted = [u for u in ran if u in after and after[u][0] in RESTARTED
                         and after[u][2] not in ("", before[u][2])]  # fmt: skip
        return restarted

    async def apt_runs(self) -> bool:
        """Whether unattended-upgrades runs now (`APT_UNIT` active): between two of its apt runs
        the history shows none under way. A query that fails, or gives no ActiveState, counts as
        running, so that the round waits (#1226); logged once until systemctl answers again."""
        found = await asyncio.to_thread(units, self.command, (APT_UNIT,))
        state = found.get(APT_UNIT, ("",))[0]
        if not state:
            if not self.apt_unknown:
                LOG.warning("library updates: systemctl can't say whether %s runs: deferred",
                            APT_UNIT)  # fmt: skip
            self.apt_unknown = True
            return True
        self.apt_unknown = False
        return state in RUNNING

    def _ask(self) -> None:
        """The request rewritten in place: its close after the write starts the oneshot."""
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC
        fd = os.open(self.request, flags, 0o600)
        try:
            os.write(fd, f"{_iso(self.server.clock())}\n".encode("ascii"))
        finally:
            os.close(fd)


#: A deployer's restart's hold (#1298; `zab.admin.inflight --hold`, which names them too): its
#: request, `{"version": 1, "id": "<hex>", "until": <Unix seconds>}`, and the bot's answer,
#: `{"version": 1, "id": "<the request's>", "held": true|false}`, in the bots' state; and the
#: lock by which a check knows that the running bot holds (#1325's Codex, round 5).
HOLD_REQUEST, HOLD_ANSWER, HOLD_CAPABLE = "hold-request", "hold-answer", "hold.capable"
HOLD_LOCK = "hold.lock"  # a check's, while it asks; the bot's, for an instant, to retire one
HOLD_POLL = 1.0
#: How long a bot holds when it can't read the request at its start, where the last process may
#: have answered `held` (#1341's Codex): as long as a request can last, its check's longest wait
#: (`inflight --wait`, 7200 s at most) and `GRACE` (round 4); a read ends it sooner
HOLD_DOUBT = 7200.0 + 600.0
#: The stop's tries at removing the request it held for, `CLOSE_PAUSE` s apart: a check that
#: refuses another's hold holds `hold.lock` for an instant (#1356 item 2, as `--withdraw` does)
CLOSE_TRIES, CLOSE_PAUSE = 30, 0.1
#: How long the stop asks systemd whether it stops the bot's unit (`_why_kept`)
STOP_SHOW_SECONDS = 5.0


def _regular(path: Path) -> bytes:
    """`path`'s bytes, opened without waiting, never through a link, and only as a regular file:
    a FIFO there is an OSError, never a start that hangs before any listener (#1356 item 17)."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path.name} is not a regular file")
        with os.fdopen(os.dup(fd), "rb") as f:
            return f.read()
    finally:
        os.close(fd)


def _read_json(path: Path, *, strict: bool = False) -> dict[str, Any] | None:
    """A request's or an answer's JSON; None for none, or one out of shape. `strict`: an I/O
    error but a missing file raises, so that a look that can't read the request keeps the hold
    as it is, and the next one reads it again (#1325's Codex, round 3)."""
    try:
        found = json.loads(_regular(path).decode("utf-8"))  # as read_text read it: no BOM
    except FileNotFoundError:
        return None
    except OSError:
        if strict:
            raise
        return None
    except ValueError:
        return None
    return found if isinstance(found, dict) and found.get("version") == 1 else None


#: `bot --check`'s tries at a shared lock on `hold.capable`, `CAPABLE_PAUSE` s apart: a check's
#: probe holds it exclusively for an instant (`inflight._locked`)
CAPABLE_TRIES, CAPABLE_PAUSE = 10, 0.1


def _shared(fd: int) -> bool:
    """Whether a shared lock on `fd`'s file is taken within `CAPABLE_TRIES` tries: the bot's own
    is shared, so only another's exclusive lock refuses it."""
    for tried in range(CAPABLE_TRIES):
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if tried + 1 < CAPABLE_TRIES:
                time.sleep(CAPABLE_PAUSE)
    return False


def capable_problem(state: str | Path) -> str:
    """Why this process can't take `hold.capable` as the bot does (`Holds.capable`), or "": for
    `bot --check`, so that a deployer sees a bot that holds nothing for a restart (#1337). A
    missing file is none: the bot makes it at its start. One that can't be opened stops a
    deploy's or a hand restart's check (`inflight.capable`); one the bot can't take, they check
    without a hold (#1356 item 4). A lock held on it (`CAPABLE_TRIES`, `CAPABLE_PAUSE` apart),
    longer than the instant of a check's probe, is said too: the bot's start waits for it,
    answering nothing meanwhile (#1422, from #1377's Codex at 91c7a013)."""
    why, fd, locked = "", -1, False
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC  # no wait on a FIFO
    try:  # (#1356 item 3)
        fd = os.open(Path(state, HOLD_CAPABLE), flags)
    except FileNotFoundError:  # the bot makes it at its start, where it can write
        why = "" if os.access(state, os.W_OK) else "PermissionError"
    except OSError as exc:
        return (
            f"hold.capable can't be read ({type(exc).__name__}): a deploy's or a hand restart's "
            "check stops at once, asking nothing (ADMIN §2.4 step 6)"
        )
    try:
        if fd >= 0 and not stat.S_ISREG(os.fstat(fd).st_mode):  # which the bot's open refuses
            why = "not a regular file"  # (#1341's Codex, round 4; #1356 item 3)
        elif fd >= 0:
            locked = not _shared(fd)  # a check's probe holds it for an instant: waited out
    except OSError as exc:
        why = type(exc).__name__
    finally:
        if fd >= 0:
            os.close(fd)
    if locked:
        return (
            "hold.capable is held locked by another process (a check's probe stopped, say): the "
            "bot's start waits for it, answering nothing meanwhile (ADMIN §2.4 step 6)"
        )
    if not why:
        return ""
    return (
        f"hold.capable can't be taken ({why}): the bot holds no approvals for a deploy's or a "
        "hand restart, which then check without a hold (ADMIN §2.4 step 6)"
    )


def _why_kept() -> str:
    """Why this signal stop keeps the hold, or "" for the stop of the unit that removes it:
    `deactivating` with a stop job queued (`Job` set), as a `systemctl restart` or `stop` queues
    one, the deployer's among them. A `kill` or `systemctl kill` leaves the unit `active`, and
    systemd starts the bot again (`Restart=always`, #1356 item 9); systemd's own stop, after a
    child killed for memory (`OOMPolicy=stop`), is `deactivating` with no job (item 14, measured
    on systemd 255); and a state systemd can't give (#1377's Codex, round 3), or a job whose
    type it can't give (#1399's Codex, round 2), each said so: each keeps the hold, never a grant
    lost, for the next start. `inactive` or `failed` is a unit that runs no bot, so this process
    isn't its own (one run outside systemd), said so rather than as a kill (#1422, from #1399's
    review: 7487204706, point 5); any other state is said as it is, no stop (#1457's Codex). A
    deploy withdraws it by its ID once the bot has restarted; a hand restart's lasts to its time,
    or to the next restart (ADMIN §2.4)."""
    argv = [SYSTEMCTL, "show", "-p", "ActiveState", "-p", "Job", BOT]
    try:
        done = subprocess.run(  # noqa: S603 - a fixed argument list
            argv, capture_output=True, text=True, timeout=STOP_SHOW_SECONDS, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"systemd can't say ({type(exc).__name__})"
    fields = dict(line.partition("=")[::2] for line in done.stdout.splitlines())
    state, job = fields.get("ActiveState", ""), fields.get("Job", "")
    if done.returncode != 0 or not state:
        return f"systemd can't say (exit {done.returncode})"
    if state == "active":
        return "active: a kill, not a stop of the unit"
    if state in ("inactive", "failed"):  # not systemd's process: a kill is no word for it
        return f"{state}: the unit runs no bot, so no stop of it (a bot run outside systemd, say)"
    if state != "deactivating":  # `activating`, `reloading`: no stop job (#1457's Codex)
        return f"{state}: no stop of the unit"
    if not job:
        return "deactivating with no job: systemd's own stop, after an OOM kill say"
    kind = _job_type(job)
    if kind in STOP_JOBS:
        return ""
    if kind is None:  # never taken for systemd's own stop (#1399's Codex, round 2)
        return f"deactivating with job {job}, whose type systemd can't say"
    if not kind:
        return f"deactivating with job {job}, gone before its type was read"
    # a start queued during systemd's own stop is no stop (round 1)
    return f"deactivating with a {kind} job, no stop: systemd's own stop, after an OOM kill say"


#: The jobs a deployer's `systemctl restart` or `stop` queues, as `list-jobs` names them while the
#: process stops (measured on systemd 255: `restart`, `stop`)
STOP_JOBS = ("restart", "stop", "try-restart")


def _job_type(job: str) -> str | None:
    """The type of the bot unit's job `job` (`systemctl list-jobs`), "" when it is gone, or None
    when systemd can't say (#1399's Codex, rounds 1 and 2)."""
    argv = [SYSTEMCTL, "list-jobs", "--no-legend", "--plain", BOT]
    try:
        done = subprocess.run(  # noqa: S603 - a fixed argument list
            argv, capture_output=True, text=True, timeout=STOP_SHOW_SECONDS, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    for line in done.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] == job and parts[1] == BOT:
            return parts[2]
    return ""


class Holds:
    """A deployer's restart, held for (#1298; ADMIN §2.4 step 6). `zab.admin.inflight --hold`
    writes a request; within `HOLD_POLL` the bot holds every workshop (`hold_restart`): an
    approval is answered `busy: the bot restarts shortly …`, and no month-end run, disk growth,
    tick or library-update round starts, as in a round (§1.9). It answers `held: false` at
    once, then `held: true` once quiet (`Planning.quiet`: no plan planned, approved or applying,
    no apply's result or backup, no request or `!status` under way). The deployer restarts the
    bots then. The hold ends with the process, or at the request's `until`, or when the request
    goes (the check gave up). A process whose unit systemd stops (`stopping`, `_why_kept`),
    as the deployer's restart stops it, removes the request it answered `held` (`close`); one
    left, by a crash, an error or a `kill` say, is served by the next start, held or not before
    (#1337), until its `until` at most: answered `held` at once where it was (`carried`), and
    taken before any listener."""

    def __init__(self, server: AdminServer) -> None:
        self.server = server
        self.request = Path(server.paths.state, HOLD_REQUEST)
        self.answer = Path(server.paths.state, HOLD_ANSWER)
        self.held: str | None = None  # the request's ID this process holds for
        self.until = 0.0  # that request's time, as last read
        self.said: tuple[str, bool] | None = None  # its last answer
        self.ended: str | None = None  # the request whose hold ended last: never taken again
        self.carried: str | None = None  # the request the last process answered `held`, left
        self.carried_until = 0.0  # its time, as the start read it
        self.retire: str | None = None  # an ended request still to remove, a check's lock held
        self.stopping = False  # stopped by a signal, as by systemd's stop (`bot.serve`)
        self.doubt = False  # held over a crash, or unreadable at the start: until a read says
        self.fds = {"capable": -1, "said": -1}  # the locks below, held while they stand
        self.fds_lock = threading.Lock()  # `_answer`'s thread and the stop's `close` (#1422)
        self.closed = False  # by `close`: an answer's thread then keeps no descriptor

    def capable(self) -> None:
        """Before the store's lock (`AdminServer.start`): `hold.capable`, shared, for this
        process's life. A check that finds the store's lock held, and this one, knows that the
        running bot holds, however early in its start (#1325's Codex, round 5). A second bot,
        which never owns the store, takes it too, which harms nothing. The lock is waited for:
        another's, a check's probe for an instant, delays the start, which answers nothing
        meanwhile, and `bot --check` names one held on (`capable_problem`, #1422)."""
        flags = os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC  # read
        fd, why = -1, ""  # only, a lock; never a wait on a FIFO there (#1356 item 3)
        try:
            fd = os.open(Path(self.server.paths.state, HOLD_CAPABLE), flags, 0o600)
            if stat.S_ISREG(os.fstat(fd).st_mode):
                fcntl.flock(fd, fcntl.LOCK_SH)
            else:
                why = "not a regular file"
        except OSError as exc:  # a bot that can't say it holds still starts: checks hold nothing
            why = type(exc).__name__
        if why:
            if fd >= 0:
                os.close(fd)
            LOG.warning("a restart's hold: hold.capable can't be taken (%s)", why)
            return
        self.fds["capable"] = fd

    def close(self) -> None:
        """At the bot's end: the request it answered `held` goes, when a signal stops it and
        systemd stops its unit, since that is the restart held for (#1337), never at an error's
        end (#1341's Codex) nor at a `kill` (#1356 item 9), and its locks go, as with its
        process. By the answer as written, which a stop can cut `_say` after, before it notes it
        in `said`."""
        told = _read_json(self.answer) or {} if self.stopping else {}
        held = self.held or self.carried  # carried too, a stop before the first look (round 4)
        if held and told.get("id") == held and told.get("held") is True:
            if why := _why_kept():  # the next start holds on (#1356 items 9, 14, 15),
                until = self.until if self.held else self.carried_until  # until its time, as
                try:  # a check's refusal names it; one out of range never cuts the stop (round 3)
                    at = time.strftime("%H:%M:%SZ", time.gmtime(until))
                except (OverflowError, OSError, ValueError):
                    at = "its time (which can't be shown)"
                LOG.warning("a restart's hold: kept for the next start (%s): it lasts until %s "
                            "at most; before any restart of the bots, see ADMIN §2.4 step 6", why,
                            at)  # fmt: skip  # an upper bound, which another stop of the unit can
                # come before; it names no way to end it sooner, which a hand restart's check
                # refuses while it stands (#1422; #1458's Codex, rounds 3 and 4)
            else:
                for _ in range(CLOSE_TRIES):  # under the check's lock (#1341's Codex, round 4),
                    if self._retire(held):  # again while a check holds it or the removal fails
                        break  # (#1356 item 2)
                    time.sleep(CLOSE_PAUSE)
                else:  # once more after the last pause (#1377's Codex, round 2)
                    if not self._retire(held):
                        LOG.warning("a restart's hold: its request can't be removed: the next "
                                    "start holds until its time")  # fmt: skip
        with self.fds_lock:  # never one closed twice: `_answer` may still run in `_say`'s
            self.closed, open_fds = True, [fd for fd in self.fds.values() if fd >= 0]  # thread,
            self.fds = dict.fromkeys(self.fds, -1)  # its look cancelled by the stop (#1422)
        for fd in open_fds:
            os.close(fd)

    def start(self) -> None:
        """At the bot's start (`AdminServer.start`), once it owns the store: an answer to no
        request yet. A request left, answered `held` or not, is served (`look`): a process that
        ended by its restart removed the one it held for (`close`), so the last one crashed,
        and its hold goes on (#1337)."""
        try:  # unknown is never "none" (#1341's Codex): the answer kept, the hold taken at once
            request = _read_json(self.request, strict=True)
            answer = _read_json(self.answer, strict=True)
        except OSError as exc:
            LOG.warning("a restart's hold: its files can't be read (%s)", type(exc).__name__)
            self.doubt = True
            return
        try:  # a bot that can't say it holds still starts: checks then hold nothing
            rid = (request or {}).get("id")
            if rid and answer and answer.get("id") == rid and answer.get("held") is True:
                self.carried, self.doubt = rid, True  # its answer kept, which a second check
                until = (request or {}).get("until")  # refuses (#1341's Codex), until `look`
                self.carried_until = float(until) if isinstance(until, (int, float)) else 0.0
                return  # answers it again
            self._answer("", False)
        except OSError as exc:
            LOG.warning("a restart's hold: its files can't be written (%s)", type(exc).__name__)

    async def run(self) -> None:
        while True:
            try:
                await self.look()
            except Exception as exc:
                LOG.warning("a restart's hold: a look failed (%s)", type(exc).__name__)
            await asyncio.sleep(HOLD_POLL)

    async def look(self) -> None:
        planner = self.server.planner
        if planner is None:
            return
        try:
            request = await asyncio.to_thread(lambda: _read_json(self.request, strict=True))
        except OSError:  # the hold kept, never past the time last read (#1325's Codex, round 5)
            if self.held is None and self.doubt and planner.hold_restart():  # a start that
                self.held = self.carried or ""  # can't read what the last process held for:
                doubt = self.server.clock() + HOLD_DOUBT  # held until the carried request's
                self.until = self.carried_until if self.carried else doubt  # time, or a while
            elif self.held is not None and self.server.clock() >= self.until:
                self._end(planner)
            raise
        rid, until = (request or {}).get("id"), (request or {}).get("until")
        live = isinstance(rid, str) and isinstance(until, (int, float))
        unread = False  # the last process's answer, which can't be read yet
        live = live and self.server.clock() < until  # one past its time: no doubt (round 4)
        if self.doubt and live and self.carried is None:  # a doubt ends once the answer the
            try:  # last process left is read too: a `held` one is a grant (#1356 item 1)
                kept = await asyncio.to_thread(_read_json, self.answer, strict=True)
            except OSError:  # unknown: neither a grant made up, which a busy bot would publish
                kept, unread = None, True  # (round 2), nor one taken back (round 3): held as
                # any request is, the answer left as it is and read again at the next look,
                # `held` once quiet (#1377's Codex)
            if (kept or {}).get("id") == rid and (kept or {}).get("held") is True:
                self.carried, self.carried_until = rid, float(until)
        self.doubt = unread
        if self.retire is not None and (rid != self.retire or self._retire(self.retire)):
            self.retire = None
        if not live:  # withdrawn, or past its time
            if self.held is not None or (rid is not None and rid == self.carried):
                self._end(planner, rid)  # a carried one too (#1341's Codex, round 3)
            return
        if rid == self.ended:  # a hold ended, seen again after the clock stepped back (#1337)
            return
        if self.held != rid:
            if self.held is None and not planner.hold_restart():
                if not unread:  # a library-update round holds them: its end first
                    await self._say(rid, False)
                return
            LOG.info("a restart's hold: approvals wait until the bots restart")
            self.held = rid
            if rid != self.carried:  # a request taken over (`inflight --replace`): the grant
                self.carried = None  # carried is past, and answers no request again (#1452's
                # Codex, round 2)
        self.until = until
        # once quiet, held until the restart: a request or `!status` after it, which the
        # restart cuts, visibly, doesn't take back what the deployer was told (#1325's Codex)
        held = self.said == (rid, True) or rid == self.carried  # (#1341's Codex)
        answer = held or planner.quiet(holding=True)
        if unread and not answer:  # never `held: false` over an answer it can't read (round 3)
            return
        await self._say(rid, answer)

    def _end(self, planner: Planning, rid: str | None = None) -> None:
        LOG.info("a restart's hold ends: no restart came")
        planner.release_restart()
        self.ended, self.held, self.said = self.held or rid, None, None
        self.doubt, self.carried = False, None  # its fallback never renewed (round 3)
        if self.ended and not self._retire(self.ended):  # gone, so that no start takes it
            self.retire = self.ended  # again after the clock steps back (#1341's Codex)
        try:  # a check still waiting finds it no more (#1337)
            self._answer(self.ended or "", False)
        except OSError:  # nor the old answer's lock, which it would take for a live hold
            if self.fds["said"] >= 0:  # (#1341's Codex)
                os.close(self.fds["said"])
            self.fds["said"] = -1

    def _retire(self, rid: str) -> bool:
        """The request `rid`, ended, removed under `hold.lock`, which a check holds while it
        publishes its own (#1341's Codex, round 3); False while a check holds it: again at the
        next look."""
        fd = -1
        try:
            fd = os.open(Path(self.server.paths.state, HOLD_LOCK),
                         os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)  # fmt: skip
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if (_read_json(self.request, strict=True) or {}).get("id") == rid:
                self.request.unlink()
        except OSError:  # a check's lock, or a read or unlink that failed: again (round 4)
            return False
        finally:
            if fd >= 0:
                os.close(fd)
        return True

    async def _say(self, rid: str, held: bool) -> None:
        if (rid, held) != self.said:
            await asyncio.to_thread(self._answer, rid, held)
            self.said = (rid, held)

    def _answer(self, rid: str, held: bool) -> None:
        """The answer, its file locked, shared, from before it is in place and while it stands:
        a check takes it only while its writer runs (#1325's Codex, round 5). Its `.new` is
        opened without waiting, and only as a regular file: a FIFO there is an OSError, never a
        start or a look that hangs (#1422, from #1399's review: 7487204706, point 2)."""
        new = self.answer.with_name(f"{HOLD_ANSWER}.new")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        fd = os.open(new, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError(f"{new.name} is not a regular file")
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            os.write(fd, json.dumps({"version": 1, "id": rid, "held": held}).encode("utf-8"))
            os.replace(new, self.answer)
        except BaseException:
            os.close(fd)
            raise
        with self.fds_lock:  # the swap whole, before `close` or after it (#1422)
            keep = not self.closed
            old, self.fds["said"] = self.fds["said"], fd if keep else -1
        for stale in (old, -1 if keep else fd):  # each closed once, by its one holder
            if stale >= 0:
                os.close(stale)


def _said(fields: dict[str, Any]) -> str:
    """The log's line for a round's record."""
    said = f"apt upgraded at {fields['upgraded']}; started before: {', '.join(fields['outdated'])}"
    said += f"; restarted {', '.join(fields['restarted']) or 'none'}"
    said += (
        f"; unchanged, incomplete: {', '.join(fields['unchanged'])}" if fields["unchanged"] else ""
    )
    return said + ("; the bots restart" if fields["bots"] else "")
