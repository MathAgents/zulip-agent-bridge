"""Each admin command's scripts, as exact argument lists (docs/ADMIN.md §2.3, §2.4, §3).

`build(command, fleet)` maps a parsed `Command` (`zab.admin.grammar`) to an `Action`: every
step's argument list on apply and, where the step has one, in the plan's dry run. `plan_hash`
hashes a plan (§2.4, step 3) through the verb's target material and normalizer.

- **Fail closed.** A verb without an entry in `VERBS` is refused, never guessed, as is a keyword
  or setting without a flag in `KEYWORD_FLAGS` or `SETTING_FLAGS`, or a field the verb's spec
  doesn't name. A test keeps `VERBS` and `BOT_VERBS` equal to the grammar's `SPECS`.
- **Only this workshop.** `Fleet` is the bot's own workshop. Every slug and spare is checked
  against it again, and every value in a list comes from it, from `Layout` or from a fixed flag,
  through `_value` (a safe alphabet, never a leading `-`). Nothing is copied from a message.
- **Never an implicit everyone.** The scripts read a missing `--only` as every participant
  (`admin_common.select_rows`), so each per-participant step names its targets: `--only` for
  each (`all` is every roster slug, listed), or `power.py --all`/`--spares`. An empty target
  list is refused.
- **Scope and region.** Every AWS script gets each scope tag (`--tag K=V`) and the workshop's
  one region; a selected row recorded in another region is refused (§2.6).
- **Retired rows** (#559). `all` never names a row that a `!retire` ended (`Fleet.retired`);
  naming it still works.
- **Excluded rows** (#627). `all` never names a row `!roster remove` excluded (`Row.excluded`),
  and a change verb that names one is refused, but for `!roster restore` and `!roster rename`:
  nothing is provisioned for it, and nothing is until it is restored.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import math
import os
import re
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from zab.admin import kept
from zab.admin.config import SCOPE_KEY, Workshop
from zab.admin.grammar import (
    CLAUDE_EFFORTS,
    MAX_DISK_GB,
    SPECS,
    VERSION_RE,
    Command,
    Roster,
    Selection,
    keep_until_end,
)
from zab.admin.kept import Lost, Setting

Argv = tuple[str, ...]
#: How a verb's plan is hashed beyond its lists and inputs (§2.4's target-material table).
READ, TARGETS, DRY_RUN, INPUTS, RECONCILER = "read", "targets", "dry-run", "inputs", "reconciler"
RETIRE = "retire"  # each target's VMs and the teardown's dry run (#559)
#: A dry run's exit code for "nothing to change" (`Verb.nothing`; the `NOTHING` of roster_sync.py,
#: roster_import.py and provision_repos.py): no plan is offered for a change that makes none
#: (#627), and the bot answers it as a success, with ☑ (#708).
NOTHING = 3
#: A value from config or roster never starts with `-`; every word of a list is in `_WORD`.
_VALUE = re.compile(r"[A-Za-z0-9_./:=@+~,][A-Za-z0-9_./:=@+~,-]{0,1023}", re.ASCII)
_WORD = re.compile(r"[A-Za-z0-9_./:=@+~,-]{1,1024}", re.ASCII)
_TIMESTAMP = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?", re.ASCII
)
_DURATION = re.compile(r"\b\d+(?:\.\d+)?(?:ms|s)\b", re.ASCII)
_GH = ("GH_TOKEN",)
BOT_KINDS = ("claude", "codex")  # zulip_provision.py's bots per row, out/<slug>/<kind>.zuliprc


class ActionError(ValueError):
    """The command can't be mapped exactly: nothing runs. One line of safe words."""


@dataclass(frozen=True, slots=True)
class Layout:
    """The admin server's fixed paths (§1.3, §2.3, #329); tests pass others."""

    release: str = "/opt/zab-admin/current"  # the signed tree, scripts under workshop/
    python: str = "/opt/zab-admin/current/.venv/bin/python"  # -E -s -B -u, not -I (§2.3)
    provisioner_zuliprc: str = "/etc/zab-admin/secrets/provisioner.zuliprc"
    wheels: str = "/var/lib/zab-admin/releases/wheels"  # placed by deploy.sh --wheel (§2.6)
    runs: str = "/var/lib/zab-admin/runs"  # runs/P-<n>/roster-upload.csv (§3.1)
    retired: str = "/var/lib/zab-admin/retired-slugs.txt"  # slugs never reused (§2.1)
    waker: str = "/var/lib/zab-admin/waker"  # the waker's config and opted-in keys (§1.3)
    fleet_key: str = "/var/lib/zab-admin/.ssh/id_ed25519.pub"  # its public half: key pairs
    config_request: str = "/var/lib/zab-admin-config/requests"  # to the config helper (§2.9)
    config_result: str = "/var/lib/zab-admin-config/result.json"  # the helper's outcome
    upgrade: str = "/var/lib/zab-admin-upgrade"  # the upgrade helpers' requests/, results/ (#569)
    files_request: str = "/var/lib/zab-files-request"  # the files host's request.json (#993)


LAYOUT = Layout()


@dataclass(frozen=True, slots=True)
class Ending:
    """A row's end of the workshop, as the audit log has it (`fleet.Ledger`; §3, action 7):
    its latest successful `!uninstall` and its latest successful `!final-sync`, each `P-n at
    <time>` or "", and whether that sync counts for `!teardown`: it came after an uninstall
    (`after`, the one it followed: no agent could work on after it), and no plan has named the
    row since."""

    uninstalled: str = ""
    synced: str = ""
    counts: bool = False
    after: str = ""  # the uninstall the counting sync followed

    def line(self, slug: str) -> str:
        """The row's state, for the teardown plan (decided on #367); its times in
        order, whatever uninstall came later."""
        if self.counts:
            return f"{slug}: synced {self.synced}, after its uninstall {self.after}"
        if self.synced and self.uninstalled:
            return f"{slug}: synced {self.synced} before its uninstall {self.uninstalled}: unsynced"
        if self.synced:
            return f"{slug}: synced {self.synced} while its agents ran, not uninstalled: unsynced"
        if self.uninstalled:
            return f"{slug}: uninstalled {self.uninstalled}, not synced since: unsynced"
        return f"{slug}: not uninstalled, not synced: unsynced"

    def flags(self) -> tuple[bool, bool, bool]:
        """What the plan hash covers of it (the review of #367): the states, never the times,
        whose minutes may read differently after a restart."""
        return (bool(self.uninstalled), bool(self.synced), self.counts)

    @staticmethod
    def said(flags: Sequence[bool] | None) -> str:
        """A row's `flags()` in `line`'s words, without its times: what a STALE teardown names
        as changed since its plan (`Runner._diff`, #376). None: the plan doesn't name the row."""
        if flags is None:
            return "not in the plan"
        uninstalled, synced, counts = flags
        if counts:
            return "synced after its uninstall"
        if synced and uninstalled:
            return "synced before its uninstall"
        if synced:
            return "synced while its agents ran, not uninstalled"
        return "uninstalled, not synced since" if uninstalled else "not uninstalled, not synced"


#: How long after an apply that changes termination protection `!teardown` is refused in its
#: workshop, at plan time and again at apply (#378). EC2 showed such a change 157 s late on Oct
#: 15, and enforced it late too: within this, a teardown's dry run may read the old protection,
#: and its `TerminateInstances` meet the old enforcement, so that a VM just protected is
#: terminated. A test pins it.
PROTECT_SETTLE = 300


@dataclass(frozen=True, slots=True)
class Protection:
    """The workshop's last apply that changes termination protection (`fleet.Ledger`): `!protect`,
    or `!launch … protect`. Its plan and verb, and its last record's `ts` (its `apply_start`,
    `apply_end` or `interrupted`) in seconds since the epoch: cut to the second, so the record
    was written up to 1 s after `at`."""

    plan: str
    verb: str
    at: float

    @property
    def until(self) -> float:
        """When `!teardown` may run again: `PROTECT_SETTLE` after the end of the record's second,
        so never early, whenever in that second it was written."""
        return self.at + 1 + PROTECT_SETTLE

    def wait(self, now: float | None) -> str:
        """Why `!teardown` waits, or "" from `until` on. `now` None (unknown) waits: fail closed.
        The time to retry is a whole minute, never early."""
        if now is not None and now >= self.until:
            return ""
        since, retry = _hhmm(self.at), _hhmm(math.ceil(self.until / 60) * 60)
        return (
            f"{self.plan} ({_what(self.verb)}) changed termination protection here at {since} "
            f"UTC, and EC2 can take minutes to show and enforce that: no !teardown or !retire "
            f"for {PROTECT_SETTLE // 60} minutes after it. Request it again from {retry} UTC"
        )


def protect_applying(plan: str, verb: str) -> str:
    """Why `!teardown` waits while `plan`, an apply that changes termination protection, is busy
    in its workshop (`Planning`): its end, and so the time to retry, isn't known yet."""
    return (
        f"{plan} ({_what(verb)}) is changing termination protection here now, and EC2 can take "
        f"minutes to show and enforce that: no !teardown or !retire for {PROTECT_SETTLE // 60} "
        f"minutes after it ends. Request it again {PROTECT_SETTLE // 60} minutes after its result"
    )


def _what(verb: str) -> str:
    return "!protect" if verb == "protect" else f"!{verb} … protect"


def _hhmm(ts: float) -> str:
    return time.strftime("%H:%M", time.gmtime(ts))


@dataclass(frozen=True, slots=True)
class Row:
    """A roster row as the scripts read it: its slug (`slug_of`), `ip` and `region` cells, and
    its `host` (`ws-<slug>` once launched), with which `launch.py` leaves a row alone;
    `excluded`, its `excluded` cell set by `!roster remove` (#627); `keep_until`, its kept VM's
    end as `!keep-until` wrote it (§11.5, #570); `instance`, its VM's ID, by which the scripts
    find it (#917; "" for one launched before, found at its `ip`); `login`, its GitHub login as
    written, for a row whose slug is that login's, having no `slug` cell: `launch.py` looks for a
    VM tagged with it too (`legacy_tags`; #1559)."""

    slug: str
    ip: str = ""
    region: str = ""
    host: str = ""
    excluded: bool = False
    keep_until: str = ""
    instance: str = ""
    login: str = ""

    @property
    def launched(self) -> bool:
        """Whether the roster records a VM for it: an `ip`, or an `instance` (#917)."""
        return bool(self.ip or self.instance)


@dataclass(frozen=True, slots=True)
class Fleet:
    """The bot's own workshop: its admin.toml entry, its participant rows in roster order, the
    available spares of its `spares.json`, the pattern of admin.toml's `release`, what the
    bot records for `!adopt-spare` (§3, action 7), and the server's other workshops, whose
    slugs `!roster import` may not take (§2.1; only their names and roster paths are used).
    For `!adopt-spare`, which must give the new VM what the rest of the fleet has: the release
    of the workshop's last `!rollout`; whether it is held (its last `!provision zulip` had
    `hold`); and its push_config settings, as the grammar's words of `!rollout`
    (`multi-party=off`, `steer=off`, `idle-stop=15`, `lean-shared`, …; `()` for none), kept
    current by the bot (a later `!idle-stop` included); `lean-shared` or `idle-stop=` left out
    is the rollout's default (#704). `restart-codex` is a one-time step.
    `waker`: the workshop's last `!waker` of the whole fleet was `on`, so the new VM is opted
    in too, before its idle stop (#440).
    For `!teardown`: `ending`, each row's `Ending`, and `protection`, the last apply that changed
    termination protection (`fleet.Ledger`); `read_at`, when the bot read the fleet.
    `retired`: each row a `!retire` ended → `P-n at <time>` (#559), which `all` leaves out.
    For `!rollout` (#1147, `kept`): `kept`, each row's record of the five settings a rollout
    writes; `lost`, the named values a rollout from before #1147 put back to the default; and
    `ws_kept`, the workshop's named values, which a row without a record takes (None: its record
    doesn't read back, and a rollout is refused); `asked`, the values its rollouts of `all` asked
    for (`fleet.Recorded.asked`, #1559), for the plan of one that leaves rows out. `releases`:
    each row's release as its last rollout or `!adopt-spare` gave it (`fleet.Recorded.releases`),
    at which a stopped `!retire` puts the row back in service (`runner._put_back`, #1221)."""

    workshop: Workshop
    rows: tuple[Row, ...]
    spares: tuple[str, ...]
    release_pattern: re.Pattern[str]
    release: str | None = None
    held: bool | None = None
    others: tuple[Workshop, ...] | None = None
    settings: tuple[str, ...] | None = None
    ending: Mapping[str, Ending] = field(default_factory=dict)
    protection: Protection | None = None
    read_at: float | None = None
    waker: bool = False
    retired: Mapping[str, str] = field(default_factory=dict)
    kept: Mapping[str, Mapping[str, Setting]] = field(default_factory=dict)
    lost: Mapping[str, Mapping[str, Lost]] = field(default_factory=dict)
    ws_kept: Mapping[str, str] | None = field(default_factory=dict)
    asked: Mapping[str, str] = field(default_factory=dict)
    releases: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        rows_ok = all(
            isinstance(r, Row) and isinstance(r.ip, str) and isinstance(r.region, str)
            for r in self.rows
        )
        if not (isinstance(self.workshop, Workshop) and rows_ok):
            raise ActionError("a fleet is a Workshop and its Rows")
        if not isinstance(self.release_pattern, re.Pattern):
            raise ActionError("the release pattern is a compiled pattern")
        try:
            Roster(self.slugs, self.spares)  # the grammar's slug and spare rules, no repeats
        except ValueError as exc:
            raise ActionError(str(exc)) from None
        if self.release is not None and not _version(self.release, self.release_pattern):
            raise ActionError("the recorded release is not a tag this server takes")
        if not (self.held is None or self.held is True or self.held is False):
            raise ActionError("held is unknown, true or false")
        if not (self.waker is True or self.waker is False):
            raise ActionError("waker is true or false")
        mine = (self.workshop.name, self.workshop.roster)
        if self.others is not None and not all(
            isinstance(ws, Workshop) and not {ws.name, ws.roster} & set(mine) for ws in self.others
        ):
            raise ActionError("the other workshops are other Workshops")
        if self.settings is not None:
            _replay(self.settings)
        if not (
            isinstance(self.ending, Mapping)
            and all(isinstance(k, str) and type(v) is Ending for k, v in self.ending.items())
        ):
            raise ActionError("each row's end is an Ending")
        if not (self.protection is None or type(self.protection) is Protection):
            raise ActionError("the last protection change is a Protection")
        if not (self.read_at is None or type(self.read_at) in (int, float)):
            raise ActionError("the fleet's read time is a number")
        if not (
            isinstance(self.retired, Mapping)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in self.retired.items())
        ):
            raise ActionError("each retired row is a slug and when")
        if not (
            isinstance(self.releases, Mapping)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in self.releases.items())
        ):
            raise ActionError("each row's release is a slug and a version")
        _check_kept(self)

    def present(self, slug: str) -> bool:
        """The row is in service: no `!retire` ended it (#559)."""
        return slug not in self.retired

    @property
    def excluded(self) -> frozenset[str]:
        """The rows `!roster remove` excluded (#627)."""
        return frozenset(row.slug for row in self.rows if row.excluded)

    def in_all(self, slug: str) -> bool:
        """`all` names the row: in service, and not excluded."""
        return self.present(slug) and slug not in self.excluded

    @property
    def slugs(self) -> tuple[str, ...]:
        return tuple(row.slug for row in self.rows)


def _check_kept(fleet: Fleet) -> None:
    """The fleet's records of the five settings (#1147), as `fleet.Ledger` writes them: each
    row's has every key, each a `kept.Setting` of a value the grammar takes."""
    rows = fleet.kept
    if not (isinstance(rows, Mapping) and isinstance(fleet.lost, Mapping)):
        raise ActionError("the settings' records are mappings")
    for record in rows.values():
        if not (isinstance(record, Mapping) and set(record) == set(kept.KEYS)):
            raise ActionError("a row's settings record has every setting")
        for key, setting in record.items():
            if type(setting) is not Setting or not kept.valid(key, setting.value):
                raise ActionError("a row's setting is a value the grammar takes")
    for lost in fleet.lost.values():
        if not (isinstance(lost, Mapping) and all(type(v) is Lost for v in lost.values())):
            raise ActionError("a row's settings put back are Lost")
    if any(
        not (isinstance(ws, Mapping) and all(kept.valid(k, v) for k, v in ws.items()))
        for ws in ({} if fleet.ws_kept is None else fleet.ws_kept, fleet.asked)
    ):
        raise ActionError("the workshop's settings are values the grammar takes")


@dataclass(frozen=True, slots=True)
class Step:
    """One script run: `argv` on apply; `dry_run` in the plan, None when the step has none or
    depends on an earlier step (§3); `env`, what the runner adds to the environment (§2.3).

    `!retire`'s steps (#559) also say: their `row`, and their `stage`, a column of the result
    (`STAGES`); a row's steps stop at its first failure, unless the step is `tolerated`; a `vm`
    step needs the row's VM: for a row without one (`Live.vms`) it is skipped if `gone` (the
    plan says `unsynced`), and fails the row otherwise. A step of no row that is tolerated never
    stops the plan. A `plan_only` step is a read: its dry run runs at plan time, and again at
    apply for the hash, and nothing else."""

    argv: Argv
    dry_run: Argv | None = None
    env: tuple[str, ...] = ()
    row: str = ""
    stage: str = ""
    tolerated: bool = False
    vm: bool = False
    plan_only: bool = False
    gone: bool = False


@dataclass(frozen=True, slots=True)
class Action:
    verb: str
    workshop: str
    bot: int  # the user ID of the workshop's bot: a plan is bound to it (§2.5)
    args: tuple[str, ...]  # `Command.tokens()`, the normalized arguments
    steps: tuple[Step, ...]
    hashed: str  # READ, TARGETS, DRY_RUN, INPUTS or RECONCILER
    targets: tuple[str, ...]  # the slugs, then the spares, acted on
    inputs: tuple[str, ...]  # the files whose SHA-256 the hash covers
    status: Argv | None = None  # the plan's read of the targets' state: shown, never hashed
    notes: tuple[str, ...] = ()  # lines the plan shows under its targets: never hashed
    #: For `!teardown`: each row with a VM, and its `Ending.flags()`; hashed, so that a plan
    #: naming one of them between plan and apply makes the teardown STALE (the review of #367).
    ends: tuple[tuple[str, bool, bool, bool], ...] = ()
    #: The apply's deadline in seconds when it isn't the verb's (`runner.TIMEOUTS`): `!retire`'s
    #: grows with its rows (#559).
    timeout: float | None = None
    #: A plan of every workshop (#995, `zab.admin.fleetwide`): each workshop's own action, which
    #: its apply runs in turn; its `steps` are theirs, one after the other.
    parts: tuple[Action, ...] = ()
    #: `!rollout`'s and `!adopt-spare`'s (#1147): its `apply_start`'s and `apply_end`'s
    #: `settings` (`kept.record`), each target row's named values of the five settings and the
    #: values the rest get; never hashed, since its steps' lists carry them.
    settings: Mapping[str, Any] | None = None
    #: Its notes on the five settings (#1147, `kept.notes`; a `!launch`'s, #1559), which its
    #: hash covers, unlike the other notes: a record changed between plan and apply in a way
    #: that changes them, or the commands, makes the plan STALE, so that it never applies what
    #: its note didn't say; one that changes neither leaves it as it is (Codex rounds 1 and 15
    #: on #1157).
    noted: tuple[str, ...] = ()
    #: `!launch`'s rows that it gives a new VM, by the roster (`new_vms`, #1559): its
    #: `apply_start` names them, less any `launch.py` finds a VM of, and the ledger drops their
    #: records of the five settings; never hashed, since the roster and the VMs found are.
    new_vms: tuple[str, ...] = ()
    #: A `!rollout` of `all`'s (#1559): the rows still in the workshop that `all` left out, one
    #: with no VM or an excluded one that has a VM, never a retired one or an excluded one
    #: without; None for any other plan. Its records name them, and the ledger then gives the
    #: workshop no value that the others merely share; never hashed, since the roster is.
    left_out: tuple[str, ...] | None = None

    @property
    def dry_runs(self) -> tuple[Argv, ...]:
        return tuple(step.dry_run for step in self.steps if step.dry_run)

    @property
    def applied(self) -> tuple[Step, ...]:
        """The steps an apply runs: all but the plan's reads (`Step.plan_only`)."""
        return tuple(step for step in self.steps if not step.plan_only)


@dataclass(frozen=True, slots=True)
class Live:
    """What the bot read at plan time, and again at apply; the verb's hash covers only its part
    (§2.4). `vms`: each target → its VMs' IDs (`provider.targets`); `dry_run`: the dry runs'
    output; `tmpdir`: the plan's TMPDIR. `tagged`, for `!retire`: each target → the VMs tagged
    with its name exactly (`provider.tagged`), which its protection and teardown act on (#559).
    `reused`, for `!launch` at apply: each of its `Action.new_vms` → the VMs `launch.py` finds
    rather than launch a new one (`provider.reused`, #1559), never hashed.
    No Zulip lookups (#589): `!roster import`'s and the roster verbs' scripts check Zulip at
    their dry run and again at apply, which refuses what changed since."""

    vms: Mapping[str, str] = field(default_factory=dict)
    dry_run: str = ""
    tmpdir: str = ""
    tagged: Mapping[str, str] = field(default_factory=dict)
    reused: Mapping[str, str] = field(default_factory=dict)


def normalize_dry_run(text: str, tmpdir: str) -> str:
    """§2.4's normalization: paths under the plan's TMPDIR (push_config.py's `zab-push-…`
    directories) become `<tmp>`; timestamps and durations go. `--parallel 1` fixes the order."""
    if not tmpdir.strip("/"):
        raise ActionError("a hashed dry run needs the plan's TMPDIR")
    text = re.sub(re.escape(tmpdir.rstrip("/")) + r"(?:/zab-push-[A-Za-z0-9_]+)?", "<tmp>", text)
    return _DURATION.sub("<duration>", _TIMESTAMP.sub("<time>", text))


def normalize_exact(text: str, tmpdir: str) -> str:
    """§2.4 for a dry run that prints no time, duration or temporary path, `!roster sync`'s: its
    text as it is, so that every slug, name and e-mail it lists is hashed (`bob-5s` is never
    `bob-6s`, as `normalize_dry_run`'s durations would make them; review of #641). A path it
    prints is the server's own, such as one of `out/` that can't be read (#1587)."""
    return text


#: An instance's state in teardown.py's `terminate <id> <name> (<state>, participant <p>)`.
_STATE = re.compile(r"\((?:pending|running|stopping|stopped), (participant )", re.ASCII)


def normalize_teardown(text: str, tmpdir: str) -> str:
    """§2.4 for `!teardown` (Codex round 1 on #367): its dry run's lines, what it would
    terminate, keep, skip and release, sorted, so that the order EC2 lists them in doesn't
    count; without each instance's state, which idle stop may change between plan and apply
    without changing what is torn down. A VM protected or unprotected since, or an address
    gained or lost, changes the hash: the plan becomes STALE."""
    lines = normalize_dry_run(text, tmpdir).splitlines()
    return "\n".join(sorted(_STATE.sub(r"(\1", line) for line in lines if line.strip()))


class _Job:
    """One command against one fleet, with the workshop's flags, each value checked."""

    def __init__(self, command: Command, fleet: Fleet, layout: Layout, upload: str | None):
        ws = fleet.workshop
        self.command, self.fleet, self.layout, self.upload = command, fleet, layout, upload
        self.plan: str | None = None  # the plan's name, `P-n`, where a verb needs it (#627)
        self.scheduled = False  # a month-end run's `!retire` (`build_run`, #570)
        self.slugs, self.spares = _targets(command, fleet)
        self.notes: list[str] = []
        self.ends: list[tuple[str, bool, bool, bool]] = []
        self.timeout: float | None = None
        self.settings: dict[str, Any] | None = None  # `Action.settings` (#1147)
        self.noted: list[str] = []  # `Action.noted` (#1147)
        self.new_vms: tuple[str, ...] = ()  # `Action.new_vms` (#1559)
        self.left_out: tuple[str, ...] | None = None  # `Action.left_out` (#1559)
        out = _value(ws.out_dir)
        self.roster = ("--roster", _value(ws.roster))
        self.out = ("--out-dir", out)
        self.kh = ("--known-hosts", f"{out}/known_hosts")
        self.spares_file = ("--spares-file", f"{out}/spares.json")
        self.prov = ("--zuliprc", _value(layout.provisioner_zuliprc))
        self.org = _value(ws.github_org)
        self.tags = _cat(*(("--tag", _value(f"{key}={value}")) for key, value in ws.tags))
        self.region = ("--region", _value(ws.aws.region))
        # where the admin scripts read the address of a VM named by its instance, and the scope
        # it must carry (#917, `admin_common.lookup`); `power.StartStop`'s too (#995)
        scope = _cat(*(("--scope-tag", _value(f"{k}={v}")) for k, v in ws.tags))
        self.lookup = (*self.region, *scope)
        self.reach = (*self.kh, *self.lookup)  # what a script that connects to VMs gets
        self.refserve = ("--refserve-url", _value(ws.refserve_url))
        # "Start here"'s gift step (#709): free text, so base64url, which is in the alphabet
        gifts = ws.gifts_step and base64.urlsafe_b64encode(ws.gifts_step.encode()).decode()
        self.gifts = ("--gifts-step-b64", _value(gifts)) if gifts else ()
        self.mention = ("--mention-after-s", _value(str(ws.mention_after_s)))  # #711

    def run(self, script: str, *parts: str | Argv) -> Argv:
        path = _value(f"{self.layout.release}/workshop/{script}")
        # -B: nothing is written into the release; -u: output as it comes (-E ignores PYTHON*)
        return _cat(_value(self.layout.python), "-E", "-s", "-B", "-u", path, *parts)

    def wheel(self, version: object) -> Argv:
        return ("--wheel", _value(wheel_of(self.layout.wheels, version, self.fleet)))

    def flags(self) -> Argv:
        """The command's keywords, then its settings, through their fixed flags."""
        spec, out = self.command.spec, list[str]()
        for word in spec.keywords:
            if word in self.command.keywords:
                out += _lookup(KEYWORD_FLAGS.get(self.command.verb, {}), word)
        for key in spec.settings:
            value = getattr(self.command, _field(key))
            if value is not None:
                out += _lookup(SETTING_FLAGS, key)(value)
        return tuple(out)


def _status(j: _Job, slugs: Argv) -> Argv:
    return j.run("admin/status.py", j.roster, j.kh, j.tags, "--json", _only(slugs))


def _zulip(j: _Job, slugs: Argv, hold: Argv) -> Argv:
    owner = ("--repo-owner", j.org, "--no-rebind", *j.refserve, *j.gifts)
    return j.run("admin/zulip_provision.py", j.roster, j.prov, j.out, owner, hold, _only(slugs))


def _repos(j: _Job, slugs: Argv, flags: Argv) -> Argv:
    org = ("--org", j.org, *j.reach, "--no-rebind")
    return j.run("admin/provision_repos.py", j.roster, j.prov, org, flags, _only(slugs))


def _push(j: _Job, release: Argv, *parts: str | Argv) -> Argv:
    """push_config.py. With a release it writes each VM's config.toml, so it gets the
    workshop's `mention_after_s` (#711) and its `github_org` as the file server's owner
    (#693): `!rollout`'s and `!adopt-spare`'s steps."""
    owner = ("--refserve-owner", j.org) if release else ()
    mention = j.mention if release else ()
    head = (j.roster, release, j.out, j.reach, j.refserve, owner, mention)
    return j.run("admin/push_config.py", *head, *parts)


def _dry(argv: Argv, *extra: str, env: tuple[str, ...] = ()) -> Step:
    return Step(argv, _cat(argv, *extra, "--dry-run"), env)


def _build_status(j: _Job) -> tuple[Step, ...]:
    return (Step(_status(j, j.slugs)),)


def _build_roster_import(j: _Job) -> tuple[Step, ...]:
    """The upload, then what keeps slugs unique on the server (§2.1): the retired slugs and the
    other workshops' rosters, each passed when it exists (a missing one takes no slug, and
    roster_import.py refuses a named file it can't read). They are inputs of the hash too. The
    bots' keys in out/, for what a row removed or renamed holds, as `!roster remove` reads them,
    and what a new row's slug may still name (#1561): read at the dry run and again at apply."""
    shape = re.escape(j.layout.runs.rstrip("/")) + r"/P-[1-9][0-9]{0,8}/roster-upload\.csv"
    if not isinstance(j.upload, str) or not re.fullmatch(shape, j.upload, re.ASCII):
        raise ActionError("the uploaded roster is runs/P-<n>/roster-upload.csv")
    if j.fleet.others is None:
        raise ActionError("the server's other workshops are not known: refused")
    retired = ("--retired", _value(j.layout.retired)) if os.path.isfile(j.layout.retired) else ()
    others = [ws for ws in j.fleet.others if os.path.isfile(ws.roster)]
    taken = [("--workshop-roster", _value(f"{ws.name}={ws.roster}")) for ws in others]
    upload = ("--input", _value(j.upload), *j.out, *j.prov, "--org", j.org)
    argv = j.run("admin/roster_import.py", j.roster, upload, j.tags, j.region, retired, *taken)
    return (_dry(argv, env=_GH),)


def _roster_sync(j: _Job, *mode: str) -> Argv:
    """roster_sync.py (#627), with what keeps slugs unique on the server, as `!roster import`
    (§2.1): the retired slugs and the other workshops' rosters; the bots' keys in out/, the
    provisioner's key and EC2, for what a row holds."""
    if j.fleet.others is None:
        raise ActionError("the server's other workshops are not known: refused")
    retired = ("--retired", _value(j.layout.retired)) if os.path.isfile(j.layout.retired) else ()
    others = [ws for ws in j.fleet.others if os.path.isfile(ws.roster)]
    taken = [("--workshop-roster", _value(f"{ws.name}={ws.roster}")) for ws in others]
    head = (*j.prov, *j.out, *j.region, *j.tags, *retired, *(w for t in taken for w in t))
    return j.run("admin/roster_sync.py", j.roster, head, mode)  # mode: fixed flags, values


def _build_roster_sync(j: _Job) -> tuple[Step, ...]:
    """The workshop's channel's subscribers (`Workshop.channel`): hashed on its dry run, which
    lists every change (§2.4). Each dry run writes that list to `runs/P-n/roster-sync.txt`
    (`--changes`), the apply's recheck last, and the apply writes the roster only if the list
    it computes is the same, so that a join or a departure after the recheck is never applied
    unapproved (Codex round 1 on #641)."""
    channel = j.fleet.workshop.channel
    if channel is None:
        raise ActionError(
            "this workshop has no participants' channel (`channel` in admin.toml): import its "
            "roster with `!roster import` and a CSV, or a deployer records its channel"
        )
    if not isinstance(j.plan, str) or not re.fullmatch(r"P-[1-9][0-9]{0,8}", j.plan, re.ASCII):
        raise ActionError("!roster sync needs its plan's name, for its approved changes")
    changes = ("--changes", _value(f"{j.layout.runs.rstrip('/')}/{j.plan}/roster-sync.txt"))
    return (_dry(_roster_sync(j, "--sync", str(channel), *changes)),)


def _build_roster_add(j: _Job) -> tuple[Step, ...]:
    """`!roster add other-slug` (#1534): the row a sync gave, before #1534, to the subscriber it
    now leaves out by that row of another workshop, which the script finds again at each dry
    run and at apply. Hashed on its dry run, the row it adds, as `!roster sync` is; its file of
    approved changes is `runs/P-n/roster-add.txt`."""
    channel = j.fleet.workshop.channel
    if channel is None:
        raise ActionError(
            "this workshop has no participants' channel (`channel` in admin.toml): !roster add "
            "gives a row to one of its subscribers"
        )
    if not isinstance(j.plan, str) or not re.fullmatch(r"P-[1-9][0-9]{0,8}", j.plan, re.ASCII):
        raise ActionError("!roster add needs its plan's name, for its approved row")
    changes = ("--changes", _value(f"{j.layout.runs.rstrip('/')}/{j.plan}/roster-add.txt"))
    other = _value(j.command.other_slug)
    return (_dry(_roster_sync(j, "--add", other, str(channel), *changes)),)


def _build_roster_edit(j: _Job) -> tuple[Step, ...]:
    """`!roster remove` or `restore` of the rows it names, in one step (#1428), or `rename` of
    one row (#627): the script refuses a row with anything provisioned (remove, rename) at its
    dry run and again at apply, and checks a new slug against every roster. The roster and the
    others' are the hash's inputs; the slugs, each the roster's own (`_targets`), are in the
    step's list.

    One row whose mark is already as asked is refused here, in #627's words. A list goes to the
    dry run whatever its rows' marks: the script checks every row, its mark with the rest, and
    names each it refuses on a line of its own, which the refusal shows whole, attached when it
    is long, so that one refusal names them all, whichever check refuses each (Codex round 1:
    a reason here is cut at `planning.NOTE_CHARS`, and would name only the marks)."""
    verb = j.command.verb.split()[1]
    if verb == "rename":
        slug = _value(j.command.slug)
        return (_dry(_roster_sync(j, "--rename", slug, _value(j.command.new_slug))),)
    sel = j.command.selection
    if sel is None or sel.all or sel.spares or j.spares:  # the grammar's rule, again
        raise ActionError(f"!roster {verb} names its rows, never `all` or the spares")
    slugs = tuple(_value(slug) for slug in j.slugs)
    if len(slugs) == 1 and (slugs[0] in j.fleet.excluded) == (verb == "remove"):
        slug = slugs[0]
        if verb == "remove":
            raise ActionError(f"{slug} is excluded already: !roster restore {slug} brings it back")
        raise ActionError(f"{slug} is not excluded: nothing to restore")
    return (_dry(_roster_sync(j, f"--{verb}", *slugs)),)


def _build_roster_retag(j: _Job) -> tuple[Step, ...]:
    """`!roster retag slug` (#1522; ADMIN §3.3): `adopt_spare.py --retag` finds the VM by the
    row's own cells, refuses one that isn't shown to be that row's alone, and corrects the
    `participant` and `Name` tags of it, its volumes and its Elastic IP. Hashed on its dry run,
    each tag old and new; its file of approved changes is `runs/P-n/roster-retag.txt`, as
    `!roster sync`'s. Built without a plan's name, as the bot never does, it has no such file,
    and the script refuses the list."""
    argv = ("--retag", j.roster, ("--slug", _value(j.command.slug)), j.region, j.tags)
    argv += (j.spares_file,)
    if j.plan is not None:
        if not re.fullmatch(r"P-[1-9][0-9]{0,8}", j.plan, re.ASCII):
            raise ActionError("!roster retag needs its plan's name, for its approved changes")
        file = f"{j.layout.runs.rstrip('/')}/{j.plan}/roster-retag.txt"
        argv += (("--changes", _value(file)),)
    return (_dry(j.run("aws/adopt_spare.py", *argv)),)


def _build_provision_zulip(j: _Job) -> tuple[Step, ...]:
    """zulip_provision.py; its dry run is the plan's. A row it refuses (`binding changed`, …) is
    skipped in both (#1489): the dry run writes the rows it refused to
    `runs/P-n/zulip-refused.json` (`--refused`), and the apply provisions none of them, so that
    it never does more than the plan showed. Built without a plan's name, as the bot never does,
    it has no such file, and one refused row fails the dry run."""
    flags = j.flags()
    if j.plan is not None:
        if not re.fullmatch(r"P-[1-9][0-9]{0,8}", j.plan, re.ASCII):
            raise ActionError("!provision zulip needs its plan's name, for its refused rows")
        file = f"{j.layout.runs.rstrip('/')}/{j.plan}/zulip-refused.json"
        flags += ("--refused", _value(file))
    return (_dry(_zulip(j, j.slugs, flags)),)


def _build_provision_repos(j: _Job) -> tuple[Step, ...]:
    return (_dry(_repos(j, j.slugs, j.flags()), "--parallel", "1", env=_GH),)


def new_vms(fleet: Fleet, slugs: Sequence[str]) -> tuple[str, ...]:
    """Those of `slugs` that `launch.py` gives a new VM (#1559), unless it finds one by its tag:
    the roster records none (`Row.launched`), and its `host` isn't the row's `ws-<slug>`, which a
    teardown keeps and with which `launch.py` leaves a row it finds no VM for alone."""
    return tuple(
        r.slug for r in fleet.rows
        if r.slug in slugs and not r.launched and r.host.lower() != f"ws-{r.slug}"
    )  # fmt: skip


def _build_launch(j: _Job) -> tuple[Step, ...]:
    """launch.py, then the spares' idle stop (#715), then the rows' host keys: the spares' step
    right after the launch, which it needs (it pins each spare from `spares.json` itself), so
    that no failure of `scan_hosts.py` leaves the new spares running without it (review of
    #729). A failed launch stops the plan before it: the note says to `!start spares` then. A
    row's new VM starts from the workshop's settings (#1559), which another note says."""
    aws = j.fleet.workshop.aws
    j.new_vms = new_vms(j.fleet, j.slugs)
    j.noted = kept.launch_note(j.new_vms, j.fleet.kept, j.fleet.ws_kept)
    j.notes += j.noted
    image = ("--ami", _value(aws.ami), "--security-group-id", _value(aws.security_group))
    kind = ("--key-name", _value(aws.key_name), "--instance-type", _value(aws.instance_types[0]))
    keys = _cat(*(("--admin-key", _value(key)) for key in aws.admin_keys))
    targets = _only(j.slugs + j.spares)
    argv = j.run("aws/launch.py", j.roster, image, kind, j.region, j.tags, keys, j.spares_file)
    scan = j.run("admin/scan_hosts.py", j.roster, j.reach, _only(j.slugs)) if j.slugs else None
    spares = _spare_idle_stop(j)
    if spares:
        j.notes.append(
            "If the launch fails, its spares may run without it: once the cause is fixed, send "
            "`!start spares`, which gives it to them."
        )
    return (
        _dry(_cat(argv, j.flags(), targets)),
        *spares,
        *([Step(scan)] if scan else []),
    )


def _spare_idle_stop(j: _Job, *, started: bool = False) -> tuple[Step, ...]:
    """The spares' own idle stop (#715): `spare_idle_stop.py` with admin.toml's
    `spare_idle_stop` minutes, on each spare the plan names, after its launch or start; the
    plan's note says so. None without spares. No dry run: it needs what the step before does.
    After a start (`started`), `--started`: EC2 may still read a spare it was just asked to
    start as stopped, which the script then waits for rather than skips (Codex round 1 on
    #729)."""
    if not j.spares:
        return ()
    minutes = j.fleet.workshop.spare_idle_stop
    j.notes.append(
        f"**The spares' idle stop:** after {minutes} idle minutes (admin.toml's "
        "`spare_idle_stop`), never before the first boot's volume warm-up has ended; installed "
        "on each spare named once it runs. A stopped one gets it at its next `!start`; "
        "`!adopt-spare` replaces it with the row's."
    )
    head = j.run("aws/spare_idle_stop.py", j.roster, j.spares_file, j.tags, j.region)
    flags = ("--started",) if started else ()
    return (Step(_cat(head, "--minutes", _minutes(minutes), flags, _only(j.spares))),)


def _build_protect(j: _Job) -> tuple[Step, ...]:
    # off: never for a VM a row outside the plan names, which no teardown ends (#1404)
    off = () if _flag(j.command.on) else ("--off", *j.roster)
    return (_dry(j.run("aws/protect.py", j.tags, j.region, off, _only(j.slugs))),)


#: `!trust-fix`'s apply deadline (#992): an hour, or this much a row, whichever is more. A VM
#: takes 12 minutes at worst short of a hang: apt's lock waited out twice (300 s each, after a
#: start, which then blocks the later steps), or apt, then conda's two installs, a few minutes
#: each; 14 where the repair of an Oct 19 image's apt source waits for dpkg's lock before them,
#: 2 minutes at most (#1779). A stopped one is started first and stopped after (#995): a minute
#: or two as a rule, and up to about 12 more at worst (`power.START_WAIT_S` for a VM stopping and
#: again for its start, then the use check's 2). trust_fix.py runs six at a time (`--parallel`),
#: so 2.5 minutes a row gives each VM 15 minutes: the fix's 12-minute worst case with a usual
#: start and stop, not every row's worst.
TRUST_FIX_FLOOR_S, TRUST_FIX_ROW_S = 3600, 150
#: The stopped VMs a trust fix has started at once (#995): its own six SSH workers.
TRUST_FIX_AT_ONCE = 6


def _build_trust_fix(j: _Job) -> tuple[Step, ...]:
    """trust_fix.py (#992; workshop/admin/README.md §10): its run without `--apply` is the plan's
    dry run. `--admin-bot`: that dry run shows a row not reached, a stopped VM most often, rather
    than failing the plan; the apply starts it for its fix and stops it again (#995,
    `--start-stopped`, as `!rollout`'s), and prints each VM's outcome as it ends. Its deadline
    grows with its rows (`TRUST_FIX_ROW_S`)."""
    power = (*_starts_stopped(j, TRUST_FIX_AT_ONCE), *j.lookup)
    argv = j.run("admin/trust_fix.py", j.roster, j.kh, "--admin-bot", power, _only(j.slugs))
    j.timeout = float(max(TRUST_FIX_FLOOR_S, len(j.slugs) * TRUST_FIX_ROW_S))
    j.notes.append(
        "**The trust fix** (workshop/admin/README.md §10) gives each VM the current image's "
        "trust stores; a VM takes a minute or a few, six at a time. A VM stopped now (`start, "
        "then stop` under `power`) is `not reached` in the dry run: the apply starts it for its "
        "fix, at most six at a time, and stops it again once it is done, unless it was used "
        "since its start (a turn or a message taken in since then, or a background job or a "
        "login still open), its use can't be read, or its fix may still be running there (cut "
        "short, or apt killed mid-install): then it is left running, for its idle stop where "
        "that is on (a VM never rolled out has none), and otherwise until `!stop`. The "
        "commands under the result's table for a VM stopped again begin with `!start`."
    )
    return (Step(_cat(argv, "--apply"), argv),)


#: A stopped VM started for its row and stopped again after it (#995): at most this many at once,
#: push_config.py's own SSH workers (`--parallel`'s default), each workshop's rollout in turn.
START_AT_ONCE = 8
#: `!rollout`'s apply deadline (#995): 30 minutes, or a minute a row, whichever is more. A row
#: takes about 2 minutes, 8 at a time; a stopped one adds its start and stop, a minute or two as a
#: rule, and up to about 12 at worst (`power.START_WAIT_S` for a VM stopping and again for its
#: start, then the use check's 2): the deadline covers the usual case, not every row's worst.
ROLLOUT_FLOOR_S, ROLLOUT_ROW_S = 1800, 60
STARTS_STOPPED = (
    "**Stopped VMs** (`power` in the status table): each is started for its row at the apply, "
    f"at most {START_AT_ONCE} at a time, then stopped again once its row is done, unless "
    "it was used since its start (a turn or a message since then, or a background job "
    "or a login still open) or its use can't be read: then it is left running, for its idle "
    "stop where that is on, and otherwise until `!stop`. A VM running stays running. Decided at "
    "the apply, VM by VM, from EC2's state then; the result's `power` column says what became "
    "of each."
)


#: `!rollout … if-idle` (#996): push_config.py's `--if-idle` at these minutes, and its note.
IF_IDLE_MINUTES = 10
IF_IDLE = (
    f"**Only idle VMs** (`if-idle`): a VM is rolled out only with no turn, no background job and "
    f"no SSH login now, no message taken in and no turn started or ended for {IF_IDLE_MINUTES} "
    "minutes, a load under 0.5, and no other rollout's or final sync's hold. Its turns, activity "
    "and jobs are checked again under its admission gate, which holds new turns back, before its "
    "bridge is stopped. Any other is skipped, unchanged, as is a VM before 0.2.27, which has no "
    "gate, one whose running bridge is older than its zab, or one whose Codex daemon the rollout "
    "would restart, where it can tell before installing (this release moves its Codex, an "
    "earlier rollout left the daemon behind it, a changed `raw-log`, or a change to the daemon's "
    "unit): `skipped: …` in the result, which still ends `✅`. No Codex daemon is restarted: "
    "from 0.2.27 the release's own service install keeps it where it would restart it, the VM "
    "updated but for its daemon (`note: codex daemon kept: …`), and a release before 0.2.27 is "
    "refused, with no plan. Send the rollout again later for the rows skipped, or without "
    "`if-idle`, which interrupts their turns and restarts a daemon kept."
)


def _starts_stopped(j: _Job, at_once: int) -> Argv:
    """push_config.py's and trust_fix.py's `--start-stopped` (#995): `power.StartStop`, with
    the workshop's region and every scope tag, which each step gets (`_Job.lookup`, #917)."""
    return ("--start-stopped", str(at_once))


#: push_config.py's and trust_fix.py's exits when their `--start-stopped` halted its starts: the
#: use of `power.UNREAD_LIMIT` VMs in a row that it started couldn't be read (#1031). The first
#: with every row done all the same: the apply's later steps still run, and the ledger takes it
#: as an exit 0 (`fleet.ApplyEnd.halted`); the second with a row not done, as an exit 1.
#: (`admin_common.HALTED_EXIT` and `HALTED_FAILED_EXIT`, which a test holds equal.)
STARTS_HALTED, STARTS_HALTED_FAILED = 3, 4
#: The scripts that exit so, as `runner.script` names them.
HALTING = ("admin/push_config.py", "admin/trust_fix.py")


def halt_starts(part: Action, where: str) -> Action:
    """A part of a plan of every workshop (#995, `zab.admin.fleetwide`) as its apply runs it once
    the part of workshop `where` has halted its starts (`STARTS_HALTED…`, #1031): each step that
    starts stopped VMs gets `--halted-in WHERE`, and starts none, so that a use check broken on
    every VM leaves up the VMs of one workshop, not of each. Its rows of a stopped VM are refused
    `not started: …`, and the others run as approved. Never hashed: it only starts fewer VMs."""
    steps = tuple(
        dataclasses.replace(step, argv=_cat(step.argv, "--halted-in", _value(where)))
        if "--start-stopped" in step.argv else step
        for step in part.steps
    )  # fmt: skip
    return dataclasses.replace(part, steps=steps)


def _build_rollout(j: _Job) -> tuple[Step, ...]:
    """push_config.py with the release and the command's words, then the targets' status. Each
    of `lean-shared` and `idle-stop=` left out is its default (#704), which the plan's notes say;
    the rows whose waker is on are read from its config (`waker_rows`) and named, so that one
    opted in or out between plan and apply makes the plan STALE. A stopped VM is started for
    its row and stopped again (#995, `STARTS_STOPPED`), so the deadline grows with the rows.
    First, the waker's copies of the keys of the rows whose waker is on (`_waker_refresh`). Its
    lines of `--auto-result` are the result's summary (#1938, `zab.admin.rolled`)."""
    c = j.command
    if {"if-idle", "restart-codex"} <= c.keywords:  # push_config.py refuses them too
        raise ActionError(
            "`if-idle` can't go with `restart-codex`: a Codex sub-agent can run in the daemon "
            "with no turn of zab's, and the restart would end it. Send one or the other."
        )
    if c.selection and c.selection.all:
        j.left_out = left_out(j.fleet, j.slugs)
    lean, idle = "lean-shared" not in c.keywords, c.idle_stop is None
    woken = waker_rows(f"{j.layout.waker}/config.toml", j.fleet.workshop.name)
    defaults = _defaults(j, lean=lean, idle=idle, woken=woken or {})
    power = _starts_stopped(j, START_AT_ONCE)
    flags = (j.flags(), _kept(j))
    push = _push(j, j.wheel(c.version), *flags, defaults, power, "--auto-result", _only(j.slugs))
    j.notes += [*_default_notes(j, lean=lean, idle=idle, woken=woken), STARTS_STOPPED]
    j.notes += [IF_IDLE] * ("if-idle" in c.keywords)
    j.timeout = float(max(ROLLOUT_FLOOR_S, len(j.slugs) * ROLLOUT_ROW_S))
    refresh = _waker_refresh(j, tuple(s for s in j.slugs if s in (woken or {})))
    if woken is None:
        j.notes.append(
            "**The waker's copies of the bots' keys** aren't refreshed: its config can't be read."
        )
    return (*refresh, _dry(push, "--parallel", "1"), Step(_status(j, j.slugs)))


def left_out(fleet: Fleet, slugs: Sequence[str]) -> tuple[str, ...]:
    """The rows still in the workshop that `all`, naming `slugs`, leaves out (`Action.left_out`,
    #1559): each in service that has a VM or isn't excluded."""
    return tuple(
        r.slug for r in fleet.rows
        if r.slug not in slugs and fleet.present(r.slug) and (r.launched or not r.excluded)
    )  # fmt: skip


def _kept(j: _Job) -> Argv:
    """The five settings the command leaves out (#1147, `kept.resolve`): the named values that
    every row has as push_config's own flags, then each row's other named values
    (`--row-setting`); a value that follows the default goes as no flag. Each row's named values
    go into the apply's records (`Action.settings`). A workshop's record that doesn't read back
    refuses a rollout whose row without a record of its own would take it. The plan of one of
    `all` that leaves rows out names the values its rows share that it won't make the workshop's
    (`kept.not_passed_on`, #1559), right after the settings line, where a cut keeps it."""
    given = kept.named(j.command.tokens())
    if given is None:
        raise ActionError("a setting the grammar doesn't take: refused")
    ws = j.fleet.ws_kept
    if ws is None:
        left = [f"{key}=" for key in kept.KEYS if key not in given]
        if left and any(row not in j.fleet.kept for row in j.slugs):
            raise ActionError(
                "the workshop's recorded rollout settings don't read back: name "
                f"{', '.join(left)} in the rollout"
            )
        ws = {}
    got = kept.resolve(given, j.slugs, j.fleet.kept, ws)
    # the rows whose `Lost` the note shows: a key the command names isn't (Codex round 2)
    shown = [row for row in j.slugs if set(j.fleet.lost.get(row, ())) - set(given)]
    j.settings = _record(got.rows, j.command.version, j.wheel(j.command.version)[1], shown)
    # first among the plan's notes (#1147)
    defaults = j.settings["defaults"]
    j.noted = kept.notes(given, got, j.fleet.kept, j.fleet.lost, defaults)
    if j.left_out:
        j.noted[1:1] = kept.not_passed_on(given, got, defaults, j.fleet.ws_kept, j.fleet.asked,
                                          _some(j.left_out), j.command.text(),
                                          j.wheel(j.command.version)[1])  # fmt: skip
    j.notes += j.noted
    base = tuple(f"{key}={value}" for key, value in got.base.items() if key not in given)
    own = (("--row-setting", _value(f"{row}:{key}={value}")) for row, key, value in got.own)
    return _cat(_replay(base), *own)


def _record(
    rows: Mapping[str, Mapping[str, str]],
    release: object,
    wheel: str,
    shown: Sequence[str] = (),
    *,
    steps_first: bool = False,
) -> dict[str, Any]:
    """`kept.record`, its refusal an `ActionError`: a value the release can't take (#1147)."""
    try:
        return kept.record(rows, release, wheel, shown, steps_first=steps_first)
    except ValueError as exc:
        raise ActionError(str(exc)) from None


#: What a `!rollout` that leaves out `lean-shared` or `idle-stop=` gives each VM instead (#704):
#: the shared Mathlib where it isn't shared yet, and idle stop at these minutes where the waker
#: is on and no timer is set, unless it was turned off on purpose (push_config.py's
#: `--lean-shared-default`, `--idle-stop-default` and `--has-waker`). `!adopt-spare` gives a new
#: VM the same, where the fleet's recorded settings leave them out.
IDLE_STOP_DEFAULT = 60
_WAKER_CONFIG = 1024 * 1024  # bytes of the waker's config read, as `wakes.MAX_CONFIG`
_INSTANCE = re.compile(r"i-(?:[0-9a-f]{8}|[0-9a-f]{17})", re.ASCII)  # as push_waker.py's


def waker_rows(path: str, workshop: str) -> dict[str, str] | None:
    """The rows of `workshop` whose waker is on (#704), each with the instance it names: both
    their bots, `codex-<slug>` and `claude-<slug>`, in its entry of the waker's config at `path`
    (`push_waker.py --config-dir`, which `!waker on` and `!waker off` write), with one instance
    ID between them; none without a config. None when it can't be read: then no row counts as
    opted in. The instance is the VM `!waker on` found at the row's address: push_config.py
    turns idle stop on only on that VM (`--has-waker SLUG=INSTANCE`; review of #705), since a
    VM replaced by hand since then is one the waker can't start."""
    try:
        with open(path, "rb") as f:
            raw = f.read(_WAKER_CONFIG + 1)
        if len(raw) > _WAKER_CONFIG:  # never a part of it, read as the whole
            return None
        data = tomllib.loads(raw.decode())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):  # nested past Python's limit, by hand
        return None
    entries = data.get("workshop")
    bots: dict[str, set[object]] = {}
    for entry in entries if isinstance(entries, list) else ():
        listed = entry.get("bots") if isinstance(entry, dict) else None
        if isinstance(listed, list) and entry.get("name") == workshop:
            for bot in (b for b in listed if isinstance(b, dict)):
                name, vm = bot.get("name"), bot.get("instance_id")
                if isinstance(name, str):  # an array or table would be unhashable
                    bots.setdefault(name, set()).add(vm if isinstance(vm, str) else None)
    out = {}
    for name, ids in bots.items():
        slug, vm = name.removeprefix("codex-"), next(iter(ids)) if len(ids) == 1 else None
        valid = isinstance(vm, str) and _INSTANCE.fullmatch(vm)
        if name.startswith("codex-") and valid and bots.get(f"claude-{slug}") == {vm}:
            out[slug] = str(vm)
    return out


def _defaults(j: _Job, *, lean: bool, idle: bool, woken: Mapping[str, str]) -> Argv:
    """push_config.py's flags for the defaults (#704): `lean`, the shared Mathlib; `idle`, idle
    stop at `IDLE_STOP_DEFAULT`, on the targets in `woken` alone, each named with the instance
    the waker names for it, or alone where that is "" (`--has-waker`)."""
    out: Argv = ("--lean-shared-default",) if lean else ()
    if idle:
        out += ("--idle-stop-default", str(IDLE_STOP_DEFAULT))
        named = (f"{s}={woken[s]}" if woken[s] else s for s in j.slugs if s in woken)
        out += _cat(*(("--has-waker", _value(word)) for word in named))
    return out


def _default_notes(
    j: _Job,
    *,
    lean: bool,
    idle: bool,
    woken: Mapping[str, str] | None,
    dry: bool = True,
    again: bool = True,
) -> list[str]:
    """The plan's lines on the defaults it applies (#704), so that the approver sees them
    without knowing them: the targets without the waker are named, with the commands, the
    waker first, then this rollout `again` or `!idle-stop` (`!adopt-spare`'s plan has no
    rollout to send again: review round 3 of #705); and, with a `dry` run, what that shows."""
    out = []
    if lean:
        out.append(
            "**Shared Mathlib (default):** set up as `lean-shared` does on each VM whose Mathlib "
            "isn't shared yet; a VM that has it is only probed, one with no Lean workspace noted."
        )
    if idle:
        m = IDLE_STOP_DEFAULT
        out.append(
            f"**Idle stop: {m} min (default)** where the waker is on for the VM and no timer is "
            "on, unless it was turned off on purpose (`!idle-stop 0`); a timer that is on keeps "
            "its minutes, and gets this release's idle-stop script (#655). Each row's result "
            "says what it found."
        )
        missing = [s for s in j.slugs if s not in (woken or {})]
        sel = j.command.selection
        every = sel is not None and sel.all and len(missing) == len(j.slugs)
        names = " ".join(missing) if len(missing) <= 5 else "<row>"
        why = "the waker's config can't be read" if woken is None else "the waker isn't on there"
        rerun = "this rollout again, or " if again else ""
        tail = ", which turns it on even where it was off on purpose" if again else ""
        if missing:  # never `!idle-stop 60 all`, which turns on what was off on purpose too
            out.append(
                f"Not on {_some(missing)}: {why}. The waker first: "
                f"`!waker on {'all' if every else names}`, then {rerun}"
                f"`!idle-stop {m} {names}`{tail}."
            )
    if dry and (lean or idle):
        out.append("The dry run shows every step the defaults may take, as on a new VM.")
    return out


def _build_idle_stop(j: _Job) -> tuple[Step, ...]:
    minutes = ("--idle-stop", _minutes(j.command.idle_stop))
    return (_dry(_push(j, (), minutes, _only(j.slugs)), "--parallel", "1"),)


def _build_power(j: _Job) -> tuple[Step, ...]:
    sel = j.command.selection
    assert sel is not None  # _targets refused a command without one
    if (sel.all or sel.spares) and (sel.slugs or sel.spare_names):
        raise ActionError("power.py takes `all` and `spares`, or names, not both: send two")
    which = ("--all",) * _flag(sel.all) + ("--spares",) * _flag(sel.spares)
    differs = sel.all and any(r.launched and not j.fleet.in_all(r.slug) for r in j.fleet.rows)
    if sel.spares or differs:
        # each named instead. power.py's `--all` is every row with an `ip` or an `instance`
        # (#917), a retired one's too (#559; Codex on #565, #1311): the rows `all` names that
        # have one. Its `--spares` is every spare it finds free, one the plan leaves out
        # included (`fleet.read_spares` hides one at any row's address): the spares the plan
        # names, which the approval covers (Codex round 4 on #1311)
        launched = [r.slug for r in j.fleet.rows if r.launched and r.slug in j.slugs]
        which = _only(tuple(launched) * _flag(sel.all) + j.spares)
    head = j.run("aws/power.py", j.roster, j.spares_file, j.tags, j.region)
    power = _dry(_cat(head, "--" + j.command.verb, which or _only(j.slugs + j.spares)))
    return (power, *(_spare_idle_stop(j, started=True) if j.command.verb == "start" else ()))


def _build_adopt_spare(j: _Job) -> tuple[Step, ...]:
    """The hand-over chain of ORGANIZERS §7.2 (§3, action 7). Later steps depend on the first: no
    dry runs. Both push_config steps replay the fleet's settings: push_config.py's defaults
    (multi-party and steering on, idle stop left as it is) would undo a kill switch on the new VM.
    With the waker on for the fleet (`Fleet.waker`), or for the row alone (#1407), the VM is opted
    in once its bots exist and before either push_config step can install the replayed idle stop:
    the waker before idle stop, so that it never stops without a way to wake (ADMIN §8.4; #440).
    The first push_config step counts the
    row's checkout, which provision_repos clones next, as pending while it is absent
    (`--adopt-spare`, #458); the last one, without the flag, checks the doctor in full. The
    settings the fleet's record leaves out, `lean-shared` and `idle-stop=`, are the rollout's
    defaults (#704): the shared Mathlib, and idle stop at `IDLE_STOP_DEFAULT` after the waker,
    where the fleet's is on. `mention_after_s` is admin.toml's, as for a rollout (`_push`). The
    five settings a rollout writes are the workshop's, kept as its rollouts of `all` keep them
    (#1147, `kept`), and become the row's own record (`Action.settings`): its VM is a new one."""
    fleet = j.fleet
    if fleet.held is None or fleet.release is None or fleet.settings is None:
        raise ActionError("no !provision zulip or !rollout recorded here yet: run them first")
    slug, spare = _value(j.command.slug), ("--spare", _value(j.command.spare))
    if why := adoption_check(fleet, j.layout.wheels, slug)[0]:  # as `!status` says (#1147)
        raise ActionError(why)
    # the workshop's words, which `_replay` checked (Fleet), at the fleet's release
    j.settings = _record(
        {slug: kept.named(fleet.settings) or {}},
        fleet.release,
        j.wheel(fleet.release)[1],
        steps_first=True,  # its steps before push_config: the spare retagged (Codex round 7)
    )
    j.noted = [kept.spare_note(j.settings["rows"][slug], j.settings["defaults"])]
    j.notes += j.noted
    adopt = j.run("aws/adopt_spare.py", j.roster, "--slug", slug, spare, j.region, j.spares_file)
    one, wheel, same = _only((slug,)), j.wheel(fleet.release), _replay(fleet.settings)
    keys = {word.partition("=")[0] for word in fleet.settings}
    lean, idle = "lean-shared" not in keys, "idle-stop" not in keys
    # opted in by the chain, before: with the whole fleet, or on its own, whose entry names the
    # VM this one replaces (#1407)
    opted = waker_rows(f"{j.layout.waker}/config.toml", fleet.workshop.name)
    on = fleet.waker or slug in (opted or {})
    woken = {slug: ""} if on else None if opted is None else {}  # None: the note says why
    same += _defaults(j, lean=lean, idle=idle, woken=woken or {})
    j.notes += _default_notes(j, lean=lean, idle=idle, woken=woken, dry=False, again=False)
    whose = "the fleet's" if fleet.waker else "the row's"
    refused = f"{whose} waker is on, and {NO_ALERTS}: !adopt-spare refused"
    waker = (Step(_cat(_waker_on(j, (slug,), refused), "--apply")),) if on else ()
    return (
        _dry(_cat(adopt, j.tags)),
        Step(j.run("admin/scan_hosts.py", j.roster, j.reach, one)),
        Step(_zulip(j, (slug,), ("--hold",) if fleet.held else ())),
        *waker,
        Step(_push(j, wheel, same, "--adopt-spare", slug, one)),
        Step(_repos(j, (slug,), ()), env=_GH),
        Step(_push(j, wheel, same, one)),
    )


def _build_grow_disk(j: _Job) -> tuple[Step, ...]:
    """One row's root volume (#553; §3, action 3): `grow_disk.py` finds the VM by its scope and
    `participant` tag, checks it against the roster's `ip`, and refuses what can't grow (a size
    that doesn't, a modification less than 6 hours old, a volume outside the scope); its dry
    run shows the volume, the cost a month and the disk's use. SSH as the other scripts'."""
    size = ("--size", _gigabytes(j.command.size))
    slug = ("--slug", _value(j.command.slug))
    return (_dry(j.run("aws/grow_disk.py", j.roster, j.kh, j.tags, j.region, slug, size)),)


def auto_grow(
    fleet: Fleet, slug: str, cap: int, instance: str, threshold: int, *, layout: Layout = LAYOUT
) -> Argv:
    """The automatic growth's argument list (#998, `autogrow`): `!grow-disk`'s apply for one row,
    built and checked as its plan's is, with `--auto-cap` in place of `--size`, the threshold its
    `df` read checks again before ModifyVolume, `--auto-threshold` (#1005), and the VM whose disk
    was read, `--expect-instance` (Codex round 3 on #1003)."""
    command = Command("grow-disk", slug=slug, size=cap)
    argv = build(command, fleet, layout=layout).steps[0].argv
    at = argv.index("--size")
    return (*argv[:at], "--auto-cap", *argv[at + 1 :], "--auto-threshold", str(int(threshold)),
            "--expect-instance", _value(instance))  # fmt: skip


#: How far ahead `!keep-until` may set a kept VM's end (ADMIN §11.5): a month, extended a few
#: times, stays well within it, and a typo of the year doesn't.
KEEP_UNTIL_DAYS = 366


def _build_keep_until(j: _Job) -> tuple[Step, ...]:
    """§11.5 (#570): each named row's `keep_until`, the end of its kept VM, written by
    keep_until.py (`--set S=VALUE`, one per row); `none` clears it. An end must be in the
    future, as the bot's clock read the fleet (`Fleet.read_at`), and at most `KEEP_UNTIL_DAYS`
    ahead: checked at plan time and again at apply (`Planning.rebuild`), so a plan approved
    after its end is STALE. A row a `!retire` ended has no VM left to keep: a date for it is
    refused, and `none` clears it, which reaches no VM (review of #817, N3)."""
    value = j.command.until
    end = keep_until_end(value) if isinstance(value, str) else None
    if value != "none" and end is None:
        raise ActionError("expected a date like 2026-11-30, or none")
    if end is not None:
        now = j.fleet.read_at
        if now is None:  # fail closed: the end can't be checked
            raise ActionError("the bot's clock is not known: refused")
        when = utc_words(end)
        if end <= now:
            raise ActionError(f"{when} has passed: give an end in the future")
        if end > now + KEEP_UNTIL_DAYS * 86400:
            raise ActionError(f"{when} is more than {KEEP_UNTIL_DAYS} days ahead: check the year")
    gone = [s for s in j.slugs if not j.fleet.present(s)]
    if gone and end is not None:
        raise ActionError(
            f"{_some(gone)} retired ({j.fleet.retired[gone[0]]}): its VM is gone, so there is "
            "nothing to keep"
        )
    pairs = _cat(*(("--set", _value(f"{slug}={value}")) for slug in j.slugs))
    if end is None:
        j.notes.append(f"**Not kept until any date:** {_some(j.slugs)}.")
    else:  # how each ends, from the month-end schedule in `state.db`: `Planning._kept` (#868)
        j.notes.append(f"**Kept until {when}:** {_some(j.slugs)}.")
    return (_dry(j.run("admin/keep_until.py", j.roster, pairs)),)


def utc_words(ts: float) -> str:
    """A time as the plans say it: `Monday, November 30, 2026, 15:00 UTC`."""
    t = time.gmtime(ts)
    return time.strftime(f"%A, %B {t.tm_mday}, %Y, %H:%M UTC", t)


#: The schedule's verb (§11.5, #570): `zab.admin.monthend` keeps what its apply stores.
MONTH_END = "month-end schedule"
#: How the schedule's rows end, as its plan says (§11.5, #570).
MONTH_END_HOW = (
    "**At each end,** a run of the bot ends the row with these steps, under the workshop's "
    "lock, and posts its result in this topic. A row it stops is ended by hand, with "
    "`!retire`."
)


def _build_month_end(j: _Job) -> tuple[Step, ...]:
    """§11.5 (#570): the workshop's schedule, every row in service with a `keep_until`
    (`_targets`), each to end at its date with `!retire`'s steps.

    Refused for a row whose end has passed by the bot's clock (`Fleet.read_at`), or is more than
    `KEEP_UNTIL_DAYS` ahead, as `!keep-until` refuses it (a `!roster import` checks only its
    form); and for one without an `ip`, which `!retire` takes only `unsynced`. The plan reads
    the teardown's dry run of every row, which the hash covers with each row's VMs (`RETIRE`),
    as `!retire`'s does, and `runner.vms_found` refuses a row as it does there: no VM found,
    more than one, or VMs found by its address (or a `participant` tag in any case) other than
    those tagged with its slug exactly. A single VM tagged with its slug but away from its
    roster address is flagged in the plan, not refused (review of #824, N4). A recent
    `!protect` doesn't hold the plan back, since it tears nothing down now."""
    now = j.fleet.read_at
    if now is None:  # fail closed: the ends can't be checked
        raise ActionError("the bot's clock is not known: refused")
    rows = {row.slug: row for row in j.fleet.rows}
    ends = {slug: keep_until_end(rows[slug].keep_until) for slug in j.slugs}
    bad = [slug for slug, end in ends.items() if end is None]
    if bad:
        raise ActionError(
            f"{_some(bad)}: its keep_until is not a date like 2026-11-30: set it with !keep-until"
        )
    past = [slug for slug, end in ends.items() if end is not None and end <= now]
    if past:
        raise ActionError(
            f"{_some(past)}: its keep_until has passed: `!retire {past[0]}` ends it, or "
            "`!keep-until` gives it a later date"
        )
    # as `!keep-until`'s: an import checks only the form (review of #817, N1)
    far = [slug for slug, end in ends.items() if end and end > now + KEEP_UNTIL_DAYS * 86400]
    if far:
        raise ActionError(
            f"{_some(far)}: its keep_until is more than {KEEP_UNTIL_DAYS} days ahead: check "
            "the year, and set it again with !keep-until"
        )
    never = [slug for slug in j.slugs if not rows[slug].launched]  # an ip or instance (#917)
    if never:
        raise ActionError(
            f"{_some(never)}: no ip in the roster, so no VM to sync: `!retire {never[0]} "
            f"unsynced` ends it, or `!keep-until none {never[0]}` leaves it out"
        )
    out = j.out[1]
    j.notes.append(
        f"**The month end** of {len(j.slugs)} rows, each at its own end, with `!retire`'s steps: "
        "started, idle stop and the waker off, uninstalled, synced, protection off, then, 5 "
        "minutes later, torn down, and its bots deactivated. A row stops at its first failure: "
        "a row whose sync fails is not torn down."
    )
    for slug in j.slugs:
        kinds = [k for k in BOT_KINDS if os.path.isfile(f"{out}/{slug}/{k}.zuliprc")]
        bots = " and ".join(f"{k.capitalize()} · {slug}" for k in kinds) or "no bots"
        j.notes.append(f"- {slug}: ends {utc_words(ends[slug] or 0)}; {bots}")
    j.notes += [
        "**What approving it approves:** these rows, their ends and those steps. Each run builds "
        "its argument lists with the release then running, and checks its rows again first: a "
        "row whose `keep_until`, VM or bots changed since, or that was retired or excluded, "
        "drops out, and only a new `!month-end schedule` ends it. This replaces the workshop's "
        "schedule, if it has one; `!month-end cancel` takes rows out of it at once.",
        MONTH_END_HOW,
    ]
    head = j.run("aws/teardown.py", j.roster, j.tags, j.region, j.spares_file)
    read = _cat(head, "--dry-run", _only(j.slugs))
    return (Step(read, read, plan_only=True),)


#: Why `!waker on` is refused without the workshop's alerts channel (§3, action 5).
NO_ALERTS = "this workshop has no alerts_channel in admin.toml"


def wheel_of(wheels: str, version: object, fleet: Fleet) -> str:
    """The wheel of `version` in `wheels` (`Layout.wheels`); ActionError for a tag this server
    doesn't take (`Fleet.release_pattern`) or one without a wheel here."""
    if not isinstance(version, str) or not _version(version, fleet.release_pattern):
        raise ActionError("expected a release tag this server takes")
    path = f"{wheels}/zulip_agent_bridge-{version[1:]}-py3-none-any.whl"
    if not os.path.isfile(path):
        raise ActionError(f"no wheel for {version} on this server: deploy.sh --wheel first")
    return path


def adoption_check(fleet: Fleet, wheels: str, row: str = "a spare") -> tuple[str, dict[str, str]]:
    """Why `!adopt-spare` refuses every spare of a fleet whose records it has (`Fleet.held`,
    `release` and `settings`), in its words: no wheel of the fleet's release here, or a
    damaged one, its bytes not those deploy.sh placed among them (#1364), or one whose
    `zab/config.py` can't be read at all or doesn't parse (`kept.lacking`), or whose
    `zab/pins.py` push_config can't read (`kept.pins_refusal`, #1218), as push_config refuses
    it, but only once the spare is retagged (#1166); a setting of the workshop's that release
    doesn't act on (`kept.record`, for `row`), or the fleet's waker on without an alerts
    channel; "" where none holds, with the
    values it writes for the five (`kept.record`'s defaults). `_build_adopt_spare` raises
    the refusal, and `!status` says it, or the values (#1147: Codex rounds 5 and 7 on
    #1160)."""
    try:
        wheel = wheel_of(wheels, fleet.release, fleet)
        if kept.lacking(wheel) is None:  # push_config refuses it, past the retag (#1166)
            return kept.unreadable(wheel), {}
        if pins := kept.pins_refusal(wheel):  # push_config's next refusal, past the retag too
            return pins, {}
        named = kept.named(fleet.settings or ()) or {}
        record = kept.record({row: named}, fleet.release, wheel, steps_first=True)
    except (ActionError, ValueError) as exc:
        return str(exc), {}
    if fleet.waker and fleet.workshop.alerts_channel is None:
        return f"the fleet's waker is on, and {NO_ALERTS}: !adopt-spare refused", {}
    return "", record["defaults"]


def _waker_head(j: _Job) -> Argv:
    ws = j.fleet.workshop
    return ("--config-dir", _value(j.layout.waker), "--workshop", _value(ws.name), *j.roster)


def _waker_on(j: _Job, slugs: Argv, refused: str = f"{NO_ALERTS}: !waker on refused") -> Argv:
    """push_waker.py --config-dir's opt-in of `slugs`, without `--apply`: each VM looked up in
    the workshop's scope and region, its bots' keys from `out/`, alerts to the workshop's
    `alerts_channel`; without one, refused with `refused`."""
    ws = j.fleet.workshop
    if ws.alerts_channel is None:
        raise ActionError(refused)
    alerts = ("--organizers-channel", _value(str(ws.alerts_channel)))
    keys = ("--keys", _value(ws.out_dir), *j.region, *j.tags)
    return j.run("admin/push_waker.py", _waker_head(j), keys, alerts, _only(slugs))


def _waker_refresh(j: _Job, slugs: Argv) -> tuple[Step, ...]:
    """`!rollout`'s first step (#1489), for its rows whose waker is on; none without any:
    push_waker.py --refresh copies their keys from `out/` again, so that the rollout that gives
    a VM its bots' new keys gives them to the waker too, which restarts once for it.
    Before push_config.py, so that a VM that fails there leaves no other row's copies dead: a
    key in `out/` is the live one, whatever its VM still holds. It opts nobody in."""
    if not slugs:
        return ()
    keys = ("--keys", _value(j.fleet.workshop.out_dir), *j.region, *j.tags)
    argv = j.run("admin/push_waker.py", _waker_head(j), "--refresh", keys, _only(slugs))
    return (Step(_cat(argv, "--apply"), argv),)


def _build_waker(j: _Job) -> tuple[Step, ...]:
    """push_waker.py --config-dir (§3, action 5): its run without `--apply` is the dry run. On:
    `_waker_on`. Off: `--remove`, which makes no AWS call."""
    if not _flag(j.command.on):
        argv = j.run("admin/push_waker.py", _waker_head(j), "--remove", _only(j.slugs))
    else:
        argv = _waker_on(j, j.slugs)
    return (Step(_cat(argv, "--apply"), argv),)


def _build_final_sync(j: _Job) -> tuple[Step, ...]:
    """workshop/admin/README.md §7.1: each row's work to its repository; the JSON report goes to
    out/. `--strict`: a row with a VM that the script would skip fails the run, so that its exit 0,
    which marks the rows synced (`fleet.Ledger`), means each was synced (review of #367). With
    the GitHub token, which looks up each row's repository first: one the participant deleted
    or transferred is reported, and not synced (#714)."""
    argv = j.run("admin/final_sync.py", j.roster, j.reach, j.out, "--strict", _only(j.slugs))
    return (_dry(argv, env=_GH),)


def _build_uninstall(j: _Job) -> tuple[Step, ...]:
    return (_dry(_push(j, (), "--uninstall", _only(j.slugs)), "--parallel", "1"),)


def _build_teardown(j: _Job) -> tuple[Step, ...]:
    """§3, action 7. Every participant row named needs a sync that counts (`Ending.counts`: a
    successful `!final-sync` after its `!uninstall`, as decided on #367),
    unless the command says `unsynced` (and the phrase then says it too,
    `approvals.requirement`); the plan lists each row's state (`Action.notes`). A row without an
    `ip` too: teardown.py finds a VM by its participant tag, and a launch cut short may have
    left one that the roster doesn't record (Codex round 2 on #367); such a row can't be
    uninstalled or synced, so it needs `unsynced`. Spares hold no participant's work.
    teardown.py itself keeps a protected VM (`keep`) and releases each terminated VM's Elastic
    IP. The dry run never has `--yes`. Refused, after the rows' check, which lasts, within
    `PROTECT_SETTLE` of the workshop's last apply that changed termination protection
    (`Protection.wait`, #378); `Planning.rebuild` builds again at apply, so an approval within
    it makes the plan STALE."""
    launched = list(j.slugs)  # every participant row named (spares apart)
    recorded = {row.slug for row in j.fleet.rows if row.launched}
    ends = {s: j.fleet.ending.get(s, Ending()) for s in launched}
    missing = [s for s in launched if not ends[s].counts]
    if missing and "unsynced" not in j.command.keywords:
        more = f" and {len(missing) - 5} more" if len(missing) > 5 else ""
        raise ActionError(
            f"no !final-sync after its !uninstall on record for {', '.join(missing[:5])}{more}: "
            "run !uninstall, then !final-sync, or add `unsynced` to tear down their work"
        )
    if j.fleet.protection is not None and (why := j.fleet.protection.wait(j.fleet.read_at)):
        raise ActionError(why)
    j.ends = [(s, *ends[s].flags()) for s in launched]  # and hashed (`plan_hash`)
    if launched:  # each row's state, shown in the plan (decided on #367)
        j.notes += [f"**Participant rows** ({len(launched)}), {len(missing)} unsynced:"]
        j.notes += [
            f"- {ends[s].line(s)}"
            if s in recorded or ends[s] != Ending()
            else f"- {s}: no VM in the roster (one with its tag goes too), not synced: unsynced"
            for s in launched
        ]
    # --roster: the rows whose addresses it releases lose their `ip` (#604); --spares-file:
    # the spares.json entries at them go (#607)
    head = j.run("aws/teardown.py", j.roster, j.tags, j.region, j.spares_file)
    head = _cat(head, _only(j.slugs + j.spares))
    return (Step(_cat(head, "--yes"), _cat(head, "--dry-run")),)


#: A `!retire` row's cells for protect.py's `NAMED` (`--off` refused, nothing lifted, for a VM
#: another row names) and teardown.py's `NOTHING_ENDED` (refused before any termination); the
#: runner maps those exits to them (`runner.EXITS`), and the stopped row's line and the restart
#: report read them (#1404).
NAMED_CELL, KEPT_CELL = "another row names its VM", "nothing terminated"
#: The cell of a `!retire` row's step that needs the row's VM, for a row with none at apply
#: under `unsynced` (`Step.gone`): nothing ran (#1463, item 5). The runner writes it, and its
#: lines and the restart report read it (#1484, item 11).
NO_VM = "skipped: no VM"
#: The cell of a `!retire`'s step that ran but whose `retire_step` record couldn't be written,
#: or may not have been (an error after it landed): not on record, so not done as the ledger
#: has it (#837), though the step ran (`runner.stopped_row`, `runner._put_back`).
UNRECORDED = "failed: may not be on the audit log"


def protection_note(cells: Mapping[str, str], cut: str = "") -> str:
    """The one sentence on a `!retire` row's protection off (#1484), which the result
    (`runner.Runner._after`) and the restart report (`Planning._left`) append to the row's line,
    whichever wrote the rest of it, or "". It states the fact and offers no command: what an
    organizer does then, and why the bot's own `!protect on <row>` isn't always right (a month-end
    guard's stop, a VM changed or a row moved since), is ORGANIZERS §5.3's, said once. `cut`: the
    stage a restart may have cut while it ran, which has no record (`Planning._left`); "" for the
    result, whose `not run` is a step never begun. Each cell of the rule is a case of
    `PROTECTION_TABLE` in `tests/admin/test_admin_retire.py`.

    The rule. None for a row with no VM at apply (a cell says `no VM`); none where the protection
    off lifted nothing: not reached, never started (`failed: not run`), refused for a VM another
    row names (`NAMED_CELL`), or skipped; and none once the teardown is on record as `ok`. That
    record holds an exit 0, which means that every VM the teardown selected by the row's tag
    ended, which leaves out the lifted VM if the tag moved off it before (#1484). A teardown
    selects by the row's tag when it runs, so an exit 0 whose record wasn't written
    (`UNRECORDED`) doesn't establish that the VM it ended is the one lifted (Codex on 8dbca59f).
    Otherwise "ran" when the step exited 0 (`ok`, this run's or an earlier run's that a month-end
    run resumed restores, or `UNRECORDED`), and "may have run" when it failed after it may have
    lifted the protection (protect.py lifts it, then sets the shutdown behaviour, which may fail:
    exit 1; a timeout), or when a restart may have cut it."""
    protect, teardown = cells.get("protect", "not run"), cells.get("teardown", "not run")
    if any("no VM" in cell for cell in cells.values()) or teardown == "ok":
        return ""
    if protect in ("ok", UNRECORDED):
        return (
            "Its protection off ran: its VM, if it is still there, may no longer be protected "
            "(ORGANIZERS §5.3)."
        )
    if cut == "protect" or (
        protect.startswith("failed")
        and not protect.startswith((f"failed: {NAMED_CELL}", "failed: not run"))
    ):
        return (
            "Its protection off may have run: its VM, if it is still there, may no longer be "
            "protected (ORGANIZERS §5.3)."
        )
    return ""


#: `!retire`'s stages for each row, in order (#559): the separate verbs' steps, run for that
#: row alone; each is a column of the result. `export` only with the keyword.
STAGES = ("start", "idle-stop", "waker", "uninstall", "final-sync", "export", "protect",
          "teardown", "bots")  # fmt: skip
#: `!retire`'s apply deadline: per row, at least `RETIRE_FLOOR_S` (one row's worst case: the
#: start's wait, a 30-minute sync, the protection's read-back and the teardown's retries), and
#: per row with `export` (collect_exports.py's own limits: 20 minutes to export, 20 to fetch, 15
#: to check, on one VM); and the rows `export` takes at most in one plan, so that the deadline
#: stays within a few hours (ORGANIZERS §5.3).
RETIRE_ROW_S, RETIRE_FLOOR_S, EXPORT_ROW_S, EXPORT_ROWS = 1200.0, 3600.0, 3300.0, 3


def _retire_vm(row: Row | None) -> str:
    """`!retire`'s plan line for the row's VM: its instance, by which the plan finds it, with
    the address it was last read at, which another VM may have now (#917; the review of #1311,
    N2); `VM at <ip>` for a row launched before, named by its Elastic IP."""
    if row is not None and row.instance:
        return f"VM {row.instance}" + (f" (last at {row.ip})" if row.ip else "")
    return f"VM at {row.ip}" if row is not None and row.ip else "no ip in the roster"


def _build_retire(j: _Job) -> tuple[Step, ...]:
    """#559: one plan that ends the named rows. Each row in turn, alone (`--only`), runs the
    separate verbs' steps (`STAGES`): its VM started and waited for, idle stop off, the waker
    off, `!uninstall`, `!final-sync`, `!export` with `export`, its termination protection off
    (`protect.py --off` reads it back until EC2 shows it, and refuses first, with `--roster`, a
    VM a row outside the run names, which the teardown would refuse: #1404), `!teardown` with
    `--strict` (a VM EC2 still reads as protected fails the row), and `!deactivate-bots`. A
    row stops at its
    first failure, the others go on. `unsynced` tolerates a failure of the steps that save the
    row's work (start to export), and lets a row with no VM (gone, or never launched) be
    retired: its bots deactivated, anything with its tag torn down. Before the rows, one
    `power.py --start` (no wait) of every row with an `ip`, so that their VMs boot together.
    The plan reads the teardown's dry run of every row, which the hash covers with each row's
    VMs (`RETIRE`). Named rows only, never `all` (the grammar's too); a row with no `ip` needs
    `unsynced`, as for `!teardown`; `export` takes at most `EXPORT_ROWS` rows. Refused as
    `!teardown` is within `PROTECT_SETTLE` of a protection change (#378)."""
    sel, words = j.command.selection, j.command.keywords
    unsynced, export = "unsynced" in words, "export" in words
    if sel is None or sel.all or sel.spares or j.spares:
        raise ActionError("!retire names the rows that end, never `all` or the spares")
    # each row's VM, as the plan names it: its address, or its instance alone (#917)
    ips = {row.slug: row.ip or row.instance for row in j.fleet.rows}
    never = [s for s in j.slugs if not ips.get(s)]
    if never and not unsynced and not j.scheduled:  # a run's resumed row: its teardown cleared it
        raise ActionError(
            f"{_some(never)} never launched, or torn down already (no ip in the roster): nothing "
            "to uninstall or sync; add `unsynced` to retire it (its bots, and any VM with its "
            "tag, go)"
        )
    if export and len(j.slugs) > EXPORT_ROWS:
        raise ActionError(
            f"`export` takes at most {EXPORT_ROWS} rows in one !retire (one VM's export may take "
            "55 minutes): retire the rows to export in plans of their own"
        )
    # a month-end run waits that out instead (§11.5: its refusal is a wait)
    if (
        not j.scheduled
        and j.fleet.protection is not None
        and (why := j.fleet.protection.wait(j.fleet.read_at))
    ):
        raise ActionError(why)
    out = j.out[1]
    # --roster and --spares-file: as `!teardown`'s (#604, #607)
    head = j.run("aws/teardown.py", j.roster, j.tags, j.region, j.spares_file)
    read = _cat(head, "--dry-run", _only(j.slugs))
    steps = [Step(read, read, plan_only=True)]
    power = j.run("aws/power.py", j.roster, j.spares_file, j.tags, j.region, "--start")
    launched = tuple(s for s in j.slugs if ips.get(s))
    steps += [Step(_cat(power, _only(launched)), tolerated=True)] if launched else []
    bots = j.run("admin/zulip_provision.py", j.roster, j.prov, j.out, "--deactivate")
    exports = ("--out-dir", _value(f"{out}/exports"))
    for slug in j.slugs:
        one = _only((slug,))
        work = [
            ("start", _cat(power, "--wait", one)),
            ("idle-stop", _push(j, (), ("--idle-stop", "0"), one)),
            ("uninstall", _push(j, (), "--uninstall", one)),
            ("final-sync", j.run("admin/final_sync.py", j.roster, j.reach, j.out, "--strict", one)),
            *([("export", j.run("admin/collect_exports.py", j.roster, j.reach, exports, one))]
              * export),
        ]  # fmt: skip
        waker = _cat(j.run("admin/push_waker.py", _waker_head(j), "--remove", one), "--apply")
        # the sync looks up the row's repository with the token first (#714)
        mine = [Step(argv, row=slug, stage=stage, tolerated=unsynced, vm=True, gone=unsynced,
                     env=_GH if stage == "final-sync" else ()) for stage, argv in work]  # fmt: skip
        mine.insert(2, Step(waker, row=slug, stage="waker"))
        steps += [
            *mine,
            # a failed protection stops a row with a VM, `unsynced` or not (review of #564);
            # `--roster`: never lifted for a VM another row names, which its teardown would
            # then refuse, leaving it unprotected (#1404)
            Step(j.run("aws/protect.py", j.tags, j.region, "--off", j.roster, one), row=slug,
                 stage="protect", vm=True, gone=unsynced),
            Step(_cat(head, "--yes", "--strict", one), row=slug, stage="teardown"),
            Step(_cat(bots, one), row=slug, stage="bots"),
        ]  # fmt: skip
    j.timeout = max(RETIRE_FLOOR_S, len(j.slugs) * RETIRE_ROW_S) + export * len(j.slugs) * (
        EXPORT_ROW_S
    )
    j.timeout += PROTECT_SETTLE * j.scheduled  # a run's wait before its last teardown
    j.notes += _retire_notes(j, ips, unsynced=unsynced, export=export)
    return tuple(steps)


def _retire_notes(j: _Job, ips: Mapping[str, str], *, unsynced: bool, export: bool) -> list[str]:
    """What the plan shows of each row (#559): its address, its bots, and what becomes of its
    work; then the reminder, before the participants' agents stop answering."""
    out, n = j.out[1], len(j.slugs)
    then = ", exported" * export
    lines = [
        f"**Rows that end** ({n}), one after the other: started, idle stop and the waker off, "
        f"uninstalled, synced{then}, protection off, torn down, bots deactivated. A row stops "
        "at its first failure" + (
            "; with `unsynced`, a failed start, uninstall, sync or export doesn't stop it, and "
            "a row with no VM is retired all the same" if unsynced
            else ", and a row whose sync fails is not torn down"
        ) + ". A VM the dry run lists `keep` is protected (kept): its protection is turned off "
        "first.",
    ]  # fmt: skip
    rows = {row.slug: row for row in j.fleet.rows}
    for slug in j.slugs:
        kinds = [k for k in BOT_KINDS if os.path.isfile(f"{out}/{slug}/{k}.zuliprc")]
        bots = " and ".join(f"{k.capitalize()} · {slug}" for k in kinds) or "no bots"
        where = _retire_vm(rows.get(slug))
        fate = (
            "no VM to sync: torn down unsynced (a VM with its tag goes too)" if not ips.get(slug)
            else f"synced{then}, then torn down" + " (unsynced if its sync fails)" * unsynced
        )  # fmt: skip
        when = j.fleet.retired.get(slug)
        retired = f"; retired already, {when}" if when else ""
        lines.append(f"- {slug}: {where}; {bots}; {fate}{retired}")
    if unsynced:  # it covers every row named (review of #564)
        lines.append(
            "**`unsynced`** covers every row of this plan: a row whose sync fails is torn down "
            "with its work. Retire the rows that need it in a plan of their own."
        )
    lines.append(
        "**Before you approve:** have these participants sign their VM out of Codex and Claude "
        "(their agents can run `codex logout` and `claude auth logout`): after the uninstall, "
        "no agent answers."
    )
    return lines


#: The verbs that reach a row's VM, by its roster address or its tag: refused for a row a
#: `!retire` ended, which only `!launch`, `!adopt-spare`, `!retire`, `!teardown` (by its tag,
#: harmless), `!status` (a read), `!deactivate-bots` and `!provision zulip` still name (#559).
REACH_VM = frozenset({"start", "stop", "rollout", "idle-stop", "uninstall", "final-sync",
                      "export", "protect", "provision repos", "grow-disk",
                      "trust-fix", "roster retag"})  # fmt: skip


#: What brings a retired row back into service (round 2 of #565): `launch.py` leaves a row alone
#: whose `host` is recorded, and `adopt_spare.py` refuses one with a `host` or an `ip`. Its bots
#: stay deactivated until their owner, or an organization administrator, reactivates them (Zulip's
#: `can_admin_user`; #762), which no verb does, and `!provision zulip` can't make new ones, whose
#: e-mail addresses the old ones keep (#567). Their owner is the provisioner, since
#: `zulip_provision.py --deactivate` deactivates no other bot, so its key on the server does it.
#: Seven retired rows of 32 characters still fit `planning.NOTE_CHARS`, as a STALE too.
BACK = (
    "To bring it back, a deployer, as zab-admin on the server, clears its host, ip and instance in "
    "roster.csv and reactivates its bots with the provisioner's key (only their owner or a Zulip "
    "administrator can; ADMIN §3.3); then !launch or !adopt-spare it"
)


def _reaches_vm(command: Command) -> bool:
    """`!waker on` looks each VM up by its address; `!waker off` makes no AWS call."""
    return command.verb in REACH_VM or (command.verb == "waker" and command.on is True)


def _some(slugs: Sequence[str]) -> str:
    more = f" and {len(slugs) - 5} more" if len(slugs) > 5 else ""
    return ", ".join(slugs[:5]) + more


def _build_deactivate_bots(j: _Job) -> tuple[Step, ...]:
    """workshop/admin/README.md §7.3: `Claude · <slug>` and `Codex · <slug>`, by name; slugs are
    unique on the server (§2.1), so no other workshop's bot has one of these names."""
    argv = j.run("admin/zulip_provision.py", j.roster, j.prov, j.out, "--deactivate")
    return (_dry(_cat(argv, _only(j.slugs))),)


def _build_export(j: _Job) -> tuple[Step, ...]:
    """workshop/admin/README.md §7.2, steps 1 to 4: the archives go to the workshop's
    `out/exports/`, 0600."""
    exports = ("--out-dir", _value(f"{j.out[1]}/exports"))
    return (_dry(j.run("admin/collect_exports.py", j.roster, j.reach, exports, _only(j.slugs))),)


def _server_verb(j: _Job) -> tuple[Step, ...]:
    raise ActionError(f"!{j.command.verb} is the server's: it acts on no workshop's fleet")


@dataclass(frozen=True, slots=True)
class Verb:
    build: Callable[[_Job], tuple[Step, ...]]
    hashed: str
    region: bool = False  # a one-region script: a row recorded in another region is refused
    status: bool = False  # the plan also reads the targets' status (§2.4, step 2)
    launched: bool = False  # `all` is the rows with a VM (`Row.launched`): no work on others
    normalize: Callable[[str, str], str] | None = None  # DRY_RUN: its output's normalizer
    nothing: bool = False  # its one step's dry run may exit `NOTHING`: nothing to change (#708)
    nothing_flag: str = ""  # with `nothing`: only a dry run that passes this flag may say so


#: Every verb that runs a script (§3): missing here means refused, never guessed.
VERBS: dict[str, Verb] = {
    "status": Verb(_build_status, READ),
    # exit 3 (`NOTHING`): an upload that changes no row, so no plan (#708)
    "roster import": Verb(_build_roster_import, INPUTS, nothing=True),
    # #627: the channel's subscribers, hashed on its dry run (every addition, rename, removal
    # and exclusion); exit 3 (`NOTHING`): nothing to change, so no plan (#708)
    "roster sync": Verb(_build_roster_sync, DRY_RUN, normalize=normalize_exact, nothing=True),
    # #1534: hashed on its dry run, the row it adds, as the sync; a refusal, never `NOTHING`
    "roster add": Verb(_build_roster_add, DRY_RUN, normalize=normalize_exact),
    # the rows named (#1428), or one for `rename`: the roster and the others' are the inputs;
    # the script checks Zulip and EC2 again at apply (#589's rule for `!roster import`)
    "roster remove": Verb(_build_roster_edit, INPUTS),
    "roster restore": Verb(_build_roster_edit, INPUTS),
    "roster rename": Verb(_build_roster_edit, INPUTS),
    # #1522: hashed on its dry run, the tags of each resource, old and new, and no VM's state;
    # exit 3 (`NOTHING`): every tag is right, so no plan (#708)
    "roster retag": Verb(
        _build_roster_retag, DRY_RUN, region=True, normalize=normalize_exact, nothing=True
    ),
    "provision zulip": Verb(_build_provision_zulip, RECONCILER),
    # exit 3 (`NOTHING`) from `invites-only`'s dry run alone: nothing to change (#708)
    "provision repos": Verb(
        _build_provision_repos, RECONCILER, nothing=True, nothing_flag="--invites-only"
    ),
    "launch": Verb(_build_launch, TARGETS, region=True),
    "protect": Verb(_build_protect, TARGETS, region=True, status=True, launched=True),
    # a reconciler (#992): each step changes only what it finds older than the image's, so its
    # dry run, live state such as an unattended upgrade's, is shown, not hashed; `all` is the
    # rows with a VM, which the script would skip otherwise
    "trust-fix": Verb(_build_trust_fix, RECONCILER, status=True, launched=True),
    # `all` is the rows with a VM (#1559): push_config.py fails a row without one, so that a
    # plan of `all` that named it failed its dry run. Such a row's record of the settings (#1147)
    # stays as it is, and the workshop's takes what the rows named were given
    "rollout": Verb(
        _build_rollout, DRY_RUN, status=True, launched=True, normalize=normalize_dry_run
    ),
    "idle-stop": Verb(
        _build_idle_stop, DRY_RUN, status=True, launched=True, normalize=normalize_dry_run
    ),
    # No --wait: !start returns once EC2 has the requests. --wait has one deadline for all VMs
    # since #334 (10 minutes and a round, under the 15-minute timeout); the month-end's per-row
    # `power.py --start --only <slug> --wait` uses it (§11.5). `all` is the rows with a VM
    # (#1550): a row without one is no target and not in `stop <n>`, and power.py's `--all`
    # still lists it as `skip`; a workshop with none is refused at once, with no plan
    "start": Verb(_build_power, TARGETS, region=True, status=True, launched=True),
    "stop": Verb(_build_power, TARGETS, region=True, status=True, launched=True),
    "adopt-spare": Verb(_build_adopt_spare, TARGETS, region=True),
    # its target material, the row's VMs: one replaced between plan and apply is STALE; the
    # volume's size and modifications are read again by the script at apply
    "grow-disk": Verb(_build_grow_disk, TARGETS, region=True),
    # §11.5 (#570): the roster is its input; exit 3 (`NOTHING`): no row changes, so no plan
    "keep-until": Verb(_build_keep_until, INPUTS, nothing=True),
    # §11.5 (#570): hashed as !retire's, on each row's VMs and the teardown's dry run, with the
    # roster (so the ends) and the rows' bot keys among its inputs
    MONTH_END: Verb(
        _build_month_end, RETIRE, region=True, status=True, normalize=normalize_teardown
    ),
    # Hashed on its dry run: a line per selected row's opt-in (its VM, its bots, its allowlist's
    # counts) and the workshop's totals, never an address (#1088); the roster, an input of every
    # plan, covers the allowlists. push_waker.py prints nothing of another workshop (§2.1).
    "waker": Verb(_build_waker, DRY_RUN, region=True, launched=True, normalize=normalize_dry_run),
    # stage 3 (§3, action 7). `all` is the rows with a VM where a row without an `ip` has
    # nothing to act on; teardown.py also finds a VM by its participant tag alone
    "final-sync": Verb(_build_final_sync, RECONCILER, status=True, launched=True),
    "export": Verb(_build_export, RECONCILER, launched=True),
    "uninstall": Verb(
        _build_uninstall, DRY_RUN, status=True, launched=True, normalize=normalize_dry_run
    ),
    # what it terminates, keeps and releases, recomputed at apply: not only the instance IDs
    "teardown": Verb(_build_teardown, DRY_RUN, region=True, normalize=normalize_teardown),
    # its target material: each row's bot zuliprcs in out/, among the inputs (§2.4)
    "deactivate-bots": Verb(_build_deactivate_bots, INPUTS),
    # #559: hashed on each row's VMs and on the teardown's dry run, as !teardown's
    "retire": Verb(_build_retire, RETIRE, region=True, status=True, normalize=normalize_teardown),
    # the server's (§2.9): `zab.admin.newworkshop` builds it, from admin.toml, with no fleet;
    # hashed on its dry run, which names the entry, the people and the region's setup
    "new-workshop": Verb(_server_verb, DRY_RUN, normalize=normalize_dry_run),
    # #1043: `zab.admin.setworkshop` builds it, from admin.toml; hashed on its dry run whole,
    # each line old and new and the image's checks, so a newer image makes it STALE
    "set-workshop": Verb(_server_verb, DRY_RUN, normalize=normalize_exact),
    # #569, §1.6: `zab.admin.upgradeserver` builds it; hashed on its dry run whole, the plan
    # helper's text (both tags, the reviewed SHA-256, the privileged diff), which names no time
    "upgrade-server": Verb(_server_verb, DRY_RUN, normalize=normalize_exact),
    # #993: `zab.admin.upgradefiles` builds it; hashed on its dry run whole (both releases,
    # commits and trees, the host's last phase); exit 3 (`NOTHING`): the host runs that tree
    "upgrade-files": Verb(_server_verb, DRY_RUN, normalize=normalize_exact, nothing=True),
    # #1142: `zab.admin.setserver` builds it, from admin.toml; hashed on its dry run whole, the
    # line old and new, with admin.toml among its inputs
    "set-server": Verb(_server_verb, DRY_RUN, normalize=normalize_exact),
}
#: The verbs that may name an excluded row (#627): the read, and the roster's own verbs.
KEEP_EXCLUDED = frozenset({"status", "roster remove", "roster restore", "roster rename"})
#: The verbs the bot answers itself, with no script (§2.2).
BOT_VERBS = frozenset(
    {"help", "version", "plans", "plan", "audit", "console", "roster show", "approve", "reject"}
    | {"month-end show", "month-end cancel"}  # the schedule's reading and its veto (#570)
    | {"show-workshop"}  # a workshop's entry, as the bots loaded it (#1043)
)
#: Bare keywords → their fixed flags (§2.3).
KEYWORD_FLAGS: dict[str, dict[str, Argv]] = {
    "provision zulip": {"hold": ("--hold",)},
    "provision repos": {"invites-only": ("--invites-only",), "no-invite": ("--no-invite",)},
    "launch": {"protect": ("--protect",)},
    "rollout": {
        "lean-shared": ("--lean-shared",),
        "restart-codex": ("--restart-codex",),
        "if-idle": ("--if-idle", str(IF_IDLE_MINUTES)),  # #996
    },
    "teardown": {"unsynced": ()},  # the bot's own check: no flag (_build_teardown)
    "retire": {"export": (), "unsynced": ()},  # which steps it has (_build_retire): no flag
}
#: `key=value` settings → flags. An absent one passes nothing: steering is on by default
#: (#318, D25), multi-party too, raw logs are off, and push_config's own defaults are
#: `unmentioned` last and Claude's effort medium (#1098).
SETTING_FLAGS: dict[str, Callable[[object], Argv]] = {
    "steer": lambda v: ("--claude-steer",) if _flag(v) else ("--no-claude-steer",),
    "multi-party": lambda v: ("--multi-party",) if _flag(v) else ("--no-multi-party",),
    "raw-log": lambda v: ("--claude-raw-log", _lookup({"off": "off", "meta": "meta"}, v)),
    "idle-stop": lambda v: ("--idle-stop", _minutes(v)),
    "spares": lambda v: ("--spares", _count(v)),
    "unmentioned": lambda v: ("--unmentioned", _lookup({"all": "all", "last": "last"}, v)),
    "claude-effort": lambda v: ("--claude-effort", _lookup({e: e for e in CLAUDE_EFFORTS}, v)),
}
#: A recorded `!rollout` setting's word → its value, which `SETTING_FLAGS` checks and maps.
_RECORDED: dict[str, Callable[[str], object]] = {
    "steer": lambda w: {"on": True, "off": False}.get(w),
    "multi-party": lambda w: {"on": True, "off": False}.get(w),
    "raw-log": lambda w: w,
    "idle-stop": lambda w: int(w) if w.isascii() and w.isdigit() and len(w) <= 3 else None,
    "unmentioned": lambda w: w,
    "claude-effort": lambda w: w,
}


def _replay(words: object) -> Argv:
    """The push_config flags of a fleet's recorded settings (`Fleet.settings`): each word is
    one of `!rollout`'s keywords other than `restart-codex` and `if-idle`, or one of its
    `key=value` settings, at most once, mapped through the same tables as `!rollout` itself."""
    if not isinstance(words, tuple) or not all(isinstance(word, str) for word in words):
        raise ActionError("the recorded settings are a tuple of words")
    out, keys = list[str](), [word.partition("=")[0] for word in words]
    for word, key in zip(words, keys, strict=True):
        if keys.count(key) > 1 or key in ("restart-codex", "if-idle"):
            raise ActionError("a recorded setting twice, or one that is not replayed")
        if key in _RECORDED:  # a bare `steer` has no value, and its parser refuses it
            out += SETTING_FLAGS[key](_RECORDED[key](word.partition("=")[2]))
        else:
            out += _lookup(KEYWORD_FLAGS["rollout"], word)
    return tuple(out)


def build(
    command: Command,
    fleet: Fleet,
    *,
    layout: Layout = LAYOUT,
    upload: str | None = None,
    plan: str | None = None,
    scheduled: bool = False,
) -> Action:
    """The action for `command` against the bot's own `fleet`; `upload` is where the bot saved
    the CSV of `!roster import`; `plan`, the plan's name (`P-n`), for `!roster sync`'s file of
    approved changes in `runs/P-n/`; `scheduled`, a month-end run's `!retire` (`build_run`).
    Raises `ActionError` on anything but an exact mapping."""
    name = command.verb if isinstance(command, Command) else None
    verb = VERBS.get(name) if isinstance(name, str) else None
    if verb is None or not isinstance(fleet, Fleet):
        shown = name if isinstance(name, str) and name in SPECS else "it"
        raise ActionError(f"no script is mapped for {shown}: refused")
    _check_fields(command)
    if upload is not None and name != "roster import":
        raise ActionError(f"!{name} takes no upload")
    ws = fleet.workshop
    if ("workshop", ws.name) not in ws.tags or SCOPE_KEY not in dict(ws.tags):
        raise ActionError("the workshop's scope lacks its workshop tag or the fleet's zab-scope")
    job = _Job(command, fleet, layout, upload)
    job.plan, job.scheduled = plan, scheduled is True and name == "retire"
    # `!waker off` (`push_waker.py --remove`) makes no AWS call: `all` is every row, so that a
    # row whose `ip` was cleared still leaves the waker (review of #362)
    launched = verb.launched and not (name == "waker" and command.on is False)
    if launched and command.selection and command.selection.all:
        job.slugs = tuple(r.slug for r in fleet.rows if r.launched and fleet.in_all(r.slug))
        if not (job.slugs or job.spares):  # #1550: why, in the words of `all`
            raise ActionError(
                f"!{name}: `all` names no row with a VM (an ip or instance in the roster), so "
                "nothing runs"
            )
    if not (job.slugs or job.spares or name in ("roster import", "roster sync", "roster add")):
        raise ActionError(f"!{name}: nothing selected, so nothing runs")
    out = [s for s in job.slugs if s in fleet.excluded] if name not in KEEP_EXCLUDED else []
    if out:  # nothing is provisioned for it (#627): not until it is restored
        raise ActionError(
            f"{_some(out)} excluded from the roster (!roster remove): !roster restore {out[0]} "
            "first"
        )
    gone = [s for s in job.slugs if not fleet.present(s)] if _reaches_vm(command) else []
    if gone:  # named: its address may be another VM's now (review of #565)
        raise ActionError(
            f"{_some(gone)} retired ({fleet.retired[gone[0]]}): its VM is gone, and its address "
            f"may now be another VM's. {BACK}"
        )
    # the ledger's retired mark, and a `host`, which launch.py leaves alone, or an `ip`, which
    # adopt_spare.py refuses; its teardown cleared the ip and kept the host (#604)
    kept = {r.slug for r in fleet.rows if r.launched or r.host}
    back = [s for s in job.slugs if not fleet.present(s) and s in kept]
    if name in ("launch", "adopt-spare") and back:  # it would launch nothing (round 2 of #565)
        raise ActionError(
            f"{_some(back)} retired ({fleet.retired[back[0]]}), and its row keeps a host, ip or "
            f"instance, which launch.py leaves alone and adopt_spare.py refuses. {BACK}"
        )
    here = ws.aws.region  # a VM's row without a region reads as us-west-2, as in power.py
    far = [  # and status.py; a row without a VM gets this region at launch
        r for r in fleet.rows
        if verb.region and r.slug in job.slugs
        and (r.region or ("us-west-2" if r.launched else here)) != here
    ]  # fmt: skip
    if any(r.launched for r in far):
        raise ActionError(f"a selected row's VM is outside this workshop's region {here}")
    if far:  # #1559: a row with no VM has none outside it, only the region its roster names
        where = ", ".join(dict.fromkeys(r.region for r in far))
        raise ActionError(
            f"{_some([r.slug for r in far])}: no VM in the roster (no ip or instance), recorded "
            f"for {where}, outside this workshop's region {here}"
        )
    steps = verb.build(job)
    for argv in [a for step in steps for a in (step.argv, step.dry_run) if a]:
        if not all(isinstance(word, str) and _WORD.fullmatch(word) for word in argv):
            raise ActionError("an argument outside the safe alphabet: refused")
    files = [ws.roster, *([upload] if upload else [])]
    if name.startswith("roster "):  # missing ones too: a file that appears makes it stale
        files += [layout.retired, *(other.roster for other in fleet.others or ())]
    if name in ("deactivate-bots", "retire", MONTH_END):  # the bots: a key made since is stale
        files += [f"{ws.out_dir}/{s}/{kind}.zuliprc" for s in job.slugs for kind in BOT_KINDS]
    files += [w for step in steps for w in step.argv if w.endswith((".whl", "/spares.json"))]
    return Action(
        verb=name,
        workshop=ws.name,
        bot=ws.bot.user_id,
        args=command.tokens(),
        steps=steps,
        hashed=verb.hashed,
        targets=job.slugs + job.spares,
        inputs=tuple(dict.fromkeys(files)),
        status=_status(job, job.slugs) if verb.status and job.slugs else None,
        notes=tuple(job.notes),
        ends=tuple(job.ends),
        timeout=job.timeout,
        settings=job.settings,
        noted=tuple(job.noted),
        new_vms=job.new_vms,
        left_out=job.left_out,
    )


def build_run(fleet: Fleet, slugs: Sequence[str], *, layout: Layout = LAYOUT) -> Action:
    """A month-end run's action (§11.5, #570): `!retire`'s steps for `slugs`, each argument list
    built with the release running now. Without two of `!retire`'s refusals: a row without an
    `ip` (one resumed past its teardown, which cleared it, #604), whose VM steps are done, and a
    recent `!protect`, which the run waits out (§11.5: that refusal is a wait). Its apply
    deadline has `PROTECT_SETTLE` more, for its wait before a teardown."""
    command = Command("retire", selection=Selection(slugs=tuple(slugs)))
    return build(command, fleet, layout=layout, scheduled=True)


def digests(action: Action) -> dict[str, str]:
    """Each input file's SHA-256, or "" for one that doesn't exist (yet)."""
    out = {}
    for path in action.inputs:
        try:
            with open(path, "rb") as f:
                out[path] = hashlib.file_digest(f, "sha256").hexdigest()
        except FileNotFoundError:
            out[path] = ""
    return out


def target_material(action: Action, live: Live) -> dict[str, object]:
    """The verb's part of the hash (§2.4). Always the workshop and its bot. A reconciler adds
    nothing: its dry run shows live state, which may change before apply without harm."""
    out: dict[str, object] = {"workshop": action.workshop, "bot": action.bot}
    if action.hashed == TARGETS:
        out["vms"] = [[name, live.vms.get(name)] for name in action.targets]
    elif action.hashed == DRY_RUN:
        normalize = VERBS[action.verb].normalize
        assert normalize is not None  # a test checks that every DRY_RUN verb has one
        out["dry_run"] = normalize(live.dry_run, live.tmpdir)
    elif action.hashed == RETIRE:  # each row's VMs, and what the teardown would do (#559)
        out["vms"] = [[name, live.vms.get(name)] for name in action.targets]
        out["tagged"] = [[name, live.tagged.get(name)] for name in action.targets]
        out["dry_run"] = normalize_teardown(live.dry_run, live.tmpdir)
    elif action.hashed not in (INPUTS, RECONCILER):
        raise ActionError(f"!{action.verb} is a read: it has no plan")
    return out


def plan_hash(action: Action, *, release: str, digests: Mapping[str, str], live: Live) -> str:
    """SHA-256 of the canonical JSON of a plan (§2.4, step 3): the server's release, the verb
    and its arguments, every step, the inputs' digests, the target material, and, for a
    teardown, each row's end of the workshop (`Action.ends`); for a rollout, an adoption or a
    launch, its notes on the five settings (`Action.noted`, #1147, #1559)."""
    if any(path not in digests for path in action.inputs):
        raise ActionError("an input file was not hashed")
    material = {
        "release": release,
        "verb": action.verb,
        "args": action.args,
        "steps": [[step.argv, step.dry_run, step.env] for step in action.steps],
        "inputs": [[path, digests[path]] for path in action.inputs],
        "targets": target_material(action, live),
        "ends": [list(end) for end in action.ends],
    }
    if action.noted:  # #1147: only then, so that no other plan's hash changes
        material["noted"] = list(action.noted)
    text = json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def _targets(command: Command, fleet: Fleet) -> tuple[Argv, Argv]:
    """The slugs and spares acted on, in roster and spares order, each one of this fleet's."""
    if command.verb in ("roster import", "roster sync", "roster add"):
        return (), ()
    if command.verb == MONTH_END:  # every row in service with an end (§11.5, #570)
        kept = tuple(r.slug for r in fleet.rows if r.keep_until and fleet.in_all(r.slug))
        if not kept:
            raise ActionError(
                "no row in service has a keep_until: give the kept rows their end with "
                "!keep-until first"
            )
        return kept, ()
    if command.verb == "roster rename":
        if command.slug not in fleet.slugs:
            raise ActionError("a slug that is not in this workshop's roster: refused")
        return (command.slug,), ()
    if command.verb == "adopt-spare":
        slugs, spares = (command.slug,), (command.spare,)
    elif command.verb in ("grow-disk", "roster retag"):
        slugs, spares = (command.slug,), ()
    else:
        sel = command.selection
        if not isinstance(sel, Selection):
            raise ActionError(f"!{command.verb} needs a selection")
        every = _flag(sel.all)  # a truthy "false" is not `all`
        if (_flag(sel.spares) or sel.spare_names) and not command.spec.spares:
            raise ActionError(f"!{command.verb} takes no spares")
        try:  # the grammar's own reading: `all` or `spares` that finds nothing, a stray name
            chosen = sel.targets(Roster(fleet.slugs, fleet.spares))
        except (TypeError, ValueError) as exc:
            raise ActionError(f"!{command.verb}: {exc}") from None
        people = len(fleet.slugs) if every else len(sel.slugs)
        slugs, spares = chosen[:people], chosen[people:]
        if every:  # never a row a !retire ended (#559), nor one excluded (#627)
            slugs = tuple(slug for slug in slugs if fleet.in_all(slug))
        if command.verb == "launch":  # zab-spare-1..N, within --spares N (launch.py --only)
            count = 0 if command.spares is None else int(_count(command.spares))
            spares = tuple(f"zab-spare-{n}" for n in range(1, count + 1))
    if not all(slug in fleet.slugs for slug in slugs):
        raise ActionError("a slug that is not in this workshop's roster: refused")
    if command.verb != "launch" and not all(spare in fleet.spares for spare in spares):
        raise ActionError("a spare that is not available in this workshop: refused")
    if len(set(slugs)) != len(slugs) or len(set(spares)) != len(spares):
        raise ActionError("a target is named twice")
    return tuple(s for s in fleet.slugs if s in slugs), tuple(spares)


def _check_fields(command: Command) -> None:
    """Only the fields the verb's spec names may be set: fail closed on a hand-built one."""
    spec = command.spec
    names = {"verb", "keywords", *(_field(k.rstrip("?*")) for k in spec.head)}
    names |= {_field(key) for key in spec.settings}
    names |= {"selection"} if spec.selection else set()
    names |= {"upload"} if command.verb == "roster import" else set()
    for f in dataclasses.fields(command):
        if f.name not in names and getattr(command, f.name) != f.default:
            raise ActionError(f"!{command.verb} takes no {f.name.replace('_', '-')}")
    if not isinstance(command.keywords, frozenset) or not command.keywords <= set(spec.keywords):
        raise ActionError(f"!{command.verb}: a keyword it doesn't take")
    if spec.exclusive and len(command.keywords) > 1:
        raise ActionError(f"!{command.verb}: give one of {' or '.join(spec.keywords)}")


def _cat(*parts: str | Argv) -> Argv:
    return tuple(word for part in parts for word in ((part,) if isinstance(part, str) else part))


def _only(names: Argv) -> Argv:
    if not names:
        raise ActionError("nothing selected, so nothing runs")  # never a missing --only
    return _cat(*(("--only", _value(name)) for name in names))


def _value(value: object) -> str:
    if not isinstance(value, str) or not _VALUE.fullmatch(value) or ".." in value.split("/"):
        raise ActionError("a value outside the safe alphabet: refused")
    return value


def _lookup(table: Mapping[str, object], key: object) -> object:
    if not isinstance(key, str) or key not in table:
        raise ActionError("a keyword or setting without a mapped flag: refused")
    return table[key]


def _flag(value: object) -> bool:
    if value is not True and value is not False:
        raise ActionError("expected on or off")
    return value


def _count(value: object) -> str:
    if type(value) is not int or not 0 <= value <= 10:
        raise ActionError("expected 0 to 10")
    return str(value)


def _gigabytes(value: object) -> str:
    if type(value) is not int or not 1 <= value <= MAX_DISK_GB:
        raise ActionError(f"expected a size from 1 to {MAX_DISK_GB} GB")
    return str(value)


def _minutes(value: object) -> str:
    if type(value) is not int or not (value == 0 or 10 <= value <= 240):
        raise ActionError("expected minutes, 0 or 10 to 240")
    return str(value)


def _version(word: str, pattern: re.Pattern[str]) -> bool:
    return bool(VERSION_RE.fullmatch(word) and pattern.fullmatch(word))


def _field(name: str) -> str:
    return "idle_stop" if name == "minutes" else name.replace("-", "_")
