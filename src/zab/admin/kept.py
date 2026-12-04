"""The five settings a `!rollout` writes into each VM's config, kept per row (#1147; docs/ADMIN.md
§3, action 4; DECISIONS, 2026-12-01).

push_config.py writes `steer`, `multi-party`, `raw-log`, `unmentioned` and `claude-effort`
(`KEYS`) into the config of every VM it rolls out, its own default (`DEFAULTS`) where it is given
none. A rollout that leaves one out gives each of its rows the value that row has (`resolve`):

- **Each row's record** (`Setting`, by key; `fleet.Ledger`): the value its last rollout gave it;
  whether an organizer named it, there or in an earlier rollout that this one kept, or it is the
  release's default; the plan that gave it; and whether that plan, or a later one that kept it,
  ended done (`sure`). It counts from the rollout's `apply_start`, before any step runs, however
  the apply ends: a rollout that failed may have written some of its rows, and the next one
  finishes them rather than undoing them.
- **The workshop's** (`Fleet.ws_kept`, and the words `!adopt-spare` replays, `Fleet.settings`):
  the values named by its rollouts of `all` that ended done, each kept until such a rollout names
  it again. A row with no record of its own, none of its rollouts being on record, takes the
  workshop's; `!adopt-spare` gives a new VM the workshop's, which become its record.
- **Named or default.** A setting that no rollout named follows the release's default, so that a
  release can still change it, as v0.2.23 did. One named once, with the default's value too,
  stays as named until a rollout names it again.
- **Each rollout's record** (`record`): its `apply_start` and `apply_end` say, as `settings`, each
  target row's named values and the defaults push_config gave the rest, so that the ledger reads
  what the plan gave, never a second reckoning of it.
- **Records from before #1147** carry no `settings`. Each is read as its own code applied it
  (`fleet.Ledger`): every setting it named given, every other back to its release's default
  (`defaults_of`), which is what the VMs have where those rollouts reached them. A named value
  that such a rollout put back to the default, by leaving it out, is a `Lost`, which the next
  rollout plan of its row names once.
"""

from __future__ import annotations

import ast
import re
import zipfile
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from zab.admin.grammar import CLAUDE_EFFORTS

#: The settings a rollout writes on every VM, in the grammar's order (`grammar.SPECS["rollout"]`).
KEYS = ("steer", "multi-party", "raw-log", "unmentioned", "claude-effort")
#: Each one's values, as `!rollout` takes them (a test holds them to the grammar's).
VALUES: dict[str, tuple[str, ...]] = {
    "steer": ("on", "off"),
    "multi-party": ("on", "off"),
    "raw-log": ("off", "meta"),
    "unmentioned": ("all", "last"),
    "claude-effort": CLAUDE_EFFORTS,
}
#: push_config.py's own default for each, where it is given no flag (a test holds them to its
#: constants): steering on (#318), multi-party on, raw logs off, `unmentioned` last and Claude's
#: effort medium (#1098).
DEFAULTS: dict[str, str] = {
    "steer": "on",
    "multi-party": "on",
    "raw-log": "off",
    "unmentioned": "last",
    "claude-effort": "medium",
}
#: The defaults a release changed: the release, and the value before it. v0.2.23 (#1098) wrote
#: `unmentioned` last and Claude's effort medium; before it push_config.py wrote no `unmentioned`,
#: so the bridge's own `all` held, and Claude's effort high. An rc counts as before its release;
#: a production server takes final releases alone (`config.RELEASE_PATTERNS`), so that reading
#: matters only to an rc server's records, where an rc built after the change had it already.
EARLIER: dict[str, tuple[tuple[int, int, int], str]] = {
    "unmentioned": ((0, 2, 23), "all"),
    "claude-effort": ((0, 2, 23), "high"),
}
#: The config field behind three of the five (`zab/config.py`'s class and field), which a release
#: may lack: push_config.py then leaves it out of the config, and that release's bridge behaves as
#: the value here says (Codex rounds 2 and 3 on #1153): no multi-party feature and no steering,
#: as `off`, and a message without a mention to both agents, `all`.
FIELDS: dict[str, tuple[str, str, str]] = {
    "multi-party": ("BridgeConfig", "multi_party", "off"),
    "steer": ("BackendConfig", "steer", "off"),
    "unmentioned": ("BridgeConfig", "unmentioned", "all"),
}
#: The release that brought each, for a record whose wheel isn't read (one from before #1147): an
#: rc comes before its release (v0.1.0's rcs lack multi-party: Codex round 6 on #1153).
ABSENT: dict[str, tuple[int, int, int]] = {
    "multi-party": (0, 1, 0), "steer": (0, 2, 0), "unmentioned": (0, 2, 19),
}  # fmt: skip
#: A value that push_config writes but a release before this one doesn't act on: Claude's raw
#: log, `ZAB_CLAUDE_RAW_LOG`, read from v0.1.1 on (Codex round 5 on #1153); by version, since
#: it is no config field.
UNREAD: dict[tuple[str, str], tuple[int, int, int]] = {("raw-log", "meta"): (0, 1, 1)}
_RELEASE = re.compile(r"v([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,6})(?:rc([0-9]{1,4}))?", re.ASCII)
_FINAL = 10**6  # an rc's place: a release comes after each of its rcs
_CONFIG = 1024 * 1024  # bytes of a wheel's zab/config.py read at most


@dataclass(frozen=True, slots=True)
class Setting:
    """One of a row's five as its record has it: its `value`; whether it was `named` (else the
    release's default); the `plan` that gave it that value; and whether that plan, or a later
    rollout that kept it, ended done (`sure`): until then, its VM may still have the one before."""

    value: str
    named: bool
    plan: str
    sure: bool = True


@dataclass(frozen=True, slots=True)
class Lost:
    """A named value that a rollout from before #1147 put back to the default by leaving it out:
    `value`, which `plan` named, and `by`, that rollout, whose record gives the default (its VM
    has it where that rollout reached it, and the next rollout gives it all the same)."""

    value: str
    plan: str
    by: str


@dataclass(frozen=True, slots=True)
class Resolved:
    """A rollout's settings (`resolve`): each target row's named values (`rows`; the rest are the
    defaults); the named values push_config's flags give, those every row has (`base`); and
    each row's other named values, `(row, key, value)` (`own`: push_config.py's
    `--row-setting`). A value that follows the default goes as no flag."""

    rows: Mapping[str, Mapping[str, str]]
    base: Mapping[str, str]
    own: tuple[tuple[str, str, str], ...]


def valid(key: object, value: object) -> bool:
    return isinstance(key, str) and key in VALUES and value in VALUES[key]


def named(words: Iterable[object]) -> dict[str, str] | None:
    """The five among a command's words (`key=value`, its other words ignored), as {key: value};
    None when one has a value the grammar doesn't take, or comes twice."""
    out: dict[str, str] = {}
    for word in words:
        if not isinstance(word, str):
            return None
        key, eq, value = word.partition("=")
        if not eq or key not in VALUES:
            continue
        if key in out or not valid(key, value):
            return None
        out[key] = value
    return out


def defaults_of(
    server: object, release: object = None, lacks: frozenset[str] | None = None
) -> dict[str, str]:
    """The value of each setting a rollout left out: push_config.py's default under the server's
    release `server`, an audit record's `vX.Y.Z+<commit>` (today's where it doesn't say which),
    or the bridge's own (`FIELDS`) for a key the release rolled out lacks: `lacks`, as its wheel
    says (`lacking`), or else by the release's version, `release` (`ABSENT`)."""
    out = dict(DEFAULTS)
    if (at := _version(server)) is not None:
        out |= {key: before for key, (since, before) in EARLIER.items() if at < (*since, _FINAL)}
    if lacks is None and (at := _version(release)) is not None:
        lacks = frozenset(key for key, since in ABSENT.items() if at < (*since, _FINAL))
    return out | {key: FIELDS[key][2] for key in lacks or ()}


def effective(named: Mapping[str, str], release: object) -> dict[str, str]:
    """An old record's named values that the release rolled out acted on (Codex round 11 on
    #1153). One it didn't act on, by version (`ABSENT`, `UNREAD`), is left out: the record then
    holds what that bridge did, its default (`defaults_of`: `off`, or the bridge's own
    `unmentioned`), never as an organizer's named choice, which a later rollout would pass
    (review of #1157). A new record's plan refuses such values (`record`)."""
    at = _version(release)
    if at is None:
        return dict(named)
    absent = {key for key, since in ABSENT.items() if at < (*since, _FINAL)}
    unread = {kv for kv, since in UNREAD.items() if at < (*since, _FINAL)}
    return {k: v for k, v in named.items() if k not in absent and (k, v) not in unread}


#: What opening or reading a wheel's member it found raises, damaged (`lacking`): a local
#: header that doesn't match, a method it can't inflate, a stream that doesn't, a bad CRC.
_DAMAGED = (OSError, EOFError, RuntimeError, NotImplementedError, zlib.error,
            zipfile.BadZipFile)  # fmt: skip


def lacking(wheel: str) -> frozenset[str] | None:
    """The keys of `FIELDS` that the release in `wheel` lacks, read from its `zab/config.py` as
    push_config.py reads it (`config_fields`: its classes' annotated fields, no import); None
    when there is no such wheel or member to read: then by the version. ValueError when the
    member is listed but doesn't open or read back (`_DAMAGED`), or is over `_CONFIG` bytes,
    which no release's is: a damaged wheel, which push_config would fail on or read otherwise.
    `record` refuses it, so that a plan is refused, or goes STALE at its rebuild, before any
    step (Codex rounds 21 to 23 on #1153, round 7 on #1160)."""
    try:
        whl = zipfile.ZipFile(wheel)
    except (OSError, zipfile.BadZipFile):
        return None
    with whl:
        if "zab/config.py" not in whl.namelist():
            return None
        try:
            with whl.open("zab/config.py") as f:
                raw = f.read(_CONFIG + 1)
        except _DAMAGED as exc:
            why = f"{type(exc).__name__} reading its zab/config.py"
        else:  # a cut one would read as lacking what it has (Codex round 23 on #1153)
            why = f"its zab/config.py is over {_CONFIG} bytes" * (len(raw) > _CONFIG)
    if why:
        name = wheel.rsplit("/", 1)[-1]
        raise ValueError(
            f"{name} is damaged ({why}): move it aside, out of "
            "/var/lib/zab-admin/releases/wheels/, then run deploy.sh --wheel again"
        )  # a version's wheel is never replaced (`place_wheel`)
    try:
        tree = ast.parse(raw.decode())
    except (SyntaxError, ValueError):
        return None
    fields = {
        node.name: {n.target.id for n in node.body
                    if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)}
        for node in tree.body if isinstance(node, ast.ClassDef)
    }  # fmt: skip
    return frozenset(
        key for key, (cls, name, _) in FIELDS.items() if name not in fields.get(cls, ())
    )


def _version(word: object) -> tuple[int, int, int, int] | None:
    m = _RELEASE.match(word) if isinstance(word, str) else None
    if m is None:
        return None
    return int(m[1]), int(m[2]), int(m[3]), int(m[4]) if m[4] else _FINAL


def written(
    prev: Mapping[str, Setting] | None, given: Mapping[str, str], defaults: Mapping[str, str],
    plan: str,
) -> dict[str, Setting]:  # fmt: skip
    """A row's record once `plan` has given it the named values `given` and `defaults` for the
    rest: a value that is what it was keeps whether it is `sure`, its VM having it either way
    (Codex round 4 on #1157), and its plan too where it is named or default as before."""
    out = {}
    for key in KEYS:
        value, was_named = (given[key], True) if key in given else (defaults[key], False)
        old = prev.get(key) if prev is not None else None
        if old is None or old.value != value:
            out[key] = Setting(value, was_named, plan, False)
        else:  # the same value: named now or default now, it is on the VM or not as before
            out[key] = old if old.named == was_named else Setting(value, was_named, plan, old.sure)
    return out


def unconfirmed(prev: Mapping[str, Setting]) -> dict[str, Setting]:
    """A row's record once its VM is gone: no rollout has written it on the next."""
    return {key: replace(setting, sure=False) for key, setting in prev.items()}


def confirmed(prev: Mapping[str, Setting]) -> dict[str, Setting]:
    """A row's record once a rollout that wrote it ended done."""
    return {key: replace(setting, sure=True) for key, setting in prev.items()}


def resolve(
    given: Mapping[str, str], rows: Sequence[str], kept: Mapping[str, Mapping[str, Setting]],
    workshop: Mapping[str, str],
) -> Resolved:  # fmt: skip
    """Each row's settings for a rollout that names `given` (module doc): those named now; for
    the others, the row's own named values, or the workshop's where the row has no record.
    A named value always goes to push_config named, the default's value too, so that a release
    without its key refuses it as the flag named would (Codex round 1 on #1153): as the flag,
    where every row has it, and as each row's own otherwise; a value that follows the default
    goes as none."""
    out: dict[str, dict[str, str]] = {}
    for row in rows:
        mine = kept.get(row)
        names = dict(given)
        for key in (k for k in KEYS if k not in given):
            if mine is not None and mine[key].named:
                names[key] = mine[key].value
            elif mine is None and key in workshop:
                names[key] = workshop[key]
        out[row] = {key: names[key] for key in KEYS if key in names}
    base = {}
    for key in KEYS:
        values = {out[row].get(key) for row in rows}
        if len(values) == 1 and (value := values.pop()) is not None:
            base[key] = value
    own = tuple(
        (row, key, out[row][key]) for row in rows for key in KEYS
        if key in out[row] and key not in base
    )  # fmt: skip
    return Resolved(out, base, own)


#: The start of the plan's line, and `!status`'s, on values the record can't confirm on a VM:
#: never a claim of the VM's history, which a teardown that kept a protected VM leaves
#: unknown (Codex round 5 on #1157).
UNSURE = (
    "**Not confirmed** (the record can't confirm them on the row's current VM: a rollout cut "
    "short, or a teardown since): "
)
#: The end of the plan's line on what a rollout from before #1147 put back (`notes`): naming one
#: gives it again only where the release rolled out acts on it (Codex round 10 on #1157).
BACK = (
    ". This rollout gives each row the values above; naming one gives it again, where the release "
    "rolled out acts on it. Once this rollout is applied, later plans don't say this again."
)


def notes(
    given: Mapping[str, str], got: Resolved, kept: Mapping[str, Mapping[str, Setting]],
    lost: Mapping[str, Mapping[str, Lost]], defaults: Mapping[str, str],
) -> list[str]:  # fmt: skip
    """A rollout plan's lines on the five (#1147, criterion 2), first among its notes: whether any
    row's value changes, and the values each row then has; each change, old → new and why
    (named now, or the release's default changed); the rows with no record, whose VMs' values
    the bot doesn't know; the values no rollout that ended done has written on the row's VM
    (`Setting.sure`: a rollout cut short, or a VM torn down since), which it may lack, a change
    from one of them counted as possible, not certain (Codex round 3 on #1157); and the named
    values a rollout from before #1147 left out (`Lost`), shown once. `defaults`: what the
    rest get, the record's (`record`)."""
    rows = list(got.rows)
    changes: dict[tuple[str, str, str, str], list[str]] = {}
    unsure: dict[str, list[str]] = {}  # row → its words not confirmed, each with its plan
    for row in rows:
        mine = kept.get(row)
        for key in KEYS if mine is not None else ():
            old, new = mine[key], got.rows[row].get(key, defaults[key])
            if not old.sure:  # whether this rollout changes it or not (Codex round 1, #1157)
                unsure.setdefault(row, []).append(f"`{key}={old.value}` ({old.plan})")
            if old.value != new:
                why = "named now" if key in given else "the release's default changed"
                why += "; its VM may have the new one already" * (not old.sure)
                changes.setdefault((key, old.value, new, why), []).append(row)
    # a change from a value not confirmed is possible, not certain: counted as not confirmed
    changed = {row for (*_, why), named in changes.items() if "may have" not in why
               for row in named}  # fmt: skip
    unknown = [row for row in rows if row not in kept]
    # a row whose value isn't confirmed may change too: never `no change` for it (Codex
    # round 2 on #1157), so that the line a runbook compares says so
    doubt = set(unsure)
    back: dict[tuple[str, str, str, str], list[str]] = {}
    for row in rows:
        for key, was in lost.get(row, {}).items():
            if key not in given:
                back.setdefault((key, was.value, was.plan, was.by), []).append(row)
    gone = {row for named in back.values() for row in named}
    if changed or unknown or doubt or gone:  # each count the record's (Codex, #1157)
        has = "has" if len(unknown) == 1 else "have"
        said = [f"{len(changed)} of {len(rows)} rows change"] * bool(changed)
        said += [f"{len(unknown)} {has} no readable record"] * bool(unknown)
        said += [f"{len(doubt)} not confirmed"] * bool(doubt)
        # what an old rollout set back, in the head too: the head alone shows a stop
        said += [f"{len(gone)} set back before 0.2.24"] * bool(gone)
        head = f"from the record, {' and '.join(said)}, below"
    else:
        head = "no change on any row from the record"
    out = [f"**Settings** (kept since 0.2.24, #1147): {head}. {_values(got, defaults)}"]
    if changes:
        out.append("**Changes:** " + "; ".join(
            f"`{key}` {old} → {new} on {_rows(named, rows)} ({why})"
            for (key, old, new, why), named in changes.items()
        ) + ".")  # fmt: skip
    if unknown:
        out.append(
            f"**No readable rollout on record** for {', '.join(unknown)}: each gets the values "
            "above, whatever its VM has now."
        )
    if unsure:
        out.append(UNSURE + "; ".join(
            f"{row} {' '.join(words)}" for row, words in unsure.items()
        ) + ". Its VM may have others.")  # fmt: skip
    if back:
        out.append("**Set back before 0.2.24:** " + "; ".join(
            # what the record holds, not why nor whether that rollout reached the VM: left
            # out, or named where its release ignored it, perhaps cut short (Codex rounds 11
            # and 14 on #1157)
            f"`{key}={value}` on {', '.join(named)} (named by {plan}; {by} recorded the default)"
            for (key, value, plan, by), named in back.items()
        ) + BACK)  # fmt: skip
    return out


def recorded(
    rows: Sequence[str], kept: Mapping[str, Mapping[str, Setting]],
    workshop: Mapping[str, str] | None, refused: str | None = "",
    defaults: Mapping[str, str] | None = None,
) -> list[str]:  # fmt: skip
    """`!status`'s lines on the five settings (#1147, criterion 3), from the fleet's record: each
    of `rows`' values, `(named)` or the default of its last rollout's release, by the rows that
    have them; the rows with no readable record; the values not confirmed, which a VM may
    lack; and what a spare gets, the workshop's named values (None: its record doesn't read
    back), or that `!adopt-spare` is refused, `refused` saying until when or why (review of
    #1160)."""
    known = [row for row in rows if row in kept]
    out = []
    if known:
        items = []
        for key in KEYS:
            by: dict[tuple[str, bool], list[str]] = {}
            for row in known:
                setting = kept[row][key]
                by.setdefault((setting.value, setting.named), []).append(row)
            items += [
                f"`{key}={value}`{' (named)' * named}"
                + ("" if len(have) == len(known) else f" on {', '.join(have)}")
                for (value, named), have in by.items()
            ]
        out.append(f"**Settings** on record (#1147): {', '.join(items)}.")
    unknown = [row for row in rows if row not in kept]
    if unknown:
        their = "its settings" if len(unknown) == 1 else "their settings"
        out.append(
            f"**No readable rollout on record** for {', '.join(unknown)}: the bot doesn't know "
            f"{their} until one."
        )
    doubt = {
        row: [f"`{key}={s.value}` ({s.plan})" for key, s in kept[row].items() if not s.sure]
        for row in known
    }
    doubt = {row: words for row, words in doubt.items() if words}
    if doubt:  # as a plan says it (`notes`)
        out.append(UNSURE + "; ".join(
            f"{row} {' '.join(words)}" for row, words in doubt.items()
        ) + ". Its VM may have others.")  # fmt: skip
    if workshop is None:
        out.append(
            "**A spare gets** nothing yet: the workshop's record of its settings doesn't read "
            "back, so `!adopt-spare` is refused until a rollout of `all` gives readable ones."
        )
    elif refused:
        out.append(f"**A spare gets** nothing yet: `!adopt-spare` is refused {refused}.")
    else:
        named = ", ".join(f"`{key}={value}`" for key, value in workshop.items()) or "none named"
        unsure = ", if `!adopt-spare` takes them: the bot couldn't check" * (refused is None)
        # the values adoption writes, as its check computed them, not the release's own
        # (Codex round 7 on #1160: a v0.2.22 fleet's spare gets today's `last`, `medium`)
        rest = ", ".join(f"`{k}={v}`" for k, v in (defaults or {}).items() if k not in workshop)
        other = f"every other as `!adopt-spare` writes it: {rest}" if rest else ""
        other = other or ("every other its release's default" * (len(workshop) < len(KEYS)))
        out.append(f"**A spare gets** the workshop's: {'; '.join(filter(None, (named, other)))}"
                   f"{unsure}.")  # fmt: skip
    return out


def spare_note(named: Mapping[str, str], defaults: Mapping[str, str]) -> str:
    """`!adopt-spare`'s line on the five (#1147): the workshop's, which become the row's own."""
    return f"**Settings** (kept since 0.2.24, #1147): the workshop's, the row's own from now on. " \
        f"{_values(Resolved({'': dict(named)}, {}, ()), defaults, spare=True)}"  # fmt: skip


def _values(got: Resolved, defaults: Mapping[str, str], *, spare: bool = False) -> str:
    """The values each row then has: those named, by the rows that have them, then the defaults."""
    rows = list(got.rows)
    by: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        for key, value in got.rows[row].items():
            by.setdefault((key, value), []).append(row)
    # a default is listed where some row has it: not where every row has a value named
    whole = {key for key in KEYS if all(key in got.rows[row] for row in rows)}
    rest = ", ".join(f"`{key}={defaults[key]}`" for key in KEYS if key not in whole)
    if not by:
        return f"{'It gets' if spare else 'Each row has'} the release's defaults: {rest}."
    where = "" if spare else " on {}"
    named = "; ".join(
        f"`{key}={value}`" + where.format(_rows(have, rows)) for (key, value), have in by.items()
    )
    tail = f" Every other is the release's default: {rest}." if rest else ""
    return f"Named: {named}.{tail}"


def _rows(named: Sequence[str], rows: Sequence[str]) -> str:
    return "every row" if len(named) == len(rows) > 1 else ", ".join(named)


def record(
    rows: Mapping[str, Mapping[str, str]],
    release: object,
    wheel: str | None = None,
    shown: Sequence[str] = (),
    *,
    steps_first: bool = False,
) -> dict[str, Any]:
    """The `settings` of a rollout's or `!adopt-spare`'s `apply_start` and `apply_end` (module
    doc): each target row's named values, and the values the rest get when push_config installs
    `release` from `wheel`: what its config has, as push_config reads it (`lacking`), or by its
    version where the wheel can't be read (`defaults_of`). Raises ValueError for a row's named
    value, given now or kept, that the release doesn't act on: `multi-party=on` without the
    key, which push_config would take and leave out (Codex round 4 on #1153); steering on and
    any `unmentioned` without theirs, which push_config refuses, but only once an
    `!adopt-spare` has retagged its spare (Codex round 6); `UNREAD`'s by version."""
    lacks = lacking(wheel) if wheel else None
    at = _version(release)
    absent = {"multi-party": ("on",), "steer": ("on",), "unmentioned": VALUES["unmentioned"]}
    # a wheel it can't read: by version, where steps come before push_config's own refusal,
    # an `!adopt-spare`'s (Codex round 7 on #1153); a rollout's dry run refuses it first
    missing = lacks
    if missing is None and steps_first and at is not None:
        missing = frozenset(key for key, since in ABSENT.items() if at < (*since, _FINAL))
    refused = {(key, value) for key in missing or () for value in absent.get(key, ())}
    refused |= {kv for kv, since in UNREAD.items() if at is not None and at < (*since, _FINAL)}
    for key, value in sorted(refused):
        given = [row for row, named in rows.items() if named.get(key) == value]
        if given:
            instead = f"name {key}=off, or " if "off" in VALUES[key] else ""
            raise ValueError(
                f"{release} can't give `{key}={value}` (named, or kept for {', '.join(given)}), "
                f"which it doesn't act on: {instead}roll out a later release"
            )
    defaults = defaults_of(None, release, lacks)
    out = {"defaults": defaults, "rows": {r: dict(v) for r, v in rows.items()}}
    return out | ({"lost": list(shown)} if shown else {})  # the plan showed their `Lost`


def read(
    value: object, rows: Sequence[str]
) -> tuple[dict[str, str], dict[str, dict[str, str]], frozenset[str]]:
    """A record's `settings` (`record`): the defaults, each of `rows`' named values, and the
    rows whose `Lost` its plan showed (`lost`, none in a record without it: Codex round 1 on
    #1157). Raises ValueError unless it is exactly that: every key's default, rows of `rows`
    alone, each value one the grammar takes."""
    if not isinstance(value, dict) or set(value) - {"lost"} != {"defaults", "rows"}:
        raise ValueError("not a record of settings")
    shown = value.get("lost", [])
    if not (isinstance(shown, list) and all(isinstance(r, str) for r in shown)):
        raise ValueError("the rows whose settings set back were shown, not a list of rows")
    if not set(shown) <= set(rows):
        raise ValueError("a row shown that is not a target")
    defaults, given = value["defaults"], value["rows"]
    if not (isinstance(defaults, dict) and set(defaults) == set(KEYS)):
        raise ValueError("not every default")
    if not all(valid(key, value) for key, value in defaults.items()):
        raise ValueError("a default the grammar doesn't take")
    if not (isinstance(given, dict) and set(given) <= set(rows)):
        raise ValueError("a row that is not a target")
    out = {}
    for row, values in given.items():
        if not (isinstance(values, dict) and all(valid(k, v) for k, v in values.items())):
            raise ValueError("a value the grammar doesn't take")
        out[row] = dict(values)
    return dict(defaults), out, frozenset(shown)
