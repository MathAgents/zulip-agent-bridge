"""What a bot reads about its workshop: the roster, `spares.json`, and the audit log's record of
what has been applied (docs/ADMIN.md §2.1, §2.6, §2.8; §3, action 7).

- **The fleet.** `read_fleet` reads a workshop's roster and `spares.json` afresh for each
  command into the `Fleet` that `actions.build` takes, as the scripts read them
  (`aws_common.read_roster`, `power.select`), without importing `workshop/`.
- **The ledger.** The audit log is the server's memory, and it is backed up (§1.7); `state.db`
  is not. At start the bot reads every record into a `Ledger`, and then each record it appends:
  - `floor`, the highest plan ID handed out, for `PlanStore`: only from the `request` records,
    which the bot writes as it hands each ID out, never from a name someone typed (an
    `!approve P-999999999` of no plan is recorded as `named`; review of #346);
  - which lines of `deploys.jsonl` are in the chain already (`upgrade` records), by digest,
    so that a server restored from another's backup (§1.7) still copies its own;
  - the release the server runs, from the last deploy;
  - per workshop, what `!adopt-spare` must give a new VM (§3, action 7): whether the fleet is
    held, its last rollout's release, the settings its VMs now have (each of the five of
    `kept.KEYS` as its rollouts named it, #1147, and the `STICKY` ones as last given), and
    whether its waker is on (its last `!waker`; #440),
    from successful `apply_end` records of the whole fleet
    (`all`): a canary, a single VM's change or a late joiner never changes what a spare gets
    (decided on #344). The runner (PR 10)
    writes those with `ApplyEnd`, the one definition of their fields. A workshop with no such
    record has nothing recorded, and `!adopt-spare` stays refused (`actions.build`), as it
    does for a record that doesn't read back exactly;
  - per workshop, each row's record of the five settings a rollout writes, and what a rollout
    from before #1147 put back to its default (`kept`; #1147): from the `apply_start` of every
    `!rollout` and `!adopt-spare`, of any rows, and confirmed by its successful `apply_end`;
    dropped by the `apply_start` of a `!launch` that gives the row a new VM (`new_vms`, #1559);
    and per workshop, the values its rollouts of `all` asked for (`Recorded.asked`), from their
    `apply_start`: where `all` left a row out (`left_out`, #1559), a value the others merely
    share is the workshop's only if it is one of these;
  - per workshop, each row's end of the workshop (`Ending`; §3, action 7; the
    decision on #367): its last successful `!uninstall` and `!final-sync`. The sync counts,
    and `!teardown` takes the row without `unsynced`, only if it came after the uninstall, so
    that no agent could work on after it, and no plan has named the row since:
    - the `apply_start` of any plan that could let someone work on, or that syncs again
      (`TOUCH`: `!launch`, `!adopt-spare`, `!start`, `!rollout`, `!final-sync`, `!retire`),
      forgets the row's sync, before anything runs, and so does its `apply_end`, whatever its
      exit: an apply whose end is never written (a killed bot, a failed write) has forgotten it
      already;
    - those that bring the bridge back (`REINSTALL`: `!launch`, `!adopt-spare`, `!rollout`)
      forget the uninstall too; a `!start` doesn't, since the bridge stays uninstalled;
    - only a successful `apply_end` marks anything, and only the `targets` it names;
    - a record of those verbs without its `targets`, from a runner older or newer than this
      code, forgets every row of its workshop: it fails closed;
    - a `!retire` (#559) runs each row's steps alone, so its `apply_end` says per row which of
      them exited 0 (`ApplyEnd.rows`), whatever the plan's exit; and each step is on the log
      as it ends, a `retire_step` record, from which the ledger marks the row in place (#837),
      so that a hard stop that cuts the `apply_end` loses none of it: a row's uninstall that did
      marks it uninstalled, and its sync, which follows it, synced, as the separate verbs
      would; a row whose steps all ran to their end is retired (`Recorded.retired`), and `all`
      leaves it out from then on. A month-end run writes the same `retire_step` records (#855);
      a `month_end` record of `what: "retired"`, which only the development builds between
      #835 and #860 wrote, never a release, for a run's row that a restart left with every step
      done but no `apply_end`, still retires it. A later `!launch` or `!adopt-spare` of it
      makes it a row in service again, from its `apply_start`, whatever its outcome: a launch
      that failed may have left a VM, which `all` must reach (review of #565). Both are refused
      for a retired row until a deployer clears its `host` and `ip` in the roster
      (`actions.BACK`): with them, `launch.py` would leave it alone and exit 0, and the row
      would be back in `all` with no VM and a released address. A `rows` field that doesn't
      read back exactly marks nothing.

    The waker (§3, action 5) can start a VM outside any plan, but after `!uninstall` no agent
    answers on it.
  - per workshop, its last apply that changes termination protection (`Protection`: `!protect`,
    `!launch … protect`; #378), whatever its outcome: the time of its latest `apply_start` or
    `apply_end`, or of the `interrupted` record of one whose end was never written. A start
    counts, for the apply's first `actions.PROTECT_SETTLE`; while it is busy after that, the
    planner refuses a `!teardown` plan itself (`Planning._protecting`), and the check at apply
    catches any plan made before. The `interrupted` record counts, so that the wait covers an
    apply cut short by a killed bot, from the restart. `!teardown` waits `PROTECT_SETTLE` after
    it, from the time `read_fleet` is given.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from zab.admin import kept
from zab.admin.actions import _INSTANCE, ActionError, Ending, Fleet, Protection, Row
from zab.admin.config import SCOPE_KEY, AdminConfig, Workshop
from zab.admin.grammar import SPARE_RE
from zab.admin.kept import Lost, Setting

#: A roster or spares.json larger than this is refused rather than read.
MAX_FILE = 4 * 1024 * 1024
_PLAN = re.compile(r"P-([1-9][0-9]{0,17})", re.ASCII)
_VERSION = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:rc[0-9]+)?", re.ASCII)
_COMMIT = re.compile(r"[0-9a-f]{7,64}", re.ASCII)
DEPLOYS = "deploys.jsonl"  # an `upgrade` record's `source` when it copies a deploys.jsonl line
CHANGES = "changes.jsonl"  # a `config` record's: a line of the config helper's (#418)
FILES_STATUS = "status.json"  # a `files_upgrade` record's: the files host's status (#993)
_TREE = re.compile(r"[0-9a-f]{64}", re.ASCII)  # a files_tree


class FleetError(ValueError):
    """A workshop's roster or spares.json can't be read: no command runs against it."""


def _text(path: str) -> str | None:
    """The file's text, or None when it doesn't exist yet."""
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_FILE + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise FleetError(f"{Path(path).name}: {exc.strerror}") from None
    return _decoded(data, Path(path).name)


def _decoded(data: bytes, name: str) -> str:
    if len(data) > MAX_FILE:
        raise FleetError(f"{name} is larger than {MAX_FILE} bytes")
    try:
        return data.decode("utf-8-sig")  # a byte-order mark, as aws_common.read_roster
    except UnicodeDecodeError:
        raise FleetError(f"{name} is not UTF-8") from None


def read_roster(path: str) -> list[dict[str, str]]:
    """The roster's participant rows (`roster_rows`). A missing roster has no rows: a new
    workshop's."""
    text = _text(path)
    return [] if text is None else _rows(text)


def roster_rows(data: bytes, name: str = "roster.csv") -> list[dict[str, str]]:
    """A roster's participant rows from its bytes, as `read_roster` reads its file: the one
    reading of a roster on the bot's side, for bytes already read and hashed (`Runner._schedule`;
    Codex round 4 on #829). Each column stripped and its name lower-cased; a row's `slug` is
    its `github` login in lower case when it has none, as the scripts read it."""
    return _rows(_decoded(data, name))


def _rows(text: str) -> list[dict[str, str]]:
    rows = []
    for raw in csv.DictReader(io.StringIO(text, newline="")):
        row = {str(k).strip().lower(): (v or "").strip() for k, v in raw.items() if k is not None}
        if not row.get("slug"):  # its login as written, a tag of its VM's too (`Row.login`)
            row["slug_login"] = row.get("github", "")
            row["slug"] = row["slug_login"].lower()
        if row["slug"]:
            rows.append(row)
    return rows


def is_excluded(row: dict[str, str]) -> bool:
    """Whether `!roster remove` excluded a roster row (`read_roster`'s): its `excluded` cell holds
    any mark at all, so that `all` leaves the row out (#627), `!roster show` marks it, and the
    console leaves it out while it has no VM (#1083)."""
    return bool(row.get("excluded"))


def scope_label(ws: Workshop) -> str:
    """The workshop's name in `spares.json` keys (`aws_common.scope_label`): its tag's value
    when it has one tag, else every `key=value`, sorted and comma-joined; `zab-scope`, the same
    for every workshop of the server, left out."""
    tags = [(k, v) for k, v in ws.tags if k != SCOPE_KEY] or list(ws.tags)
    if len(tags) == 1:
        return tags[0][1]
    return ",".join(f"{k}={v}" for k, v in sorted(tags))


def read_spares(ws: Workshop, rows: list[dict[str, str]]) -> tuple[str, ...]:
    """The workshop's available spares in `spares.json`, as `power.py --spares` selects them:
    this scope and region, not adopted, with an instance or an address, whose instance no row names
    (#917), nor its address a row named by it (launched before #917). An entry without an
    `instance_id` (from before #154) is hidden at any row's address, one named by its instance
    included: rather hidden than another's offered (Codex round 3 on #1311). An entry with one
    isn't, at the address a row named by its instance kept: AWS gives a stopped spare's former
    address to new VMs (Codex round 4 on #1327). Nor is one whose `host_keys` share a
    fingerprint with a row's, at whatever address: handed to that row by hand (ORGANIZERS §7.2),
    maybe before #917 at an Elastic IP it has lost since (Codex round 8 on #1327)."""
    text = _text(f"{ws.out_dir}/spares.json")
    if text is None:
        return ()
    try:
        data = json.loads(text)
    except ValueError:
        raise FleetError("spares.json is not valid JSON") from None
    if not isinstance(data, dict):
        raise FleetError("spares.json is not a JSON object")
    prefix = f"{scope_label(ws)}/{ws.aws.region}/"
    cells = [((r.get("instance") or "").strip(), (r.get("ip") or "").strip()) for r in rows]
    named = {iid for iid, _ in cells} - {""}
    addressed = {ip for iid, ip in cells if not iid} - {""}  # rows named by their addresses
    every = {ip for _, ip in cells} - {""}
    held = {fp for r in rows for fp in (r.get("host_keys") or "").split()}
    names = []
    for key, entry in data.items():
        if not (isinstance(entry, dict) and key.startswith(prefix)):
            continue
        name = entry.get("name") or key[len(prefix) :]
        cells = (entry.get("ip"), entry.get("instance_id"))
        ip, iid = (v if isinstance(v, str) else "" for v in cells)
        if not isinstance(name, str) or not SPARE_RE.fullmatch(name):
            continue
        if entry.get("adopted_by") or not (ip or iid):  # a stopped one's `ip` may be "" (#1406)
            continue
        if iid:  # handed over by hand: by its instance, or its address
            if iid in named or ip in addressed:
                continue
        elif ip in every:
            continue
        printed = entry.get("host_keys")
        if isinstance(printed, str) and held & set(printed.split()):
            continue
        names.append(name)
    return tuple(sorted(set(names), key=lambda n: int(n.rsplit("-", 1)[1])))


def read_fleet(
    config: AdminConfig, ws: Workshop, ledger: Ledger | None = None, now: float | None = None
) -> Fleet:
    """`ws` as `actions.build` takes it, read `now` (the bot's clock). What the ledger recorded
    for `!adopt-spare` is added only when it reads back as a valid `Fleet`; otherwise it stays
    unrecorded. A roster with an `instance` that is no instance ID is refused (#1408)."""
    rows = read_roster(ws.roster)
    others = tuple(other for other in config.workshops if other.name != ws.name)
    base = {
        "workshop": ws,
        "rows": tuple(
            Row(
                r["slug"],
                r.get("ip", ""),
                r.get("region", ""),
                r.get("host", ""),
                excluded=is_excluded(r),
                keep_until=r.get("keep_until", ""),  # a kept VM's end (#570)
                instance=r.get("instance", ""),  # its VM's ID (#917)
                login=r.get("slug_login", ""),  # #1559
            )
            for r in rows
        ),
        "spares": read_spares(ws, rows),
        "release_pattern": config.release_pattern,
        "others": others,
        "read_at": now,
    }
    state = ledger.workshop(ws.name) if ledger else None
    if state is not None:
        base["ending"] = state.ending()
        base["protection"] = state.protection
        base["retired"] = dict(state.retired)
        base["kept"] = {row: dict(values) for row, values in state.kept.items()}  # #1147
        base["lost"] = {row: dict(values) for row, values in state.lost.items()}
        base["ws_kept"] = kept.named(state.rollout or ())
        base["asked"] = dict(state.asked)  # #1559
        base["releases"] = dict(state.releases)  # #1221
    try:
        fleet = Fleet(**base)
    except ActionError as exc:
        raise FleetError(f"the roster of {ws.name}: {exc}") from None
    # as every script refuses such a roster whole (`aws_common.validate_row`), before the cell
    # goes into a plan (#1408); the cell isn't quoted: it could be anything, pasted by mistake
    if bad := [
        row.slug for row in fleet.rows if row.instance and not _INSTANCE.fullmatch(row.instance)
    ]:
        raise FleetError(
            f"the roster of {ws.name}: the instance of {', '.join(bad)} is no EC2 instance ID "
            "(i- and 8 or 17 hex digits), so every script refuses the roster: a deployer corrects "
            "it in roster.csv"
        )
    if state is None or not state.recorded():
        return fleet
    try:
        return Fleet(
            **base,
            release=state.release,
            held=state.held,
            settings=state.settings,
            waker=state.waker,
        )
    except ActionError:
        return fleet  # a record that doesn't read back exactly: !adopt-spare stays refused


def roster_slugs(ws: Workshop) -> frozenset[str]:
    """The slugs of `ws`'s roster, for the hint to another workshop's bot (§2.1); none when the
    roster can't be read."""
    try:
        return frozenset(row["slug"] for row in read_roster(ws.roster))
    except FleetError:
        return frozenset()


# ------------------------------------------------------------------------------------ ledger


@dataclass(frozen=True, slots=True)
class ApplyEnd:
    """The fields of an `apply_end` audit record that the ledger reads back (§2.8). The runner
    (PR 10) writes every one with `fields()`, and may add others (`argv`, `duration_s`, …).
    `args` are the plan's `Command.tokens()`; `exit` 0 means every step succeeded; `targets`
    are its `Action.targets`, the slugs and spares acted on (`all` listed), and the runner
    writes them in its `apply_start` record too (`start_fields`). None: not written. `rows`,
    a `!retire`'s alone (#559): each row → each of its stages → `ok`, `skipped: …`, `failed:
    …` or `not run`, and whether the row was retired (`retire_rows` reads it back). `halted`,
    written only when set (#1031): every step exited 0 but a push_config.py or trust_fix.py that
    halted its starts with every row done (`actions.STARTS_HALTED`), which the ledger takes as
    an exit 0. Beside these, the runner writes a `!rollout`'s and an `!adopt-spare`'s `settings`
    in both records (#1147, `kept.record`), which the ledger reads from the record itself."""

    workshop: str
    plan: str  # "P-<n>"
    verb: str  # a key of grammar.SPECS, such as "rollout" or "provision zulip"
    args: tuple[str, ...]
    exit: int
    targets: tuple[str, ...] | None = None
    rows: Mapping[str, RowEnd] | None = None
    halted: bool = False

    @property
    def done(self) -> bool:
        """Every step did its work: exit 0, or `halted` with every row done (#1031)."""
        return self.exit == 0 or self.halted

    def fields(self) -> dict[str, Any]:
        out = {
            "workshop": self.workshop,
            "plan": self.plan,
            "verb": self.verb,
            "args": list(self.args),
            "exit": self.exit,
        }
        out |= {} if self.targets is None else {"targets": list(self.targets)}
        if self.rows is not None:
            out["rows"] = {row: end.fields() for row, end in self.rows.items()}
        return out | ({"halted": True} if self.halted else {})

    @staticmethod
    def start_fields(targets: tuple[str, ...]) -> dict[str, Any]:
        """What `apply_start` adds for the ledger: the plan's targets."""
        return {"targets": list(targets)}

    @classmethod
    def read(cls, record: Mapping[str, Any]) -> ApplyEnd | None:
        """The record as an ApplyEnd, or None when a field is missing or of the wrong type;
        `targets` may be missing, and is then None."""
        args, targets = record.get("args"), _words(record.get("targets"))
        values = (record.get("workshop"), record.get("plan"), record.get("verb"))
        if not all(isinstance(v, str) for v in values) or type(record.get("exit")) is not int:
            return None
        if _words(args) is None or (targets is None and "targets" in record):
            return None
        assert isinstance(args, list)
        halted = record.get("halted") is True
        return cls(*values, tuple(args), record["exit"], targets,  # type: ignore[arg-type]
                   halted=halted)  # fmt: skip


@dataclass(frozen=True, slots=True)
class RowEnd:
    """One row of a `!retire` (#559): each stage's cell, in order, whether it was retired, and
    the seconds its steps took (review of #564: the organizers size their batches by them)."""

    cells: tuple[tuple[str, str], ...]
    retired: bool
    seconds: int = 0

    def fields(self) -> dict[str, Any]:
        return {"cells": dict(self.cells), "retired": self.retired, "seconds": self.seconds}


def retire_rows(record: Mapping[str, Any], targets: tuple[str, ...]) -> dict[str, RowEnd] | None:
    """A `!retire`'s `apply_end` `rows`, as `ApplyEnd.fields` writes them, for its `targets`
    only; None when anything in it is not exactly that shape."""
    rows = record.get("rows")
    if not isinstance(rows, dict) or not set(rows) <= set(targets):
        return None
    out = {}
    for row, end in rows.items():
        cells = end.get("cells") if isinstance(end, dict) else None
        if not (isinstance(cells, dict) and isinstance(end.get("retired"), bool)):
            return None
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in cells.items()):
            return None
        seconds = end.get("seconds", 0)
        if type(seconds) is not int:
            return None
        out[row] = RowEnd(tuple(cells.items()), end["retired"], seconds)
    return out


def _when(plan: str, ts: object) -> str:
    """The ledger's words for when a plan did something: `P-<n> at <date> <time> UTC`."""
    return f"{plan} at {ts[:16].replace('T', ' ')} UTC" if isinstance(ts, str) else plan


def _words(value: object) -> tuple[str, ...] | None:
    if isinstance(value, list) and all(isinstance(word, str) for word in value):
        return tuple(value)
    return None


#: The settings `push_config.py` leaves as they are when a rollout omits them: the idle-stop
#: timer (`idle_stop` None) and the shared Mathlib, which nothing uninstalls. The others, the
#: five of `kept.KEYS` (`steer=`, `multi-party=`, `raw-log=`, `unmentioned=`, `claude-effort=`),
#: push_config.py writes on every VM it rolls out; since #1147 the bot gives each the value its
#: row's record has, and the workshop's record keeps them as its rollouts of `all` give them.
#: Since #704 a rollout without them applies their defaults where a VM lacks them (the shared
#: Mathlib; idle stop where the waker is on, unless turned off on purpose), and `!adopt-spare`
#: gives a new VM those defaults where nothing was recorded (`actions.IDLE_STOP_DEFAULT`).
STICKY = ("idle-stop", "lean-shared")
#: The verbs whose `apply_start` writes rows' records of the five settings (#1147).
KEPT = frozenset({"rollout", "adopt-spare"})
#: A plan of these that names a row forgets its sync, from its `apply_start` (module doc).
TOUCH = frozenset({"launch", "adopt-spare", "start", "rollout", "final-sync", "retire"})
#: These bring a row's bridge back: they forget its uninstall too.
REINSTALL = frozenset({"launch", "adopt-spare", "rollout"})


@dataclass(slots=True)
class Recorded:
    """One workshop's fleet as its last successful applies left it; None: not recorded yet."""

    held: bool | None = None  # its last `!provision zulip` had `hold`
    release: str | None = None  # its last successful `!rollout` of `all`'s version
    #: each row's release as its last rollout or `!adopt-spare` gave it, from its `apply_start`
    #: as `kept` counts (#1221): the release whose plan checked the row's own settings
    releases: dict[str, str] = field(default_factory=dict)
    #: the five settings' named words (`kept.KEYS`) as its rollouts of `all` left them: each one
    #: until such a rollout names it again (#1147), or, before #1147, its last one's alone
    rollout: tuple[str, ...] | None = None
    #: the five's values as its last rollout of `all` to name each asked for it, from its
    #: `apply_start`, however it ended (#1559, `Ledger._applied`)
    asked: dict[str, str] = field(default_factory=dict)
    #: those of its last one alone, what an `!adopt-spare` from before #1147 replayed, a server
    #: run back to such a release's included (Codex round 1 on #1153)
    last_all: tuple[str, ...] = ()
    sticky: dict[str, str] = field(default_factory=dict)  # STICKY: the last word given for each
    #: #1147: each row's record of the five (`kept.Setting` by key), from each rollout's and
    #: `!adopt-spare`'s `apply_start`; and the named values that a rollout from before #1147 put
    #: back to their default (`kept.Lost`), until a rollout names them or a new plan shows them
    kept: dict[str, dict[str, Setting]] = field(default_factory=dict)
    lost: dict[str, dict[str, Lost]] = field(default_factory=dict)
    down: dict[str, str] = field(default_factory=dict)  # row → its last uninstall, "P-n at …"
    #: row → (when, the uninstall it followed or ""): it counts when that isn't ""
    synced: dict[str, tuple[str, str]] = field(default_factory=dict)
    protection: Protection | None = None  # its last apply that changes termination protection
    waker: bool = False  # its last `!waker` was `on` (#440)
    #: the rows whose last successful `!waker`, of any selection, was `on`, until a `!teardown`
    #: or a `!retire` may remove their VMs: what the waker's config should name (#1178)
    woken: set[str] = field(default_factory=set)
    retired: dict[str, str] = field(default_factory=dict)  # row → the `!retire` that ended it

    def ending(self) -> dict[str, Ending]:
        rows = self.down.keys() | self.synced.keys()
        out = {}
        for row in sorted(rows):
            when, after = self.synced.get(row, ("", ""))
            out[row] = Ending(self.down.get(row, ""), when, bool(after), after)
        return out

    @property
    def settings(self) -> tuple[str, ...] | None:
        """The words `!adopt-spare` replays (`Fleet.settings`), once there has been a rollout."""
        return None if self.rollout is None else self.rollout + tuple(self.sticky.values())

    def recorded(self) -> bool:
        return None not in (self.held, self.release, self.settings)

    def copy(self) -> Recorded:
        """A copy with dicts of its own, for `read_fleet` in a thread while the event loop's
        `Ledger.observe` changes this one (the review of #344); the rest is immutable."""
        mine = {"sticky": dict(self.sticky), "down": dict(self.down), "synced": dict(self.synced),
                "retired": dict(self.retired), "woken": set(self.woken),
                "releases": dict(self.releases), "asked": dict(self.asked),
                "kept": {row: dict(v) for row, v in self.kept.items()},
                "lost": {row: dict(v) for row, v in self.lost.items()}}  # fmt: skip
        return replace(self, **mine)


def _key(word: str) -> str:
    return word.partition("=")[0]


def _ignored(word: str, release: str) -> bool:
    """One of the five whose value that release didn't act on (`kept.effective`): its bridge
    had its default instead."""
    key, eq, value = word.partition("=")
    return bool(eq) and key in kept.KEYS and key not in kept.effective({key: value}, release)


def protects(verb: object, args: object) -> bool:
    """An apply of this command changes termination protection: `!protect`, `!launch … protect`."""
    if verb == "launch":
        return isinstance(args, list) and "protect" in args
    return verb == "protect"


def _epoch(ts: object) -> float | None:
    """A record's `ts` (`2026-10-31T14:02:11Z`, §2.8) in seconds since the epoch, or None."""
    try:
        when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ") if isinstance(ts, str) else None
    except ValueError:
        return None
    return when.replace(tzinfo=UTC).timestamp() if when else None


@dataclass(slots=True)
class Ledger:
    floor: int = 0  # the highest plan ID handed out (its `request` record)
    deployed: set[str] = field(default_factory=set)  # the SHA-256 of each line copied
    release: str = ""  # "vX.Y.Z+<commit>", from the last bootstrap or upgrade deploy
    files_tree: str = ""  # that deploy's files_tree (#993), or "" when it records none
    workshops: dict[str, Recorded] = field(default_factory=dict)
    #: plan → (workshop, verb) of each apply that changes termination protection, from its
    #: `apply_start` to its `apply_end`: an `interrupted` record of it counts as its end
    protecting: dict[str, tuple[str, str]] = field(default_factory=dict)
    #: plan → (workshop, each row's chain, from its `apply_start`) of a `!retire` whose end is
    #: not on record, and its rows' cells so far (`retire_step`; #837)
    chains: dict[str, tuple[str, dict[str, list[str]]]] = field(default_factory=dict)
    cells: dict[str, dict[str, dict[str, str]]] = field(default_factory=dict)

    def workshop(self, name: str) -> Recorded | None:
        return self.workshops.get(name)

    def copy_of(self, name: str) -> Ledger:
        """A ledger of the workshop `name` alone, all `read_fleet` reads, copied (`Recorded.copy`):
        taken on the event loop, which alone changes this one, and read in a thread."""
        state = self.workshops.get(name)
        return Ledger(workshops={} if state is None else {name: state.copy()})

    def observe(self, record: Mapping[str, Any]) -> None:
        """Take one audit record into account; anything unexpected in it is ignored."""
        event, plan = record.get("event"), record.get("plan")
        if event == "request" and isinstance(plan, str) and (m := _PLAN.fullmatch(plan)):
            self.floor = max(self.floor, int(m[1]))
        if event == "upgrade" and record.get("source") == DEPLOYS:
            self._deploy(record)
        if event == "files_upgrade" and record.get("source") == FILES_STATUS:
            if isinstance(digest := record.get("line_sha256"), str):
                self.deployed.add(digest)  # copied once, as each status (#993)
        if event == "config" and record.get("source") == CHANGES:
            if isinstance(digest := record.get("line_sha256"), str):
                self.deployed.add(digest)  # copied once, as a deploys.jsonl line
        if event in ("apply_start", "apply_end"):
            self._ending(record)
        if event in ("apply_start", "apply_end", "interrupted"):
            self._protection(record)
        verb = record.get("verb")  # a str before a set's lookup: a list is unhashable
        if (
            event == "apply_start"
            and isinstance(verb, str)
            and verb in KEPT
            and isinstance(plan, str)
        ):
            self._kept(plan, record)
            self._asked(record)
        if event == "apply_start" and verb == "launch":
            self._launched(record)
        if event == "apply_start" and verb in ("teardown", "retire"):
            # their VMs may be gone from here on, whatever the apply's exit: a teardown can
            # remove a row's VM and fail after, or keep one and exit 0 (Codex round 4 on #1157)
            ws, targets = record.get("workshop"), _words(record.get("targets"))
            if isinstance(ws, str) and targets is not None:
                self._gone(ws, targets)
        if event == "apply_end" and (end := ApplyEnd.read(record)) and end.done:
            # no field, as before #1559: none left out; one that doesn't read back: some were
            self._applied(end, record.get("settings"), partly=record.get("left_out", []) != [])
            self._confirmed(end)
            # `script`'s value in one of its steps (`runner._step_record`), whole, with its quotes
            self._woke(end, "'admin/push_waker.py'" in str(record.get("steps")))
        if event == "month_end" and record.get("what") == "retired":
            self._recovered(record)
        if event == "apply_start" and record.get("verb") == "retire" and isinstance(plan, str):
            self._chained(plan, record)
        if event == "retire_step":
            self._stepped(record)
        if isinstance(plan, str) and (event == "interrupted" or (
            event == "apply_end" and record.get("outcome") != "interrupted"
        )):  # fmt: skip
            # its end on record (a stop of the service's `apply_end` is not: the next start
            # marks the plan, and says what its steps did)
            self.chains.pop(plan, None)
            self.cells.pop(plan, None)

    def _chained(self, plan: str, record: Mapping[str, Any]) -> None:
        """A `!retire` begins: its rows' chains, which its `retire_step` records fill in."""
        ws, chains = record.get("workshop"), record.get("chains")
        if isinstance(ws, str) and isinstance(chains, dict):
            ok = {row: list(stages) for row, stages in chains.items()
                  if isinstance(row, str) and _words(stages) is not None}  # fmt: skip
            self.chains[plan], self.cells[plan] = (ws, ok), {}

    def _stepped(self, record: Mapping[str, Any]) -> None:
        """A `!retire`'s row's step, at its place in the log (#837; module doc): its uninstall
        `ok` marks the row uninstalled, its sync `ok` synced after it, its bots `ok`, its last
        step, retired, as its `apply_end` would; a later plan naming the row changes them as
        it always does. The plan's cells so far are kept until its end is on record, for the
        message of a restart that cuts it (`Planning.start`)."""
        words = _words([record.get(k) for k in ("workshop", "plan", "row", "stage", "cell")])
        if words is None:
            return
        ws, plan, row, stage, cell = words
        self.cells.setdefault(plan, {}).setdefault(row, {})[stage] = cell
        if cell == "ok" and stage in ("uninstall", "final-sync", "bots"):
            state = self.workshops.setdefault(ws, Recorded())
            when = _when(plan, record.get("ts"))
            if stage == "uninstall":
                state.down[row] = when
            elif stage == "final-sync":
                state.synced[row] = (when, state.down.get(row, ""))
            else:
                state.retired[row] = when
                self._gone(ws, (row,))

    def cut(self, plan: str) -> dict[str, RowEnd]:
        """A `!retire` whose end is not on record, from its own records: each row's chain with
        its cells (`not run` for a step that never ended), retired when its last step is `ok`,
        as `Rows.retired` has it; {} for any other plan."""
        if plan not in self.chains:
            return {}
        _, chains = self.chains[plan]
        cells = self.cells.get(plan, {})
        out = {}
        for row, stages in chains.items():
            got = tuple((s, cells.get(row, {}).get(s, "not run")) for s in stages)
            out[row] = RowEnd(got, bool(got) and got[-1][1] == "ok")
        return out

    def _recovered(self, record: Mapping[str, Any]) -> None:
        """A month-end run's rows whose steps a restart left all done, its `apply_end` never
        written (module doc): as that record would have said, retired. Only the development
        builds between #835 and #860 wrote such records, never a release; a run's steps are
        `retire_step` records now, which mark the rows in place, and the ledger still reads the
        old ones, as an audit log those builds wrote has them."""
        ws, plan, targets = (
            record.get("workshop"),
            record.get("plan"),
            _words(record.get("targets")),
        )
        if isinstance(ws, str) and isinstance(plan, str) and targets is not None:
            state = self.workshops.setdefault(ws, Recorded())
            self._retired(state, record, targets, _when(plan, record.get("ts")))

    def _protection(self, record: Mapping[str, Any]) -> None:
        """The workshop's last apply that changes termination protection (module doc)."""
        event, plan = record.get("event"), record.get("plan")
        if not (isinstance(plan, str) and _PLAN.fullmatch(plan)):
            return
        if event == "interrupted":
            if (known := self.protecting.pop(plan, None)) is None:
                return
            ws, verb = known
        else:
            ws, verb = record.get("workshop"), record.get("verb")
            if not (isinstance(ws, str) and isinstance(verb, str)):
                return
            if not protects(verb, record.get("args")):
                return
            if event == "apply_start":
                self.protecting[plan] = (ws, verb)
            else:
                self.protecting.pop(plan, None)
        at = _epoch(record.get("ts"))
        if at is None:
            return
        state = self.workshops.setdefault(ws, Recorded())
        if state.protection is None or at >= state.protection.at:
            state.protection = Protection(plan, verb, at)

    def _deploy(self, record: Mapping[str, Any]) -> None:
        digest, deploy = record.get("line_sha256"), record.get("deploy")
        if not isinstance(digest, str):
            return
        self.deployed.add(digest)
        if isinstance(deploy, dict) and deploy.get("event") in ("bootstrap", "upgrade"):
            version, commit = deploy.get("version"), deploy.get("commit")
            if isinstance(version, str) and _VERSION.fullmatch(version):
                ok = isinstance(commit, str) and _COMMIT.fullmatch(commit)
                self.release = f"{version}+{commit[:12] if ok else 'unknown'}"
                tree = deploy.get("files_tree")
                self.files_tree = tree if isinstance(tree, str) and _TREE.fullmatch(tree) else ""

    def _ending(self, record: Mapping[str, Any]) -> None:
        """Each row's uninstall and sync, from any plan's start and end, not only the whole
        fleet's (module doc)."""
        ws, verb, plan = record.get("workshop"), record.get("verb"), record.get("plan")
        if not (isinstance(ws, str) and isinstance(verb, str)) or verb not in TOUCH | {"uninstall"}:
            return
        state = self.workshops.setdefault(ws, Recorded())
        # a record that isn't exactly the runner's forgets every row (the review of #367)
        targets = _words(record.get("targets")) if isinstance(plan, str) else None
        for verbs, rows in ((TOUCH, state.synced), (REINSTALL, state.down)):
            if verb in verbs:
                for row in list(rows) if targets is None else targets:
                    rows.pop(row, None)
        if verb in ("launch", "adopt-spare"):  # a VM, or one on its way: back in service (#559)
            for row in list(state.retired) if targets is None else targets:
                state.retired.pop(row, None)
        exit = record.get("exit")
        if record.get("event") != "apply_end" or type(exit) is not int:
            return
        if targets is None or not isinstance(plan, str):
            return
        when = _when(plan, record.get("ts"))
        if verb == "retire":  # each row's own steps, whatever the plan's exit (#559)
            self._retired(state, record, targets, when)
            return
        if exit != 0:
            return  # exactly the int 0, as `ApplyEnd.read` requires: never False or 0.0
        if verb == "uninstall":
            state.down.update((row, when) for row in targets)
        elif verb == "final-sync":  # it counts only after the row's uninstall
            state.synced.update((row, (when, state.down.get(row, ""))) for row in targets)

    @staticmethod
    def _retired(
        state: Recorded, record: Mapping[str, Any], targets: tuple[str, ...], when: str
    ) -> None:
        """A `!retire`'s rows (module doc): uninstalled, synced after it, retired."""
        for row, end in (retire_rows(record, targets) or {}).items():
            cells = dict(end.cells)
            if cells.get("uninstall") == "ok":
                state.down[row] = when
            if cells.get("final-sync") == "ok":
                state.synced[row] = (when, state.down.get(row, ""))
            if end.retired:
                state.retired[row] = when
                if row in state.kept:  # its VM gone (#1147; Codex round 3 on #1157)
                    state.kept[row] = kept.unconfirmed(state.kept[row])

    def _kept(self, plan: str, record: Mapping[str, Any]) -> None:
        """#1147 (`kept`): a rollout's or `!adopt-spare`'s rows' records of the five settings, from
        its `apply_start`, whatever its end. Its `settings` give each row's named values and the
        defaults of the rest. A record from before #1147 has none, and is read as its code applied
        it: a rollout's named words given, every other setting back to its release's default
        (`kept.defaults_of`), a named value so put back kept as `Lost` until a rollout names it
        again, or the plan of a new one has shown it (`kept.notes`); an `!adopt-spare`'s, the
        words of the last successful rollout of `all` alone, as its code replayed them
        (`Recorded.last_all`). An `!adopt-spare`'s row is a new VM: nothing of the old one's
        stays. A record whose words don't read back, a rollout's version included (a release
        tag's shape, `_VERSION`), forgets its rows' records. With each row's record goes its
        release (`Recorded.releases`, #1221): the rollout's version, or the fleet's, which an
        `!adopt-spare` installs; the release whose plan checked those values, so that the two are
        forgotten together (Codex on #1242), and a row without a record takes the workshop's
        values at the workshop's release."""
        ws, targets = record.get("workshop"), _words(record.get("targets"))
        if not isinstance(ws, str) or targets is None:
            return
        state = self.workshops.setdefault(ws, Recorded())
        rows = [t for t in targets if not SPARE_RE.fullmatch(t)]
        adopt = record.get("verb") == "adopt-spare"
        legacy = "settings" not in record
        version = state.release if adopt else (_words(record.get("args")) or (None,))[0]
        shown: frozenset[str] = frozenset()  # the rows whose `Lost` its plan showed
        try:
            if not (version or adopt) or (version and not _VERSION.fullmatch(version)):
                raise ValueError("a version that doesn't read back")  # Codex round 2, #1242
            if not legacy:
                defaults, given, shown = kept.read(record["settings"], rows)
            else:
                words = state.last_all if adopt else _words(record.get("args"))
                named = None if words is None else kept.named(words)
                release = state.release if adopt else (words or ("",))[0]  # the version rolled
                defaults = kept.defaults_of(record.get("server"), release)
                if named is None:
                    raise ValueError("a setting that doesn't read back")
                given = dict.fromkeys(rows, kept.effective(named, release))
        except ValueError:
            for row in rows:
                state.kept.pop(row, None)
                state.lost.pop(row, None)
                state.releases.pop(row, None)
            return
        for row in rows:
            if version:
                state.releases[row] = version
            else:  # an adoption before any rollout of `all`: none to name
                state.releases.pop(row, None)
            prev = None if adopt else state.kept.get(row)
            # a new rollout's plan showed the row's `Lost` (`kept.notes`), as its record says:
            # once is enough (a record without `lost` showed none: Codex round 1 on #1157)
            lost = {} if adopt or (not legacy and row in shown) else dict(state.lost.get(row, {}))
            mine = given.get(row, {})
            for key, old in (prev or {}).items():
                if key in mine:
                    lost.pop(key, None)  # named again
                elif legacy and old.named and old.value != defaults[key]:  # never the default
                    lost[key] = Lost(old.value, old.plan, plan)
            state.kept[row] = kept.written(prev, mine, defaults, plan)
            if lost:
                state.lost[row] = lost
            else:
                state.lost.pop(row, None)

    def _asked(self, record: Mapping[str, Any]) -> None:
        """What a rollout of `all` asks for (`Recorded.asked`, #1559), from its `apply_start`,
        whatever its end: each value named, since the plan of a record with `settings` refused
        any that its release can't give, and took `steer=off` for one without steering (Codex
        round 2 on #1703); from before #1147, those its release acted on (`kept.effective`).
        Words that don't read back, its version's included, as `_kept` reads it, leave nothing
        asked for: no value is then the workshop's for having been asked."""
        ws, words = record.get("workshop"), _words(record.get("args"))
        if record.get("verb") != "rollout" or not isinstance(ws, str) or "all" not in (words or ()):
            return
        assert words is not None
        state = self.workshops.setdefault(ws, Recorded())
        named = kept.named(words) if _VERSION.fullmatch(words[0]) else None
        others = {} if named is None else {k: v for k, v in state.asked.items() if k not in named}
        if named and "settings" not in record:
            named = kept.effective(named, words[0])
        state.asked = others | (named or {})

    def _launched(self, record: Mapping[str, Any]) -> None:
        """A `!launch`'s rows that get a new VM (`new_vms`, #1559), from its `apply_start`,
        whatever its end: what the row's earlier VM had goes, the release that gave it too, and
        its next rollout gives it the workshop's (`kept.resolve`), as a row never rolled out. A
        record from before #1559 names none, and leaves every row its own."""
        state = self.workshops.get(ws) if isinstance(ws := record.get("workshop"), str) else None
        for row in _words(record.get("new_vms")) or () if state is not None else ():
            state.kept.pop(row, None)
            state.lost.pop(row, None)
            state.releases.pop(row, None)

    def _gone(self, ws: str, rows: Sequence[str]) -> None:
        """Rows whose VMs a `!teardown` or `!retire` may remove, from its `apply_start` (#1147;
        Codex rounds 3 and 4 on #1157), a month-end run's too:
        their settings are kept, as wanted, but no longer confirmed on a VM."""
        state = self.workshops.get(ws)
        for row in rows if state is not None else ():
            if row in state.kept:
                state.kept[row] = kept.unconfirmed(state.kept[row])
            state.woken.discard(row)  # its waker entry may go with it (#1178)

    def _woke(self, end: ApplyEnd, opted: bool) -> None:
        """A `!waker` that ended done, of any selection: its rows' waker on, or off (#1178); and
        an `!adopt-spare` that ended done while the fleet's waker is on, or that opted its row in
        alone (`opted`: push_waker.py is among its steps; #1407), as `actions._build_adopt_spare`
        does (Codex on #1189 and #1750). One with no targets on record names no rows."""
        if end.verb not in ("waker", "adopt-spare") or end.targets is None:
            return
        rows = {t for t in end.targets if t != "all" and not SPARE_RE.fullmatch(t)}
        if end.verb == "adopt-spare":
            known = self.workshops.get(end.workshop)
            if known is not None and (known.waker or opted):
                known.woken |= rows
            return
        if not end.args:
            return
        state = self.workshops.setdefault(end.workshop, Recorded())
        if end.args[0] == "on":
            state.woken |= rows
        elif end.args[0] == "off":
            state.woken -= rows

    def _confirmed(self, end: ApplyEnd) -> None:
        """A rollout's or `!adopt-spare`'s rows' records, once it ended done (#1147): sure. Not an
        `if-idle` rollout's (#996): it may have skipped a row, whose VM kept its values, and ended
        done all the same, so what it changed stays unconfirmed (Codex round 5 on #1059)."""
        state = self.workshops.get(end.workshop)
        if end.verb not in KEPT or state is None or end.targets is None:
            return
        if end.verb == "rollout" and "if-idle" in end.args:
            return
        for row in end.targets:
            if row in state.kept:
                state.kept[row] = kept.confirmed(state.kept[row])

    def _applied(self, end: ApplyEnd, settings: object = None, *, partly: bool = False) -> None:
        """The whole fleet's successful applies (module doc). `settings`: a rollout's record's
        (#1147). With them, each of the five its words leave out takes the value every target
        row was given, where they all agree (a retry of a failed `all multi-party=off` without
        the words gives every row `off`: review of #1153), none where every one follows the
        default (Codex round 14), and otherwise stays as the workshop had it; a record from
        before #1147 put every one back to its default. A value its release didn't act on is
        none of the workshop's (`kept.effective`, Codex round 14), but `last_all` keeps it, as
        an `!adopt-spare` from before #1147 replayed it. `partly`: `all` left out a row still in
        the workshop (`Action.left_out`, #1559). A value the others share is then the workshop's
        only where the last rollout of `all` to name that setting asked for it (`asked`: the
        retry again); any other, the default too, leaves the workshop's as it was, never cleared:
        one row's own value, named while it alone had a VM, would be every later VM's."""
        keeps = isinstance(settings, dict)
        if "all" not in end.args:  # `all` is reserved: no slug can be it
            return  # a subset of the fleet: what a spare gets stays as the fleet has it
        state = self.workshops.setdefault(end.workshop, Recorded())
        if end.verb == "provision zulip":
            state.held = "hold" in end.args
        elif end.verb == "rollout" and end.args:
            # the words `actions._replay` maps: `key=value` settings and `lean-shared`, never the
            # version, the selection, `restart-codex` or `if-idle`
            given = [w for w in end.args[1:] if "=" in w or w == "lean-shared"]
            state.release = end.args[0]
            state.last_all = tuple(w for w in given if _key(w) not in STICKY)
            words = [w for w in state.last_all if not _ignored(w, state.release)]
            named = {_key(w): w for w in words}
            twice = len(named) != len(words)
            # before `was`, so never a key twice: None, every row at the default
            agreed = self._agreed(settings, end.targets or (), named) if keeps and not twice else {}
            if partly:
                asked = {key: f"{key}={value}" for key, value in state.asked.items()}
                agreed = {k: w for k, w in agreed.items() if w is not None and w == asked.get(k)}
            named |= {key: word for key, word in agreed.items() if word is not None}
            # what it leaves out stays as the workshop had it, word for word: a setting given
            # twice, here or before, stays so and doesn't read back (`actions._replay`,
            # `kept.named`), never merged into one of its values (Codex round 5 on #1153)
            gone = named.keys() | agreed.keys()
            was = tuple(w for w in state.rollout or () if _key(w) not in gone) if keeps else ()
            state.rollout = tuple(words) if twice else was + tuple(named.values())
            state.sticky.update((_key(w), w) for w in given if _key(w) in STICKY)
        elif end.verb == "idle-stop" and end.args:
            state.sticky["idle-stop"] = f"idle-stop={end.args[0]}"
        elif end.verb == "waker" and end.args:
            state.waker = end.args[0] == "on"

    @staticmethod
    def _agreed(
        settings: object, targets: Sequence[str], named: Mapping[str, str]
    ) -> dict[str, str | None]:
        """The words of each of the five not in `named` that every row of `targets` was given in
        a record's `settings`, all the same value, or None where every row's follows the
        default (Codex round 14 on #1153); nothing where they differ, or where the record
        doesn't read back."""
        rows = [t for t in targets if not SPARE_RE.fullmatch(t)]
        try:
            given = kept.read(settings, rows)[1]
        except ValueError:
            return {}
        out: dict[str, str | None] = {}
        for key in (k for k in kept.KEYS if k not in named):
            values = {given.get(row, {}).get(key) for row in rows}
            if rows and len(values) == 1:
                value = values.pop()
                out[key] = None if value is None else f"{key}={value}"
        return out


def read_records(path: Path) -> Iterator[dict[str, Any]]:
    """The audit log's records, in order; a line that is no JSON object is skipped (`verify`
    reports it)."""
    try:
        f = path.open("rb")
    except FileNotFoundError:
        return
    with f:
        for raw in f:
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            if isinstance(record, dict):
                yield record


def plan_dirs_floor(runs: str) -> int:
    """The highest `<n>` of the `runs/P-<n>/` directories (§1.3), or 0."""
    try:
        names = os.listdir(runs)
    except FileNotFoundError:
        return 0
    return max((int(m[1]) for name in names if (m := _PLAN.fullmatch(name))), default=0)
