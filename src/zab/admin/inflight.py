"""The plans in flight on the bots, for a deploy that restarts them (docs/ADMIN.md §2.4 step 6;
#989).

A deploy restarts the bots, and the restart interrupts every plan being planned, approved or
applying (§2.4 step 6). So `deploy.sh`'s upgrade asks this module first, as `zab-admin`, from
the release it deploys (`python -m zab.admin.inflight`), after the build and before anything is
installed. The in-band upgrade's plan names the same plans in its notes (`notes`), and its
approval is answered `busy:` while one applies (the apply lock, §2.4 step 5). Each plan, by its
state:

- **applying, or approved** (about to apply; a month-end run applies too): the deploy waits for
  it, up to `--wait` seconds, then refuses, naming each with its bot;
- **ending** (#1298): its state is final, but its bot is still posting its result, or making
  the encrypted backup after it (§1.7): waited for as one applying. The bot marks each apply's
  task in `state.db`'s `handed` table until it ends (`Planning._hand`); a bot before #1298 marks
  none, and the check sees the plans' states alone;
- **pending**: it stays pending through the restart, but its hash names the running release
  (§2.4 step 3), so its approval after the deploy finds it STALE: named, so that it is
  requested again;
- **being planned**: named; the restart interrupts it, and its requester requests it again.

`state.db` is read read-only, never through `PlanStore`, whose lock the running bot holds: a
second store would fail to open, and one that took the lock would keep the bot from starting.
Whether a bot runs is that lock. Held, the rows are live. Free, no bot runs (stopped, or failing
to start): nothing is in flight, and the next start marks what the last one left (`recover`).
The probe takes it shared for an instant, non-blocking; a bot that starts in that instant fails
its own take, and systemd starts it again 5 s later (`Restart=always`). With `--hold` (`hold`),
it also writes its request, `hold-request`, and takes `hold.lock`, in the bots' state directory.
With `--replace ID` too, it takes over hold ID, granted, in one step (`deploy.sh`'s kept line,
#1422).

**Exit status:** 0 when nothing applies or is approved, or no bot runs; 1 when something still
does after the wait, or the plans can't be read (`state.db`, its lock, or a row out of shape);
2 for a usage error; with `--hold`, 3 when the hold itself is refused or ends before the
restart, whatever the plans (`REFUSED`: another check's, a bot that stopped, a hold file, its
time, an interrupted check; #1337), so that `deploy.sh` says which. With `--report`, for
`deploy.sh --interrupt-plans`, it never waits, and exits 0 unless the plans can't be read: then
1, which `deploy.sh` records as `unknown`, never as the empty list of a check that found none.
Its lines for the deployer go to stderr, made of fixed words and each plan's ID, workshop and
verb, each checked (`_WORKSHOP`, `_VERB`); an error is one line, never a traceback. Stdout is
one line: the IDs of the plans the restart would cut (applying, approved or being planned),
which `deploy.sh` records with `--interrupt-plans`.

Standard library only: it reads what the running release's bot wrote, and runs in any release's
venv.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import io
import json
import os
import re
import signal
import sqlite3
import stat
import sys
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

#: `plans.py`'s states, the ones a restart reaches (a test keeps them equal).
PLANNING, PENDING, APPROVED, APPLYING = "planning", "pending", "approved", "applying"
LIVE = (PLANNING, PENDING, APPROVED, APPLYING)
ENDING = "ending"  # no state of the store's: a final one, its result or backup under way
STATE_DIR = "/var/lib/zab-admin"
EVERY = 2.0  # seconds between two reads while it waits
SAY_EVERY = 60.0  # seconds between two of its waiting lines
#: What may be shown of a row: a workshop name as admin.toml's loader takes it, and a verb.
_WORKSHOP = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?", re.ASCII)
_VERB = re.compile(r"[a-z][a-z-]{0,39}", re.ASCII)
MONTH_END = "a month-end run of P-"  # the note of a month-end run's plan (`planning._run`)
#: `--hold` (#1298): its request, the bot's answer and the lock a bot that holds takes, in the
#: bots' state (`librestart`'s names, a test keeps them equal), and the lock one check holds
#: them by; the hold's time after the wait, for the restart; and the time a bot's first answer
#: may take, whatever the wait (it looks once a second).
HOLD_REQUEST, HOLD_ANSWER, HOLD_CAPABLE = "hold-request", "hold-answer", "hold.capable"
HOLD_LOCK = "hold.lock"
GRACE, HANDSHAKE = 600.0, 5.0
REFUSED = 3  # `--hold`'s exit status when the hold, not the plans, stops it (#1337)
_ID = re.compile(r"[0-9a-f]{16}", re.ASCII)  # a request's ID, as `--id`, `--replace` and
# `--withdraw` take it
WITHDRAW_TRIES = 50  # `--withdraw`'s tries at `hold.lock`, 0.1 s apart (#1344's Codex)


@dataclass(frozen=True, slots=True)
class Flight:
    """A plan a restart would reach: planning, pending (not past its TTL), approved or applying."""

    id: int
    workshop: str  # "" for the server's bot
    verb: str  # the command's first word, without its `!`; "?" when it isn't one
    state: str
    since: float  # its approval for one approved or applying, else its request
    month_end: bool = False

    @property
    def name(self) -> str:
        return f"P-{self.id}"

    @property
    def holds(self) -> bool:
        """Applying, about to, or ending: a deploy waits for it."""
        return self.state in (APPROVED, APPLYING, ENDING)

    @property
    def cut(self) -> bool:
        """The restart interrupts it (a pending plan stays pending)."""
        return self.state != PENDING

    @property
    def what(self) -> str:
        return "a month-end run" if self.month_end else f"!{self.verb}"


def bot_name(workshop: str) -> str:
    return f"{workshop}'s bot" if workshop else "the server's bot"


_UNMARKED = (
    "SELECT id, workshop, command, CASE WHEN state IN (?, ?, ?, ?) THEN state ELSE ? END, "
    "created, approved, expires, note, bot, requester FROM plans WHERE state IN (?, ?, ?, ?) "
    "ORDER BY id"
)
_MARKED = _UNMARKED.replace(" ORDER BY", " OR id IN (SELECT plan FROM handed) ORDER BY")


def flights(db: sqlite3.Connection, now: float, marked: bool = True) -> list[Flight]:
    """Every plan of `db` that a restart would reach, by ID; a pending one past its TTL is
    left out (the bot's next tick expires it). One query, so one snapshot: the plans' states
    and, while `marked` (`marks_live`), the bot's marks of the applies whose tasks run on
    (#1298), whose final state is `ENDING`; a bot before #1298 has no such table."""
    handed = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'handed'"
    ).fetchone()  # fmt: skip
    query = _MARKED if handed is not None and marked else _UNMARKED
    rows = db.execute(query, (*LIVE, ENDING, *LIVE)).fetchall()
    found = []
    for pid, workshop, command, state, created, approved, expires, note, bot, asker in rows:
        if state == PENDING and not (isinstance(expires, (int, float)) and expires > now):
            continue
        verb = str(command).removeprefix("!").split(" ", 1)[0]
        workshop = str(workshop)
        found.append(
            Flight(
                id=int(pid),
                workshop=workshop if not workshop or _WORKSHOP.fullmatch(workshop) else "?",
                verb=verb if _VERB.fullmatch(verb) else "?",
                state=state,
                since=float(approved if state in (APPROVED, APPLYING) and approved else created),
                # its note goes when it ends; it alone is its bot's own request (#1321's Codex)
                month_end=str(note).startswith(MONTH_END) or (bot == asker and state == ENDING),
            )
        )
    return found


def line(flight: Flight, now: float) -> str:
    """One plan, for the deployer: `P-41, applying on zab-test's bot (!rollout) for 18 min`."""
    minutes = max(0, int((now - flight.since) // 60))
    state = "being planned" if flight.state == PLANNING else flight.state
    where = bot_name(flight.workshop)
    if flight.state == ENDING:  # #1298: its end's time isn't kept
        return f"{flight.name}, ended on {where} ({flight.what}), posting its result or backup"
    return f"{flight.name}, {state} on {where} ({flight.what}) for {minutes} min"


def notes(found: list[Flight]) -> list[str]:
    """The in-band upgrade's notes on the plans in flight (shown, never hashed: §2.4 step 3)."""

    def named(*states: str) -> str:
        return ", ".join(
            f"{f.name} on {bot_name(f.workshop)} (`{f.what}`)" for f in found if f.state in states
        )

    said = []
    if busy := named(APPLYING, APPROVED, ENDING):
        said.append(
            f"**Applying now:** {busy}. This plan's approval is answered `busy:` until each "
            "has ended: the bots' restart, after this plan's result, would interrupt it."
        )
    if pending := named(PENDING):
        said.append(
            f"**Pending now:** {pending}. Each stays pending through the bots' restart, but its "
            "hash names the release that runs now: approved after the upgrade, it is STALE, and "
            "is requested again."
        )
    if planning := named(PLANNING):
        said.append(
            f"**Being planned now:** {planning}. The bots' restart, after this plan's result, "
            "interrupts each one still being planned then: its requester requests it again."
        )
    return said


# ------------------------------------------------------------------------- the state files


def bot_runs(state_dir: Path) -> bool:
    """Whether a bot holds `state.db.lock`, as `PlanStore` does while it runs (module doc)."""
    try:
        fd = os.open(state_dir / "state.db.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)  # the shared lock, if taken, goes with it
    return False


def marks_live(state_dir: Path) -> bool:
    """Whether a store from #1298 on holds `state.db.marks` (`PlanStore`), so that the
    `handed` marks are its own (#1321's Codex): none left by a bot before it counts."""
    try:
        fd = os.open(state_dir / "state.db.marks", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def read(state_dir: Path, now: float) -> list[Flight]:
    """The plans in flight, as `state.db` has them now, read read-only; [] without one."""
    path = state_dir / "state.db"
    if not path.exists():
        return []
    marked = marks_live(state_dir)
    uri = f"file:{urllib.parse.quote(str(path))}?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as db:
        return flights(db, now, marked)


def _why(exc: BaseException) -> str:
    return re.sub(r"[^ -~]", "?", f"{type(exc).__name__}: {exc}")[:300]


def fate(flight: Flight, report: bool) -> str:
    """What the deploy's restart does to `flight`, for its line."""
    if flight.holds:
        return "the deploy interrupts it" if report else "the deploy refuses until it has ended"
    if flight.state == PENDING:
        return (
            "it stays pending, but its hash names the running release: approved after the "
            "deploy, it is STALE, and is requested again"
        )
    return "the bots' restart interrupts it, and its requester requests it again"


@dataclass
class Check:
    """One run of the check: its exit status, and the plans in flight at its end."""

    status: int
    found: list[Flight]


def check(
    state_dir: Path,
    *,
    wait: float,
    report: bool,
    err: TextIO,
    clock: Callable[[], float] = time.time,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Check:
    """The check (module doc): it reads, waits up to `wait` seconds while a plan applies or is
    approved (never with `report`), then says what it found."""
    deadline, said = monotonic() + wait, None
    while True:
        try:
            runs = bot_runs(state_dir)
        except OSError as exc:  # with --report too: unknown, never "none" (review of #1034, B1)
            err.write(f"state.db.lock can't be read ({_why(exc)}): the plans are unknown.\n")
            return Check(1, [])
        if not runs:
            err.write(
                "No bot holds state.db (zab-admin-bot.service is stopped, or doesn't start): "
                "nothing is in flight. Its next start marks interrupted any plan the last one "
                "left being planned, approved or applying (ADMIN 2.4, step 6).\n"
            )
            return Check(0, [])
        try:
            found = read(state_dir, clock())
        except Exception as exc:  # sqlite3's, the file's, or a row out of shape: one line (N3)
            err.write(f"state.db can't be read ({_why(exc)}): the plans in flight are unknown.\n")
            return Check(1, [])
        holding = [f for f in found if f.holds]
        if report or not holding or monotonic() >= deadline:
            break
        if said is None or monotonic() - said >= SAY_EVERY:
            left = max(0, int((deadline - monotonic() + 59) // 60))
            names = "; ".join(line(f, clock()) for f in holding)
            err.write(f"Waiting for {names}: at most {left} min more (--plan-wait).\n")
            said = monotonic()
        sleep(EVERY)
    now = clock()
    if not found:
        err.write("No plan is in flight on the bots.\n")
    else:
        err.write("The plans in flight on the bots:\n")
    for f in found:
        err.write(f"  {line(f, now)}: {fate(f, report)}.\n")
    if holding and not report:
        names = ", ".join(f.name for f in holding)
        err.write(f"Still applying or approved after the wait: {names}.\n")
        return Check(1, found)
    return Check(0, found)


def _regular(fd: int, path: Path) -> None:
    """Refuse a file that isn't a regular one, a FIFO say: opened without waiting, it is no
    hold's file (#1356 items 17 and 19)."""
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        raise OSError(f"{path.name} is not a regular file")


def _write(path: Path, data: bytes) -> None:
    """`data` into `path`, made or emptied, never through a link and never a wait on a FIFO
    there: only a regular file is written (#1422, from #1399's review: 7487204706, point 2)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    fd = os.open(path, flags, 0o666)  # as write_text made it, under the caller's umask
    try:
        _regular(fd, path)
        while data:  # whole, as write_text wrote it, or an OSError
            data = data[os.write(fd, data) :]
    finally:
        os.close(fd)


def _request(path: Path, *, strict: bool = False) -> dict[str, object] | None:
    """The request's JSON, or None. `strict`: a read that fails but for a missing file raises
    (#1337). Never a wait on a FIFO there (#1356 item 17)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            _regular(fd, path)
            with os.fdopen(os.dup(fd), "rb") as f:
                found = json.loads(f.read().decode("utf-8"))  # UTF-8 text, as before
        finally:
            os.close(fd)
    except FileNotFoundError:
        return None
    except OSError:
        if strict:
            raise
        return None
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


def _locked(fd: int) -> bool:
    """Whether another holds a lock on `fd`'s file, shared as a bot holds its own (`librestart`)."""
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    return False  # the probe's lock goes with its descriptor


def capable(state_dir: Path) -> bool:
    """Whether a bot from #1298 on runs: it holds `hold.capable` from before the store's lock to
    its end (#1325's Codex, round 5). None ever made: False; one that can't be read: OSError."""
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC  # no wait on a FIFO
        fd = os.open(state_dir / HOLD_CAPABLE, flags)  # there (#1356 item 3)
    except FileNotFoundError:
        return False
    try:  # a FIFO, which flock allows, is no bot's lock (#1356 item 19)
        return stat.S_ISREG(os.fstat(fd).st_mode) and _locked(fd)
    finally:
        os.close(fd)


def _answer(path: Path, *, strict: bool = False) -> tuple[dict[str, object] | None, bool]:
    """The bot's answer, and whether its writer runs: the bot holds a lock on the answer's file
    while it stands, so that one whose writer has ended is none (#1325's Codex, round 5). An
    answer that can't be read is none: a check waits on, and refuses at the end of its wait.
    `strict`: a read that fails but for a missing file raises (#1337)."""
    try:  # never a wait on a FIFO there (#1356 item 17)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None, False
    except OSError:
        if strict:
            raise
        return None, False
    try:
        _regular(fd, path)
        data, live = os.read(fd, 65536), _locked(fd)
        found = json.loads(data)
    except OSError:
        if strict:
            raise
        return None, False
    except ValueError:
        return None, False
    finally:
        os.close(fd)
    return (found if isinstance(found, dict) else None), live


def hold(
    state_dir: Path,
    *,
    wait: float,
    err: TextIO,
    clock: Callable[[], float] = time.time,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    rid: str | None = None,
    none_planned: bool = False,
    replace: str | None = None,
) -> Check:
    """`--hold` (#1298): asks the running bot to hold every workshop's approvals until its
    restart, and waits up to `wait` seconds for its answer that it is quiet (no plan being
    planned, approved or applying, no result or backup under way, no request or `!status`):
    then the plans check, whose exit status it is, and the deployer restarts the bots, which
    ends the hold. Not quiet by then: 1, and the request is withdrawn, which ends it too. The
    bot's first answer may take `HANDSHAKE`, whatever the wait. A bot that holds no
    `hold.capable` (`capable`) is of a release before #1298: the check without a hold runs
    instead. One check holds at a time (`hold.lock`, #1325's Codex): a second refuses, and so
    does one while another's hold is granted. `rid`: the request's ID, which the caller then
    withdraws by (`withdraw`, `deploy.sh`'s clean-up); a random one by default. `none_planned`:
    the hold is no success while a plan is being planned (BOOTSTRAP §16 step 2), its request
    withdrawn (#1337). `replace` (#1422): the ID of a hold this check takes over, granted, for
    `deploy.sh`'s kept line: its request is written over that one in one step, which the bot
    that holds moves to without releasing (`librestart.Holds.look`), never withdrawn first,
    which would let approvals in between, nor refused as another check's; while no bot that
    holds runs, that grant is refused, untouched, since the bot's next start holds it at once."""

    def left(seen: bool = False) -> Check | None:  # a grant left, with no bot that holds:
        return _granted(state_dir, err, clock, replace, runs=False, seen=seen)  # `replace`'s too

    if rid is not None and replace is not None:  # the grant's own answer would pass it, unasked
        raise ValueError("a check that takes a hold over asks with an ID of its own")  # (#1452's
        # review, N2; `main` refuses `--id` with `--replace`)

    try:
        runs = bot_runs(state_dir)
    except OSError as exc:
        err.write(f"state.db.lock can't be read ({_why(exc)}): the plans are unknown.\n")
        return Check(1, [])
    if not runs:  # between a crash and systemd's start, a grant left still holds (#1341's Codex)
        refused = _locked_out(state_dir, err, clock, left)
        done = refused or check(state_dir, wait=0, report=False, err=err, clock=clock)
        return _none_planned(done, err) if none_planned else done  # a bot started since
    try:
        holds = capable(state_dir)
    except OSError as exc:  # unknown, never "a bot before #1298" (#1325's Codex, round 5)
        err.write(f"hold.capable can't be read ({_why(exc)}): whether the running bot holds is "
                  "unknown, and nothing was asked.\n")  # fmt: skip
        return Check(REFUSED, [])
    if not holds:  # nor here, where a bot that held may have crashed since the first probe
        refused = _locked_out(state_dir, err, clock, lambda: left(seen=True))
        if refused is not None:  # (#1341's Codex, round 3)
            return refused
        err.write("The running bot holds nothing for a restart (a release before #1298): the "
                  "check without a hold.\n")  # fmt: skip
        done = check(state_dir, wait=wait, report=False, err=err, clock=clock,
                     monotonic=monotonic, sleep=sleep)  # fmt: skip
        return _none_planned(done, err) if none_planned else done
    found = _locked_out(state_dir, err, clock, lambda: _held(
        state_dir, wait, err, clock, monotonic, sleep, rid, none_planned, replace
    ))  # fmt: skip
    assert found is not None
    return found


def _none_planned(done: Check, err: TextIO) -> Check:
    """`--none-planned` over a check without a hold, as with one (#1344's Codex, rounds 1 and 2):
    1 while a plan is being planned, the check passing otherwise."""
    planned = [f.name for f in done.found if f.state == PLANNING]
    if done.status != 0 or not planned:
        return done
    err.write(f"not quiet: {' '.join(planned)} still being planned: run this again once posted\n")
    return Check(1, done.found)


def _locked_out(
    state_dir: Path, err: TextIO, clock: Callable[[], float], then: Callable[[], Check | None]
) -> Check | None:  # fmt: skip
    """`then()` under `hold.lock`, which one check holds at a time (#1325's Codex)."""
    try:
        lock = os.open(state_dir / HOLD_LOCK, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    except OSError as exc:  # one line, never a traceback (#1337)
        err.write(f"hold.lock can't be opened ({_why(exc)}): nothing was asked.\n")
        return Check(REFUSED, [])
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock)
        err.write("Another check holds the bots for a restart now: nothing was asked; run this "
                  "again once it has ended.\n")  # fmt: skip
        return Check(REFUSED, [])
    try:
        return then()
    finally:
        os.close(lock)


def _at(until: float) -> str:
    """A request's `until` for a line: `HH:MM:SSZ`, or words for one out of range, which only
    `zab-admin` can write, never a traceback (#1422 item 3)."""
    try:
        return time.strftime("%H:%M:%SZ", time.gmtime(until))
    except (OverflowError, OSError, ValueError):
        return "its time, which can't be shown"


def _granted(
    state_dir: Path, err: TextIO, clock: Callable[[], float], mine: str | None = None,
    runs: bool = True, seen: bool = False,
) -> Check | None:  # fmt: skip
    """The refusal of a check's hold, granted and lasting, or None (under `hold.lock`): another
    check's always; `mine`, the one `--replace` takes over (#1422), only while no bot that holds
    it runs (`runs` False, or the grant's writer gone, a bot that crashed since the probes:
    #1452's Codex, round 2): its next start holds it at once, and a check now would find no
    bot, pass, and leave it to that start, held until its time after the restart. `seen`: a bot
    ran at the first probe (`bot_runs`), and none held `hold.capable` at the second: one that
    stopped in between, or one that can't take the file and may hold all the same, which the
    words say (#1452's review, N4; #1462 item 4). A bot takes `hold.capable` before its
    store's lock, so one starting again never shows so."""
    request, answered = state_dir / HOLD_REQUEST, state_dir / HOLD_ANSWER
    try:  # unknown is never "none": it could be another check's granted hold (#1337)
        given, (answer, live) = _request(request, strict=True), _answer(answered, strict=True)
    except OSError as exc:
        err.write(f"hold-request or hold-answer can't be read ({_why(exc)}): whether another "
                  "check's hold is granted is unknown, and nothing was asked.\n")  # fmt: skip
        return Check(REFUSED, [])
    until = given.get("until") if given is not None else None
    if (given is not None and answer is not None and answer.get("id") == given.get("id")
            and answer.get("held") is True and isinstance(until, (int, float))
            and until > clock()):  # fmt: skip
        if mine is not None and given.get("id") == mine:  # the hold `--replace` takes over
            if runs and live:
                return None
            if seen:  # what the probes saw: the bot may have stopped since (#1462 item 4)
                err.write(f"The hold to replace stands, until {_at(until)}, but a bot ran when "
                          "this check first looked, and none held hold.capable a moment later "
                          "(it stopped in between, and systemd starts it again after a crash; "
                          "or it can't take that file, which bot --check names), so this check "
                          "can't take it over: nothing was asked. Run this again once the bot is "
                          "up, or after that time.\n")  # fmt: skip
                return Check(REFUSED, [])
            err.write(f"The hold to replace stands, until {_at(until)}, but no bot that holds "
                      "runs now (zab-admin-bot.service starting again after a crash, or "
                      "stopped): nothing was asked. Its next start holds at once: run this again "
                      "once the bot runs (systemd starts it 5 s after a crash; a stopped one: "
                      "sudo systemctl start zab-admin-bot.service).\n")  # fmt: skip
            return Check(REFUSED, [])
        # another check's hold, which the bot granted and which lasts: neither replaced, which
        # a check that gave up would end under that one's deploy, nor joined, which that one's
        # restart would end under this one's (#1325's Codex, rounds 3 and 5); its writer gone
        # too, a bot that crashed, whose next start holds it again (#1341's Codex)
        err.write(f"The bots hold every workshop's approvals for another check's restart, until "
                  f"{_at(until)}: nothing was asked; run this again after their restart, or "
                  "after that time.\n")  # fmt: skip
        return Check(REFUSED, [])
    return None


def _held(
    state_dir: Path, wait: float, err: TextIO, clock: Callable[[], float],
    monotonic: Callable[[], float], sleep: Callable[[float], None], rid: str | None = None,
    none_planned: bool = False, replace: str | None = None,
) -> Check:  # fmt: skip
    """`hold`'s request and wait, under its lock: the request withdrawn only while it is this
    check's own, so that it never ends another's hold. Its request is written over the one
    there, `replace`'s granted one too, by a rename: never a moment with none (#1422)."""
    if (refused := _granted(state_dir, err, clock, replace)) is not None:
        return refused
    request, answered = state_dir / HOLD_REQUEST, state_dir / HOLD_ANSWER
    rid = rid or os.urandom(8).hex()
    new = request.with_name(f"{HOLD_REQUEST}.new")
    until = clock() + wait + GRACE

    def withdraw() -> bool:
        try:  # strict: a request it can't read is said, never taken for gone (#1344's Codex)
            there = (_request(request, strict=True) or {}).get("id")
            if there == rid:
                request.unlink(missing_ok=True)
        except OSError as exc:
            err.write(f"The request can't be withdrawn ({_why(exc)}): the hold lasts until its "
                      "time.\n")  # fmt: skip
            return False
        # a check cut before its request took `replace`'s place leaves that hold to its time
        return replace is None or there != replace  # (#1422)

    try:  # from the request's publication on, withdrawn on any way out (#1341's Codex)
        try:
            _write(new, json.dumps({"version": 1, "id": rid, "until": until}).encode("utf-8"))
            os.replace(new, request)
        except OSError as exc:  # one line, never a traceback (#1337)
            err.write(f"hold-request can't be written ({_why(exc)}): nothing was asked.\n")
            return Check(REFUSED, [])
        return _wait(answered, rid, until, withdraw, state_dir, wait, err, clock, monotonic, sleep,
                     none_planned)  # fmt: skip
    except BaseException as exc:  # an interrupted check holds nothing (#1337): Ctrl-C, SIGHUP,
        gone = False  # SIGTERM (`main`), a stderr gone
        try:
            with contextlib.suppress(OSError):
                gone = withdraw()
        except BaseException as again:  # a second signal during the withdrawal, which may or may
            again.withdrawn = None  # type: ignore[attr-defined]  # not have gone: unknown (#1422,
            raise  # N6; #1457's Codex, round 2)
        exc.withdrawn = gone  # type: ignore[attr-defined]  # for `main`'s line (#1356 item 6)
        raise


def _wait(
    answered: Path, rid: str, until: float, withdraw: Callable[[], bool], state_dir: Path,
    wait: float, err: TextIO, clock: Callable[[], float], monotonic: Callable[[], float],
    sleep: Callable[[float], None], none_planned: bool = False,
) -> Check:  # fmt: skip
    """`_held`'s wait for the bot's answer to request `rid`, then the plans check."""
    started, said = monotonic(), None
    while True:
        answer, live = _answer(answered)
        mine = answer is not None and answer.get("id") == rid
        if mine and answer.get("held") is True and live and clock() < until:  # a hold in time
            # (a check suspended past `until` finds the bot's answer stale: #1325's Codex), and
            # its bot still runs once the plans are read (round 5)
            plans = io.StringIO()
            done = check(state_dir, wait=0, report=False, err=plans, clock=clock)
            if done.status != 0:  # the plans unknown: no restart, and no hold kept (#1337)
                gone = withdraw()  # said as it went (#1356 item 6)
                err.write(plans.getvalue())
                err.write("The hold is withdrawn, and nothing changed.\n" if gone
                          else "The hold lasts until its time, and nothing changed.\n")  # fmt: skip
                return Check(1, done.found)
            planned = [f.name for f in done.found if f.state == PLANNING]
            if none_planned and planned:  # a plan asked for since the answer (#1337)
                gone = withdraw()  # said only where it went (#1344's Codex, round 4)
                err.write(plans.getvalue())
                hold = "the hold is withdrawn" if gone else "the hold lasts until its time"
                err.write(f"not quiet: {' '.join(planned)} still being planned: {hold}; run this "
                          "again once posted\n")  # fmt: skip
                return Check(1, done.found)
            if _answer(answered) == (answer, True) and clock() < until:  # (#1337: in time)
                err.write("The bots hold every workshop's approvals until their restart, and "
                          "nothing else is under way: restart them now (#1298).\n")  # fmt: skip
                err.write(plans.getvalue())
                return done
            answer, live = _answer(answered)
        if mine and answer is not None and answer.get("held") is True and not live:
            # its bot ended after its answer, and holds nothing (#1325's Codex, round 5)
            withdraw()
            err.write("The bot that held stopped before the restart, and holds nothing now: "
                      "nothing changed; run this again.\n")  # fmt: skip
            return Check(REFUSED, [])
        if mine and answer is not None and answer.get("held") is True and clock() >= until:
            withdraw()  # the bot holds no longer (#1325's Codex, round 4; #1337)
            err.write("The hold's time ran out before the check's end: nothing changed; run "
                      "this again.\n")  # fmt: skip
            return Check(REFUSED, [])
        waited = monotonic() - started
        # a bot that stops meanwhile (a `!set-workshop`'s restart, say) leaves the request to
        # its next start, which answers it (#1325's Codex, round 3): the wait goes on
        if waited >= max(wait, HANDSHAKE) or (mine and waited >= wait):
            gone = withdraw()  # said as it went (#1356 item 6)
            err.write("Not quiet after the wait: the hold is withdrawn, and nothing changed.\n"
                      if gone else "Not quiet after the wait: the hold lasts until its time, and "
                      "nothing changed.\n")  # fmt: skip
            done = check(state_dir, wait=0, report=False, err=err, clock=clock)
            # no plan holding it then: the hold's own refusal, not the plans' (#1344's Codex)
            return Check(1 if done.status else REFUSED, done.found)
        if mine and (said is None or monotonic() - said >= SAY_EVERY):  # it holds
            try:
                names = "; ".join(line(f, clock()) for f in read(state_dir, clock()) if f.cut)
            except Exception:  # said at the end, if it lasts
                names = ""
            err.write(f"Approvals held; waiting for {names or 'a request, a !status or a disk'}"
                      " to end (--wait).\n")  # fmt: skip
            said = monotonic()
        sleep(EVERY)


def withdraw(state_dir: Path, rid: str, err: TextIO) -> None:
    """`--withdraw ID`: the request `rid` goes, if it is still the one served, as a check that
    gives up withdraws its own; for `deploy.sh`, whose run stopped between its check and its
    restart (#1337). Under `hold.lock`; while another check holds it, that check has replaced
    the request or will refuse, so nothing is done. Never an error: the hold then lasts until its
    `until` at most."""
    request = state_dir / HOLD_REQUEST
    try:
        lock = os.open(state_dir / HOLD_LOCK, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    except OSError as exc:
        err.write(f"hold.lock can't be opened ({_why(exc)}): the hold lasts until its time.\n")
        return
    try:
        for _ in range(WITHDRAW_TRIES):  # a check that refuses this hold holds the lock for an
            try:  # instant (#1344's Codex): retried while the request is still this one
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if (_request(request, strict=True) or {}).get("id") != rid:
                    return
                time.sleep(EVERY / 20)
        else:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # its BlockingIOError, said below
        if (_request(request, strict=True) or {}).get("id") == rid:  # (#1344's Codex)
            request.unlink()
            err.write("The bots' hold for this restart is withdrawn.\n")
    except OSError as exc:  # another check's lock, or the request's: left to its time
        err.write(f"The hold is left until its time ({_why(exc)}).\n")
    finally:
        os.close(lock)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m zab.admin.inflight",
        description="The plans in flight on the admin bots, which a deploy's restart would "
        "reach (docs/ADMIN.md §2.4 step 6).",
    )
    parser.add_argument("--state-dir", type=Path, default=Path(STATE_DIR))
    parser.add_argument(
        "--wait", type=float, default=0.0, help="seconds to wait for those applying or approved"
    )
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--report", action="store_true", help="name them; never wait or refuse")
    how.add_argument(
        "--hold", action="store_true",
        help="hold the bots' approvals until their restart, once quiet (#1298)",
    )  # fmt: skip
    how.add_argument("--withdraw", metavar="ID", help="withdraw the hold ID asked for (#1337)")
    parser.add_argument("--id", help="with --hold: the request's ID, 16 hex digits (#1337)")
    parser.add_argument(
        "--none-planned", action="store_true",
        help="with --hold: refuse while a plan is being planned, the hold withdrawn (#1337)",
    )  # fmt: skip
    parser.add_argument(
        "--replace", metavar="ID",
        help="with --hold: take over the hold ID, granted, in one step; refused while no bot "
        "that holds runs (#1422)",
    )  # fmt: skip
    args = parser.parse_args(argv)
    if not 0 <= args.wait <= 7200:
        parser.error("--wait: 0 to 7200 seconds")
    for given in (args.id, args.withdraw, args.replace):
        if given is not None and not _ID.fullmatch(given):
            parser.error("an ID: 16 lowercase hex digits")
    if (args.id is not None or args.none_planned or args.replace is not None) and not args.hold:
        parser.error("--id, --replace and --none-planned go with --hold")
    if args.id is not None and args.replace is not None:  # its own ID random, never one the bot
        parser.error("--replace takes no --id")  # held before, whose answer would pass it unasked
        # (#1452's Codex, rounds 1 and 2)
    if args.withdraw is not None:
        withdraw(args.state_dir, args.withdraw, sys.stderr)
        return 0
    if args.hold:
        for signum in (signal.SIGHUP, signal.SIGTERM):  # a lost connection, a stop: as Ctrl-C,
            signal.signal(signum, signal.default_int_handler)  # which withdraws (#1337)
        try:
            done = hold(args.state_dir, wait=args.wait, err=sys.stderr, rid=args.id,
                        none_planned=args.none_planned, replace=args.replace)  # fmt: skip
        except KeyboardInterrupt as exc:  # said as the withdrawal went (#1356 item 6); before
            gone = getattr(exc, "withdrawn", ...)  # unset: before one, the hold to replace, if any,
            if gone is None or (gone is ... and args.replace is not None):  # stands (#1452's Codex;
                which = "the hold to replace" if gone is ... else "the hold"  # its review, N3);
                said = (f"Interrupted: nothing changed; {which}, if it still stands, lasts until "
                        "its time.")  # fmt: skip  # None, a withdrawal cut, may have left this
                # check's own request, which the hold to replace no longer names (N6; #1457's
                # Codex, round 3)
            elif gone is False:
                said = "Interrupted: the hold lasts until its time, and nothing changed."
            else:
                said = "Interrupted: the hold is withdrawn, and nothing changed."
            with contextlib.suppress(OSError):
                print(said, file=sys.stderr)
            return REFUSED
    else:
        done = check(args.state_dir, wait=args.wait, report=args.report, err=sys.stderr)
    print(" ".join(f.name for f in done.found if f.cut))
    return done.status


if __name__ == "__main__":
    sys.exit(main())
