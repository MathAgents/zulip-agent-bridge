#!/usr/bin/env python3
"""Say which rows still hold a bot key that no longer works (#1489; BOOTSTRAP §17 step 7).

    sudo -H -u zab-admin /opt/zab-admin/current/.venv/bin/python -E -s -B -u \\
        /opt/zab-admin/current/workshop/admin/check_keys.py

A deployer runs it on the admin server once every workshop had its `!provision zulip`, its
`!waker on` and its `!rollout` after `regenerate_bots.py` gave every bot a new key: between them
the three write every copy of a row's keys, and nothing else says that one was forgotten. It reads,
and changes nothing.

**What it compares.** One `GET /bots` with the provisioner's key gives the current key of every
active bot it owns. For each row of each workshop of `admin.toml`, it compares with them the key in
- `out/<slug>/{codex,claude}.zuliprc`, which `!provision zulip` writes;
- the waker's copies, for a row whose waker is on, which `!waker on` writes, and a `!rollout` too;
- the VM's `~/.config/zab/{codex,claude}.zuliprc`, which `!rollout` writes: over SSH, by the
  files' SHA-256 against those of `out/`, so no key leaves the VM or the server.
No key is sent to Zulip but the provisioner's own, and none is printed.

**What it says.** A line for each row with a copy that isn't current, and the commands that
write it again:
- `current`: the key Zulip gives now;
- `DEAD`: another key than the one Zulip gives for that bot now;
- `not listed`: no active bot of the provisioner's has the file's e-mail (it is deactivated, or
  another account owns it), so this can't tell whether the key works;
- `missing` or `unreadable`, the file; `not as out/`, a VM's file; `off`, the row's waker.
A row with neither a VM nor a waker entry, whose keys are missing or not listed, is left out: it
was never provisioned, or `!retire` ended it. One with a waker entry left needs only `!waker off`.
Then a line for each workshop, which names the rows with a VM whose waker is off: that counts
against no row, since it may be off on purpose, but after a server was rebuilt it is on for none
until its `!waker on`.

**What it can't see.** A VM that is stopped, can't be reached or doesn't give its files' digests
(`not seen`). A bridge or a waker that wasn't restarted since its file was written, which
`!rollout` and `!waker on` do themselves.
Whether the waker names the row's present VM: that is no key, and the waker checks it itself
(SPEC §13.4). A bot whose name or e-mail someone changed (BOOTSTRAP §17 step 7).

It exits 0 only when every copy of every row was seen and is current, 1 when some row isn't, and
2 when it can't read `admin.toml`, a roster, the waker's config or `GET /bots`.
"""

from __future__ import annotations

import argparse
import hashlib
import pathlib
import re
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import httpx

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from admin_common import (
    Addresses,
    Runner,
    first_line,
    format_table,
    found,
    host_of,
    instance_of,
    keys_dir,
    load_roster,
    load_zuliprc,
    lookup,
    run_parallel,
    slug_of,
    ssh_argv,
    subprocess_runner,
)
from push_waker import _NAME_RE
from zulip_provision import BOT_KINDS, ZulipAdmin, ZulipAdminError

CURRENT, DEAD, NOT_LISTED = "current", "DEAD", "not listed"
MISSING, UNREADABLE, OFF = "missing", "unreadable", "off"
NO_VM, NOT_SEEN, NOT_AS_OUT = "no VM", "not seen", "not as out/"
#: Run on the VM as `agent`, whose files they are: a fixed literal. A missing file is said on
#: stderr, and the others' lines are still printed, `/dev/null`'s (`WHOLE`) last: an answer
#: without that one was cut off, or `sudo` was refused, and shows no file to be missing.
DIGESTS_CMD = "cd / && sudo -u agent sha256sum " + " ".join(
    [*(f"/home/agent/.config/zab/{kind}.zuliprc" for kind in BOT_KINDS), "/dev/null"]
)
WHOLE = f"{hashlib.sha256().hexdigest()}  /dev/null"
_DIGEST = re.compile(r"([0-9a-f]{64})  /home/agent/\.config/zab/(codex|claude)\.zuliprc")


def state(path: pathlib.Path, keys: Mapping[str, str]) -> str:
    """Whether the zuliprc at `path` holds its bot's current key (`keys`: e-mail → key)."""
    try:
        if not found(path):
            return MISSING
        _, email, key = load_zuliprc(str(path))
    except (OSError, ValueError):
        return UNREADABLE
    now = keys.get(email.strip().casefold())
    return NOT_LISTED if now is None else CURRENT if now == key.strip() else DEAD


def cell(states: Mapping[str, str]) -> str:
    """The two bots' states: one word where they agree."""
    if len(set(states.values())) == 1:
        return next(iter(states.values()))
    return ", ".join(f"{kind} {word}" for kind, word in states.items())


@dataclass(slots=True)
class Row:
    workshop: str
    slug: str
    out: dict[str, str]
    waker: dict[str, str]
    vm: dict[str, str]
    why: str = ""  # why its VM wasn't seen

    @property
    def ended(self) -> bool:
        """Whether the row was never provisioned, or `!retire` ended it (module doc)."""
        return cell(self.vm) == NO_VM and set(self.out.values()) <= {MISSING, NOT_LISTED}

    @property
    def held(self) -> bool:
        """Whether the row is one to report on at all (module doc)."""
        return not (self.ended and cell(self.waker) == OFF)

    @property
    def current(self) -> bool:
        return (
            cell(self.out) == CURRENT
            and cell(self.waker) in (CURRENT, OFF)
            and cell(self.vm) in (CURRENT, NO_VM)
        )

    def commands(self) -> str:
        """What writes its copies again, in the order they are sent. Without a VM, `!waker on` is
        refused, and `!waker off` removes the waker's copies: all that is left of an ended row."""
        if self.ended:
            return f"!waker off {self.slug}"
        out = [] if cell(self.out) == CURRENT else [f"!provision zulip {self.slug}"]
        if cell(self.waker) not in (CURRENT, OFF):
            out.append(f"!waker {'off' if cell(self.vm) == NO_VM else 'on'} {self.slug}")
        if cell(self.vm) == NOT_SEEN:  # `why`, under the table, isn't always a stopped VM
            out.append(f"see below: !start {self.slug} if it is stopped; then run this again")
        elif cell(self.vm) not in (CURRENT, NO_VM):
            out.append(f"!rollout <the release it runs> {self.slug}")
        return "; ".join(out)


def on_vm(
    row: Mapping[str, str],
    out: Mapping[str, str],
    files: Mapping[str, pathlib.Path],
    runner: Runner,
    known_hosts: str,
    addresses: Addresses | None,
) -> tuple[dict[str, str], str]:
    """The states of the VM's two files, and why they weren't seen: `out/`'s own state where a
    file is the same as there, else `not as out/`. The VM's answer is only matched, never shown."""
    if not instance_of(row) and not (row.get("ip") or "").strip():
        return dict.fromkeys(BOT_KINDS, NO_VM), ""
    try:
        host = host_of(row, addresses)
    except ValueError as exc:
        return dict.fromkeys(BOT_KINDS, NOT_SEEN), first_line(str(exc))
    res = runner(ssh_argv(host, DIGESTS_CMD, known_hosts=known_hosts), timeout_s=60)
    lines = res.stdout.splitlines()
    if WHOLE not in lines:  # its stderr could be the VM's words, a key among them: never shown
        why = {-1: "no answer in time", 255: "ssh couldn't connect, or was cut off"}
        unread = why.get(res.exit_code, "its files' read as `agent` failed there")
        return dict.fromkeys(BOT_KINDS, NOT_SEEN), unread
    said = {m[2]: m[1] for m in map(_DIGEST.fullmatch, lines) if m}
    states = {}
    for kind in BOT_KINDS:
        try:
            same = said.get(kind) == hashlib.sha256(files[kind].read_bytes()).hexdigest()
        except OSError:
            same = False
        states[kind] = MISSING if kind not in said else out[kind] if same else NOT_AS_OUT
    return states, ""


def waker_files(config: pathlib.Path, workshop: str) -> dict[str, pathlib.Path]:
    """The waker's zuliprcs of the workshop's opted-in bots, by the bot's name. ValueError for a
    workshop without its name, or two bots of one name, whichever workshop's, which the waker
    refuses too: such an entry would be passed over here, and its rows' waker read as off, or as
    another copy."""
    if not found(config):  # one that can't be read raises: never taken for a waker that is off
        return {}
    entries = tomllib.loads(config.read_text(encoding="utf-8")).get("workshop", [])
    if not isinstance(entries, list) or not all(isinstance(w, dict) for w in entries):
        raise ValueError(f"{config}: `workshop` isn't a list of tables")
    if not all(isinstance(w.get("name"), str) and _NAME_RE.fullmatch(w["name"]) for w in entries):
        raise ValueError(f"{config}: a workshop's `name` is missing or malformed")
    bots = [w.get("bots", []) for w in entries]
    if not all(isinstance(b, list) and all(isinstance(one, dict) for one in b) for b in bots):
        raise ValueError(f"{config}: a workshop's `bots` isn't a list of tables")
    names = [str(b["name"]) for some in bots for b in some]
    if len(set(names)) < len(names):  # in two workshops too, as the waker's loader has it
        raise ValueError(f"{config}: two of its `bots` have one name")
    mine = [b for w in entries if w["name"] == workshop for b in w.get("bots", [])]
    return {str(b["name"]): pathlib.Path(str(b["zuliprc"])) for b in mine}


def check(
    ws: Any, keys: Mapping[str, str], waker: pathlib.Path, runner: Runner, parallel: int
) -> list[Row]:
    """One workshop's rows (`zab.admin.config.Workshop`), those with nothing to report on aside."""
    rows = load_roster(ws.roster)
    opted = waker_files(waker, ws.name)
    scope = [f"{key}={value}" for key, value in ws.tags]
    where = SimpleNamespace(roster=ws.roster, region=ws.aws.region, scope_tag=scope)
    addresses = lookup(where, rows)

    def one(row: dict[str, str]) -> Row:
        slug = slug_of(row)
        home, unread = pathlib.Path(ws.out_dir) / slug, False
        try:
            home, _ = keys_dir(pathlib.Path(ws.out_dir), row, strict=True)
        except OSError:  # its copies in `out/` alone: the waker's and the VM's are read as ever
            unread = True
        files = {kind: home / f"{kind}.zuliprc" for kind in BOT_KINDS}
        out = {kind: UNREADABLE if unread else state(path, keys) for kind, path in files.items()}
        copies = {kind: opted.get(f"{kind}-{slug}") for kind in BOT_KINDS}
        mine = {kind: OFF if path is None else state(path, keys) for kind, path in copies.items()}
        known = f"{ws.out_dir}/known_hosts"
        vm, why = on_vm(row, out, files, runner, known, addresses)
        return Row(ws.name, slug, out, mine, vm, why)

    def failed(row: dict[str, str], exc: BaseException) -> Row:
        unread = dict.fromkeys(BOT_KINDS, UNREADABLE)
        return Row(ws.name, slug_of(row), unread, unread, unread, type(exc).__name__)

    done = run_parallel([r for r in rows if slug_of(r)], one, parallel=parallel, on_error=failed)
    return [row for row in done if row.held]


def waker_line(name: str, rows: list[Row]) -> str:
    """The workshop's rows with a VM whose waker is off, named: on purpose, or forgotten."""
    mine = [r for r in rows if r.workshop == name and cell(r.vm) != NO_VM]
    off = [r.slug for r in mine if cell(r.waker) == OFF]
    tail = f"; off for {', '.join(off)}" if off else ""
    return f"{name}: the waker is on for {len(mine) - len(off)} of {len(mine)} rows with a VM{tail}"


def render(rows: list[Row], workshops: list[str]) -> str:
    """The rows that aren't current, why VMs weren't seen, each workshop's waker, the count."""
    stale = [r for r in rows if not r.current]
    lines = []
    if stale:
        headers = ["workshop", "participant", "out/", "waker", "VM", "send"]
        body = [[r.workshop, r.slug, cell(r.out), cell(r.waker), cell(r.vm), r.commands()]
                for r in stale]  # fmt: skip
        lines += [format_table(headers, body), ""]
        lines += [f"{r.slug}: its VM wasn't seen: {r.why}" for r in stale if r.why]
        if any(cell(r.out) != CURRENT for r in stale):
            lines.append("While a workshop's sandboxes are held: !provision zulip hold <slug>")
    lines += [waker_line(name, rows) for name in workshops]
    seen = f"{len(rows) - len(stale)} of {len(rows)} rows hold only current keys"
    return "\n".join([*lines, seen])


def main(argv: list[str] | None = None, *, admin: Any = None, runner: Runner | None = None,
         roots: Any = None) -> int:  # fmt: skip
    from zab.admin.config import DEFAULT_PATH, ROOTS, load_admin_config

    parser = argparse.ArgumentParser(
        prog="check_keys.py", description="Which rows still hold a bot key that no longer works."
    )
    parser.add_argument("--config", default=str(DEFAULT_PATH), help="the server's admin.toml")
    parser.add_argument("--zuliprc", default="/etc/zab-admin/secrets/provisioner.zuliprc")
    parser.add_argument("--waker-dir", default="/var/lib/zab-admin/waker")
    parser.add_argument("--parallel", type=int, default=8, help="VMs read at once (default 8)")
    args = parser.parse_args(argv)
    try:
        config = load_admin_config(args.config, roots=roots or ROOTS)
        admin = admin or ZulipAdmin(*load_zuliprc(args.zuliprc))
        try:
            bots = admin.bots()
        finally:
            admin.close()
        keys = {str(b.get("username") or b.get("email") or "").strip().casefold():
                str(b.get("api_key") or "") for b in bots}  # fmt: skip
        waker = pathlib.Path(args.waker_dir) / "config.toml"
        rows, names = list[Row](), list[str]()
        for ws in config.workshops:
            if not found(pathlib.Path(ws.roster)):
                print(f"{ws.name}: no roster yet")
                continue
            names.append(ws.name)
            rows += check(ws, keys, waker, runner or subprocess_runner, args.parallel)
    except (OSError, ValueError, KeyError, ZulipAdminError, httpx.HTTPError) as exc:
        print(f"can't check: {type(exc).__name__}: {first_line(str(exc))}", file=sys.stderr)
        return 2
    print(render(rows, names))
    return 0 if all(row.current for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
