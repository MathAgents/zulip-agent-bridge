"""The runner: a plan's scripts, run (docs/ADMIN.md §2.3, §2.4, §2.7, §2.8; #342, PR 10).

`Runner` is `planning.Runner`. It runs in the bot's process, through the bot's plan store, audit
log and scrubber (`AdminServer`).

- **Processes** (`Runner.run`). Each step's argument list as `actions.build` made it: no shell
  (CONTRIBUTING.md, rule 3), the release venv's Python with `-E -s -B -u` (§2.3: not `-I`, since
  the scripts import their siblings). Stdin is /dev/null. The environment is built, never
  inherited: `PATH`, `HOME` (the state directory, whose `.ssh` holds the fleet key), `LANG`, the
  plan's own `TMPDIR`, and `GH_TOKEN` only for a step that names it. No AWS key (the role comes
  through IMDS), and no agent's credential (CONTRIBUTING.md, rule 2). Each run leads its own
  process group; when its leader ends, the rest of the group is killed. A process that leaves the
  group (`setsid`, as a daemonizing ssh master would; no script of the release does) is beyond
  `killpg`: the run waits `DRAIN` seconds for the output it holds, and the unit's cgroup ends it
  when the bot stops (`KillMode`, with the runner's second part).
- **Time** (§2.4). One deadline by verb (`TIMEOUTS`) for a plan's dry runs and status read, and
  for `!status`; the apply gets the same. At the deadline the group gets SIGTERM, then SIGKILL
  after `GRACE`, and the output says so. When the bot stops (a cancelled task), the same within
  `STOP_GRACE`: nothing of the group is left running. The waits are `asyncio.timeout`, never
  `asyncio.wait_for`: on Python 3.11 that returns the exit code for a stop that comes as the
  process ends (gh-86296), and an apply would go on to its next step (#491).
- **Output** (§2.7). Stdout and stderr, merged in order. A `Capture` keeps the first `KEEP`
  characters, cut at a line: the rest is counted, never kept or shown. So everything kept is
  scrubbed whole, in one call, before anything cuts it, and a secret across a later cut shows
  neither its head nor its tail. Bytes that aren't UTF-8 decode to lone surrogates, which the
  scrubber deletes like any invisible character, never to a visible U+FFFD that would split a
  secret. A line that a kill cut short (the deadline's, a stop's, or the SIGKILL of what the
  leader left) is dropped: it could hold a secret's head alone. What `prepare` and `read`
  return is already scrubbed, with the note on a cut after it, where a key block cut at the end
  can't take the note in. Each plan's scrubbed dry run is saved as `runs/P-<n>/dry-run.txt`.
- **Plans** (§2.4 steps 2 and 3, `prepare`). Every dry run, then the status read, in the plan's
  fresh TMPDIR (`tmp/P-<n>`, removed after); a failing dry run refuses the plan, and one that
  says there is nothing to change (`Unchanged`, #708) offers none. The status read is captured
  apart, for the plan's table, and never hashed. The hash covers
  the verb's live state: each target's VMs (`vms`, `provider.targets`), or the dry runs' output,
  which `actions.normalize_dry_run` makes deterministic. Every character hashed is shown: a
  hashed dry run is refused once it passes `KEEP // 2` characters, or once the output shown is
  cut, so the plan's attachment, one scrubber call with the plan's own lines, holds all of it.
- **Apply** (§2.4 step 5, `apply`). The workshop's apply lock is taken before the first await, a
  second line behind the planner's busy mark. The hash is recomputed from the fleet as it is now
  (the VMs, or the dry run again), and `begin_apply` makes the plan APPLYING, or else EXPIRED,
  or STALE, said with what changed since the plan: the release, the commands, an input file, a
  target's VMs (`alice: i-1 → i-9`), the dry run. Then `apply_start`; the steps in order up to
  the first failure, with one progress message edited at most every `PROGRESS` seconds, only
  when it changed, and at most 19 times (`AdminBot.edit`), from everything so far, scrubbed
  whole and only its whole lines; and `apply_end` (`fleet.ApplyEnd`) on every way out: done,
  failed, timed out, an error, or cancelled. Both name the plan's `targets`, which the ledger
  reads for each row's end of the workshop (stage 3, #367), and a `!rollout`'s or
  `!adopt-spare`'s `settings`, each row's five settings (#1147, `kept.record`). The
  result shows the last lines of the scrubbed output and attaches the whole when that cuts it,
  a rollout's below what is left to do (`rolled`, #1938); `runs/P-<n>/apply.txt` keeps it.
  Its post is tried `POSTS` times while each try surely failed; the outcome is in the audit
  log, and the result says so when `apply_end` could not be written. §2.7's reloads come
  before each scrub that something is posted from: each progress edit, after its snapshot of the
  output, reloads the secrets if a secret's file or `out/` changed (`watch_secrets`: a key the
  snapshot holds was written to its file before it was printed), and `_end` reloads them all
  before the output is
  saved and the result posted. No step's output is posted in between: a progress edit shows the
  last line only, which is the running step's. A reload adds to the registry, so a secret
  replaced while a step ran is scrubbed under its old value as well as its new one, and the
  GitHub token a step is given is registered as the runner reads it (`_token`, #1300). After
  the result, still under the lock, the encrypted backup (`backup.Backups.after`, §1.7) if the
  apply changed a workshop's directory, or the last backup failed; its failure is said in the
  topic and changes nothing here. A cancelled apply stays APPLYING: the next start marks it
  INTERRUPTED (`PlanStore.recover`) and says so, and it never runs again on its own.
- **The roster lock** (#646). A slug is unique on the server (§2.1), and each roster verb's
  plan hashes the other workshops' rosters and the retired slugs. An apply of a roster verb
  (`!roster import`, `sync`, `remove`, `restore`, `rename`: the verbs that add, rename or
  exclude rows) takes the server's one roster lock after its workshop's, always in that order, and
  holds it from the recheck to its end. So the recheck, which reads the others' rosters again,
  and the script's own check of the slugs at apply run while no other roster verb runs. The
  other verbs write other columns of their own workshop's roster, never a slug, so two
  workshops approving at once can't both take one free slug, and the second, whose inputs the
  first changed, is STALE. A plan that waits for the lock says so in its topic, once
  (`roster_wait`), and holds its workshop's lock meanwhile; one whose TTL passed while it
  waited is EXPIRED before its recheck.
- **Rows** (`!retire`, #559). A plan whose steps name their row (`Step.row`) runs them in
  order, but a failure stops its row alone (`Rows`): the row's later steps are `not run`, and
  the other rows go on. A tolerated step's failure stops nothing. A step that needs the row's
  VM, for a row with none at apply (`Live.vms`, from the recheck), is `skipped: no VM` when
  `gone` (the plan says `unsynced`), and fails the row otherwise. Only the deadline, or a step
  of no row that fails, stops the rest. `apply_end` names each row's cells and whether it was
  retired (`fleet.ApplyEnd.rows`), for the ledger, and each step's row; the result shows them
  as a table, first, then what each stopped row's VM is left as and how to go on. The deadline
  is the action's (`Action.timeout`), which grows with its rows.
- **The VM synced is the VM torn down** (`!retire`; review of #564). Its scripts reach a row's
  VM by the roster's address or by its `participant` tag in any case (`Live.vms`), while its
  protection and teardown act on the VMs tagged with the slug exactly (`Live.tagged`). At plan
  time and at the apply's recheck, a row for which the two differ is refused, with what to fix,
  and so is a row with no VM found, unless the plan says `unsynced`; both are hashed. The plan
  shows each row's VMs as found. The apply then reads the tag again just before the row's
  protection off and its teardown (`TagGuard`, #1484), and stops the row when it is on any other
  VM than the one approved.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import dataclasses
import hashlib
import json
import logging
import os
import shutil
import signal
import tempfile
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zab.admin import actions as actions_mod
from zab.admin import kept, monthend, rolled
from zab.admin.actions import (
    DRY_RUN,
    IDLE_STOP_DEFAULT,
    KEPT_CELL,
    MONTH_END,
    NAMED_CELL,
    NO_VM,
    NOTHING,
    RETIRE,
    TARGETS,
    UNRECORDED,
    VERBS,
    Action,
    ActionError,
    Argv,
    Ending,
    Fleet,
    Live,
    Step,
    build_run,
    digests,
    protection_note,
    target_material,
)
from zab.admin.fleet import ApplyEnd, FleetError, RowEnd, read_roster, roster_rows
from zab.admin.grammar import VERSION_RE, Command, Selection
from zab.admin.planning import NOTE_CHARS, PART, Job, Prepared, noted_vm
from zab.admin.plans import APPLYING, APPROVED, DONE, EXPIRED, FAILED, STALE, Plan, fingerprint
from zab.admin.reads import footer, short
from zab.admin.scrub import (
    ATTACHMENT_BYTES,
    INLINE_CHARS,
    INLINE_LINES,
    MAX_SCRUB_CHARS,
    fence,
    span,
)

if TYPE_CHECKING:
    from zab.admin.bot import AdminBot, AdminServer

LOG = logging.getLogger("zab.admin.runner")
#: §2.4: how long a verb's apply may take, in seconds; its dry runs and status read too.
#: `teardown`: up to 300 s of retries for a VM refused as protected (#378), then EC2's waiter
TIMEOUTS = {
    "launch": 3600.0,
    "rollout": 1800.0,
    "final-sync": 1800.0,
    "export": 1800.0,
    "teardown": 1800.0,
    "upgrade-server": 1800.0,  # #569: a review, or a build and its wheels; its helper stops at 1500
    "upgrade-files": 1800.0,  # #993: the script waits 1200 s for the files host, then checks
    "trust-fix": 3600.0,  # #992: its dry runs; its apply's grows with its rows (Action.timeout)
}
TIMEOUT = 900.0  # every other verb, `!status` included
GRACE = 30.0  # at a timeout: SIGTERM, then SIGKILL this much later (§2.4)
STOP_GRACE = 5.0  # the same when the bot stops, well within systemd's TimeoutStopSec
DRAIN = 5.0  # seconds to read what is left in the pipe once the group is gone
PROGRESS = 60.0  # one progress edit at most this often, 19 in all (`AdminBot.edit`, D41)
POSTS, BACKOFF = 3, 2.0  # a result is posted in at most this many tries, 2 s, then 4 s apart
#: The output characters kept per run: one scrubber call scrubs them all (`MAX_SCRUB_CHARS`).
KEEP = MAX_SCRUB_CHARS - 4096
_CHUNK = 65536
_CUT = "[output cut here: {} more characters, neither kept nor shown]\n"
_KILLED = "[its last line, cut short by the kill, is not shown]\n"
_MATERIAL = """
CREATE TABLE IF NOT EXISTS plan_material (
    plan INTEGER PRIMARY KEY REFERENCES plans (id),
    material TEXT NOT NULL  -- JSON: what the plan's hash covered at plan time, for a STALE's why
);
"""
#: Each of a plan's targets → the IDs of the VMs its scripts could act on (`provider.targets`),
#: comma-joined; run in a thread.
Vms = Callable[[Fleet, tuple[str, ...]], Mapping[str, str]]


class RunnerError(Exception):
    """The runner can't run this; one line of its own words, never output."""


class Unchanged(RunnerError):
    """A plan's dry run says there is nothing to change (`NOTHING`, `Verb.nothing`; #627, #708):
    no plan is offered, and the planner answers it as a success, not a refusal."""


#: Its words: the plan's note, and the `unchanged` record's reason.
NOTHING_TO_CHANGE = "nothing to change, as its dry run says"


def timeout(verb: str) -> float:
    return TIMEOUTS.get(verb, TIMEOUT)


def says_nothing(action: Action) -> bool:
    """Whether a dry run's `NOTHING` exit means the plan has nothing to change: a verb whose
    script says so (`Verb.nothing`), of one step, so that no other step's dry run is left
    unread, and whose dry run passes the verb's `nothing_flag`, if it has one (`!provision
    repos`: `--invites-only` alone). Anything else that exits `NOTHING` is a failed dry run."""
    verb = VERBS.get(action.verb)
    if verb is None or not verb.nothing or len(action.steps) != 1:
        return False
    return not verb.nothing_flag or verb.nothing_flag in (action.steps[0].dry_run or ())


def limit(action: Action) -> float:
    """The apply's deadline: the action's own (`!retire`'s, by its rows), or the verb's."""
    return action.timeout or timeout(action.verb)


def script(argv: Argv) -> str:
    """The script that `argv` runs, as `aws/power.py`."""
    path = next((word for word in argv if word.endswith(".py")), argv[0])
    return "/".join(Path(path).parts[-2:])


def took(seconds: float) -> str:
    s = round(seconds)
    if s < 60:
        return f"{s} s"
    return f"{s // 60} min {s % 60} s" if s < 3600 else f"{s // 3600} h {s % 3600 // 60} min"


def roster_wait(plan: Plan, ahead: list[Plan]) -> str:
    """The line of a roster plan that waits for the roster lock (#646): the plan that holds it,
    or takes it next, and how many more come before this one. They are other workshops'."""
    first, more = ahead[0], f" and {len(ahead) - 1} more" * (len(ahead) > 1)
    return (
        f"⏳ {plan.name} waits for {first.name} of {first.workshop}{more}: slugs are unique on "
        "the server, so roster plans apply one at a time. Meanwhile this workshop answers its "
        "other approvals with `busy:`."
    )


class Capture:
    """Output as it arrives: its first `limit` characters, cut at a line, and a count of the
    rest. A cut between lines splits no secret in scope (§2.7 item 5), and nothing past it is
    ever kept, so it can't be shown."""

    def __init__(self, limit: int | None = None) -> None:
        self.limit = KEEP if limit is None else limit
        self.parts: list[str] = []
        self.size = self.dropped = 0
        self.full = False

    def feed(self, text: str) -> None:
        if self.full:
            self.dropped += len(text)
        elif self.size + len(text) <= self.limit:
            self.parts.append(text)
            self.size += len(text)
        else:
            whole = "".join(self.parts) + text
            cut = whole.rfind("\n", 0, self.limit) + 1
            self.parts, self.size, self.full = [whole[:cut]], cut, True
            self.dropped += len(whole) - cut

    def end_line(self, *, killed: bool) -> None:
        """End the last line before what follows: kept, or dropped when a kill may have cut it
        inside a secret, whose head alone no pattern matches."""
        kept = "".join(self.parts)
        if self.full or not kept or kept.endswith("\n"):
            return
        self.parts = [kept[: kept.rfind("\n") + 1] if killed else kept]
        self.size = len(self.parts[0])
        self.feed(_KILLED if killed else "\n")

    def kept(self, *, whole_lines: bool = False) -> str:
        """What is kept. `whole_lines`: without a last line still arriving, which could hold a
        secret's head without its tail."""
        kept = "".join(self.parts)
        return kept[: kept.rfind("\n") + 1] if whole_lines else kept

    def note(self) -> str:
        """The runner's own line saying what was dropped, if anything was. It goes after the
        scrubbed text, where a key block cut at the end can't take it in."""
        return _CUT.format(self.dropped) if self.full else ""

    def text(self) -> str:
        return self.kept() + self.note()


@dataclass(slots=True)
class Ran:
    """One run of a script: its exit code (negative: the signal that ended it); `ended` is
    "timeout" or "stopped" when the runner ended it, `killed` when that took SIGKILL for any of
    its group; `cut`, when the runner's own kill, or a drain cut short, may have cut its last
    line."""

    script: str
    code: int | None = None
    ended: str = ""
    killed: bool = False
    cut: bool = False
    row: str = ""  # the row it ran for (`Step.row`)
    at: float = 0.0  # when it began, by the bot's clock: `apply_end` records it (#570)
    took: float = 0.0  # its seconds

    @property
    def label(self) -> str:
        """The script, and the row it ran for: `aws/teardown.py for bob`."""
        return f"{self.script} for {self.row}" if self.row else self.script

    @property
    def ok(self) -> bool:
        """Exited 0 on its own: a script that exits 0 on the SIGTERM of a timeout still timed
        out (Codex on #354)."""
        return self.code == 0 and not self.ended

    @property
    def halted(self) -> bool:
        """push_config.py or trust_fix.py, ended on its own, halted its starts (#1031): the use
        of the VMs it started couldn't be read (`actions.STARTS_HALTED…`)."""
        halts = (actions_mod.STARTS_HALTED, actions_mod.STARTS_HALTED_FAILED)
        return not self.ended and self.script in actions_mod.HALTING and self.code in halts

    @property
    def halted_done(self) -> bool:
        """`halted`, with every row done all the same (`actions.STARTS_HALTED`)."""
        return self.halted and self.code == actions_mod.STARTS_HALTED

    def __str__(self) -> str:
        how, name = (", then SIGKILL" if self.killed else ""), self.label
        if self.code is None:
            return f"{name} could not be run"
        if self.ended == "timeout":
            return f"{name} timed out: SIGTERM{how}; exit {self.code}"
        if self.ended == "stopped":
            return f"{name} was stopped with the bot: SIGTERM{how}; exit {self.code}"
        return f"{name} exited {self.code}"

    @property
    def cell(self) -> str:
        """Its row's cell (`Rows`): `ok`, or why it failed, in a few words; a script's own exit
        that says why by itself (`EXITS`) is named."""
        if self.ok:
            return "ok"
        if self.code is None:
            return "failed: not run"
        if not self.ended and (why := EXITS.get((self.script, self.code))):
            return f"failed: {why}"
        return f"failed: {'timed out' if self.ended == 'timeout' else f'exit {self.code}'}"


class Rows:
    """Each row's cells as a per-row apply goes (module doc), in the action's order of rows and
    stages; `vms`, each row's VMs at apply (`Live.vms`); `approved`, for a `!retire` and a
    month-end run, the VM tagged with each row's slug as approved, the only one its protection
    off and teardown may start for (`TagGuard`, `RunHooks`), which its lines name (#1484)."""

    def __init__(
        self, action: Action, vms: Mapping[str, str], approved: Mapping[str, str] | None = None
    ) -> None:
        mine = [step for step in action.applied if step.row]
        self.cells: dict[str, dict[str, str]] = {step.row: {} for step in mine}
        self.stages = list(dict.fromkeys(step.stage for step in mine))
        self.order = {row: [step.stage for step in mine if step.row == row] for row in self.cells}
        self.stopped: set[str] = set()
        self.seconds: dict[str, float] = {}  # each row's steps' time, in seconds
        self.vms = vms
        self.approved = dict(approved or {})
        #: the rows that an earlier run of the same schedule held and didn't end: it may have
        #: done steps their cells don't show, and their lines say so (`_after`; #1484)
        self.resumed: frozenset[str] = frozenset()

    def resume(self, steps: Sequence[Step], finished: Mapping[str, Mapping[str, object]]) -> None:
        """A month-end run's rows resumed (#570): the stages an earlier run of the same schedule
        did (`finished`, as `monthend.done` has them), which this run skips, `ok` in their
        place among the row's whole chain (`steps`, before `monthend.order`), unless they run
        again (`start`). The result's table and `apply_end`'s cells then name them: this run's
        `apply_start` made the ledger forget the row's uninstall and sync, and its `apply_end`
        gives them back, whatever happens to the rest (Codex round 6 on #835)."""
        for row, cells in self.cells.items():
            done = finished.get(row, {})
            if not done:
                continue
            for stage in done:
                if stage not in self.order[row]:
                    cells[stage] = "ok"
            whole = [step.stage for step in steps if step.row == row]
            self.order[row] = [s for s in whole if s in done or s in self.order[row]]
        shown = {stage for order in self.order.values() for stage in order}
        whole = dict.fromkeys(step.stage for step in steps if step.row)
        self.stages = [stage for stage in whole if stage in shown]

    def skip(self, step: Step) -> bool:
        """Whether `step` doesn't run, its cell set: its row stopped, or no VM for it."""
        if not step.row:
            return False
        cells = self.cells[step.row]
        if step.row in self.stopped:
            cells[step.stage] = "not run"
            return True
        if step.vm and not self.vms.get(step.row):
            cells[step.stage] = NO_VM if step.gone else "failed: no VM"
            if not step.gone:
                self.stopped.add(step.row)
            return True
        return False

    def stop(self, step: Step, cell: str) -> None:
        """`step`'s row stops before it, with `cell` as its cell (a month-end run's row
        cancelled while the run applies, #570)."""
        self.cells[step.row][step.stage] = cell
        self.stopped.add(step.row)

    def ran(self, step: Step, ran: Ran, seconds: float = 0.0, *, stored: bool = True) -> None:
        """`step` ran; `stored`: False for an export that left no new archive (`archive_id`)."""
        cell = NO_ARCHIVE if ran.ok and not stored else ran.cell
        self.cells[step.row][step.stage] = cell
        self.seconds[step.row] = self.seconds.get(step.row, 0.0) + seconds
        if cell != "ok" and not step.tolerated:
            self.stopped.add(step.row)

    def retired(self, row: str) -> bool:
        """It ran to its last step, which exited 0: every step that could stop it passed."""
        return row not in self.stopped and self.cells[row].get(self.order[row][-1]) == "ok"

    def unsaved(self, row: str) -> list[str]:
        """The steps that save its work and failed, tolerated (`unsynced`): `final-sync`, …"""
        saving = ("start", "idle-stop", "uninstall", "final-sync", "export")
        return [s for s in saving if self.cells[row].get(s, "").startswith("failed")]

    def ends(self) -> dict[str, RowEnd]:
        """For `apply_end`: a step never reached (the deadline, the bot stopping) is `not run`."""
        return {
            row: RowEnd(tuple((s, cells.get(s, "not run")) for s in self.order[row]),
                        self.retired(row), round(self.seconds.get(row, 0.0)))
            for row, cells in self.cells.items()
        }  # fmt: skip

    def table(self) -> str:
        """`participant`, a column per stage, `time` and `retired`, as the scripts' tables are
        laid out (`admin_common.format_table`: two spaces between columns, a rule of dashes)."""
        ends = self.ends()
        head = ["participant", *self.stages, "time", "retired"]
        body = [[row, *(dict(end.cells).get(s, "") for s in self.stages), took(end.seconds),
                 "yes" if end.retired else "no"] for row, end in ends.items()]  # fmt: skip
        widths = [max(len(r[i]) for r in [head, *body]) for i in range(len(head))]
        lines = [head, ["-" * w for w in widths], *body]
        return "\n".join(
            "  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip() for r in lines
        )


def _signal(group: int, sig: int) -> bool:
    """`sig` to every process left in the group: whether it reached any; none left is fine."""
    try:
        os.killpg(group, sig)
    except ProcessLookupError:
        return False
    except OSError as exc:  # never: the group is the bot's own uid's
        LOG.warning("signal %d to group %d failed (%s)", sig, group, type(exc).__name__)
        return False
    return True


async def _stop(proc: asyncio.subprocess.Process, grace: float, ran: Ran) -> None:
    """SIGTERM to the group, and SIGKILL if its leader is still there after `grace`."""
    _signal(proc.pid, signal.SIGTERM)
    try:
        async with asyncio.timeout(grace):
            await proc.wait()
    except TimeoutError:
        ran.killed = True
        _signal(proc.pid, signal.SIGKILL)
        await proc.wait()


async def _pump(reader: asyncio.StreamReader, out: tuple[Capture, ...]) -> None:
    # not "replace": U+FFFD is visible, and would split a secret the scrubber then can't join
    decoder = codecs.getincrementaldecoder("utf-8")("surrogateescape")
    while chunk := await reader.read(_CHUNK):
        text = decoder.decode(chunk)
        for capture in out:
            capture.feed(text)
    text = decoder.decode(b"", final=True)
    for capture in out:
        capture.feed(text)


def _tail(text: str) -> tuple[str, bool]:
    """The last lines of scrubbed `text` that fit in a post (§2.7 item 5), fenced, and whether
    that leaves anything out. Only ever applied to text already scrubbed whole."""
    whole = text.removesuffix("\n") or "(no output)"
    body = "\n".join(whole.split("\n")[-INLINE_LINES:])
    while len(fence(body)) > INLINE_CHARS:
        cut = body.find("\n") + 1
        body = body[cut:] if cut else body[len(body) // 2 :]
    return fence(body), body != whole


def _fields(plan: Plan) -> dict[str, Any]:
    return {"plan": plan.name, "workshop": plan.workshop, "bot": plan.bot}


def _shown(job: Job) -> str:
    """The command a result or a progress line names: the plan's, or, for a part of a plan of
    every workshop (#995), its workshop and that workshop's own command."""
    if not job.part:
        return f"`{short(job.plan.command)}`"
    return f"{job.part} · `{short(' '.join(('!' + job.action.verb, *job.action.args)))}`"


def _stem(job: Job) -> str:
    """How its attachments' names begin: `P-12`, or, for a part of a plan of every workshop,
    `P-12-<workshop>`, so that one is never taken for the whole plan's (#1938)."""
    return f"{job.plan.name}-{job.part}" if job.part else job.plan.name


def _headed(job: Job, output: str) -> str:
    """`output` as attached: a part's says first which workshop of how many it covers."""
    if not job.part:
        return output
    every = job.plan.targets  # a server plan's: its workshops
    return (
        f"{job.part}: workshop {every.index(job.part) + 1} of {len(every)} of {job.plan.name}, "
        f"`{job.plan.command}`. Each workshop's output is a file of its own.\n{output}"
    )


def _step_record(ran: Ran) -> dict[str, Any]:
    """A step as `apply_end` records it, with its row when it has one (review of #564)."""
    out: dict[str, Any] = {"script": ran.script, "exit": ran.code, "ended": ran.ended}
    out |= {"at": round(ran.at, 1), "s": round(ran.took, 1)}  # A17 reads them (#570)
    return out | ({"row": ran.row} if ran.row else {})


def _rolled(
    job: Job, plan: Plan, steps: Sequence[Ran], scrubbed: str, outcome: str
) -> rolled.Rolled | None:  # fmt: skip
    """What a rollout did to its rows (#1938), or None for another verb. push_config.py begins
    none when a step before it fails, or when it refuses the run (exit 2)."""
    if job.action.verb != rolled.VERB:
        return None
    push = next((r for r in steps if r.script == PUSH), None)
    begun = push is not None and (push.ended or push.code not in (2, None))
    why = "" if begun else f"not reached: {steps[-1] if steps else 'no step ran'}"
    action, ws = job.action, job.part or plan.workshop
    return rolled.read(scrubbed, ws, action.targets, action.args, outcome, why)


#: Why a step that halted its starts with every row done fails the apply (#1031; `Ran.halted`).
#: A start that can't be read counts as a use that can't (`power.START_UNREAD`, #1410).
HALTED_DONE = (
    "it halted its starts, as the use or the start of 3 VMs in a row that it started couldn't be "
    "read, and did every row all the same: tell a deployer"
)
#: The steps that an apply runs on into after such a step: reads alone, `!rollout`'s status
#: read (`!trust-fix` has no step after its fix). Before any other, the halt stops the apply as
#: any failure does (#1031 item 10): a change would run on a fleet whose use check is broken.
READS_AFTER_HALT = frozenset({"admin/status.py"})
PUSH = "admin/push_config.py"  # as `script` names a rollout's step


def halted_done(steps: Sequence[Ran], total: int) -> bool:
    """Every step of `total` ran and exited 0 but one that halted its starts with every row
    done (#1031): the ledger takes the apply as an exit 0 (`ApplyEnd.halted`), and its title
    names the halt. A later step that failed is named instead (item 8)."""
    halts = any(r.halted_done for r in steps)
    return halts and len(steps) == total and all(r.ok or r.halted_done for r in steps)


#: The cell of a month-end run's row cancelled during the run, before its step (#570).
CANCELLED_CELL = "cancelled"
#: The cells of a step that ran: `ok`, or one whose record may not be on the log (`UNRECORDED`).
RAN = ("ok", UNRECORDED)


def archive_id(step: Step) -> tuple[int, ...] | None:
    """The archive a `!retire`'s row's `export` stores (`collect_exports.py`, its `--out-dir`), as
    its inode and mtime; () when there is none, or for any other step; None when it can't be
    read (`stored_new`)."""
    if step.stage != "export":
        return ()
    out_dir = step.argv[step.argv.index("--out-dir") + 1]
    try:
        found = os.stat(Path(out_dir) / f"export-{step.row}.tar.gz")
    except FileNotFoundError:
        return ()
    except OSError:
        return None
    return found.st_ino, found.st_mtime_ns


def stored_new(before: tuple[int, ...] | None, after: tuple[int, ...] | None) -> bool:
    """Whether an export stored a new archive, by its `archive_id` before and after: one is there
    now, and it isn't the one from before. False when either can't be read: an old archive may
    have been there, unseen (Codex round 1 on #1631)."""
    return bool(after) and before is not None and after != before


def unrecorded(cell: str) -> str:
    """The cell of a step whose `retire_step` record may not be on the log, keeping how the
    step went (Codex round 1 on #860): `UNRECORDED` for one that exited 0, which ran (`RAN`);
    else its own failure, or its skip, said failed, so that the row stops there, and the note:
    neither counts as a step that ran. A guard's stop, whose step never began, stays one (#1484)."""
    if cell == "ok":
        return UNRECORDED
    if cell.startswith("stopped: "):
        return f"{cell}, may not be on the audit log"
    said = cell if cell.startswith("failed") else f"failed: {cell}"
    return f"{said}, may not be on the audit log"


#: The looks in a row at which a month-end run's reads at its start may fail (the roster, EC2)
#: before its rows stop: until then each waits for the next look (review of #835, N8).
READ_TRIES = 5
#: Kept free in a result's message for its footer and the attachment's line (#559).
RESULT_ROOM = 600
#: A row's cell for a script's exit that says why by itself: final_sync.py's `GONE`, the row's
#: repository deleted or transferred by its participant (#714).
GONE_CELL = "repository gone"
#: protect.py's `NAMED` and teardown.py's `NOTHING_ENDED` (#1404): `actions.NAMED_CELL`,
#: `actions.KEPT_CELL`.
EXITS = {("admin/final_sync.py", 4): GONE_CELL, ("aws/protect.py", 3): NAMED_CELL,
         ("aws/teardown.py", 3): KEPT_CELL}  # fmt: skip
#: The cell of a `!retire`'s row's export that exited 0 and stored no archive, as
#: collect_exports.py does for a row not provisioned, which it skips (#1484, item 17).
NO_ARCHIVE = "failed: no archive"
#: Which row to fix when two name one VM, as the stopped rows' lines say it (#1404): the
#: script's output names it, by the VM's tag (Codex round 1 on #1424).
STALE_IP = (
    "its output says which row is likely wrong, by the VM's `participant` tag, as a rule one "
    "whose `ip` is stale (ORGANIZERS §7.2)"
)


def vms_found(
    action: Action, fleet: Fleet, vms: Mapping[str, str], tagged: Mapping[str, str],
    addressed: Mapping[str, str] | None = None,
) -> tuple[str, str]:  # fmt: skip
    """`!retire`'s rows and their VMs as found (module doc): the lines the plan shows, and why
    it is refused, or "". A row is refused when the VMs its scripts reach (`vms`: by its
    address, or a `participant` tag in any case) are not exactly those tagged with its slug
    (`tagged`), which its protection and teardown end; when it has more than one, since its
    steps sync the one at its address and its teardown would end them all (Codex on #564); or
    when none is found, unless the plan says `unsynced` (review of #564). So a row's teardown
    ends one VM, the one its steps reach; a VM away from the row's address can't be reached,
    and its row stops before its teardown, unless `unsynced` says to end it all the same; the
    plan flags it, from `addressed` (review of #564)."""
    region, unsynced = fleet.workshop.aws.region, "unsynced" in action.args
    lines, wrong, none = [f"── the rows' VMs, as the bot found them in {region}"], [], []
    many = []
    for row in action.targets:
        found, exact = vms.get(row, ""), tagged.get(row, "")
        if not found:
            none.append(row)
            then = ": the steps that need one are skipped (`unsynced`)" if unsynced else ""
            lines.append(f"{row}: no VM found{then}")
        elif found != exact:
            wrong.append(row)
            lines.append(f"{row}: {found}, but tagged participant={row}: {exact or 'none'}")
        elif "," in found:
            many.append(row)
            lines.append(f"{row}: {found}: more than one VM")
        else:
            r = next((r for r in fleet.rows if r.slug == row), None)
            named = r and (  # how the roster names its VM (#917)
                f"its roster instance {r.instance}" if r.instance
                else r.ip and f"at its roster address {r.ip}")  # fmt: skip
            away = addressed is not None and named and addressed.get(row) != found
            lines.append(f"{row}: {found}" + (
                f", not {named}: its steps can't reach it" if away else ""
            ))  # fmt: skip
    why = ""
    if many and not wrong:
        why = (
            f"{', '.join(many)}: more than one VM tagged with its slug: its steps sync the one at "
            "its roster address, and its teardown would end them all. End the others by hand, or "
            "tag them apart"
        )
    if wrong:
        why = (
            f"{', '.join(wrong)}: its steps reach VMs (by its address, or a tag in another case) "
            "other than those tagged participant=<slug>, which its teardown ends: "
            f"`!roster retag {wrong[0]}` tags the VM as the row's (a spare handed over keeps "
            "participant=zab-spare-N), or end it by hand"
        )
    elif none and action.verb != "retire":  # the schedule's (#570): no `unsynced` there
        why = (
            f"no VM found in {region} for {', '.join(none)}: `!retire {none[0]} unsynced` ends "
            f"it, or `!keep-until none {none[0]}` leaves it out; or check the roster's ip and "
            "region"
        )
    elif none and not unsynced:
        why = (
            f"no VM found in {region} for {', '.join(none)}: add `unsynced` to retire "
            f"{'it' if len(none) == 1 else 'them'} (the bots go, and the row is marked retired), "
            "in a plan of its own; or check the roster's ip and region"
        )
    return "\n".join(lines) + "\n", why


def _settings(action: Action) -> dict[str, Any]:
    """What a `!rollout`'s and an `!adopt-spare`'s `apply_start` and `apply_end` add (#1147): each
    target row's named values of the five settings, and push_config's defaults for the rest
    (`kept.record`), which the ledger reads (`fleet.Ledger`). Nothing for another plan."""
    return {} if action.settings is None else {"settings": dict(action.settings)}


def _left_out(action: Action) -> dict[str, Any]:
    """What a `!rollout` of `all`'s `apply_start` and `apply_end` add (#1559): the rows still in
    the workshop that `all` left out (`Action.left_out`), which the ledger reads. A field of its
    own, never one of `settings`: an earlier release's `kept.read` refuses a `settings` with a
    key it doesn't know, and would forget the rows' records. Nothing for another plan."""
    return {} if action.left_out is None else {"left_out": list(action.left_out)}


def _new_vms(action: Action, live: Live) -> dict[str, Any]:
    """What a `!launch`'s `apply_start` adds (#1559): its rows that get a new VM
    (`Action.new_vms`), less any whose VM `launch.py` finds by its tag and records again
    (`Live.reused`, from the recheck). Nothing for another plan."""
    if action.verb != "launch":
        return {}
    return {"new_vms": [row for row in action.new_vms if not live.reused.get(row)]}


def _chains(action: Action) -> dict[str, Any]:
    """What a `!retire`'s `apply_start` adds: each row's chain of stages, in order, which its
    `retire_step` records then fill in (#837; `fleet.Ledger.chains`). Nothing for another
    plan."""
    if action.verb != "retire":
        return {}
    chains: dict[str, list[str]] = {}
    for step in action.applied:
        if step.row:
            chains.setdefault(step.row, []).append(step.stage)
    return {"chains": chains}


def stopped_at(cells: Mapping[str, str]) -> str:
    """The step that stopped a row: a month-end run's row stopped before a step (#570),
    cancelled or by its guard (`RunHooks`), that step, which didn't run; otherwise its last
    failed cell, its cells being in the order its steps ran. An earlier one is a failure that
    `unsynced` tolerated (#820: an export that failed under `unsynced`, then a protection that
    stopped the row)."""
    halted = [stage for stage, cell in cells.items()
              if cell == CANCELLED_CELL or cell.startswith("stopped: ")]  # fmt: skip
    if halted:
        return halted[0]
    return [stage for stage, cell in cells.items() if cell.startswith("failed")][-1]


def _outs(dropped: Mapping[str, str], halted: Mapping[str, str], redone: Sequence[str] = ()) -> str:
    """The rows a month-end run left out, each with why (#570); and those whose work it saves
    again (`monthend.unsaved`)."""
    parts = []
    if redone:
        parts.append(
            "uninstalled and synced again, the ledger no longer having their work saved (a plan "
            f"since, such as a rollout, may have reinstalled the bridge): {', '.join(redone)}"
        )
    if dropped:
        parts.append("dropped out of the schedule: " + "; ".join(f"{s} ({w})" for s, w in
                                                                dropped.items()))  # fmt: skip
    if halted:
        parts.append("stopped before the run: " + "; ".join(f"{s} ({w})" for s, w in
                                                           halted.items()))  # fmt: skip
    return "; ".join(parts) + "."


def guard_stop(
    fleet: Fleet | None, row: str, stage: str, cells: Mapping[str, str], again: str
) -> str:
    """The line of a row stopped before `stage`: a month-end run's (#570), cancelled or by its
    guard (`RunHooks`), or a `!retire`'s by its own (`TagGuard`, #1484); `again`, the `!retire`
    to send. Before its bots, a run's teardown is on record, in this run or one before
    (`monthend.order` puts it first): its VM is gone, and the teardown cleared its `ip`
    (#604), so only `!retire … unsynced` ends its bots (review of #835, B1). A cancelled row's
    line gives every command that puts a row back in service (`_put_back`, #1238), whatever its
    cells say, and nothing of its VM's state: the cells miss what an earlier run did and this one
    had to do again (`monthend.unsaved`; Codex round 4 on #1631). Its rollout may so restart a
    bridge that never stopped, and the line says what that costs. A guard's stop offers none,
    since the row or its VM may have changed."""
    cell = cells[stage]
    reason = cell.removeprefix("stopped: ")
    if stage == "bots":
        why = (
            "its month end was cancelled during the run" if cell == CANCELLED_CELL
            else f"which didn't run: {reason}"
        )  # fmt: skip
        return (
            f"- {row} stopped before bots{':' if cell == CANCELLED_CELL else ','} {why}. Its VM "
            f"is gone, torn down already: `!retire {row} unsynced` deactivates its bots and "
            "marks it retired."
        )
    if cell == CANCELLED_CELL:
        line = (
            f"- {row} stopped before {stage}: its month end was cancelled during the run. "
            f"`{again}` ends it."
        )
        return f"{line}\n  To put it back in service instead: {_way_back(fleet, row, None)}."
    return (
        f"- {row} stopped before {stage}, which didn't run: {reason}. Check the row, then "
        f"`{again}`."
    )


#: On every way back into service: the participants sign their VM out before the `!retire`
#: (ORGANIZERS §5.2, step 3), whether or not it then uninstalled the bridge (#820, #808)
LOGIN = (
    " A participant who signed the VM out of Codex and Claude (ORGANIZERS §5.2) then sends "
    "`!login` to both bots"
)


#: What the rollout of a whole way back costs (`_way_back`): the bridge may never have stopped
RESTARTS = "The rollout restarts the bridge, which interrupts a turn running on the VM."
#: The VM of a row resumed by a month-end run (`Rows.resumed`), in place of `_vm_state`: its cells
#: miss the steps this run had yet to do again (`monthend.unsaved`) and one a restart cut, and an
#: earlier run's start says nothing of whether the VM runs now (#1484). "May": no record tells a
#: row whose steps were forgotten from one that the earlier run never came to.
RESUMED = (
    "an earlier run may have done some of its steps, so its idle stop and its waker may be off, "
    "and its bridge uninstalled; `!status {}` shows whether its VM runs"
)


def _runs(cells: Mapping[str, str]) -> str:
    """Whether a row's VM runs, by its `start` and `idle-stop` cells. Under `unsynced` either may
    have failed: one whose idle stop may still be on may have stopped since (#1484, item 18).
    Never a resumed row's (`RESUMED`)."""
    if cells.get("start") not in RAN:
        return "its VM may be stopped (its start didn't succeed)"
    if cells.get("idle-stop", "").startswith("failed") and cells["idle-stop"] not in RAN:
        return (
            "its VM ran after its start, and may have stopped since (its idle stop off didn't "
            "succeed)"
        )
    return "its VM runs"


def _vm_state(cells: Mapping[str, str]) -> str:
    """What a row's steps left its VM as, by the steps that ran (review of #564): idle stop off,
    the waker off, its bridge uninstalled. Its protection off is `actions.protection_note`'s,
    never said here (#1484). It runs only when its start ran: under
    `unsynced` a failed start is tolerated, and the VM may be stopped (Codex 7487854258 on
    #1424, for #1404). A start that ran and no step after it: the VM ran after it, which it
    either started or found running (`power.py` exits 0 for both), and nothing more is said of
    a failed step's effect (#1484, item 12; Codex round 1 on #1495). With no start that ran, the
    one of every row's VM before the rows, tolerated, may have started it (Codex round 1 on
    #1631). A row with no VM at apply,
    each VM step `skipped: no VM` under `unsynced`, has none to say so of: no VM was found, and
    the waker's removal alone may have run (Codex 7569843821 on #1453; #1463, item 5)."""
    left = [what for stage_, what in (("idle-stop", "idle stop off"), ("waker", "the waker off"),
                                     ("uninstall", "its bridge uninstalled"))
            if cells.get(stage_) in RAN]  # fmt: skip
    # a substring, not a prefix: `unrecorded` writes a skip whose record may not be on the log
    # `failed: skipped: no VM, may not be on the audit log` (#1484, item 9)
    if NO_VM in cells.get("start", ""):
        return "no VM was found" + "; the waker is off" * (cells.get("waker") in RAN)
    started = cells.get("start") in RAN
    if not left:
        if started:
            return "its VM was running after its start"
        return "its VM may have been started with the other rows', and is otherwise as it was"
    return f"{_runs(cells)}, with {', '.join(left)}"


def stopped_row(
    fleet: Fleet | None, row: str, cells: Mapping[str, str], keywords: Collection[str] = (),
    *, resumed: bool = False,
) -> str:  # fmt: skip
    """A stopped row's line under the result's table (review of #564): what its VM is left
    as, how to send it again, and how to put it back in service instead. The `!retire` to send
    again repeats the plan's `keywords` (#820), but `export` once the row's `export` cell is
    `ok`, its archive collected. The cells end where the row stopped (a deadline leaves the
    later ones unwritten), so whether the plan exports is read from `keywords`. One stopped at
    its export is told how to end it without the archive, and how to put it back in service
    first when its participant must change what the export refused (ORGANIZERS §5.6). Each
    way back into service says that a participant who signed the VM out sends `!login` to both
    bots (§5.2). A row stopped before a step, a month-end run's cancelled during it (#570) or one
    whose guard stopped it, has its own line (`guard_stop`). A row whose protection
    off was refused for a VM another row names (`NAMED_CELL`), or whose teardown ended nothing
    (`KEPT_CELL`), says its VM is still there (#1404). Its protection off is
    `actions.protection_note`'s, which `Runner._after` appends (#1484). `resumed`: a row an
    earlier month-end run held, whose cells don't say what its VM is left as
    (`RESUMED`): it gets the whole way back, as a cancelled one."""
    stage = stopped_at(cells)
    unsynced = "unsynced" in keywords
    export = " export" * ("export" in keywords and cells.get("export") != "ok")
    again = f"!retire {row}{export}" + " unsynced" * unsynced
    if cells[stage] == CANCELLED_CELL or cells[stage].startswith("stopped: "):
        return guard_stop(fleet, row, stage, cells, again)
    tear = f"!retire {row}{export} unsynced"  # whatever its start, uninstall, sync or export do
    if cells[stage].startswith(f"failed: {GONE_CELL}"):  # #714; the log's note too (#860, N4)
        org = fleet.workshop.github_org if fleet is not None else "the organization"
        return (
            f"- {row} stopped at {stage}: `{org}/{row}` no longer exists here: the participant "
            f"deleted or transferred it, so its VM's work can't be pushed there. `{tear}` tears "
            "it down all the same, and loses the work that is only on its VM: what wasn't "
            "pushed before the repository went" + ", unless its export takes it" * bool(export)
            + "."
        )  # fmt: skip
    # by its prefix, as `GONE_CELL`'s: `unrecorded` may add the audit log's note (Codex round 1
    # on #1424)
    if stage == "teardown" and cells[stage].startswith(f"failed: {KEPT_CELL}"):  # #1404
        return (
            f"- {row} stopped at teardown: nothing was terminated, so its VM is still there. Fix "
            f"the cause its output gives, then send `{again}` again. When another row names its "
            f"VM, {STALE_IP}."
        )
    if cells.get("teardown") == "ok" or stage in ("teardown", "bots") or "no VM" in cells[stage]:
        if_gone = f"; if its plan finds no VM, `{tear}`" * (not unsynced)
        return f"- {row} stopped at {stage}: its VM may be gone. Send `{again}` again{if_gone}."
    state = RESUMED.format(row) if resumed else _vm_state(cells)
    back = _way_back(fleet, row, None if resumed else cells)
    if stage == "protect" and cells[stage].startswith(f"failed: {NAMED_CELL}"):  # #1404
        lines = [
            f"- {row} stopped at protect: another row of the roster names its VM, so nothing was "
            f"lifted or torn down: {state}. Fix the roster, then send `{again}` again: "
            f"{STALE_IP}."
        ]
        if back:
            lines.append(f"  To put it back in service instead: {back}.")
        return "\n".join(lines)
    if stage == "export":  # its sync ran: its work is on GitHub, only the archive is missing
        lines = [
            f"- {row} stopped at export (`{cells[stage]}`): {state}. Fix the cause, then send "
            f"`{again}` again, or `!retire {row}` to end it without the archive."
        ]
        if back:
            lines.append(
                f"  If its participant must change what the export refused (ORGANIZERS §5.6), "
                f"put it back in service first: {back}, before an agent can change "
                f"it. Then send `{again}` again."
            )
        return "\n".join(lines)
    lines = [
        f"- {row} stopped at {stage} (`{cells[stage]}`): {state}. Fix the cause, then send "
        f"`{again}` again" + f", or `{tear}` to tear it down with its work" * (not unsynced) + "."
    ]
    if back:
        lines.append(f"  To put it back in service instead: {back}.")
    return "\n".join(lines)


def left_row(
    fleet: Fleet | None, row: str, cells: Mapping[str, str], order: Sequence[str],
    words: Sequence[str], *, resumed: bool = False,
) -> str:  # fmt: skip
    """The line of a row an apply left part way when it stopped before the row's next step
    (another row's step record that couldn't be written, say: #860's review, B2 and N2):
    where it was left, and what to do once the cause is fixed. After its protection off, whether
    its VM runs and its work is synced is read from its `start` and `final-sync` cells: under
    `unsynced` either may have failed (Codex 7569843821 on #1453; #1463, item 5). The `!retire`
    to send again drops `export` once the row's archive is in, as `stopped_row`'s (#1484, item
    13). `resumed`: as `stopped_row`'s, whatever its protection off."""
    stage = next(s for s in order if cells.get(s, "not run") == "not run")
    exported = cells.get("export") == "ok"
    again = " ".join([f"!retire {row}", *(w for w in words if not (w == "export" and exported))])
    said = f"- {row} left before {stage}, the run having stopped"
    if cells.get("teardown") in RAN:
        return f"{said}: its VM is gone. `!retire {row} unsynced` ends its bots."
    if cells.get("protect") in RAN and not resumed:
        # a failed sync may still have pushed it all: its report is written after the pushes
        # (Codex round 1 on #1474)
        synced = "synced" if cells.get("final-sync") in RAN else "its final sync didn't succeed"
        # its protection off: `actions.protection_note`, appended (#1484)
        return f"{said}: {_runs(cells)}, {synced}. Send `{again}` again."
    back = _way_back(fleet, row, None if resumed else cells)
    state = RESUMED.format(row) if resumed else _vm_state(cells)
    out = f"{said}: {state}. Send `{again}` again"
    return out + (f", or put it back in service: {back}." if back else ".")


def _noted(line: str, note: str) -> str:
    """A row's `line` with `note` (`actions.protection_note`) at the end of its first line,
    before any indented one (the way back into service); the line as it is for none."""
    first, sep, rest = line.partition("\n")
    return f"{first} {note}{sep}{rest}" if note else line


def _way_back(fleet: Fleet | None, row: str, cells: Mapping[str, str] | None) -> str:
    """How a row is put back in service, up to its last full stop: `_put_back`'s commands, then
    the participant's `!login`; "" for none. `cells` None: they don't say what an earlier run
    did, or a cancelled row's had to do again, so every command, which are right whatever ran,
    with what the rollout then costs (`guard_stop`, `RESUMED`)."""
    if cells is None:
        whole = dict.fromkeys(("idle-stop", "waker", "uninstall"), "ok")
        return f"{_put_back(fleet, row, whole)}. {RESTARTS}{LOGIN}"
    back = _put_back(fleet, row, cells)
    return f"{back}.{LOGIN}" if back else ""


def _put_back(fleet: Fleet | None, row: str, cells: Mapping[str, str]) -> str:
    """The commands that undo a stopped row's idle stop off, waker off and uninstall, in the
    order of ORGANIZERS §3.5 (the waker before idle stop), from what the ledger has recorded of
    the workshop (review of #564): a `!rollout` with the fleet's `lean-shared`
    (`Fleet.settings`), and none of the five that a rollout keeps per row (`kept.KEYS`, #1147),
    which then keeps the row's own (Codex round 3 on #1153), at the release the row's last
    rollout or `!adopt-spare` named for it (`Fleet.releases`), whose plan took those values, so
    the rollout neither refuses them nor moves a canary back to the fleet's release (#1221);
    counted as the record of its values is, one that skipped the row or was cut short included
    (Codex on #1242); at the workshop's last release where the row's isn't on record, or isn't
    a tag this server takes;
    the idle-stop minutes are the ledger's, or the rollout's default (#704), named all the same:
    the row's idle stop was turned off on purpose, which the default leaves off; the waker is
    put back for the row if the fleet's was on, else if it was opted in, which the ledger no
    longer has here; an `!idle-stop` alone, the waker's own step not done, has that condition
    always, since the row may have been opted out by name (#1484).
    Then the rollout is given without the minutes too, for a row that wasn't:
    named, they turn idle stop on without a waker, for a VM that no message then wakes (#1484).
    Never as an `!idle-stop` after the rollout, which stops again a VM it started: that command
    can't connect to a stopped one (Codex round 3 on #1725). Never `!protect on`: ORGANIZERS
    §5.3 says when (#1484). None for a row with no VM, which nothing puts back in service
    (#1484, item 14)."""
    if NO_VM in cells.get("start", ""):  # a substring, as `_vm_state` reads it
        return ""
    settings = fleet.settings if fleet is not None and fleet.settings else ()
    settings = tuple(w for w in settings if w.partition("=")[0] not in kept.KEYS)
    known = next((w.split("=", 1)[1] for w in settings if w.startswith("idle-stop=")), None)
    minutes = known or str(IDLE_STOP_DEFAULT)
    release = fleet.release if fleet is not None and fleet.release else "<release>"
    mine = fleet.releases.get(row, "") if fleet is not None else ""
    if mine and VERSION_RE.fullmatch(mine) and fleet.release_pattern.fullmatch(mine):
        release = mine
    out, opted = [], " (if it was opted in)"
    every = fleet is not None and fleet.waker  # the waker is every row's
    if cells.get("waker") in RAN:  # a step whose record may not be on the log ran (#855)
        out.append(f"`!waker on {row}`" + opted * (not every))
    idle = cells.get("idle-stop") in RAN and minutes != "0"
    if cells.get("uninstall") in RAN:
        words = [w for w in settings if not w.startswith("idle-stop=")]
        plain = f"!rollout {' '.join([release, row, *words])}"
        named = f"`{plain} idle-stop={minutes}`"
        if not every:
            named += f" (if it wasn't opted in, `{plain}`)"
        out.append(named if idle else f"`{plain}`")
    elif idle:
        out.append(f"`!idle-stop {minutes} {row}`" + opted * (not every or not out))
    return ", then ".join(out)


#: The stages of a month-end run that destroy something, guarded at once before they run
#: (`RunHooks.before`, Codex round 1 on #835): protection off, the teardown, the bots.
GUARDED = ("protect", "teardown", "bots")


async def _people(fleet: Fleet) -> dict[str, str]:
    """Each row's Zulip ID, as the roster has it now."""
    rows = await asyncio.to_thread(read_roster, fleet.workshop.roster)
    return {row["slug"]: row.get("zulip_user_id", "") for row in rows}


async def _vm_moved(runner: Runner, plan: Plan, fleet: Fleet, row: str, approved: str) -> str:
    """Why `row`'s protection off or teardown may not start, or "": the VMs tagged with its slug,
    read afresh as the plan's were (`provider.tagged`), are not exactly the one `approved` ("":
    none), or can't be read. A VM replaced meanwhile is not the approved one, nor one that took
    its tag. That read is not quite the scripts' own selection: it takes a tag with spaces around
    the slug for the slug, and leaves out a VM outside the region's own zones (a Local Zone's),
    so neither change stops the row (Codex round 2 on #1631)."""
    try:
        if runner.tagged is None:
            raise RunnerError("no VM lookup")
        tagged = await asyncio.to_thread(runner.tagged, fleet, (row,))
    except Exception as exc:
        LOG.warning("%s: %s's VMs can't be read (%s)", plan.name, row, type(exc).__name__)
        return "stopped: its VMs can't be read"
    if (found := tagged.get(row, "")) != approved:
        return f"stopped: its VM changed ({approved or 'none'} → {found or 'none'})"
    return ""


class TagGuard:
    """A `!retire`'s hook into `Runner._steps` (#1484, items 24 and 26): before a row's protection
    off, and again before its teardown, the VM tagged with its slug must still be the one of the
    apply's recheck, which the plan's hash covers (`_vm_moved`), as a month-end run's guard has
    it. So neither starts for another VM that took the tag since, and a teardown that finds the
    tag moved off the VM just unprotected is never counted as its end. The scripts select by the
    tag again as they start: a move in those seconds is not caught."""

    def __init__(self, runner: Runner, plan: Plan, fleet: Fleet, approved: Mapping[str, str]):
        self.runner, self.plan, self.fleet, self.approved = runner, plan, fleet, approved

    async def before(self, step: Step, shown: Capture) -> str:
        if step.stage not in ("protect", "teardown"):
            return ""
        approved = self.approved.get(step.row, "")
        return await _vm_moved(self.runner, self.plan, self.fleet, step.row, approved)

    def after(self, step: Step, ran: Ran) -> None:
        """Nothing: its `retire_step` record is `Runner._stepped`'s."""


class RunHooks:
    """A month-end run's hooks into `Runner._steps` (#570). Before each step of a row, the row
    as `state.db` has it now: a step of a row that is no longer `running` under its own schedule
    (cancelled, or anything else) doesn't run. Before a step that destroys something
    (`GUARDED`), and after any wait for it, every check again, last of all, with no await
    between the last one and the step's start but the runner's own (Codex rounds 1 and 2 on
    #835): its VMs (for `protect` and `teardown`, those tagged with its slug) still the approved
    ones, read afresh; the roster, read afresh, still as approved (`monthend.changed`: its
    `keep_until`, in service, not excluded, its Zulip ID, its bots' keys); and the row still
    `running`. Anything that can't be told (a read that fails) stops the row: it never
    proceeds. Before a teardown, this schedule's final sync and protection off on record (the
    order puts them first: the check is the data's own guard, review of #835, N5), and the
    wait of `PROTECT_SETTLE` after the protection off. After each step, its record when it
    exited 0. `sleep` is `asyncio.sleep`, which tests replace."""

    sleep = staticmethod(asyncio.sleep)

    def __init__(
        self, runner: Runner, plan: Plan, entries: list[monthend.Entry], fleet: Fleet
    ) -> None:
        self.runner, self.plan, self.fleet = runner, plan, fleet
        self.entries = {e.slug: e for e in entries}

    async def before(self, step: Step, shown: Capture) -> str:
        """ "" to run `step`, or the cell its row stops with (the class doc)."""
        server = self.runner.server
        assert server.store is not None
        entry = self.entries[step.row]
        if why := self._held(entry):
            return why
        if step.stage not in GUARDED:
            return ""
        if step.stage == "teardown":
            done = monthend.done(server.store.db, entry)
            if "final-sync" not in done:  # never: the order puts it first (review of #835, N5)
                return "stopped: its final sync is not on record for this schedule"
            protect = done.get("protect")
            if protect is None:  # never: the order puts it first; unknown, so no teardown
                return "stopped: its protection off is not on record"
            until = protect[2] + actions_mod.PROTECT_SETTLE
            if self.fleet.protection is not None:
                until = max(until, self.fleet.protection.until)
            wait = until - server.clock()
            if wait > 0:  # §11.5: EC2 shows and enforces a lifted protection late (#378)
                shown.feed(f"── {step.row}: {round(wait)} s more before its teardown, after "
                           "its protection off (#378)\n")  # fmt: skip
                await self.sleep(wait)
        if step.stage in ("protect", "teardown"):
            if why := await _vm_moved(self.runner, self.plan, self.fleet, entry.slug, entry.tagged):
                return why
        try:  # the roster afresh: its `keep_until`, Zulip ID and bots as approved (#835)
            server_ = self.runner.server
            fleet = await server_.read_fleet(self.fleet.workshop)
            people = await _people(fleet)
            why = await asyncio.to_thread(monthend.changed, entry, fleet, people)
        except Exception as exc:
            LOG.warning("%s: %s's roster can't be read (%s)", self.plan.name, entry.slug,
                        type(exc).__name__)  # fmt: skip
            return "stopped: its roster can't be read"
        if why:
            return f"stopped: {why}"
        return self._held(entry)  # last, after every await: a cancel meanwhile stops it

    def _held(self, entry: monthend.Entry) -> str:
        """Why the row may not go on, as `state.db` has it now: "" while it is `running` under
        its own schedule."""
        store = self.runner.server.store
        assert store is not None
        now = monthend.current(store.db, entry)
        if now is None:
            return "stopped: no longer in the schedule"
        if now.state == monthend.CANCELLED:
            return CANCELLED_CELL
        if now.state != monthend.RUNNING:
            return f"stopped: {now.state}"
        return ""

    def after(self, step: Step, ran: Ran) -> None:
        store = self.runner.server.store
        if ran.ok and store is not None:
            entry = self.entries[step.row]
            monthend.record(store.db, entry, step.stage, self.plan.id, ran.at, ran.at + ran.took)


class Runner:
    """`planning.Runner` (module doc)."""

    def __init__(
        self, server: AdminServer, *, vms: Vms | None = None, tagged: Vms | None = None,
        addressed: Vms | None = None, reused: Vms | None = None,
    ) -> None:  # fmt: skip
        """`vms` lists a workshop's VMs for the verbs whose hash covers their targets (§2.4);
        without it those verbs are refused. `tagged`, the VMs tagged with each name exactly,
        for `!retire` (#559), which is refused without it; `addressed`, those at each row's
        roster address, which its plan flags when they differ (shown, not hashed); `reused`,
        those `launch.py` finds rather than launch a new one (#1559), else `vms`."""
        self.server, self.vms, self.tagged = server, vms, tagged
        self.addressed, self.reused = addressed, reused or vms
        self.applying: dict[str, Plan] = {}  # the apply lock: workshop → its plan applying
        self.rosters = asyncio.Lock()  # the server's roster lock (module doc, #646)
        self.queued: list[Plan] = []  # the plans that hold it or wait for it, in order
        self._hashed: dict[int, dict[str, str]] = {}  # an apply's input digests, as rechecked
        #: (plan, workshop) → (outcome, chain head, whether it halted its starts, its rollout's
        #: rows) of each part of a plan of every workshop
        self._parted: dict[tuple[int, str], tuple[str, Any, bool, rolled.Rolled | None]] = {}
        self.unread: dict[str, int] = {}  # a workshop's month-end runs whose reads failed

    # -------------------------------------------------------------------------- processes

    def environment(self, tmp: str, names: tuple[str, ...] = ()) -> dict[str, str]:
        """§2.3's environment, built and never inherited; `names` from `Step.env`."""
        env = {"PATH": "/usr/bin:/bin", "HOME": self.server.paths.state, "LANG": "C.UTF-8"}
        env["TMPDIR"] = tmp
        for name in names:
            if name != "GH_TOKEN":
                raise RunnerError(f"no step may have {name}")
            env[name] = self._token()
        return env

    def _token(self) -> str:
        """The GitHub token, read afresh for a step, and registered with the scrubber as read:
        the step's output is scrubbed against the very value it was given, even one that was
        on disk only between two reloads (#1300)."""
        try:
            token = Path(self.server.paths.github_token).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            token = ""
        if not token or any(c.isspace() for c in token):
            raise RunnerError("the GitHub token can't be read")
        self.server.scrubber.add_secrets([token])
        return token

    async def run(
        self, argv: Argv, env: dict[str, str], cwd: str, deadline: float, out: tuple[Capture, ...],
        ran: Ran,
    ) -> Ran:  # fmt: skip
        """`argv` as the leader of a new process group, its merged output fed to `out`, until
        it exits or `deadline` (time.monotonic) passes. Every way out kills what is left of
        the group; a cancellation stops it first (`STOP_GRACE`), and is raised again."""
        loop = asyncio.get_running_loop()
        read_fd, write_fd = os.pipe()
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.DEVNULL, stdout=write_fd,
                stderr=asyncio.subprocess.STDOUT, env=env, cwd=cwd, start_new_session=True,
            )  # fmt: skip
        except BaseException:
            os.close(read_fd)
            raise
        finally:
            os.close(write_fd)
        pipe = os.fdopen(read_fd, "rb", buffering=0)
        transport: asyncio.BaseTransport | None = None
        pump: asyncio.Task[None] | None = None
        try:
            reader = asyncio.StreamReader()
            transport, _ = await loop.connect_read_pipe(
                lambda: asyncio.StreamReaderProtocol(reader), pipe
            )
            pump = asyncio.create_task(_pump(reader, out))
            async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                await proc.wait()
        except TimeoutError:
            ran.ended = "timeout"
            await _stop(proc, GRACE, ran)
        except asyncio.CancelledError:
            ran.ended = "stopped"
            await _stop(proc, STOP_GRACE, ran)
            raise
        finally:
            if _signal(proc.pid, signal.SIGKILL):  # what is left of the group, or all of it
                ran.cut = True  # a process of the group may have been mid-line
                ran.killed = ran.killed or bool(ran.ended)
            try:
                if proc.returncode is None:
                    await proc.wait()
                ran.code = proc.returncode
                if pump is not None and not (await asyncio.wait([pump], timeout=DRAIN))[0]:
                    ran.cut = True  # a process outside the group holds the pipe
                    LOG.warning("%s: output left unread after its group ended", ran.script)
            finally:
                if pump is not None:
                    pump.cancel()
                    if pump.done() and not pump.cancelled() and pump.exception():
                        LOG.warning("%s: its output could not be read", ran.script)
                (transport or pipe).close()
        return ran

    async def _step(
        self, argv: Argv, env: dict[str, str], tmp: str, deadline: float, *out: Capture,
        ran: Ran | None = None, framed: bool = True,
    ) -> Ran:  # fmt: skip
        """One run, between a line naming it and a line with how it ended, in `out[0]` (the
        output shown); `framed=False` says only a failure."""
        ran = ran or Ran(script(argv))
        if framed:
            out[0].feed(f"── {ran.label}\n")
        try:
            await self.run(argv, env, tmp, deadline, out, ran)
        finally:
            for capture in out:
                capture.end_line(killed=bool(ran.ended) or ran.cut)
            if framed or not ran.ok:
                out[0].feed(f"── {ran}\n")
        return ran

    def _fresh(self, name: str | None) -> str:
        """A new, empty TMPDIR for a plan (§2.3), 0700, where an earlier run's goes; or, with
        no name, for a `!status`."""
        root = Path(self.server.paths.tmp)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if name is None:
            return tempfile.mkdtemp(prefix="status-", dir=root)
        path = root / name
        shutil.rmtree(path, ignore_errors=True)
        path.mkdir(mode=0o700)
        return str(path)

    def _write(self, plan: Plan, name: str, scrubbed: str) -> tuple[str | None, str | None]:
        """`runs/P-<n>/<name>`, new, 0600 (§1.3): its path as recorded, and its SHA-256."""
        path = Path(self.server.paths.layout.runs) / plan.name / name
        data = scrubbed.encode("utf-8")
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
            with os.fdopen(os.open(path, flags, 0o600), "wb") as f:
                f.write(data)
        except OSError as exc:
            LOG.warning("%s: %s not saved (%s)", plan.name, name, type(exc).__name__)
            return None, None
        return f"runs/{plan.name}/{name}", hashlib.sha256(data).hexdigest()

    # ----------------------------------------------------------------------- the protocol

    async def prepare(self, plan: Plan, action: Action, fleet: Fleet | None) -> Prepared:
        """§2.4 step 2: every dry run, then the status read, and what the hash covers. The
        status read is kept apart, for the plan's table, and saved after the dry runs."""
        shown, read, why, unchanged = Capture(), Capture(), "", False
        try:
            live = await self._live(plan, action, fleet, shown, planning=True, read=read)
        except RunnerError as exc:
            live, why, unchanged = Live(), str(exc), isinstance(exc, Unchanged)
        scrubbed = await asyncio.to_thread(self.server.scrub, shown.kept()) + shown.note()
        status = ""
        if read.kept():  # its JSON with its escapes undone: they hide what the strip deletes
            json_text = self.server.scrubber.json_text
            status = await asyncio.to_thread(json_text, read.kept()) + read.note()
        name = script(action.status) if action.status else ""
        saved = scrubbed + (f"── {name}, the status read\n{status}" if status else "")
        await asyncio.to_thread(self._write, plan, "dry-run.txt", saved)
        if not why:
            self._keep(plan, self._material(action, live))
        # the planner's second scrub keeps the notes
        return Prepared(not why, scrubbed, live, why, status=status, unchanged=unchanged)

    def _material(self, action: Action, live: Live) -> dict[str, Any]:
        """What the plan's hash covers (`actions.plan_hash`), a VM per target and a teardown's
        rows' ends (`Action.ends`, #376) as they stand, the rest as digests, to say what changed
        when a plan goes STALE (§2.4 step 5)."""

        def digest(value: object) -> str:
            return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

        targets = target_material(action, live)
        out: dict[str, Any] = {"release": self.server.release, "inputs": digests(action)}
        out["steps"] = digest([[step.argv, step.dry_run, step.env] for step in action.steps])
        out["vms"] = dict(targets.get("vms", []))
        if "tagged" in targets:
            out["tagged"] = dict(targets["tagged"])
        out["ends"] = {row: list(flags) for row, *flags in action.ends}
        out |= {key: digest(targets[key]) for key in ("dry_run",) if key in targets}
        out |= {"noted": digest(list(action.noted))} if action.noted else {}  # #1147
        return out

    def _keep(self, plan: Plan, material: dict[str, Any]) -> None:
        store = self.server.store
        assert store is not None
        store.db.executescript(_MATERIAL)
        with store.db:
            store.db.execute(
                "INSERT OR REPLACE INTO plan_material (plan, material) VALUES (?, ?)",
                (plan.id, json.dumps(material)),
            )

    def _changes(self, plan: Plan, now: dict[str, Any]) -> list[str]:
        """What changed since the plan, as words (§2.4 step 5: "the bot posts the difference")."""
        store = self.server.store
        assert store is not None
        store.db.executescript(_MATERIAL)
        row = store.db.execute(
            "SELECT material FROM plan_material WHERE plan = ?", (plan.id,)
        ).fetchone()
        if row is None:
            return []
        try:  # a row it can't read (another format) never costs the stale record or its post
            changes = self._diff(json.loads(row[0]), now)
        except Exception as exc:
            LOG.warning("%s: what changed can't be read (%s)", plan.name, type(exc).__name__)
            return []
        if len(changes) > 20:  # a teardown's rows can be many: the cut is said (review of #502)
            changes = [*changes[:20], f"and {len(changes) - 20} more"]
        return changes

    @staticmethod
    def _diff(then: dict[str, Any], now: dict[str, Any]) -> list[str]:
        out = list[str]()
        if then["release"] != now["release"]:
            out.append(f"the server's release, {then['release']} → {now['release']}")
        if then["steps"] != now["steps"]:
            out.append("the commands")
        for path in sorted(set(then["inputs"]) | set(now["inputs"])):
            was, new = then["inputs"].get(path, ""), now["inputs"].get(path, "")
            if was != new:
                how = "appeared" if not was else "gone" if not new else "changed"
                out.append(f"{Path(path).name} {how}")
        for name in [*then["vms"], *(n for n in now["vms"] if n not in then["vms"])]:
            was, new = then["vms"].get(name), now["vms"].get(name)
            if was != new:
                out.append(f"{name}: {was or 'no VM'} → {new or 'gone'}")
        tagged = then.get("tagged", {}), now.get("tagged", {})
        for name in [*tagged[0], *(n for n in tagged[1] if n not in tagged[0])]:
            was, new = tagged[0].get(name), tagged[1].get(name)
            if was != new:
                out.append(f"{name} tagged participant={name}: {was or 'none'} → {new or 'none'}")
        if "ends" in then:  # a material kept before #376 has none: its rows aren't named
            ends = then["ends"], now["ends"]
            for name in [*ends[0], *(n for n in ends[1] if n not in ends[0])]:
                was, new = (end.get(name) for end in ends)
                if was != new:
                    out.append(f"{name}: {Ending.said(was)} → {Ending.said(new)}")
        if then.get("dry_run") != now.get("dry_run"):
            out.append("the dry run")
        if then.get("noted") != now.get("noted"):
            out.append("the settings' record, so the plan's note on them (#1147)")
        return out

    async def _live(
        self, plan: Plan, action: Action, fleet: Fleet | None, shown: Capture, *, planning: bool,
        read: Capture | None = None,
    ) -> Live:  # fmt: skip
        """The live state the plan's hash covers (§2.4): the VMs, or the dry runs' own output,
        run in a fresh TMPDIR. `planning`: every dry run, and the status read into `read`, to
        show, never to hash; at apply, only what the hash needs."""
        listing = action.hashed in (TARGETS, RETIRE)
        if (listing and self.vms is None) or (action.hashed == RETIRE and self.tagged is None):
            raise RunnerError("this server can't list its VMs yet: nothing runs")
        tmp = self._fresh(plan.name)
        # a plan of every workshop: the verb's deadline once a workshop (#995, review of #1030)
        deadline = time.monotonic() + timeout(action.verb) * max(1, len(action.parts))
        hashed = Capture(KEEP // 2)  # with the plan's own lines, one scrubber call holds it all
        try:
            for step in action.steps:
                if step.dry_run is not None and (planning or action.hashed in (DRY_RUN, RETIRE)):
                    env = self.environment(tmp, step.env)
                    ran = await self._step(step.dry_run, env, tmp, deadline, shown, hashed)
                    if ran.code == NOTHING and not ran.ended and says_nothing(action):  # #708
                        raise Unchanged(NOTHING_TO_CHANGE)
                    if not ran.ok:
                        raise RunnerError(f"the dry run failed: {ran}")
            if action.hashed in (DRY_RUN, RETIRE) and (shown.full or hashed.full):  # all seen
                too_long = f"the dry run printed over {hashed.limit} characters: too long to hash"
                raise RunnerError(too_long)
            if planning and action.status is not None:  # its own exit said only on a failure
                out = read if read is not None else shown
                env = self.environment(tmp)
                await self._step(action.status, env, tmp, deadline, out, framed=read is None)
            for part in action.parts if planning else ():  # every workshop's (#995)
                out = read if read is not None else shown
                if part.status is not None:
                    out.feed(f"{PART}{part.workshop}\n")
                    env = self.environment(tmp)
                    await self._step(part.status, env, tmp, deadline, out, framed=read is None)
            vms: Mapping[str, str] = {}
            tagged: Mapping[str, str] = {}
            reused: Mapping[str, str] = {}
            if action.hashed in (TARGETS, RETIRE) and self.vms is not None:
                if fleet is None:  # never: a server verb's hash is its dry run's
                    raise RunnerError("a plan of no workshop can't list its VMs")
                vms = await asyncio.to_thread(self.vms, fleet, action.targets)
                # one shutting down is among them, and launch.py replaces it (#1559)
                if not planning and self.reused and any(vms.get(r) for r in action.new_vms):
                    reused = await asyncio.to_thread(self.reused, fleet, action.new_vms)
            if action.hashed == RETIRE and self.tagged is not None and fleet is not None:
                tagged = await asyncio.to_thread(self.tagged, fleet, action.targets)
                at: Mapping[str, str] | None = None
                if planning and self.addressed is not None:
                    at = await asyncio.to_thread(self.addressed, fleet, action.targets)
                found = vms_found(action, fleet, vms, tagged, at)
                if planning:
                    shown.feed(found[0])
                if found[1]:
                    raise RunnerError(found[1])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        dry = hashed.text() if action.hashed in (DRY_RUN, RETIRE) else ""
        return Live(dict(vms), dry_run=dry, tmpdir=tmp, tagged=dict(tagged), reused=dict(reused))

    async def read(self, action: Action, fleet: Fleet) -> str:
        """`!status` (§3, action 6): read only, no plan. The output scrubbed whole, with its
        JSON's escapes undone (`Scrubber.json_text`), then the note on a cut; the planner's
        second scrub before it cuts changes nothing."""
        tmp = self._fresh(None)
        out = Capture()
        deadline = time.monotonic() + timeout(action.verb)
        try:
            for step in action.steps:
                env = self.environment(tmp, step.env)
                await self._step(step.argv, env, tmp, deadline, out, framed=False)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return await asyncio.to_thread(self.server.scrubber.json_text, out.kept()) + out.note()

    def busy(self, workshop: str) -> Plan | None:
        """The workshop's plan that is applying: in this process, or as `state.db` has it."""
        plan = self.applying.get(workshop)
        store = self.server.store
        if plan is None and store is not None:
            row = store.db.execute(
                "SELECT id FROM plans WHERE workshop = ? AND state = ? ORDER BY id LIMIT 1",
                (workshop, APPLYING),
            ).fetchone()
            plan = store.get(row[0]) if row else None
        return plan

    def _blocking(self, workshop: str) -> Plan | None:
        """What keeps a plan of `workshop` from applying (§2.4 step 5): its workshop's apply, or
        a server plan's (workshop ""), which holds every workshop's lock; for a server plan, any
        apply at all."""
        if workshop:
            return self.busy(workshop) or self.busy("")
        plan = next(iter(self.applying.values()), None)
        store = self.server.store
        if plan is None and store is not None:
            row = store.db.execute(
                "SELECT id FROM plans WHERE state = ? ORDER BY id LIMIT 1", (APPLYING,)
            ).fetchone()
            plan = store.get(row[0]) if row else None
        return plan

    async def apply(self, job: Job) -> None:
        """§2.4 step 5, under the workshop's apply lock (module doc)."""
        plan, store = job.plan, self.server.store
        assert store is not None
        other = self._blocking(plan.workshop)
        if other is not None:  # a second line: the planner marks the workshop busy first
            plan = store.move(plan.id, (APPROVED,), STALE, f"{other.name} was applying")
            head = await self.server.audit("stale", **_fields(plan), reason=plan.note)
            await self._say(job, f"❌ {plan.name}: {plan.note}; nothing was done.", head)
            return
        self.applying[plan.workshop] = plan
        try:
            if job.action.verb.startswith("roster "):
                await self._roster(job)
            else:
                await self._apply(job)
        finally:
            del self.applying[plan.workshop]

    async def _roster(self, job: Job) -> None:
        """A roster verb's apply, under the server's roster lock, taken after the workshop's
        (module doc, #646). A wait for it is said once: the plans that hold it or wait for it
        are `queued`, in the order they came, each until its apply has released it, so that a
        plan that comes as the lock passes on sees the one it waits for. The lock may take them
        in another order: each posts its wait before it joins the lock's queue (#799). A plan
        whose TTL passed while it waited expires before its recheck, which would run under the
        lock."""
        store = self.server.store
        assert store is not None
        ahead = list(self.queued)
        self.queued.append(job.plan)
        try:
            if ahead:
                await self._say(job, roster_wait(job.plan, ahead), None)
            async with self.rosters:
                if (late := store.late(job.plan.id)) is not None:
                    head = await self.server.audit("expired", **_fields(late), reason=late.note)
                    text = f"❌ {late.name} is expired ({late.note}): nothing was done."
                    await self._say(job, f"{text} Request again.", head)
                    return
                await self._apply(job)
        finally:
            self.queued.remove(job.plan)

    # ------------------------------------------------------------------------- the apply

    async def _apply(self, job: Job) -> None:
        server, plan, action = self.server, job.plan, job.action
        store = server.store
        assert store is not None and server.approvals is not None
        try:  # the hash again, from the fleet as it is now
            live = await self._live(plan, action, job.fleet, Capture(), planning=False)
            current = fingerprint(action, release=server.release, live=live)
            now = self._material(action, live)
        except Exception as exc:
            why = str(exc) if isinstance(exc, RunnerError) else type(exc).__name__
            note = f"the recheck failed: {why}"[:NOTE_CHARS]
            plan = store.move(plan.id, (APPROVED,), STALE, note)
            head = await server.audit("stale", **_fields(plan), reason=plan.note)
            await self._say(job, f"❌ {plan.name} is stale: {plan.note}. Request again.", head)
            return
        plan = store.begin_apply(plan.id, current)
        if plan.state != APPLYING:
            event = "expired" if plan.state == EXPIRED else "stale"
            changes = self._changes(plan, now) if event == "stale" else []
            what = {"changes": changes} if changes else {}
            head = await server.audit(event, **_fields(plan), reason=plan.note, **what)
            since = f"; since the plan: {'; '.join(changes)}" if changes else ""
            text = f"❌ {plan.name} is {plan.state} ({plan.note}{since}): nothing was done."
            await self._say(job, f"{text} Request again.", head)
            return
        if action.parts:  # every workshop's (#995): each part under its own records
            await self._parts(job, plan)
            return
        try:
            await server.audit(
                "apply_start",
                **_fields(plan),
                hash=plan.hash,
                verb=action.verb,
                args=list(action.args),
                approvers=list(server.approvals.approved_by(plan.id)),
                server=server.release,
                **ApplyEnd.start_fields(action.targets),  # the ledger forgets their syncs here
                **_chains(action),  # a `!retire`'s rows' chains, for its steps' records (#837)
                **_new_vms(action, live),  # whose five settings' records the ledger drops (#1559)
                **_settings(action),  # each row's five settings (#1147)
                **_left_out(action),  # the rows a rollout of `all` left out (#1559)
            )
        except Exception as exc:  # nothing has run, and nothing will
            LOG.warning("%s: apply_start not recorded (%s)", plan.name, type(exc).__name__)
            store.finish(plan.id, False)
            await self._say(job, f"❌ {plan.name} failed: the audit log can't be written.", None)
            return
        self._hashed[plan.id] = now["inputs"]  # what `_schedule` stores (review of #824, N7)
        try:
            guard = None
            if action.verb == "retire" and job.fleet is not None:
                guard = TagGuard(self, plan, job.fleet, live.tagged)
            await self._steps(job, plan, Rows(action, live.vms, live.tagged), live, guard)
        finally:
            self._hashed.pop(plan.id, None)

    async def _parts(self, job: Job, plan: Plan) -> None:
        """A plan of every workshop (#995, `fleetwide`): each workshop's part in turn, as that
        workshop's own `!rollout … all` applies, under its records (`apply_start` and
        `apply_end` with its workshop, its command's words and its rows, which the ledger reads
        as that workshop's), with its own deadline and result; one that fails doesn't stop the
        next. Their records say `part`, so that the console shows the plan applying until its
        `plan_end`, which follows the last. An error past a part's own handling ends the loop:
        the plan is finished all the same, so its locks are released (review of #1030, N5); only
        the bot's stop leaves it APPLYING, for the next start to mark INTERRUPTED. Once a part
        has halted its starts (`actions.STARTS_HALTED`: a use check broken on its VMs), each
        later part runs with `--halted-in` (`actions.halt_starts`) and starts no VM (#1031). The
        plan is DONE when every part is; then one line for them all, which names such a halt, and
        under a rollout's, what is left to do in each workshop (#1938, `rolled`): every row of a
        part cut short or never begun too, and saved for the next start when the bot stops."""
        server, started, ended = self.server, time.monotonic(), list[tuple[str, str]]()
        sums: dict[str, rolled.Rolled | None] = {}  # of each part begun

        def rows() -> list[rolled.Rolled]:
            said = dict(ended)
            return [sums.get(p.workshop) or rolled.read(
                "", p.workshop, p.targets, p.args, said.get(p.workshop, "not begun"),
                "" if p.workshop in sums else "not reached: the run ended before this workshop",
            ) for p in job.action.parts]  # fmt: skip

        whole = job.action.verb == rolled.VERB
        assert server.store is not None and server.approvals is not None
        head, halted, held = None, "", list[str]()  # the part that halted its starts, and after
        for part in job.action.parts:
            record = {**_fields(plan), "workshop": part.workshop, "part": True}
            try:
                await server.audit(
                    "apply_start", **record, hash=plan.hash, verb=part.verb, args=list(part.args),
                    approvers=list(server.approvals.approved_by(plan.id)), server=server.release,
                    **ApplyEnd.start_fields(part.targets), **_settings(part), **_left_out(part),
                )  # fmt: skip
            except asyncio.CancelledError:  # the bot stops between two parts
                with contextlib.suppress(Exception):
                    self._told(job, plan, rows()) if whole else None
                raise
            except Exception as exc:  # nothing more runs without its record
                LOG.warning("%s: apply_start not recorded (%s)", plan.name, type(exc).__name__)
                ended.append((part.workshop, "not begun: the audit log can't be written"))
                break
            try:
                run = actions_mod.halt_starts(part, halted) if halted else part
                held += [part.workshop] * bool(halted)
                sums[part.workshop] = None
                await self._steps(dataclasses.replace(job, action=run, part=part.workshop),
                                  plan, Rows(run, {}))  # fmt: skip
            except asyncio.CancelledError:  # the bot stops
                sums[part.workshop] = self._parted.pop((plan.id, part.workshop), (None,))[-1]
                with contextlib.suppress(Exception):
                    self._told(job, plan, rows()) if whole else None
                raise
            except Exception as exc:  # past the part's own handling: no further part runs
                LOG.warning("%s: %s's part failed (%s)", plan.name, part.workshop,
                            type(exc).__name__, exc_info=exc)  # fmt: skip
                self._parted.pop((plan.id, part.workshop), None)
                ended.append((part.workshop, f"error ({type(exc).__name__})"))
                break
            outcome, head, halt, sums[part.workshop] = self._parted.pop(
                (plan.id, part.workshop), ("error", head, False, None)
            )
            ended.append((part.workshop, outcome))
            halted = halted or part.workshop * halt
        done = [ws for ws, outcome in ended if outcome == "done"]
        ok = len(done) == len(job.action.parts)
        server.store.finish(plan.id, ok)
        try:  # the whole plan's end, after its parts' (the console's, N2)
            head = await server.audit(
                "plan_end", **_fields(plan), verb=job.action.verb, exit=0 if ok else 1,
                outcome="done" if ok else "failed", parts=dict(ended),
            )  # fmt: skip
        except Exception as exc:  # the parts' own records stand; the footer is the last's
            LOG.warning("%s: plan_end not recorded (%s)", plan.name, type(exc).__name__)
        others = "; ".join(f"{ws}: {outcome}" for ws, outcome in ended if outcome != "done")
        never = [p.workshop for p in job.action.parts][len(ended) :]
        others += f"; not begun: {', '.join(never)}" * bool(never)
        if halted:  # #1031: the use of the VMs it started couldn't be read
            then = f": {', '.join(held)} started no VM" if held else ""
            others += f"; starts halted in {halted}{then}"
        title = (
            f"{'✅' if ok else '❌'} **{plan.name}** · `{short(plan.command)}`: "
            f"{len(done)} of {len(job.action.parts)} workshops done in "
            f"{took(time.monotonic() - started)}" + (f"; {others.lstrip('; ')}" if others else "")
        )
        if whole:
            title += "\n" + await self._summary(job, plan, rows(), len(title))
        await self._say(job, title, head)

    def _told(self, job: Job, plan: Plan, parts: list[rolled.Rolled]) -> str:
        """A rollout's summary (#1938), whole: scrubbed again, as its rows' lines were JSON, and,
        but for a part's, saved, for the next start's message when the bot stops
        (`Planning.start`)."""
        own = not (job.part or job.action.parts)
        said = self.server.scrub(rolled.text(parts, own=own))
        if not job.part:
            self._write(plan, rolled.SAVED, said)
        return said

    async def _summary(
        self, job: Job, plan: Plan, parts: list[rolled.Rolled], taken: int
    ) -> str:  # fmt: skip
        """`_told`, as it fits in the message beside its other `taken` characters."""
        said = await asyncio.to_thread(self._told, job, plan, parts)
        most = job.bot.client.limits.get("max_message_length", 10000) - 2 * RESULT_ROOM
        attach = partial(self._attach, job.bot, f"{_stem(job)}-summary.txt", said)
        return await rolled.posted(said, most - taken, attach)

    async def month_end(
        self, plan: Plan, bot: AdminBot, where: tuple[int, str], fleet: Fleet, schedule: Plan,
        due: list[monthend.Entry],
    ) -> None:  # fmt: skip
        """A month-end run (`_month_end`), the workshop's apply lock held from its start to its
        end, however it ends (Codex round 5 on #835): an error that escapes it never leaves the
        workshop busy in this process; its caller fails the plan if it is still APPLYING
        (`Planning._abandoned`)."""
        self.applying[plan.workshop] = plan
        try:
            await self._month_end(plan, bot, where, fleet, schedule, due)
        finally:
            self.applying.pop(plan.workshop, None)

    async def _month_end(
        self, plan: Plan, bot: AdminBot, where: tuple[int, str], fleet: Fleet, schedule: Plan,
        due: list[monthend.Entry],
    ) -> None:  # fmt: skip
        """A month-end run (§11.5, #570; `monthend`'s module doc). `plan` is APPLYING already,
        and `Planning._run` marked its workshop busy. Under the workshop's apply lock: each
        row's VMs checked against its approval while a step that reaches them remains, and a row
        whose VMs changed dropped; `!retire`'s steps for the rest, built now (`build_run`), in
        `monthend.order`; `apply_start`, which names the schedule and its approvers; the steps
        with `RunHooks`, and `apply_end`; then each row's state: `done` (retired) or `stopped`,
        or still `running` after a restart, which the next look resumes, or when `apply_end`
        couldn't be written for a row retired, which the next look records retired, then done
        (`Planning._retired`)."""
        server, store = self.server, self.server.store
        assert store is not None and server.approvals is not None
        db, ws = store.db, plan.workshop
        dropped: dict[str, str] = {}  # out of the schedule, and why
        halted: dict[str, str] = {}  # stopped before the run, and why
        try:
            if self.vms is None or self.tagged is None:  # never on a server: as `_live`
                raise RunnerError("this server can't list its VMs yet")
            # the roster afresh, under the lock: a `!keep-until` (or any roster write) that
            # applied while the look awaited is seen here (Codex round 2 on #835)
            fleet = await server.read_fleet(fleet.workshop)
            people = await _people(fleet)
            for e in due:
                if why := await asyncio.to_thread(monthend.changed, e, fleet, people):
                    dropped[e.slug] = why
                    monthend.settle(db, e, monthend.DROPPED, why, server.clock())
            slugs = tuple(e.slug for e in due if e.slug not in dropped)
            vms = await asyncio.to_thread(self.vms, fleet, slugs)
            tagged = await asyncio.to_thread(self.tagged, fleet, slugs)
        except Exception as exc:  # a blip of EC2 or the roster: the rows wait (review, N8)
            await self._unread(plan, bot, where, schedule, due, dropped, exc)
            return
        self.unread.pop(ws, None)
        finished = {e.slug: monthend.done(db, e) for e in due}
        for e in due:
            at, exact = vms.get(e.slug, ""), tagged.get(e.slug, "")
            if e.slug in dropped:
                continue
            stages = finished[e.slug]
            if "protect" in stages and "teardown" not in stages and not (at or exact):
                # review of #835, N2: gone after its protection off, its teardown not on
                # record: one a restart cut short, most likely. Its bots stay active
                why = (
                    "its VM is gone after its protection off: its teardown may have run before a "
                    f"restart. `!retire {e.slug} unsynced` deactivates its bots and marks it "
                    "retired"
                )
                halted[e.slug] = why
                monthend.settle(db, e, monthend.STOPPED, why, server.clock())
            elif why := monthend.vm_changed(e, stages, at, exact):
                dropped[e.slug] = why
                monthend.settle(db, e, monthend.DROPPED, why, server.clock())
        keep = [e for e in due if e.slug not in dropped and e.slug not in halted]
        # `running` as the look read them, before this run marked its own: a run held them and
        # didn't end, whatever is still on record (Codex round 1 on #1725)
        resumed = frozenset(e.slug for e in keep if e.state == monthend.RUNNING)
        redone: list[str] = []  # review of #835, round 2, B1: their work no longer saved
        for e in keep:  # the ledger as read under the lock: a rollout since forgot their sync
            if lost := monthend.unsaved(finished[e.slug], fleet.ending.get(e.slug)):
                monthend.forget(db, e, lost)  # done again, and on record again as it ends
                finished[e.slug] = {s: v for s, v in finished[e.slug].items() if s not in lost}
                if {"uninstall", "final-sync"} & set(lost):  # said only when so (#860, N1)
                    redone.append(e.slug)
        if not keep:  # every row dropped out or stopped
            await self._unrun(plan, bot, where, schedule, "nothing to run", dropped, True, halted)
            return
        try:
            built = build_run(fleet, [e.slug for e in keep], layout=server.paths.layout)
        except ActionError as exc:  # a refusal, not a blip: nothing ran, and the rows stop
            for e in keep:
                monthend.settle(db, e, monthend.STOPPED, f"its run failed: {exc}"[:300],
                                server.clock())  # fmt: skip
            await self._unrun(plan, bot, where, schedule, f"{exc}. Nothing ran", dropped, False,
                              halted)  # fmt: skip
            return
        action = dataclasses.replace(built, steps=tuple(monthend.order(built.steps, finished)))
        command = Command("retire", selection=Selection(slugs=action.targets))
        job = Job(plan, bot, where[0], where[1], command, action, fleet)
        if dropped or halted or redone:  # review of #835, B3: on record first, then said
            head = await server.audit(
                "month_end", **_fields(plan), what="run", reason="out of the run",
                dropped=dropped, stopped=halted, redone=redone,
            )  # fmt: skip
            await self._say(job, f"⚠ {plan.name}: {_outs(dropped, halted, redone)}", head)
        # an error writing it (or anything after) fails the run (`Planning._abandoned`)
        await server.audit(
            "apply_start", **_fields(plan), hash="", verb=action.verb,
            args=list(action.args), server=server.release, schedule=schedule.name,
            approvers=list(server.approvals.approved_by(schedule.id)),
            **ApplyEnd.start_fields(action.targets),
        )  # fmt: skip
        rows = Rows(action, vms, {e.slug: e.tagged for e in keep})
        rows.resume(built.steps, finished)  # what earlier runs did, in its cells (round 6)
        rows.resumed = resumed
        await self._steps(job, plan, rows, hooks=RunHooks(self, plan, keep, fleet))
        now = server.clock()  # not after a restart: its CancelledError went past this
        for e in keep:
            if rows.retired(e.slug):  # its bots step on the log: retired there, at its place
                monthend.settle(db, e, monthend.DONE, f"retired by {plan.name}", now)
                continue
            cells = rows.cells.get(e.slug, {})
            chain = [(s, cells.get(s, "not run")) for s in rows.order.get(e.slug, [])]
            failed = next((f"{s} ({c})" for s, c in chain if c not in ("ok", "not run")), "")
            unrun = next((s for s, c in chain if c == "not run"), "")
            if failed:
                note = f"stopped at {failed} in {plan.name}"
            elif unrun and any(c == "ok" for _, c in chain):  # #860's review, N2
                note = f"left before {unrun} in {plan.name}, the run having stopped"
            else:
                note = f"not reached in {plan.name}"
            monthend.settle(db, e, monthend.STOPPED, note, now)

    async def _unrun(
        self, plan: Plan, bot: AdminBot, where: tuple[int, str], schedule: Plan, why: str,
        dropped: dict[str, str], ok: bool, halted: dict[str, str] | None = None,
    ) -> None:  # fmt: skip
        """A run that ran nothing: its plan DONE (every row dropped out or stopped) or FAILED,
        a `month_end` record, and one line in the schedule's topic."""
        store = self.server.store
        assert store is not None
        store.move(plan.id, (APPLYING,), DONE if ok else FAILED, why[:NOTE_CHARS])
        halted = halted or {}
        head = await self.server.audit(
            "month_end", **_fields(plan), what="run", reason=why, dropped=dropped,
            stopped=halted,
        )  # fmt: skip
        text = f"{'⚠' if ok else '❌'} {plan.name}, a month-end run of {schedule.name}: {why}"
        text += f"; {_outs(dropped, halted)}" if dropped or halted else "."
        await bot.post(where[0], where[1], f"{text}\n{footer(head)}")

    async def _unread(
        self, plan: Plan, bot: AdminBot, where: tuple[int, str], schedule: Plan,
        due: list[monthend.Entry], dropped: dict[str, str], exc: Exception,
    ) -> None:  # fmt: skip
        """A read at the run's start that failed, the roster's or EC2's (review of #835, N8):
        nothing ran, and the rows, `running`, wait for the next look, which runs them again;
        after `READ_TRIES` looks in a row, they stop, for a `!retire`. Each says so in the
        schedule's topic."""
        why = str(exc) if isinstance(exc, (RunnerError, ActionError, FleetError)) else (
            type(exc).__name__
        )  # fmt: skip
        LOG.warning("%s: a month-end run's reads failed (%s)", plan.name, type(exc).__name__)
        tries = self.unread[plan.workshop] = self.unread.get(plan.workshop, 0) + 1
        if tries < READ_TRIES:
            said = (
                f"its rows or VMs can't be read ({why}). Nothing ran: the next look tries "
                f"again ({tries} of {READ_TRIES})"
            )
            await self._unrun(plan, bot, where, schedule, said, dropped, False)
            return
        self.unread.pop(plan.workshop, None)
        assert self.server.store is not None
        for e in due:
            if e.slug not in dropped:
                monthend.settle(self.server.store.db, e, monthend.STOPPED,
                                f"its run failed: {why}"[:300], self.server.clock())  # fmt: skip
        said = f"its rows or VMs can't be read ({why}), {READ_TRIES} looks in a row. Nothing ran"
        await self._unrun(plan, bot, where, schedule, said, dropped, False)

    async def _schedule(self, job: Job, plan: Plan, live: Live) -> str:
        """`!month-end schedule`'s apply (#570): its rows stored as the workshop's schedule
        (`monthend.store`), with their VMs as the recheck found them, and their bots' keys and
        the roster as it hashed them (review of #824, N7): a roster that changed since, by
        hand, refuses it."""
        store = self.server.store
        assert store is not None and job.fleet is not None
        hashed = self._hashed.get(plan.id) or digests(job.action)
        path = job.fleet.workshop.roster
        data = await asyncio.to_thread(Path(path).read_bytes)
        if hashlib.sha256(data).hexdigest() != hashed.get(path):
            raise RunnerError("the roster changed since the recheck: request again")
        # read as every roster is read on the bot's side: `fleet.roster_rows` (Codex round 4)
        people = {row["slug"]: row.get("zulip_user_id", "") for row in roster_rows(data)}
        return monthend.store(
            store.db, plan=plan.id, action=job.action, fleet=job.fleet, live=live,
            digests=hashed, people=people, now=self.server.clock(),
        )  # fmt: skip

    async def _steps(
        self, job: Job, plan: Plan, rows: Rows, live: Live | None = None,
        hooks: RunHooks | TagGuard | None = None,
    ) -> bool:  # fmt: skip
        """The steps in order, up to the first that fails, or each row's up to its own first
        failure (`Rows`); past one that halted its starts with every row done, which fails the
        apply but runs the steps after it when they only read, `!rollout`'s status read (#1031,
        `Ran.halted_done`, `READS_AFTER_HALT`);
        `apply_end` however it ends, and whether it was recorded (`_end`).
        `!month-end schedule` has no step: its apply stores the schedule (`_schedule`), from
        the recheck's `live`. A month-end run's `hooks` (#570) may wait before a row's step or
        stop its row, and record each one that ends; a `!retire`'s (`TagGuard`) may stop its row,
        which is on record as a step's end is, for the restart report. A `!retire`'s row's step,
        a month-end run's too (#855), as it ends or is skipped, has its `retire_step` record (#837,
        `_stepped`), and one that can't be written stops the apply; a month-end run then
        records the step for its resume (`hooks.after`, `month_end_steps`), never before."""
        shown, steps, started = Capture(), list[Ran](), time.monotonic()
        deadline = started + limit(job.action)
        ticker: asyncio.Task[None] | None = None
        tmp, outcome, before = "", "error", None
        try:  # from here on, every way out writes apply_end
            before = await asyncio.to_thread(self.server.backups.state)  # what a backup holds
            tmp = self._fresh(plan.name)
            text = self._progress(job, steps, "")
            message = await job.bot.post(job.stream, job.topic, text)
            if message is not None:
                ticker = asyncio.create_task(self._ticker(job, message, steps, shown, text))
            if job.action.verb == MONTH_END and live is not None:
                shown.feed(await self._schedule(job, plan, live))
            failed = False
            stepped = job.action.verb == "retire"  # a `!retire`'s, or a month-end run's (#855)
            for at, step in enumerate(applied := job.action.applied):
                if rows.skip(step):
                    if stepped:
                        await self._stepped(plan, step, rows)
                    continue
                if hooks is not None and step.row and (why := await hooks.before(step, shown)):
                    rows.stop(step, why)
                    if isinstance(hooks, TagGuard):
                        await self._stepped(plan, step, rows)
                    continue
                env = self.environment(tmp, step.env)
                steps.append(ran := Ran(script(step.argv), row=step.row, at=self.server.clock()))
                began, archive = time.monotonic(), archive_id(step)
                await self._step(step.argv, env, tmp, deadline, shown, ran=ran)
                ran.took = time.monotonic() - began
                if step.row:
                    stored = step.stage != "export" or stored_new(archive, archive_id(step))
                    rows.ran(step, ran, ran.took, stored=stored)
                    if stepped:  # on the log first: one that can't be written stops the row
                        await self._stepped(plan, step, rows)
                if hooks is not None and step.row:  # then the resume's own record (#855): it
                    hooks.after(step, ran)  # never claims a step the log doesn't have
                if ran.ended or not (ran.ok or step.tolerated or step.row):
                    failed = True
                    reads = {script(s.argv) for s in applied[at + 1 :]} <= READS_AFTER_HALT
                    if not (ran.halted_done and reads):  # every row done: the status read runs
                        break  # (#1031)
            timed_out = any(ran.ended for ran in steps)
            failed = failed or bool(rows.stopped)
            outcome = "timed out" if timed_out else "failed" if failed else "done"
        except asyncio.CancelledError:
            outcome = "interrupted"
            raise
        except Exception as exc:
            LOG.warning("%s: the apply failed (%s)", plan.name, type(exc).__name__, exc_info=exc)
            why = str(exc) if isinstance(exc, RunnerError) else type(exc).__name__
            shown.feed(f"── the runner failed ({why}): nothing more ran\n")
        finally:
            if ticker is not None:
                ticker.cancel()
                await asyncio.wait([ticker])
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)
            recorded = await self._end(job, plan, steps, shown, started, outcome, before, rows)
        return recorded

    async def _stepped(self, plan: Plan, step: Step, rows: Rows) -> None:
        """A `!retire`'s row's step on the audit log as it ends, or is skipped: its
        `retire_step` record, from which the ledger marks the row in place (#837,
        `fleet.Ledger`), so that what it did is never lost with an `apply_end` a hard stop
        cuts. One that can't be written stops the apply, as an `apply_start` that can't does:
        nothing more runs without its record. Its protection off's names the VM it was approved
        for (`vm`; #1484, item 24)."""
        cell = rows.cells.get(step.row, {}).get(step.stage, "")
        if not step.row or not cell or cell == "not run":
            return
        vm = rows.approved.get(step.row) if step.stage == "protect" else None
        try:
            await self.server.audit(
                "retire_step", workshop=plan.workshop, plan=plan.name, bot=plan.bot,
                row=step.row, stage=step.stage, cell=cell[:200], **({"vm": vm} if vm else {}),
            )  # fmt: skip
        except Exception as exc:
            LOG.warning("%s: a step's record not written (%s)", plan.name, type(exc).__name__)
            # what is on record is what counts: the row's result and its line say so, as the
            # ledger has it (#849's review of the rework, N1), with the step's own outcome:
            # only one that exited 0 ran, for its line and its way back (Codex round 1, #860)
            rows.stop(step, unrecorded(cell))
            raise RunnerError("a step's record can't be written to the audit log") from exc

    async def _end(
        self, job: Job, plan: Plan, steps: list[Ran], shown: Capture, started: float, outcome: str,
        before: tuple[Any, ...] | None, rows: Rows,
    ) -> bool:  # fmt: skip
        """`apply_end`, then (unless the bot is stopping) the plan's state, its result and the
        backup that follows a change: whether `apply_end` was recorded, from which alone the
        fleet's ledger learns what the plan did (a month-end run's rows retired, Codex round 4
        on #835)."""
        server, action = self.server, job.action
        assert server.store is not None
        failed = next((ran for ran in steps if not ran.ok), None)
        code = 0 if outcome == "done" else (failed.code if failed and failed.code else -1)
        head = None
        await asyncio.to_thread(server.reload_secrets)  # what a cut-short step wrote, too
        scrubbed = await asyncio.to_thread(server.scrub, shown.kept()) + shown.note()
        name = f"apply-{job.part}.txt" if job.part else "apply.txt"  # a part's own (#995)
        saved, digest = await asyncio.to_thread(self._write, plan, name, scrubbed)
        ends = rows.ends() if rows.cells else None
        halted = halted_done(steps, len(action.applied)) and outcome == "failed"  # #1031
        end = ApplyEnd(job.part or plan.workshop, plan.name, action.verb, action.args, code,
                       action.targets, ends, halted=halted)  # fmt: skip
        recorded = False
        try:
            head = await server.audit(
                "apply_end",
                **end.fields(),
                bot=plan.bot,
                hash=plan.hash,
                outcome=outcome,
                steps=[_step_record(r) for r in steps],
                argv=[list(step.argv) for step in action.steps],
                duration_s=round(time.monotonic() - started),
                output=saved,
                output_sha256=digest,
                server=server.release,
                **({"part": True} if job.part else {}),  # a part's: the plan goes on (#995)
                **_settings(action),  # each row's five settings (#1147)
                **_left_out(action),  # the rows a rollout of `all` left out (#1559)
            )
            recorded = True
        except Exception as exc:  # the result says so (review of #354)
            LOG.warning("%s: apply_end not recorded (%s)", plan.name, type(exc).__name__)
        rows_ = _rolled(job, plan, steps, scrubbed, outcome)
        if job.part:  # a part of a plan of every workshop (#995): `_parts` finishes it
            halts = any(r.halted for r in steps)
            self._parted[(plan.id, job.part)] = (outcome, head, halts, rows_)
        if outcome == "interrupted":
            if rows_ and not job.part:
                await asyncio.to_thread(self._told, job, plan, [rows_])
            return recorded  # still APPLYING: the next start marks it INTERRUPTED and says so
        if not job.part:
            server.store.finish(plan.id, code == 0)
        await self._result(job, plan, outcome, steps, scrubbed, started, head, rows, rows_)
        await server.backups.after(job, before)
        return recorded

    async def _result(
        self, job: Job, plan: Plan, outcome: str, steps: list[Ran], scrubbed: str,
        started: float, head: Any, rows: Rows | None = None,
        summary: rolled.Rolled | None = None,
    ) -> None:  # fmt: skip
        n, total = len(steps), len(job.action.applied)
        where = f"step {n} of {total}: {steps[-1]}" if steps else ""
        failed = f"failed at {where}. Nothing after it ran"
        halt = next((i for i, r in enumerate(steps) if r.halted_done), None)
        if halt is not None and halted_done(steps, total):  # #1031: the steps after it ran
            later = ". The steps after it ran" if halt + 1 < n else ""
            failed = f"failed at step {halt + 1} of {total}: {steps[halt]}: {HALTED_DONE}{later}"
        elif halt is not None and halt + 1 < n:  # item 8: a later step failed, named first
            failed += f"; step {halt + 1} had halted its starts: tell a deployer"
        elif halt is not None:  # item 10: a change came next, which the halt stopped
            failed = f"failed at {where}: {HALTED_DONE}. Nothing after it ran"
        what = {
            "done": ("✅", f"done in {took(time.monotonic() - started)}, every step exited 0"),
            "failed": ("❌", failed),
            "timed out": ("⏱", f"timed out after {took(limit(job.action))}, at {where}"),
        }.get(outcome, ("❌", f"the runner failed, {n} of {total} steps begun. Nothing more ran"))
        if job.action.verb == MONTH_END and outcome == "done":  # its apply has no step (#570)
            count = len(job.action.targets)
            what = ("✅", f"done in {took(time.monotonic() - started)}: {monthend.counted(count)} "
                          "scheduled")  # fmt: skip
        table: list[str] = []
        if rows is not None and rows.cells:  # a row's failure stops that row alone
            what, table = self._rows(rows, outcome, started, what), [fence(rows.table())]
            table += self._after(job, rows)
        shown = rolled.shown(scrubbed) if summary else scrubbed
        inline, cut = _tail(shown)
        cut = cut or shown != scrubbed
        title = f"{what[0]} **{plan.name}** · {_shown(job)}: {what[1]}"
        most = job.bot.client.limits.get("max_message_length", 10000) if job.bot else 10000
        if table and len("\n".join([title, *table, inline])) > most - RESULT_ROOM:
            # cut to fit, as a plan is (review of #564): the whole of it attached
            whole = "\n".join([title, rows.table() if rows else "", *table[1:], scrubbed])
            link = await self._attach(job.bot, f"{_stem(job)}-result.txt", _headed(job, whole))
            got = f"the whole result, its table included: {link}" if link else "attachment failed"
            table = [f"*Too long to show here: {got}.*", table[-1]]  # the reminder stays
        if summary:  # a rollout's, first (#1938)
            title += "\n" + await self._summary(job, plan, [summary], len(title) + len(inline))
        lines = [title, *table, inline]
        if cut:
            link = await self._attach(job.bot, f"{_stem(job)}-apply.txt", _headed(job, scrubbed))
            whole = f"the whole output: {link}" if link else "the whole output's attachment failed"
            lines.append(f"*The last lines; {whole}.*")
        if job.part:  # its output's `!` commands are its workshop's (review of #1030, N4)
            lines.append(f"*A command this output names, such as a rerun, goes to {job.part}'s "
                         "own bot, in its organizers channel, not to this one.*")  # fmt: skip
        lines.append(
            footer(head)
            if head is not None
            else "⚠ `apply_end` was not written to the audit log: tell a deployer. Until it is "
            "fixed, `!adopt-spare` replays the fleet's settings as they were before this apply."
        )
        await self._post(job, "\n".join(lines))

    @staticmethod
    def _rows(rows: Rows, outcome: str, started: float, what: tuple[str, str]) -> tuple[str, str]:
        """A per-row result's headline: how many rows ran to their end, those torn down after a
        failure that `unsynced` tolerated, and the first stopped (review of #564)."""
        done = [row for row in rows.cells if rows.retired(row)]
        said = f"{len(done)} of {len(rows.cells)} rows retired"
        lost = [f"{row} ({', '.join(rows.unsaved(row))} failed)" for row in done
                if rows.unsaved(row)]  # fmt: skip
        if lost:
            said += f"; torn down unsynced: {', '.join(lost)}"
        stopped = next((row for row in rows.cells if row in rows.stopped), None)
        if stopped is not None:
            stage = stopped_at(rows.cells[stopped])
            said += f"; {stopped} stopped at {stage}" + " and more" * (len(rows.stopped) > 1)
        if outcome == "done":
            return "✅", f"done in {took(time.monotonic() - started)}, {said}"
        if outcome == "failed":
            return "❌", f"{said}. The other rows went on; send it again for those stopped"
        return what[0], f"{what[1]}; {said}"

    @staticmethod
    def _after(job: Job, rows: Rows) -> list[str]:
        """Under the table: each stopped row's VM as it is left and how to go on, the rows an
        apply that stopped early never reached, each archive exported, and what the
        participants still do. Each row's line ends its first line with the one sentence on its
        protection off (`actions.protection_note`), whichever builder wrote the rest of it,
        and the VM it was approved for (`planning.noted_vm`; #1484). A row an earlier month-end
        run held (`Rows.resumed`) is never said not reached."""

        def note(row: str) -> str:
            return noted_vm(protection_note(rows.cells[row]), rows.approved.get(row, ""))

        out = [_noted(stopped_row(job.fleet, row, cells, job.command.keywords,
                                  resumed=row in rows.resumed), note(row))
               for row, cells in rows.cells.items() if row in rows.stopped]  # fmt: skip
        words = [w for w in ("export", "unsynced") if w in job.command.keywords]
        never, part = [], []
        for row, cells in rows.cells.items():
            if row in rows.stopped or rows.retired(row):
                continue
            chain = [cells.get(s, "not run") for s in rows.order[row]]
            resumed = row in rows.resumed
            if all(c == "not run" for c in chain) and not resumed:
                never.append(row)
            elif "not run" in chain:  # left part way by a run that stopped (#860's review, N2)
                line = left_row(job.fleet, row, cells, rows.order[row], words, resumed=resumed)
                part.append(_noted(line, note(row)))
        out += part
        if never:  # an apply that stopped before them (#849's review of the rework, N2)
            again = " ".join(["!retire", *never, *words])
            out.append(f"- not reached: {', '.join(never)}. Send `{again}` again.")
        out += [f"- {row}'s archive: `out/exports/export-{row}.tar.gz`, on the server"
                for row, cells in rows.cells.items() if cells.get("export") == "ok"]  # fmt: skip
        out.append(
            "Remind the participants to revoke their other sessions in their ChatGPT and Claude "
            "account settings."
        )
        return out

    async def _post(self, job: Job, text: str) -> None:
        """A result in the plan's topic, tried `POSTS` times, `BACKOFF` seconds apart and
        doubling, but only while each try surely never landed (`AdminBot.deliver`); the outcome
        is in the audit log whatever happens to the post."""
        for attempt in range(POSTS):
            posted, unsent = await job.bot.deliver(
                type="stream", to=job.stream, topic=job.topic, content=text
            )
            if posted is not None:
                return
            if not unsent:  # it may have landed: never posted twice (re-review of #354)
                LOG.warning("%s: its result may have been posted; not sent again", job.plan.name)
                return
            if attempt + 1 < POSTS:
                await asyncio.sleep(BACKOFF * 2**attempt)
        LOG.warning("%s: its result was not posted", job.plan.name)

    async def _attach(self, bot: AdminBot, name: str, scrubbed: str) -> str | None:
        """Scrubbed text as an attachment of at most `ATTACHMENT_BYTES`: its link, or None."""
        data = scrubbed.encode("utf-8")
        if len(data) > ATTACHMENT_BYTES:
            note = f"\n[cut at {ATTACHMENT_BYTES} bytes]\n".encode()
            data = data[: ATTACHMENT_BYTES - len(note)].decode("utf-8", "ignore").encode() + note
        try:
            url = await bot.client.upload(name, data)
        except Exception as exc:
            LOG.warning("%s: the attachment failed (%s)", name, type(exc).__name__)
            return None
        return f"[{name}]({url})"

    def _progress(self, job: Job, steps: list[Ran], scrubbed: str) -> str:
        """The progress line: the step and the output's last whole line, no time, so that it
        changes only when they do (#754); the result says how long the apply took."""
        n, total = len(steps), len(job.action.applied)
        where = f"step {n} of {total}, {steps[-1].script}" if steps else "starting"
        where += f" for {steps[-1].row}" if steps and steps[-1].row else ""
        lines = (x for x in reversed(scrubbed.split("\n")) if not x.startswith(rolled.AUTO))
        line = next((x for x in lines if x.strip()), "")  # a rollout's rows' own are data (#1938)
        said = f"\nlast line: {span(line[-200:])}" if line else ""
        return f"⏳ **{job.plan.name}** · {_shown(job)}: applying, {where}{said}"

    async def _ticker(
        self, job: Job, message: int, steps: list[Ran], shown: Capture, posted: str
    ) -> None:
        """Edit the progress message every `PROGRESS` seconds, from everything so far, when it
        changed since the text `posted` last (#754)."""
        while True:
            await asyncio.sleep(PROGRESS)
            try:
                # The snapshot first: a key it holds was written to its file before it was
                # printed, so the check after it sees the file (re-review of #354).
                whole = shown.kept(whole_lines=True)
                await self.server.watch_secrets()
                scrubbed = await asyncio.to_thread(self.server.scrub, whole)
                text = self._progress(job, steps, scrubbed)
                if text != posted and await job.bot.edit(message, text):
                    posted = text
            except Exception as exc:
                LOG.warning("%s: no progress edit (%s)", job.plan.name, type(exc).__name__)

    async def _say(self, job: Job, text: str, head: Any) -> None:
        await self._post(job, f"{text}\n{footer(head)}" if head else text)
