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
  it again; and a value one leaves out that all its rows share, where `all` left no row out, or
  the last rollout of `all` to name it asked for it (#1559; `fleet.Ledger._applied`). The plan of
  one that leaves a row out names each value so held back (`not_passed_on`). A row with no record
  of its own, none of its rollouts being on record, takes the workshop's; `!adopt-spare` gives a
  new VM the workshop's, which become its record.
- **A new VM starts from the workshop's** (#1559). A teardown leaves the row's record, not
  confirmed, since it may have kept the VM; the `apply_start` of a `!launch` that gives the row a
  new one (`new_vms`: `actions.new_vms`, less any row `launch.py` finds a VM of) drops it, so
  that the row's next rollout gives it the workshop's, as `!adopt-spare` gives a spare them.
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
- **What the VMs run with** (#1163): each VM's bridge reports its own five (`zab status --json`),
  which `!status` and a rollout's plan compare with the record (`compared`, `overwritten`). The
  comparison is shown alone: it changes neither the record nor what a rollout gives.
"""

from __future__ import annotations

import ast
import codecs
import hashlib
import json
import lzma
import os
import re
import zipfile
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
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
#: deploy.sh's record, where `place_wheel` notes each wheel it places for `!rollout` with its
#: SHA-256 (a `wheel` line): `bot.Paths.deploys`, which a test holds equal (#1364).
DEPLOYS = "/opt/zab-admin/deploys.jsonl"
_HEX64 = re.compile(r"[0-9a-f]{64}")
#: The most bytes of a wheel hashed (`not_as_placed`): far above any release's, a pure-Python
#: wheel of about a megabyte, and a bound on what a check on the bot's event loop reads; a file
#: larger is a damaged copy, unread (Codex round 2 on #1416). push_config's `WHEEL_MAX`, which a
#: test holds equal.
WHEEL_MAX = 64 * 1024 * 1024
#: The names deploy.sh gives the wheels it places, the release's version in each (`_again`).
_WHEEL = re.compile(r"zulip_agent_bridge-([0-9]+\.[0-9]+\.[0-9]+(?:rc[0-9]+)?)-py3-none-any\.whl")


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
#: header that doesn't match, a method it can't inflate, a stream that doesn't (deflate's
#: `zlib.error`, LZMA's `LZMAError`: Codex round 3 on #1250; bzip2's is an OSError), a bad CRC,
#: a local header's name that claims UTF-8 and isn't (`UnicodeDecodeError`, #1335).
_DAMAGED = (OSError, EOFError, RuntimeError, NotImplementedError, zlib.error, lzma.LZMAError,
            zipfile.BadZipFile, UnicodeDecodeError)  # fmt: skip
#: What opening a wheel raises when the wheel is there and damaged (`lacking`, `pins_refusal`): no
#: end record or a bad central directory, a central name that claims UTF-8 and isn't (#1335), an
#: entry that claims a version of the format past zipfile's (Codex round 1 on #1343).
_DAMAGED_OPEN = (zipfile.BadZipFile, UnicodeDecodeError, NotImplementedError)


def _again(name: str) -> str:
    """The remedy for a wheel on the server that deploy.sh must place again, in push_config's
    words (`another_copy`): the one command that does it whatever state the wheel is in (#1462),
    run on a deployer's machine with BOOTSTRAP's `$HOST`, in the release's own worktree (§9,
    §11), without which it stops before it moves anything. The move comes before `--wheel`, since
    `place_wheel` never replaces a wheel it finds, nor records it, and the server half that runs
    is the wheel's release's own, however old. It goes to `releases/`, whose files nothing reads,
    numbered where an earlier one is there. Before it the record's last line is ended, as
    `record` does since 0.2.27: an older one would append the wheel's onto a line cut short,
    which no reader takes; a blank line, which each skips, is all it leaves otherwise. Where that
    fails (a full disk), nothing is moved (Codex rounds 1 and 2 on #1724). A name that deploy.sh
    gives no wheel has no such command."""
    if not (m := _WHEEL.fullmatch(name)):
        return (
            "move it aside, out of /var/lib/zab-admin/releases/wheels/: deploy.sh places no wheel "
            "of that name"
        )
    return (
        "move it aside, then have deploy.sh place and record it again. A deployer's one command "
        f'for both, on their machine (BOOTSTRAP §11): `cd ~/zab-v{m[1]} && ssh -t "$HOST" "echo '
        "| sudo flock /run/zab-admin-deploy.lock tee -a /opt/zab-admin/deploys.jsonl && sudo -u "
        "zab-admin mv --backup=numbered -t /var/lib/zab-admin/releases "
        f'/var/lib/zab-admin/releases/wheels/{name}" && workshop/adminserver/deploy.sh --host '
        f'"$HOST" --etc ~/zab-admin/etc --wheel v{m[1]}`'
    )


def unreadable(wheel: str) -> str:
    """The refusal of a wheel whose `zab/config.py` can't be read, in push_config's words
    (#1166; #1343's review, B1): `lacking`'s for one that opens without it, and
    `actions.adoption_check`'s for one this process can't read or whose file doesn't parse."""
    name = wheel.rsplit("/", 1)[-1]
    return f"cannot read zab/config.py of the wheel {name}: {_again(name)}"


def recorded_sha256(name: str) -> object:
    """The SHA-256 deploy.sh recorded as it last placed the wheel `name` (`place_wheel`'s
    `wheel` line in `DEPLOYS`, #1364), as that line has it, whatever it is, "" for none or null
    (Codex rounds 3 and 4 on #1416: never an older line's in its place, nor read as no line
    naming it); None where no line names it, a wheel placed by
    hand, or no record at all, as push_config's `recorded_sha256` reads it: `not_as_placed`
    refuses it (#1462). A record that is there and can't be read raises its OSError, never read
    as none (round 1)."""
    # Not `RECORDED_PY`'s rule (#1462 item 6), and it needs none: this reads `wheel` records
    # alone, which no reader of bootstrap or upgrade records reads, and the one other reader
    # of them, push_config's `recorded_sha256`, reads them alike.
    # A record an append cut short doesn't parse and is skipped, here as by every reader, and
    # since #1460 it never joins the record after it. Since #1462 item 24, deploy.sh stops such a
    # run before it places the wheel; a wheel an earlier deploy.sh placed before a cut record
    # counts as one placed by hand, unless another whole record names it. The rule's other cases
    # (a `[`, a second `{`, a line that `json.loads` reads from bytes as UTF-16 or past a BOM)
    # are lines deploy.sh never writes.
    try:
        with open(DEPLOYS, "rb") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return None
    found = None
    for line in lines:
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(record, dict) and record.get("event") == "wheel":
            if record.get("wheel") == name:  # none or null is "", no SHA-256 (round 4)
                found = record.get("sha256") or ""
    return found


def not_as_placed(wheel: str) -> str:
    """The refusal of a wheel whose bytes aren't those deploy.sh placed (#1364), or "": checked
    before any member is read, so that every damage is refused, a damaged name in the central
    directory included, which reads as no such member (the review of #1343, N1). A wheel that no
    line of deploy.sh's record names is refused too, whatever its bytes (#1462): one copied by
    hand, or left by a deploy.sh from before 0.2.27, cut before its record. "" where there is no
    file, which the readers say. A record that can't be read, and a wheel with a record that
    can't be read whole, are refused: never passed unchecked to readers that may read enough of
    it (Codex round 1 on #1416)."""
    name = os.path.basename(wheel)
    try:
        recorded = recorded_sha256(name)
    except OSError as exc:
        return _unrecorded(name, exc)
    if recorded is None:
        if not os.path.lexists(wheel):
            return ""
        return (
            f"{name} can't be checked: {DEPLOYS}, deploy.sh's record of the wheels it placed, "
            f"doesn't name it: {_again(name)}"
        )
    if not (isinstance(recorded, str) and _HEX64.fullmatch(recorded)):
        return (
            f"{name} can't be checked: the last line of {DEPLOYS} that records it holds no "
            f"SHA-256: {_again(name)}"
        )
    digest = hashlib.sha256()
    try:
        with open(wheel, "rb") as f:
            if (size := os.fstat(f.fileno()).st_size) > WHEEL_MAX:
                return _too_large(name, size)
            while chunk := f.read(1 << 20):
                digest.update(chunk)
    except FileNotFoundError:
        return ""
    except OSError as exc:
        return _damaged(wheel, f"{type(exc).__name__} reading it")
    if digest.hexdigest() == recorded:
        return ""
    return _damaged(wheel, "its SHA-256 isn't the one deploy.sh recorded as it placed it")


def _too_large(name: str, size: int) -> str:
    """The refusal of a recorded wheel over `WHEEL_MAX` bytes, unread (`not_as_placed`), in
    push_config's words: the release's own size, or a damaged copy's, with the remedy for each
    (Codex round 3 on #1416), as `_too_long` words a member's."""
    return (
        f"{name} is {size} bytes, over the {WHEEL_MAX} a check of a wheel reads. If the "
        "release's own wheel is that large, give the fleet a smaller release; if not, this copy "
        f"is damaged: {_again(name)}"
    )


def _unrecorded(name: str, exc: OSError) -> str:
    """The refusal of a wheel whose record can't be read (`not_as_placed`), in push_config's
    words: deploy.sh's `record` leaves the file root's, mode 0644."""
    return (
        f"{name} can't be checked: {DEPLOYS}, deploy.sh's record of the wheels it placed, can't "
        f"be read ({type(exc).__name__}): make it readable as deploy.sh leaves it, root's, mode "
        f'0644 (where its mode is the cause, a deployer runs `ssh -t "$HOST" sudo chmod 0644 '
        f"{DEPLOYS}`), then try again"
    )


def _uncompiled(name: str, raw: bytes) -> ast.Module | str:
    """`raw` parsed as Python compiles and imports it, from its bytes (#1364): a UTF-8 BOM, a
    coding declaration and what each allows; or the release's own refusal of it, in push_config's
    words (`compiled`): a syntax error, the compiler's too (a `return` outside a function), a null
    byte, bytes its encoding doesn't decode, a BOM with another declared encoding, nesting too
    deep for the parser."""
    try:  # the parser's tree, then the compiler's own checks of it (Codex round 1 on #1416),
        tree = ast.parse(raw)  # whose code object is dropped, never run: `DYNAMIC_ALLOWED`
        compile(tree, "<unknown>", "exec", dont_inherit=True)  # in test_admin_imports.py
        return tree
    except SyntaxError as exc:
        why = f"doesn't parse: {exc}"
    except (RecursionError, MemoryError):  # too complex to parse (Codex round 4 on #1250)
        why = "doesn't parse: too complex"
    except ValueError as exc:
        why = f"doesn't parse: {exc}"
    return f"the release's zab/{name}: {why}: give the fleet a release whose zab/{name} parses"


def _blank(raw: bytes) -> bool:
    """A file of whitespace alone, after a UTF-8 BOM: a release without pins, as push_config
    reads one (`blank`)."""
    return not raw.removeprefix(codecs.BOM_UTF8).strip()


def _damaged(wheel: str, why: str) -> str:
    """The refusal of a damaged copy of the wheel at `wheel` (`why`, in words), with the remedy:
    `place_wheel` never replaces a version's wheel, so it is moved aside first."""
    name = wheel.rsplit("/", 1)[-1]
    return f"{name} is damaged ({why}): {_again(name)}"


#: The methods whose reads zipfile bounds by the bytes asked for in every supported Python:
#: stored, and deflate, whose inflation it passes that bound. An LZMA or bzip2 chunk it
#: decompresses whole, however much that makes, before it cuts it to the size the header lists,
#: in the CPython releases read for this (3.12.13, 3.13.14, 3.14.6), though later patch releases
#: may bound those too (Codex round 5 on #1250, rounds 1 and 3 on #1262). No release's build
#: uses another method: hatchling deflates every member.
_BOUNDED = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)


class _Over(Exception):
    """A wheel's member over `_CONFIG` bytes (`_member`), with the size its header lists."""

    def __init__(self, size: int) -> None:
        super().__init__(size)
        self.size = size


class _Unbounded(Exception):
    """A wheel's member in a method not in `_BOUNDED` (`_member`), with why, in words."""


def _member(whl: zipfile.ZipFile, name: str) -> bytes:
    """The bytes of `whl`'s member `name`, whole, checked before it is opened (#1258):
    `_Unbounded` for a method not in `_BOUNDED`, whose header's sizes would bound nothing;
    `_Over` where the size its header lists is over `_CONFIG`. A header that understates the
    size is read only to the size it lists: a bounded read, whose CRC fails (`_DAMAGED`) unless
    the header's CRC is that of the bytes read (Codex round 2 on #1262). The compressed size
    bounds nothing either way: a valid deflate stream can be many times its output (round 1),
    and is read a chunk at a time."""
    info = whl.getinfo(name)
    if info.compress_type not in _BOUNDED:
        method = zipfile.compressor_names.get(info.compress_type, f"method {info.compress_type}")
        raise _Unbounded(f"its {name} is compressed with {method}, which no release's build uses")
    if info.file_size > _CONFIG:
        raise _Over(info.file_size)
    with whl.open(info) as f:
        raw = f.read(_CONFIG + 1)
    if len(raw) > _CONFIG:  # zipfile stops at the listed size; any reader past it, never cut
        raise _Over(len(raw))
    return raw


def _too_long(wheel: str, member: str, size: int, what: str, then: str = "") -> str:
    """The refusal of a wheel whose `member` it lists at `size` bytes, over `_CONFIG` (#1258).
    The size may be the release's own, which another copy of its wheel doesn't change (as for
    one that isn't UTF-8: round 4 on #1250), or a damaged copy's (Codex round 2 on #1262): the
    refusal names it, and the remedy for each, with how to tell them apart. No release's file
    is anywhere near the cap."""
    name = wheel.rsplit("/", 1)[-1]
    return (
        f"{name} lists its {member} at {size} bytes, over the {_CONFIG} the bot reads to check "
        f"its {what}. If the release's own src/{member} is that long, give the fleet a release "
        f"whose {member} fits{then}; if not, this copy is damaged: {_again(name)}"
    )


def lacking(wheel: str) -> frozenset[str] | None:
    """The keys of `FIELDS` that the release in `wheel` lacks, read from its `zab/config.py` as
    push_config.py reads it (`config_fields`: its classes' annotated fields, no import); None
    when there is no such wheel (an OSError opening it): then by the version. ValueError, in
    push_config's words, when the wheel's bytes aren't those deploy.sh placed (`not_as_placed`,
    #1364), or it is there but doesn't open (`_DAMAGED_OPEN`, #1335), or opens and lists no
    `zab/config.py`, which every release has, so a damaged copy (`unreadable`, #1343's review,
    B1), or the member is listed but doesn't open or read back (`_DAMAGED`), or is in a method
    no release's build uses (`_Unbounded`): a damaged wheel; or when it is over `_CONFIG` bytes,
    never cut and read as lacking the fields past the cut (`_member`, `_too_long`); or when the
    release's own `zab/config.py` doesn't parse as Python compiles it (`_uncompiled`, #1364),
    which a plan read by the version before. `record` refuses it, so that a plan is refused, or
    goes STALE at its rebuild, before any step (Codex rounds 21 to 23 on #1153, round 7 on
    #1160)."""
    if refused := not_as_placed(wheel):
        raise ValueError(refused)
    try:
        whl = zipfile.ZipFile(wheel)
    except OSError:
        return None
    except _DAMAGED_OPEN as exc:  # read by the version before #1335, or a bare codec error
        raise ValueError(_damaged(wheel, f"{type(exc).__name__} opening it")) from None
    with whl:
        if "zab/config.py" not in whl.namelist():  # refused at the plan, as push_config does
            raise ValueError(unreadable(wheel))
        try:
            raw, why = _member(whl, "zab/config.py"), ""
        except _Over as over:
            raise ValueError(_too_long(wheel, "zab/config.py", over.size, "settings")) from None
        except _Unbounded as exc:
            why = str(exc)
        except _DAMAGED as exc:
            why = f"{type(exc).__name__} reading its zab/config.py"
    if why:
        raise ValueError(_damaged(wheel, why))
    tree = _uncompiled("config.py", raw)
    if isinstance(tree, str):
        raise ValueError(tree)
    fields = {
        node.name: {n.target.id for n in node.body
                    if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)}
        for node in tree.body if isinstance(node, ast.ClassDef)
    }  # fmt: skip
    return frozenset(
        key for key, (cls, name, _) in FIELDS.items() if name not in fields.get(cls, ())
    )


#: push_config.py's reading of a release's `zab/pins.py` (`release_pins`, through
#: `agent_clis.read_pins` and `Pins`, then `release_models`), which a test holds equal to its own
#: (#1218): the four strings, and the one that a release before v0.2.27 lacks (#1413); each pin's
#: and digest's shape, and each default model's name.
_PINS = ("CODEX_VERSION", "CODEX_PACKAGE_SHA256", "CLAUDE_VERSION", "CLAUDE_SHA256")
_LATER = "CODEX_BIN_SHA256"
_PIN = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MODELS = ("CODEX_MODEL", "CLAUDE_MODEL")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,99}")


def pins_refusal(wheel: str) -> str:
    """Why push_config.py refuses the release in `wheel` for its `zab/pins.py`, in its words
    (`the release's zab/pins.py: …`), or "". It refuses only once an `!adopt-spare` has
    retagged its spare, so `actions.adoption_check` reads the file first, as `lacking` reads
    `zab/config.py` (#1218, the review of #1225). No such file, or an empty one, is a release
    without pins, which push_config takes; one listed that doesn't open or read back (a bad
    CRC included, which push_config refuses too, #1299), or is in a method no release's build
    uses (`_member`), is a damaged wheel (Codex on #1250, round 1 on #1262), and so is a wheel
    that doesn't open (#1335), or whose bytes aren't those deploy.sh placed (`not_as_placed`,
    #1364). One that doesn't parse as Python compiles it (`_uncompiled`, #1364), from bytes its
    encoding doesn't decode to nesting too deep, is refused as the release's (round 4 on #1250),
    as push_config refuses it: another copy of the same release is no better. One over
    `_CONFIG` bytes, by the size its header lists, before it is opened (`_member`, #1258), may
    be either: its refusal names both remedies (`_too_long`, round 2 on #1262)."""
    if refused := not_as_placed(wheel):
        return refused
    try:
        whl = zipfile.ZipFile(wheel)
    except (OSError, *_DAMAGED_OPEN) as exc:  # `lacking` opened it a moment before
        # "" only for a wheel read through: never a retag unchecked (Codex round 3 on #1250)
        return _damaged(wheel, f"{type(exc).__name__} opening it")
    with whl:
        if "zab/pins.py" not in whl.namelist():
            return ""  # a release without pins (`artifact_file`)
        try:
            raw = _member(whl, "zab/pins.py")
        except _Over as over:  # before decoding, never cut, which could split a character
            return _too_long(wheel, "zab/pins.py", over.size, "pins", ", then adopt")
        except _Unbounded as exc:
            return _damaged(wheel, str(exc))
        except _DAMAGED as exc:
            return _damaged(wheel, f"{type(exc).__name__} reading its zab/pins.py")
    said = "the release's zab/pins.py: "
    tree = _uncompiled("pins.py", raw)
    if isinstance(tree, str):
        return tree
    if _blank(raw):
        return ""
    found: dict[str, str] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in (*_PINS, _LATER)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            found[node.targets[0].id] = node.value.value
    want = (*_PINS, _LATER) if _LATER.encode() in raw else _PINS
    if missing := [key for key in want if key not in found]:
        return f"{said}has no string {', '.join(missing)}"
    for key in ("CODEX_VERSION", "CLAUDE_VERSION"):
        if not _PIN.fullmatch(found[key]):
            return f"{said}not a pinned version: {found[key]!r}"
    for key in ("CODEX_PACKAGE_SHA256", "CLAUDE_SHA256", _LATER):
        if key in found and not _SHA256.fullmatch(found[key]):
            return f"{said}not a SHA-256: {found[key]!r}"
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in _MODELS
        ):
            value = node.value.value if isinstance(node.value, ast.Constant) else None
            if not isinstance(value, str) or not _MODEL.fullmatch(value):
                return f"{said}{node.targets[0].id} is not a model name"
    return ""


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
            # the plan whose record gave the row the value, which an adoption may have
            # inherited from the rollout that named it (Codex on #1157, #1166)
            f"`{key}={value}` on {', '.join(named)} (recorded for "
            f"{'this row' if len(named) == 1 else 'these rows'} by {plan}; {by} recorded the "
            "default)"
            for (key, value, plan, by), named in back.items()
        ) + BACK)  # fmt: skip
    return out


def not_passed_on(
    given: Mapping[str, str], got: Resolved, defaults: Mapping[str, str],
    workshop: Mapping[str, str] | None, asked: Mapping[str, str], out: str, command: str,
    wheel: str,
) -> list[str]:  # fmt: skip
    """The line of a plan of `command`, a rollout of `all` that leaves out `out`, rows still in the
    workshop, on each of the five that it leaves unnamed and its rows share, but that won't be the
    workshop's (#1559, `fleet.Ledger._applied`): what a VM launched or adopted later gets instead,
    and the command that would pass it on. None for a value that the workshop's record has, or that
    the last rollout of `all` to name it asked for (`asked`), which the ledger then records; nor
    for the default where a later VM gets the same; nor for one that no command could name, the
    release rolled out refusing it (`refusals`, from `wheel`). `workshop`: None where its record
    doesn't read back. A second line on a value that so stays the workshop's and that the release
    refuses: each later VM is refused with it (Codex round 1 on #1703)."""
    release, held, again, stuck = command.split()[1], [], [], []
    never = refusals(release, wheel)[1]  # once: the plan is built on the bot's event loop
    for key in (k for k in KEYS if k not in given):
        value, was = got.base.get(key), (workshop or {}).get(key)
        stays = was is not None and (value is None or value != asked.get(key))
        if refused := stays and (key, was) in never:
            stuck.append(f"`{key}={was}`")
        if value is None and (was is None or any(key in named for named in got.rows.values())):
            continue  # its rows differ, or a later VM follows the default as they do
        mine = value or defaults[key]
        if mine == was or (key, mine) in never:
            continue
        if value is not None and value == asked.get(key):
            continue
        if workshop is None:
            gets = "none: the workshop's record doesn't read back"
        elif refused:
            gets = f"none: {release} refuses the workshop's, `{was}`"
        elif was is not None:
            gets = f"the workshop's, `{was}`"
        else:
            now = f"now `{mine}` too" if mine == defaults[key] else f"`{defaults[key]}`"
            gets = f"the release's default, {now}"
        held.append(f"`{key}={mine}`{', the default' * (not value)} (such a VM gets {gets})")
        again.append(f"`{command} {key}={mine}`")
    one, lines = len(held) == 1, []
    if held:
        lines.append(
            f"**Not passed on** (#1559): `all` leaves out {out}, so "
            + ("this setting, which every row it names has, isn't" if one else
               "these settings, which every row it names has, aren't")
            + f" passed on to a VM launched or adopted later: {'; '.join(held)}. To pass "
            f"{'it' if one else 'one'} on, name it with `all`, to the workshop's own bot: "
            f"{', '.join(again)}."
        )  # fmt: skip
    if stuck:
        lines.append(
            f"**A later VM is refused {release}** (#1559): `all` leaves out {out}, so the workshop "
            f"keeps {' and '.join(stuck)}, which {release} doesn't act on, and `!adopt-spare`, or "
            "a bare `!rollout` of a VM launched later, is refused. To end that, roll out to `all` "
            "a release that does."
        )
    return lines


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
        if refused is None:  # the check failed: what adoption writes isn't known (#1166)
            return [*out, f"**A spare gets** the workshop's: {named}; the others not known:"
                    " the bot couldn't check !adopt-spare."]  # fmt: skip
        # the values adoption writes, as its check computed them, not the release's own
        # (Codex round 7 on #1160: a v0.2.22 fleet's spare gets today's `last`, `medium`)
        rest = ", ".join(f"`{k}={v}`" for k, v in (defaults or {}).items() if k not in workshop)
        other = f"every other as `!adopt-spare` writes it: {rest}" if rest else ""
        other = other or ("every other its release's default" * (len(workshop) < len(KEYS)))
        out.append(f"**A spare gets** the workshop's: {'; '.join(filter(None, (named, other)))}.")
    return out


#: The words for a value a VM reports that isn't one of its setting's (`on_vm`).
UNREADABLE = "unreadable"
#: A value a VM may run with that no rollout gives, set on it by hand (`raw_log_mode`).
BY_HAND = {"raw-log": ("content",)}
#: status.py's states of a VM it read nothing from.
_DOWN = ("stopped", "stopping", "starting", "unreachable")
_Found = dict[tuple[str, ...], list[str]]  # (setting, values) → the rows that have them


@dataclass(frozen=True, slots=True)
class OnVm:
    """What one status read says of a VM's five (#1163): `running`, those its bridge runs with, a
    value of the setting's, or `UNREADABLE`, which is neither agreement nor a difference (SPEC
    §13.1: a null, as without a Claude backend); `file`, its config's, less any that don't read;
    `chosen`, the `unmentioned` its participant chose, which its store has whatever its bridge
    does (Codex round 3 on #1701), or "": none, or none read, as where the bridge's state isn't
    (round 5). Or `why` it can't be compared."""

    why: str = ""
    running: Mapping[str, str] = field(default_factory=dict)
    file: Mapping[str, str] = field(default_factory=dict)
    chosen: str = ""


def _checked(key: str, value: object) -> str:
    """`value` where it is one a VM may have for `key`, a constant of this module; else that
    it is `UNREADABLE`, never the VM's own text."""
    known = (*VALUES[key], *BY_HAND.get(key, ()))
    return value if isinstance(value, str) and value in known else UNREADABLE


def on_vm(vm: object) -> OnVm:
    """`OnVm` of one VM of `status.py --json`, whatever it holds: the VM's owner writes what it
    reports, so nothing of it is kept but a setting's own values, and nothing is raised."""
    if not isinstance(vm, Mapping):
        return OnVm("not read")
    state = vm.get("bridge")
    if state is None:  # no VM yet, or `systemctl is-active` printed nothing, whatever else it gave
        return OnVm("its bridge's state not read")
    if state in _DOWN:
        return OnVm(f"not read, {state}")
    said = vm.get("settings")
    chosen = said.get("chosen") if isinstance(said, Mapping) else None
    rule = chosen.get("unmentioned") if isinstance(chosen, Mapping) else None
    choice = rule if isinstance(rule, str) and valid("unmentioned", rule) else ""
    if not (isinstance(state, str) and (state == "active" or state.startswith("active, "))):
        # `running` is then the last ready bridge's, not what the VM runs with
        return OnVm("its bridge not active", chosen=choice)
    if not isinstance(said, Mapping):
        return OnVm("no report of its settings, which zab gives from 0.2.27 on")
    running, file = said.get("running"), said.get("file")
    if not isinstance(running, Mapping):  # a bridge older than the zab installed beside it
        return OnVm("its running bridge reports none", chosen=choice)
    config = file if isinstance(file, Mapping) else {}
    ran = {k: _checked(k, running.get(k)) for k in KEYS}
    if set(ran.values()) == {UNREADABLE}:
        return OnVm("its settings unreadable", chosen=choice)
    return OnVm(
        running=ran,
        file={k: v for k in KEYS if (v := _checked(k, config.get(k))) != UNREADABLE},
        chosen=choice,
    )


def on_vms(answer: object, rows: Sequence[str]) -> dict[str, OnVm]:
    """Each of `rows` → its `OnVm` in `answer`, `status.py --json`'s (None: no answer read)."""
    vms = answer.get("vms") if isinstance(answer, Mapping) else None
    by: dict[str, object] = {}
    for vm in vms if isinstance(vms, list) else ():
        if isinstance(vm, Mapping) and isinstance(slug := vm.get("slug"), str):
            by.setdefault(slug, vm)
    return {row: on_vm(by.get(row)) for row in rows}


def _read(vm: OnVm) -> dict[str, str]:
    """Its bridge's settings that read, the only ones compared (Codex round 2 on #1701)."""
    return {key: value for key, value in vm.running.items() if value != UNREADABLE}


def _apart(seen: Mapping[str, OnVm], *, rollout: bool = False) -> list[str]:
    """The lines on what no comparison with the record says: the rows, and the settings of the
    others, not compared, never taken to match; a config its bridge doesn't run with yet; and
    every `unmentioned` a participant chose that `on_vm` has, the default's own value too: no
    rollout and no restart rewrites it, so no line may read as if one did (rounds 1, 3 and 4 on
    #1701), nor that a release before `ABSENT`'s, which doesn't read it, uses it (round 6).
    `rollout`: in a plan, which says what it does with the others."""
    why: dict[str, list[str]] = {}
    waiting: _Found = {}
    chosen: dict[str, list[str]] = {}
    unread: dict[tuple[str, ...], list[str]] = {}  # settings → the rows where they don't read
    for row, vm in seen.items():
        if vm.chosen:
            chosen.setdefault(vm.chosen, []).append(row)
        if vm.why:
            why.setdefault(vm.why, []).append(row)
            continue
        ran = _read(vm)
        if lack := tuple(key for key in KEYS if key not in ran):
            unread.setdefault(lack, []).append(row)
        for key, value in vm.file.items():
            if value != ran.get(key, value):
                waiting.setdefault((key, value, ran[key]), []).append(row)
    out = []
    writes = "; this rollout writes its values on each that it reaches"
    after = (
        "This rollout writes its own values there."
        if rollout
        else "A restart of the bridge puts it in effect; for `raw-log`, `zab service install`, as "
        "a rollout runs it."
    )
    if why:
        out.append(
            f"**Not compared** (each may differ{writes * rollout}): "
            + "; ".join(f"{', '.join(rows)} ({said})" for said, rows in why.items()) + "."
        )  # fmt: skip
    if unread:
        out.append(
            f"**Unreadable, so not compared** (each may differ{writes * rollout}): "
            + "; ".join(f"{', '.join(f'`{key}`' for key in keys)} on {', '.join(rows)}"
                        for keys, rows in unread.items()) + "."
        )  # fmt: skip
    if waiting:
        edited = [
            row for (key, *_), rows in waiting.items() if key == "unmentioned" for row in rows
        ]
        if own := [row for row in edited if seen[row].chosen]:
            after += (f" On {', '.join(own)}, `unmentioned` is only the default: the participant "
                      "has a choice of their own, below.")  # fmt: skip
        out.append("**In the config, not in effect yet:** " + "; ".join(
            f"`{key}={value}` on {', '.join(rows)} (its bridge runs with `{now}`)"
            for (key, value, now), rows in waiting.items()
        ) + f". {after}")  # fmt: skip
    if chosen:
        out.append("**Chosen by the participant** (their DM `!unmentioned`, which no rollout "
                   "rewrites, and which zab from 0.2.19 on uses while `multi-party` is on): "
                   + "; ".join(
            f"`unmentioned={value}` on {', '.join(rows)}" for value, rows in chosen.items()
        ) + ".")  # fmt: skip
    return out


def _readable(vms: Iterable[OnVm]) -> str:
    """What bounds a claim that nothing differs on `vms`, where a setting of theirs isn't read."""
    return " in the settings that read" * any(len(_read(vm)) < len(KEYS) for vm in vms)


def _of(n: int, total: int) -> str:
    return f"{n} of the {total} rows read" if total > 1 else "the row read"


def compared(seen: Mapping[str, OnVm], kept: Mapping[str, Mapping[str, Setting]]) -> list[str]:
    """`!status`'s lines on what the VMs run with (#1163), `seen` by the read just made, beside
    the record: first the rows that differ, or that none does; those not compared; the rest
    (`_apart`); and what a VM without a record runs with. It changes no record."""
    read = {row: vm for row, vm in seen.items() if not vm.why}
    known = [row for row in read if row in kept]
    differ: _Found = {}
    unknown: _Found = {}
    for row, vm in read.items():
        for key, value in _read(vm).items():
            if row not in kept:
                unknown.setdefault((key, value), []).append(row)
            elif value != (was := kept[row][key].value):
                differ.setdefault((key, value, was), []).append(row)
    out = []
    if differ:
        n = len({row for rows in differ.values() for row in rows})
        verb = "differs" if n == 1 else "differ"
        among = _of(n, len(known)) + " with a record" * (len(known) < len(read))
        out.append(f"**On the VMs** (read now, #1163): {among} {verb} from the "
                   "record: " + "; ".join(
            f"`{key}={value}` (recorded `{was}`) on {', '.join(rows)}"
            for (key, value, was), rows in differ.items()
        ) + ".")  # fmt: skip
    elif known:
        but = _readable(read[row] for row in known)
        have = f"the {len(known)} rows read with a record have" if known[1:] else f"{known[0]} has"
        out.append(f"**On the VMs** (read now, #1163): {have} what the record says{but}.")
    out += _apart(seen)
    if unknown:
        bare = [row for row in read if row not in kept]
        out.append(f"**On the VMs without a record,** {', '.join(bare)}: " + ", ".join(
            f"`{key}={value}`" + f" on {', '.join(rows)}" * (len(rows) < len(bare))
            for (key, value), rows in sorted(unknown.items(), key=lambda had: KEYS.index(had[0][0]))
        ) + ".")  # fmt: skip
    return out


def _takes(release: str, key: str, value: str) -> bool:
    """Whether a `!rollout` of `release` takes `key=value`: the grammar's, and one that release
    acts on, by its version alone (`record`): that rollout's own plan reads its wheel."""
    try:
        record({"": {key: value}}, release, steps_first=True)
    except ValueError:
        return False
    return valid(key, value)


def overwritten(
    seen: Mapping[str, OnVm], kept: Mapping[str, Mapping[str, Setting]],
    settings: Mapping[str, Any], *, release: str = "", if_idle: bool = False,
) -> list[str]:  # fmt: skip
    """A rollout plan's lines on what the VMs run with (#1163), `seen` by the plan's status read:
    each value that the rollout, whose `settings` are its record's (`record`), overwrites and
    that its note, made from the record alone (`notes`), doesn't say; how to keep one, with
    `release` (none in a part of a plan of every workshop, whose bot takes no such command), the
    `if-idle` of this one (else it could interrupt a VM this one skips) and a value that release
    takes (`record`; Codex round 1 on #1701); then `_apart`'s. Shown, never hashed: the apply
    doesn't read the VMs again (ADMIN §2.4)."""
    read = {row: vm for row, vm in seen.items() if not vm.why}
    over: _Found = {}
    keep = ""
    for row, vm in read.items():
        for key, value in _read(vm).items():
            gives = settings["rows"].get(row, {}).get(key, settings["defaults"][key])
            was = kept[row][key].value if row in kept else ""
            if value in (gives, was):  # nothing to overwrite, or a change the note has
                continue
            over.setdefault((key, value, gives, was), []).append(row)
            if release and not keep and _takes(release, key, value):
                keep = f"`!rollout {release} {row} {key}={value}{' if-idle' * if_idle}`"
    head = "**On the VMs** (read for this plan, not hashed, #1163): this rollout"
    skips = " A VM that `if-idle` skips keeps what it has." * if_idle
    out = []
    if over:
        n = len({row for rows in over.values() for row in rows})
        out.append(f"{head} also overwrites, on {_of(n, len(read))}: " + "; ".join(
            f"`{key}` {value} → {gives} on {', '.join(rows)} "
            f"({f'recorded `{was}`' if was else 'no record'})"
            for (key, value, gives, was), rows in over.items()
        ) + "." + f" To keep a VM's own value, name it for its row after this rollout: {keep}."
            * bool(keep) + skips)  # fmt: skip
    elif read:
        out.append(f"{head} overwrites nothing on {_of(len(read), len(read))} beyond the changes "
                   f"from the record{_readable(read.values())}.{skips}")  # fmt: skip
    return out + _apart(seen, rollout=True)


def launch_note(
    rows: Sequence[str], kept: Mapping[str, Mapping[str, Setting]],
    workshop: Mapping[str, str] | None,
) -> list[str]:  # fmt: skip
    """`!launch`'s line on the five (#1559), for those of `rows` (`actions.new_vms`, by the
    roster) that have a record: a new VM starts from the workshop's, a row whose VM `launch.py`
    finds and records again keeps its own, and each value named for the row that the workshop's
    isn't, to name again if it is still wanted. None without such a row."""
    had = [row for row in rows if row in kept]
    if not had:
        return []
    own = {
        row: [f"`{key}={s.value}`" for key, s in kept[row].items()
              if s.named and (workshop or {}).get(key) != s.value]
        for row in had
    }  # fmt: skip
    again = "; ".join(f"{row} {' '.join(words)}" for row, words in own.items() if words)
    return [
        f"**Settings** (#1559): a new VM that this launch gives {', '.join(had)} starts from the "
        "workshop's, not from those the row had before; if it finds the row's VM already there "
        "instead, the row keeps its own."
        + f" To keep one of these either way, name it in the row's first rollout: {again}."
        * bool(again)
    ]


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


def refusals(
    release: object, wheel: str | None, *, steps_first: bool = False
) -> tuple[frozenset[str] | None, set[tuple[str, str]]]:
    """The keys the release in `wheel` lacks (`lacking`), and each value, `(key, value)`, that
    `record` refuses for it, which its docstring names."""
    lacks, at = lacking(wheel) if wheel else None, _version(release)
    absent = {"multi-party": ("on",), "steer": ("on",), "unmentioned": VALUES["unmentioned"]}
    # a wheel it can't read: by version, where steps come before push_config's own refusal,
    # an `!adopt-spare`'s (Codex round 7 on #1153); a rollout's dry run refuses it first
    missing = lacks
    if missing is None and steps_first and at is not None:
        missing = frozenset(key for key, since in ABSENT.items() if at < (*since, _FINAL))
    refused = {(key, value) for key in missing or () for value in absent.get(key, ())}
    refused |= {kv for kv, since in UNREAD.items() if at is not None and at < (*since, _FINAL)}
    return lacks, refused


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
    lacks, refused = refusals(release, wheel, steps_first=steps_first)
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
