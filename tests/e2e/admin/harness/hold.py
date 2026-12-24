"""The restart's hold, as A10's hold parts see it on the test admin server (docs/ADMIN.md §2.4
step 6, §7; #1298, #1337).

- **BOOTSTRAP's own blocks.** The blocks are taken from the document itself, as the doc tests
  take them (`tests/workshop/test_bootstrap_doc.py`), so the scenario runs what a deployer
  pastes. Each `ssh -t "$HOST" "…"` block's remote part is unquoted by a local `bash`, as the
  deployer's shell does, with the variables a block names (`T`, `F`) set (`remote`). The
  harness's own SSH connection then runs it, as `ubuntu` (`Server.run`).
- **The check's lines,** as `zab.admin.inflight` and `deploy.sh` write them. The offline test
  holds them equal to the sources' (`test_harness_hold.py`). In `deploy.sh`'s output, a line of
  the check's may follow its confirmation's prompt on the same line (`DEPLOY_OTHER`).
- **The hold's files,** read as `zab-admin`, their owner, by one fixed script (`STATE`), never
  as root, who would follow a link that a `zab-admin` process left there (#1359's Codex, round
  4): the request and the answer as their bytes say; whether a process holds a lock on the
  answer (its writer runs), on `hold.capable` (a bot from #1298 on runs) and on
  `state.db.marks` (#1321's marks are live); and the `handed` table's rows.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from e2e.harness.vm import connect_failure

BOOTSTRAP = Path(__file__).resolve().parents[4] / "docs" / "BOOTSTRAP.md"
VAR = "/var/lib/zab-admin"
PYTHON = "/opt/zab-admin/current/.venv/bin/python"
#: `zab.admin.inflight`, as `zab-admin`, with these arguments (`Server.as_admin`)
INFLIGHT = (PYTHON, "-I", "-B", "-m", "zab.admin.inflight")

#: Its lines (`inflight.hold`, `main`), and `deploy.sh`'s refusals after it
HELD = ("The bots hold every workshop's approvals until their restart, and nothing else is under "
        "way: restart them now (#1298).")  # fmt: skip
LEGACY = ("The running bot holds nothing for a restart (a release before #1298): the check without "
          "a hold.")  # fmt: skip
NOT_QUIET = "Not quiet after the wait: the hold is withdrawn, and nothing changed."
INTERRUPTED = "Interrupted: the hold is withdrawn, and nothing changed."
_OTHER = (
    r"The bots hold every workshop's approvals for another check's restart, until "
    r"[0-9]{2}:[0-9]{2}:[0-9]{2}Z: nothing was asked; run this again after their restart, or "
    r"after that time\.$"
)
#: The other check's refusal, a line of its own: `inflight`'s output, a block's
OTHER = re.compile(f"^{_OTHER}", re.MULTILINE)
#: `deploy.sh`'s confirmation (`confirm`: `Type %s to %s: `). Answered from a pipe, as the
#: harness answers it, it is not echoed, so the prompt ends with no newline.
PROMPT = r"Type \S+ to [^\n:]*: "
#: The same refusal in `deploy.sh`'s output: at a line's start, or after its prompt on the same
#: line (#1359's live run, 20261207T081522Z-a4df343b)
DEPLOY_OTHER = re.compile(f"^(?:{PROMPT})?{_OTHER}", re.MULTILINE)
REFUSED_HOLD = ("deploy.sh: the bots' hold for the restart was refused, or ended before it "
                "(above): nothing was deployed. Deploy again as that line says")  # fmt: skip
REFUSED_PLAN = ("deploy.sh: a plan is applying or approved, or state.db can't be read (above): "
                "nothing was deployed.")  # fmt: skip
#: `inflight --hold`'s exit status when the hold, not the plans, stops it (`inflight.REFUSED`)
REFUSED = 3


def waiting(plan: str, workshop: str) -> re.Pattern[str]:
    """The check's line while `plan`, a `!protect` of `workshop`, applies."""
    return re.compile(
        rf"^Approvals held; waiting for {re.escape(plan)}, applying on {re.escape(workshop)}'s "
        r"bot \(!protect\) for [0-9]+ min to end \(--wait\)\.$",
        re.MULTILINE,
    )


#: The bot's answer to an approval while a restart holds it, as ADMIN §2.4 step 6 gives it,
#: never taken from the bot's own formatter (#1356 item 12; the offline test holds it to ADMIN)
BUSY = (
    "busy: the bot restarts shortly (ADMIN §2.4 step 6). Nothing was recorded: send the approval "
    "again after it, before {plan} expires."
)
#: Its answer while a plan of the same workshop applies and no restart holds it (planning.py's
#: approval; the review's N3)
APPLYING_BUSY = (
    "busy: {held} is applying. Nothing was recorded: send the approval again once it is done, "
    "before {plan} expires."
)


def busy(plan: str) -> str:
    """The bot's answer to an approval of `plan` while a restart holds it."""
    return BUSY.format(plan=plan)


def applying_busy(held: str, plan: str) -> str:
    """The bot's answer to an approval of `plan` while `held` applies, with no hold."""
    return APPLYING_BUSY.format(held=held, plan=plan)


# ------------------------------------------------------------------- BOOTSTRAP's blocks


#: An SSH block's quoted remote part, as typed in BOOTSTRAP.md (the doc tests' pattern)
BLOCK = re.compile(r'ssh -t "\$HOST" "((?:[^"\\]|\\.)*)"')


def in_band_restart(text: str) -> str:
    """§13.4's restart after an in-band upgrade the bot didn't see end: its block, as typed."""
    start = text.index("- **The bot restarted while the apply ran**")
    found = next(m for m in BLOCK.finditer(text, start) if "--hold" in m[1])
    assert "systemctl restart zab-admin-bot.service" in found[1], found[1]
    return found[1]


def secret_install(text: str) -> str:
    """§16 step 2's install and restart under its hold: its block, as typed."""
    found = [m[1] for m in BLOCK.finditer(text) if "--none-planned" in m[1]]
    assert len(found) == 1, found
    return found[0]


def remote(typed: str, **env: str) -> str:
    """What the deployer's local shell hands `ssh`: `typed` unquoted and expanded by `bash`, with
    `env` (`T`, `F`) set. `typed` is this repository's own text (`BOOTSTRAP`)."""
    run = ["bash", "-u", "-c", f'printf %s "{typed}"']  # a name it doesn't set fails here, never
    # expands to nothing in a root `install` (the review's N5)
    done = subprocess.run(  # noqa: S603 - an argument list, this repository's text
        run, capture_output=True, text=True, check=True,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env},
    )  # fmt: skip
    return done.stdout


# ------------------------------------------------------------------- the hold's files

#: As `zab-admin`: the hold's files in the directory `$1` (the bots' state), as one line of JSON.
STATE = r"""
import fcntl, json, os, sqlite3, sys
from pathlib import Path
var = Path(sys.argv[1])
def text(name):
    try:
        return json.loads((var / name).read_text())
    except FileNotFoundError:
        return None
def answer():
    # the answer and whether its writer runs, on one descriptor: never one file's JSON with
    # another's lock, as a bot that replaces it between two opens would give (#1377's Codex)
    try:
        fd = os.open(var / "hold-answer", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {"answer": None, "answer_live": None}
    try:
        with os.fdopen(os.dup(fd), "rb") as f:
            found = json.loads(f.read())
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            live = False
        except BlockingIOError:
            live = True
    finally:
        os.close(fd)
    return {"answer": found, "answer_live": live}
def locked(name, how):
    try:
        fd = os.open(var / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        fcntl.flock(fd, how | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False
rows = []
if (var / "state.db").exists():
    db = sqlite3.connect((var / "state.db").as_uri() + "?mode=ro", uri=True, timeout=10)
    try:  # no table: a release before #1321, which marks none; any other error is said
        known = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'handed'")
        if known.fetchone():
            rows = db.execute("SELECT workshop, plan FROM handed ORDER BY workshop").fetchall()
    finally:
        db.close()
print(json.dumps({
    "request": text("hold-request"), **answer(),
    "capable": locked("hold.capable", fcntl.LOCK_EX),
    "marks": locked("state.db.marks", fcntl.LOCK_SH),
    "handed": [list(r) for r in rows],
}))
"""


@dataclass(frozen=True)
class State:
    request: dict[str, Any] | None
    answer: dict[str, Any] | None
    answer_live: bool | None
    capable: bool | None
    marks: bool | None
    handed: list[list[Any]]

    @property
    def answered(self) -> bool:
        """The bot has answered the request there now, held or not yet."""
        return bool(self.request and self.answer and self.answer.get("id") == self.request["id"])


#: As `zab-admin`: the `expires` the store keeps for plan `$2` (its number), under `$1`, read-only
#: (#1457's Codex): its message says only the minute
EXPIRES = r"""
import sqlite3, sys
from pathlib import Path
db = sqlite3.connect((Path(sys.argv[1]) / "state.db").as_uri() + "?mode=ro", uri=True, timeout=10)
try:
    row = db.execute("SELECT expires FROM plans WHERE id = ?", (int(sys.argv[2]),)).fetchone()
finally:
    db.close()
print("" if row is None or row[0] is None else repr(float(row[0])))
"""


class ReadFailed(RuntimeError):
    """A read of the hold's files or of the store that failed, with its `Result`, which tells a
    connect failure (`poll` reads again) from any other (#1503's review, B1)."""

    def __init__(self, message: str, result: Any) -> None:
        super().__init__(message)
        self.result = result


def expires(server: Any, plan: str, var: str = VAR, timeout: float = 60) -> float | None:
    """When the store says `plan` (`P-<n>`) expires, to the second; None when it keeps none."""
    done = server.as_admin("python3", "-I", "-c", EXPIRES, var, plan.removeprefix("P-"),
                           timeout=timeout)  # fmt: skip
    if done.returncode != 0:
        raise ReadFailed(f"{plan}'s expiry can't be read: {done.stderr.strip()[-300:]}", done)
    said = done.stdout.strip()
    return float(said) if said else None


def state(server: Any, var: str = VAR, timeout: float = 60) -> State:
    done = server.as_admin("python3", "-I", "-c", STATE, var, timeout=timeout)
    if done.returncode != 0:
        raise ReadFailed(f"the hold's files can't be read: {done.stderr.strip()[-300:]}", done)
    return State(**json.loads(done.stdout))


#: `poll`'s read that never started: its time was up when a worker thread took it
LATE = object()


def connected(server: Any) -> Callable[[BaseException], bool]:
    """Whether a read's failure came before its command ran, at the TCP connect or the banner
    (`vm.connect_failure`, #517 item 4): `poll` then reads again at its next turn, inside its
    time, since a read given only what is left of it may be too short for `Vm.call`'s own retry,
    which needs 21 s (#1503's review, B1). Any other failure is the read's own error."""
    host = getattr(getattr(server, "vm", None), "host", None)

    def failed_at_connect(exc: BaseException) -> bool:
        result = getattr(exc, "result", None)  # `ReadFailed`'s, or `RemoteError`'s
        return host is not None and result is not None and bool(connect_failure(result, host))

    return failed_at_connect


async def poll(
    read: Callable[[float], Any],
    done: Callable[[Any], bool],
    late: Callable[[Any], str],
    within: float,
    every: float = 1,
    again: Callable[[BaseException], bool] = lambda _: False,
) -> Any:
    """`read(seconds)` every `every` seconds until `done` holds for what it read: a
    `TimeoutError`, saying `late(<the last read>)`, once `within` seconds have passed. Each read
    is given only what is left of them as its own timeout, taken in the worker thread as the
    read starts, never before its wait for a thread (#1503's Codex), none starts once they have
    passed, and one that ends after them, even with a result, counts for nothing (its process's
    start isn't in its timeout; round 2): so one slow SSH read never carries the poll past them,
    and a read that fails once they have passed (cut by that timeout) is the poll's
    `TimeoutError` too (#1462 item 13; #1457's Codex).

    What the bound leaves out (#1503's Codex, round 3): the wait for a worker thread while the
    pool is busy, and a read's process start, which `subprocess.run`'s timeout doesn't count. The
    poll can return that much past `within`, and the tests accept it so: 4 s for a 3 s poll, a
    4 s wait for a thread, and 10.15 s for a 10 s one, a 0.15 s start. No `asyncio.timeout`
    bounds the await: it would return on time and leave the SSH read running in its thread.

    A read that fails before `within` raises its own error, unless `again` says it may be read
    again (`connected`: it failed at the connect): the poll then reads again at its next turn,
    as main's reads, given their own 60 s, had `Vm.call` retry it (#1503's review, B1). So such a
    poll's `within` must exceed ssh's own connect timeout (`vm.CONNECT_TIMEOUT_S`, 15 s) by a
    pause and a read, or a connect that runs into that timeout leaves no time to read again (its
    re-review, B2)."""
    deadline, found, failed = time.monotonic() + within, None, None

    def bounded() -> Any:  # in the worker
        left = deadline - time.monotonic()
        if left <= 0:
            return LATE
        got = read(left)  # a process's start isn't in its timeout (#1503's Codex, round 2)
        return got if time.monotonic() <= deadline else LATE

    while True:
        try:
            got = await asyncio.to_thread(bounded)
        except RuntimeError as exc:  # `state`'s, `expires`'s, a `RemoteError`
            if time.monotonic() >= deadline:
                raise TimeoutError(late(found)) from exc
            if not again(exc):
                raise
            got, failed = LATE, exc  # failed at the connect: read again at the next turn
        else:
            if got is LATE:
                raise TimeoutError(late(found)) from failed
            found, failed = got, None
            if done(found):
                return found
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError(late(found)) from failed
        await asyncio.sleep(min(every, left))


async def answered(server: Any, within: float = 60) -> State:
    """The hold's files once the bot has answered the request there, every second."""
    return await poll(
        lambda t: state(server, timeout=t), lambda found: found.answered,
        lambda found: f"the bot never answered the hold's request: {found}", within,
        again=connected(server),
    )  # fmt: skip


async def withdrawn(server: Any, within: float = 30) -> State:
    """The hold's files once no request is there, every second: 30 s, room for one connect that
    runs into ssh's 15 s timeout, the pause and a read (#1503's re-review, B2)."""
    return await poll(
        lambda t: state(server, timeout=t), lambda found: found.request is None,
        lambda found: f"the hold's request is still there: {found and found.request}", within,
        again=connected(server),
    )  # fmt: skip


async def kept(server: Any, plan: str, within: float = 30) -> float:
    """`plan`'s expiry as the store keeps it, once the bot has written it, every second: the
    bot writes it when its approval message's send returns (`Plans._post`), which can come
    after Zulip shows that message to `Talk.request` (#1457's Codex, round 4; its review, B1)."""
    return await poll(
        lambda t: expires(server, plan, timeout=t), lambda found: found is not None,
        lambda _: f"{plan}'s expiry is still unset in the store after {within:.0f} s", within,
        again=connected(server),
    )  # fmt: skip


async def unmarked(server: Any, within: float = 120) -> State:
    """The hold's files once `handed` is empty: an apply's mark goes after its result and the
    backup after it (#1321), every 2 seconds."""
    return await poll(
        lambda t: state(server, timeout=t), lambda found: not found.handed,
        lambda found: f"a plan is still marked: {found and found.handed}", within, every=2,
        again=connected(server),
    )  # fmt: skip


# ------------------------------------------------------------------- a block's lines

#: The block `$2` run by `bash`, its standard error in the file `$1` while it runs and then on
#: this script's own, with its exit status: so that a part reads a line as the block writes it
#: (`said`), and the block's result has every line all the same (#1359's Codex, round 4).
LOGGED = r"""bash -c "$2" 2>"$1"
s=$?
cat -- "$1" >&2
exit "$s"
"""


async def said(
    server: Any, log: str, line: re.Pattern[str], within: float = 60, every: float = 1
) -> str:
    """The file `log` (a block's standard error, `LOGGED`) once `line` is in it."""
    done = await poll(
        lambda t: server.run(["cat", "--", log], check=False, timeout=t),
        lambda found: bool(line.search(found.stdout)),
        lambda found: f"never said ({line.pattern}): {found and found.stdout[-300:]}", within,
        every,
    )  # fmt: skip
    return done.stdout


# ------------------------------------------------------------------- the bot's restarts

BOT = "zab-admin-bot.service"


def since(text: str) -> float:
    """`systemctl show -p ActiveEnterTimestamp --value`'s time (`Mon 2026-12-07 06:10:48 UTC`),
    as Unix seconds."""
    stamp = text.strip()
    return datetime.strptime(stamp.replace(" UTC", " +0000"), "%a %Y-%m-%d %H:%M:%S %z").timestamp()


def started(server: Any, timeout: float = 120) -> float:
    """When the bot last started, as systemd says."""
    done = server.run(["systemctl", "show", "-p", "ActiveEnterTimestamp", "--value", BOT],
                      timeout=timeout)  # fmt: skip
    return since(done.stdout)


async def restarted(server: Any, before: float, within: float = 120, every: float = 2) -> float:
    """When the bot started again after `before` (systemd's own start after a `kill`, 5 s after
    the process ends: `RestartSec`)."""
    return await poll(
        lambda t: started(server, timeout=t), lambda at: at > before,
        lambda _: f"the bot never started again after {before}", within, every,
        again=connected(server),
    )  # fmt: skip


async def granted(server: Any, rid: str, within: float = 60, every: float = 1) -> State:
    """The hold's files once a running bot answers the request `rid` `held` (its answer's lock
    held: a writer runs), as a start that carries the last process's grant does (#1356 item 9)."""

    def held(found: State) -> bool:
        mine = found.request is not None and found.request.get("id") == rid
        return bool(mine and found.answer == {"version": 1, "id": rid, "held": True}
                    and found.answer_live)  # fmt: skip

    return await poll(
        lambda t: state(server, timeout=t), held,
        lambda found: f"no running bot holds for {rid}: {found}", within, every,
        again=connected(server),
    )  # fmt: skip


#: As root: SIGINT to the `zab.admin.inflight --hold` that `zab-admin` runs, as a Ctrl-C does.
#: By its owner too, so that neither this command's `sudo` (root's) nor its shell is matched.
INTERRUPT = [
    "sudo",
    "pkill",
    "-INT",
    "-u",
    "zab-admin",
    "-f",
    "--",
    r"zab[.]admin[.]inflight --hold",
]
