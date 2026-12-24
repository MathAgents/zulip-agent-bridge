"""What a Claude turn's CLI started outside its process group (#1276, SPEC §9.6).

Claude Code 2.1.311 runs a background command (`run_in_background`) in a session of its own,
and 2.1.337 a foreground one too, as 2.1.311 did in one live run (#1340), so no signal to
the turn's process group reaches them. When the CLI exits by itself, on SIGINT too, it stops
its background commands (#1065's live check L7). When a signal kills it, its cleanup never
runs, and they go on while the bridge runs: after a stop that needed SIGKILL, or the kernel's
OOM killer taking `claude` itself (`OOMPolicy=continue`, #997).

`Shells` records them while the CLI lives: `note` takes every descendant of the CLI in a
session other than the CLI's, by session id, with its start time. `end` then ends each
recorded session that still runs, every process in it: SIGTERM, and SIGKILL `SHELL_GRACE_S`
later to what is left, each signal through a pidfd once the process's session and start time
are read again (`signal_if_same`). Every process of a session descends from its leader, a
descendant of the CLI here, so it ends only what the CLI started. A session id can't be given to
a new session while a process of the old one lives, so a process seen in it, alive with the
start time it had, makes it the session recorded.

Linux only: without `/proc` nothing is recorded, and nothing is ended.
"""

from __future__ import annotations

import os
import signal
import time
from dataclasses import dataclass

from zab.core.lean_reaper import pidfd_open, pidfd_send_signal

PROC = "/proc"
#: Between the SIGTERM of a session's processes and the SIGKILL of what is left of them.
SHELL_GRACE_S = 2.0
#: How long `end` waits for the SIGKILLed to be gone, so that it returns with them ended.
KILL_WAIT_S = 1.0
#: The stream's objects at which the CLI may have started something: each loop's `init` (its MCP
#: servers), and a background task's start and the task list's change.
NOTE_SUBTYPES = frozenset({"init", "task_started", "background_tasks_changed"})


@dataclass(frozen=True, slots=True)
class _Proc:
    ppid: int
    sid: int
    start: str  # the start time in clock ticks since boot, as `/proc/<pid>/stat` gives it


def _stat(proc: str, pid: int) -> _Proc | None:
    """`pid`'s entry, or None when it has gone, is a zombie, or can't be read or parsed."""
    try:
        with open(os.path.join(proc, str(pid), "stat"), encoding="utf-8", errors="replace") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        if fields[0] in ("Z", "X"):
            return None
        return _Proc(ppid=int(fields[1]), sid=int(fields[3]), start=fields[19])
    except (OSError, ValueError, IndexError):
        return None


def start_time(pid: int, proc: str = PROC) -> str | None:
    """`pid`'s start time, a zombie's too (an unreaped child keeps its pid), or None when it has
    gone or can't be read."""
    try:
        with open(os.path.join(proc, str(pid), "stat"), encoding="utf-8", errors="replace") as f:
            return f.read().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def processes(proc: str = PROC) -> dict[int, _Proc]:
    """Every live process by pid; a zombie, already dead, is left out, as is any process whose
    `stat` can't be read or parsed (one that ended during the scan)."""
    table: dict[int, _Proc] = {}
    try:
        names = os.listdir(proc)
    except OSError:
        return table
    for name in names:
        if name.isdigit() and (p := _stat(proc, int(name))) is not None:
            table[int(name)] = p
    return table


class Shells:
    """The sessions a CLI's descendants started, recorded while it lives (module docstring)."""

    def __init__(self, proc: str = PROC) -> None:
        self._proc = proc
        #: session id -> {pid: start time} of the processes seen in it
        self.sessions: dict[int, dict[int, str]] = {}

    def note(self, root: int, root_sid: int, root_start: str | None) -> None:
        """Record every descendant of `root` in a session other than `root_sid`, if `root` is
        still the process that started at `root_start` after the scan, and so was before it: once
        the CLI has been reaped, its pid could name another process, whose children aren't the
        CLI's (Codex round 3 on #1315). Nothing is recorded otherwise, nor without a
        `root_start`, which a pid that is gone would match. Nor is a process whose chain of
        parents up to `root`, read again after the scan, isn't the one the scan read (round 4):
        a pid that changed hands during the scan could have joined another process to the
        tree."""
        if root_start is None:
            return
        table = processes(self._proc)
        children: dict[int, list[int]] = {}
        for pid, p in table.items():
            children.setdefault(p.ppid, []).append(pid)
        found: dict[int, dict[int, str]] = {}
        verified = {root}  # what `_chain_holds` found the same in this scan
        stack, seen = list(children.get(root, ())), {root}
        while stack:
            pid = stack.pop()
            if pid in seen:
                continue
            seen.add(pid)
            p = table[pid]
            if p.sid != root_sid and self._chain_holds(table, pid, verified):
                found.setdefault(p.sid, {})[pid] = p.start
            stack.extend(children.get(pid, ()))
        if start_time(root, self._proc) != root_start:
            return
        for sid, members in found.items():
            self.sessions.setdefault(sid, {}).update(members)

    def _chain_holds(self, table: dict[int, _Proc], pid: int, verified: set[int]) -> bool:
        """Whether each process from `pid` up to the CLI is still the one `table` has: the same
        start time, parent and session, read again now.

        `verified` holds what this scan has found the same, each process with every process
        above it, the CLI from the start. A walk ends with True at the first process in it, and
        the processes it read again join it then, so that, where every check passes, a scan reads
        each process at most once more, not once per descendant below it (#1389; review of #1367,
        N4).
        Each was the CLI's descendant at an instant after the listing. A later walk from a child
        of such a process, by the table and by the child's own read again, ends there: the
        child's parent was that process from the listing to that read, since a parent only
        ever changes to an ancestor, which can't have the same pid, so the child too was the
        CLI's descendant at that instant. A failed check isn't kept: `_stat` gives None for any
        error, one of the moment (`EMFILE`) too, so the next walk through that process reads it
        again, as every walk did before (Codex round 2 on #1437); and so a chain below a process
        that changed during the scan is read again by each walk below it (round 3)."""
        path: list[int] = []
        for _ in range(len(table)):
            if pid in verified:
                verified.update(path)
                return True
            was, now = table.get(pid), _stat(self._proc, pid)
            if was is None or now is None or now != was:
                return False
            path.append(pid)
            pid = was.ppid
        return False

    def _live(self, table: dict[int, _Proc]) -> tuple[dict[int, dict[int, str]], int]:
        """Each recorded session that still runs, with its processes now and their start times.
        Those found are added to its record, so that it is still known once the ones seen first
        have gone. Also how many processes are in a recorded session that none of its recorded
        processes is in any more, as one that a recorded shell forked and then left (Codex round
        2 on #1315): never signalled, since the session can't be told from a new one that took
        its id, but counted as still running. The witness, a recorded process found in the
        scan, is read again after it, so that the session's id can't have changed hands during
        the scan (round 4). The table is indexed by session once, not read once per recorded
        session (#1389)."""
        live: dict[int, dict[int, str]] = {}
        unverified = 0
        by_sid: dict[int, dict[int, str]] = {}
        me = os.getpid()
        for pid, p in table.items():
            if p.sid in self.sessions and pid != me:
                by_sid.setdefault(p.sid, {})[pid] = p.start
        for sid, seen in self.sessions.items():
            members = by_sid.get(sid, {})
            if not any(
                members.get(pid) == start
                and (now := _stat(self._proc, pid)) is not None
                and (now.sid, now.start) == (sid, start)
                for pid, start in seen.items()
            ):
                unverified += len(members)
                continue
            seen.update(members)
            live[sid] = members  # not empty: the witness is one of them
        return live, unverified

    def end(self, grace_s: float | None = None) -> tuple[int, int, int]:
        """End every recorded session that still runs: SIGTERM to each of its processes, then
        SIGKILL to what is left `grace_s` (`SHELL_GRACE_S`) later. Returns how many processes,
        in how many sessions, were found running, and how many still run at the end: ones that
        couldn't be signalled (no pidfd, another user's), that outlived the SIGKILL's wait, or
        that are in a recorded session no longer verified (`_live`). Blocking: run it in a
        thread."""
        grace = SHELL_GRACE_S if grace_s is None else grace_s
        live, unverified = self._live(processes(self._proc))
        found, sessions = sum(len(m) for m in live.values()), len(live)
        for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, KILL_WAIT_S)):
            if not live:
                break
            for sid, members in live.items():
                for pid, start in members.items():
                    signal_if_same(self._proc, pid, sid, start, sig)
            deadline = time.monotonic() + wait
            while live and time.monotonic() < deadline:
                time.sleep(0.05)
                live, unverified = self._live(processes(self._proc))
        if not live:
            # one fresh scan before "none left": a worker forked after the last one's listing,
            # whose recorded parent has gone since, was in neither (Codex at 24f3137c on #1315)
            live, unverified = self._live(processes(self._proc))
        return found, sessions, sum(len(m) for m in live.values()) + unverified


def signal_if_same(proc: str, pid: int, sid: int, start: str, sig: int) -> bool:
    """Send `sig` to `pid` only while it is the process seen: in session `sid`, with start time
    `start`, read after a pidfd has pinned it, the signal then going through the pidfd (as
    `lean_reaper.signal_if_same`; Codex on #1315). Without a pidfd nothing is sent: a plain
    `kill` after the check could reach the pid's next owner. Returns whether it was sent."""
    try:
        fd = pidfd_open(pid)
    except OSError:  # gone, or no pidfd here
        return False
    try:
        now = _stat(proc, pid)
        if now is None or (now.sid, now.start) != (sid, start):
            return False
        pidfd_send_signal(fd, sig)
        return True
    except OSError:  # it ended meanwhile, or another user's
        return False
    finally:
        os.close(fd)
