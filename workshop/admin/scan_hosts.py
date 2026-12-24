#!/usr/bin/env python3
"""`scan_hosts.py --roster roster.csv [--known-hosts PATH] [--replace] [--rekey]
[--region R --scope-tag KEY=VALUE …]` (README.md §0).

Records every VM's SSH host key, once, right after `launch.py` filled in the roster's `ip`
column, so that `push_config.py` and `status.py` can pin them (`StrictHostKeyChecking=yes` with
only this file trusted). For each row it runs `ssh-keyscan` against the IP and checks the
ed25519 key's `SHA256:` fingerprint against the row's `host_keys`: the fingerprints cloud-init
printed to the instance's console at first boot, which `launch.py` recorded (PM on issue #36,
Mon 07:10: Drew compares nothing by hand). A key that is not among them is refused, whatever the
options: whatever answered on that address is not the VM. A row without `host_keys` (a VM
launched before the column, or stopped before its console was read) falls back to recording the
key with a warning, for a comparison by hand with `aws ec2 get-console-output --latest
--instance-id …`. A key that differs from the one already in `known_hosts` is refused unless
`--replace` is given (a reinstalled VM; anything else is a reason to stop), or unless the row's
`host_keys` has it (#604): the console vouches for it as this VM's, as for a key recorded the
first time, and the recorded one was a previous VM's at that address. EC2 may give an Elastic IP
released with one VM to the next one it allocates, in this workshop too.

**A row with an `instance`** (#917) is scanned at the address EC2 shows for its VM now
(`admin_common.Addresses`, with `--region` and `--scope-tag`, and boto3), and its key recorded
under the instance ID, which the scripts pin it under (`HostKeyAlias`): an address AWS assigns
changes at each start, and the next VM to get it has another key. A row without one, launched
before, is scanned and recorded at its `ip`, its Elastic IP, as before.

**`--rekey`** moves a fleet launched before #917 to its instances, with no new trust: for each
row without an `instance`, the live VM of the scope at its `ip` (its Elastic IP; its own
participant tag, or the one its `host` names), whose ID it writes into the row's `instance`, and
the key pinned at that address, which it records under the instance too. Nothing is scanned. A
row whose address has no such VM is refused and left as it was, and so is one whose address a
spare holds (#1484, item 6): a stale `ip` may be the address AWS gave a spare since, whose
instance would become the row's, with the old VM's pin; a spare handed over by hand before #917
is named as ORGANIZERS §7.2 names one now, then scanned. So is a row recorded in another region
than `--region`: every script would refuse it once it is named (#1411). One with no key pinned is
given its `instance`, and its key is recorded by the next run without `--rekey`. The roster's
`instance` is written after `known_hosts`, so that no row is named by an instance its key isn't
pinned under; the pins of the rows that save didn't take are then taken back, or, when
`known_hosts` can't be written, named with the command that removes each (`pins_left`). When
`known_hosts` can't be written in the first place, by a scan or by `--rekey`, the run says so
and exits 1, nothing changed.

Standalone: `uv run python workshop/admin/scan_hosts.py …`. Nothing here is secret: host keys
are public, and the file lives in the git-ignored `out/`.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import pathlib
import shlex
import sys
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from admin_common import (
    DEFAULT_KNOWN_HOSTS,
    Addresses,
    Runner,
    add_lookup,
    column_snapshot,
    first_line,
    format_table,
    host_key_fingerprint,
    host_of,
    instance_of,
    load_roster,
    lookup,
    run_parallel,
    select_rows,
    slug_of,
    subprocess_runner,
)
from aws_common import (
    Vms,
    is_spare_name,
    merge_roster_changes,
    named_vms,
    owner_problem,
    read_roster,
    roster_changes,
    tag_key,
    tags_of,
)

KEY_TYPE = "ssh-ed25519"


@dataclass(slots=True)
class Scan:
    slug: str
    ip: str = ""
    status: str = ""  # added | unchanged | CHANGED | replaced | MISMATCH | unreachable | error
    fingerprint: str = ""
    console: str = ""  # verified | unverified (no host_keys in the roster)
    detail: str = ""
    line: str = ""  # the known_hosts line to record (added and replaced only)
    name: str = ""  # what it is recorded under: the instance (#917), else the address


def keyscan_argv(ip: str) -> list[str]:
    return ["ssh-keyscan", "-T", "10", "-t", "ed25519", "--", ip]


def key_line(stdout: str, ip: str) -> str | None:
    """The `<ip> ssh-ed25519 <key>` line of `ssh-keyscan`'s output (comments go to stderr)."""
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] == ip and parts[1] == KEY_TYPE:
            return " ".join(parts[:3])
    return None


def read_known_hosts(path: pathlib.Path) -> dict[str, str]:
    """`{name: line}` for the ed25519 entries of the file, each under an address or an instance
    ID (#917); other lines are kept verbatim on write."""
    entries: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[1] == KEY_TYPE and not parts[0].startswith(("#", "@")):
                entries[parts[0]] = " ".join(parts[:3])
    return entries


def write_known_hosts(
    path: pathlib.Path, entries: dict[str, str], drop: Collection[str] = ()
) -> None:
    """`entries`' lines in place of the file's under the same names, the file's other lines
    kept; but its ed25519 lines under a name of `drop`, which go."""
    path.parent.mkdir(parents=True, exist_ok=True)
    others: list[str] = []
    gone = set(entries) | set(drop)
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if not (len(parts) >= 3 and parts[1] == KEY_TYPE and parts[0] in gone):
                others.append(line)
    body = "\n".join([*others, *(entries[ip] for ip in sorted(entries))]).strip("\n")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(body + "\n", encoding="utf-8")
    tmp.replace(path)


def scan_row(
    row: dict[str, str],
    runner: Runner,
    known: dict[str, str],
    *,
    replace: bool,
    addresses: Addresses | None = None,
) -> Scan:
    """One `ssh-keyscan`; compares with the recorded key and says what to write (`line`, under
    `name`). A row with an `instance` is scanned where EC2 says its VM is (`addresses`), and
    its key recorded under the instance (#917)."""
    scan = Scan(slug=slug_of(row))
    try:
        host = host_of(row, addresses)
    except ValueError as exc:
        scan.status, scan.detail = "error", str(exc)
        return scan
    scan.ip, scan.name = str(host), getattr(host, "alias", "") or str(host)
    res = runner(keyscan_argv(scan.ip), timeout_s=30)
    line = key_line(res.stdout, scan.ip)
    if line is None:
        scan.status = "unreachable"
        scan.detail = first_line(res.stderr, 80) or f"ssh-keyscan exit {res.exit_code}"
        return scan
    line = f"{scan.name} {line.split(' ', 1)[1]}"
    try:
        scan.fingerprint = host_key_fingerprint(line)
    except ValueError as exc:
        scan.status, scan.detail = "error", str(exc)
        return scan
    printed = (row.get("host_keys") or "").split()
    if printed and scan.fingerprint not in printed:
        scan.status = "MISMATCH"
        scan.detail = (
            f"not the key the VM's console printed ({', '.join(printed)}); nothing recorded"
        )
        return scan
    if not printed and addresses is not None and scan.name != scan.ip:  # Codex on #1322
        # nothing vouches for the key but where it was scanned: still the instance's address?
        if not addresses.still_at(scan.name, scan.ip):
            scan.status = "unreachable"
            scan.detail = f"{scan.name} is no longer at {scan.ip}: nothing recorded; scan again"
            return scan
    scan.console = "verified" if printed else "unverified"
    recorded = known.get(scan.name)
    if recorded is None:
        scan.status, scan.line = "added", line
    elif recorded == line:
        scan.status = "unchanged"
    elif replace or printed:  # the console vouches for the new key: the VM is this row's (#604)
        scan.status, scan.line = "replaced", line
        vouched = "; the console printed this one: the recorded key was a previous VM's here"
        scan.detail = f"was {host_key_fingerprint(recorded)}" + ("" if replace else vouched)
    else:
        scan.status = "CHANGED"
        scan.detail = f"recorded {host_key_fingerprint(recorded)}; not replaced (use --replace)"
    return scan


#: Why `--rekey` never names a spare's VM found at a row's `ip` (module doc; #1484, item 6).
SPARE_AT_IP = (
    "tagged participant={tag}, a spare, which --rekey never names: a stale ip may be the "
    "address AWS gave that spare; one handed over by hand (its entry in out/spares.json marked "
    "adopted_by the row, where §7.2's last step was done) is named as ORGANIZERS §7.2 does, its "
    "instance and host_keys from that entry, then scanned"
)


def rekey_row(
    row: dict[str, str], vms: Vms, known: Mapping[str, str], claimed: dict[str, str], region: str
) -> Scan:
    """`--rekey` for one row (module doc): its `instance` set in `row`, and the line to record
    under it, copied from its address's; nothing scanned. `claimed`: `named_vms`, by which a
    row names its VM → its slug, `--only` or not: no other row's to take (Codex on #1322); the row's
    is added. A spare's VM is refused (`SPARE_AT_IP`): a key pinned at a stale `ip` is the old
    VM's, and the spare's instance would become the row's (#1484, item 6). So is a row recorded
    in another region than the run's, `region`, as `Addresses.host` refuses it (#1411)."""
    scan = Scan(slug=slug_of(row), ip=(row.get("ip") or "").strip())
    if instance_of(row):
        scan.status, scan.detail = "unchanged", f"named by its instance {instance_of(row)}"
        return scan
    where = (row.get("region") or "").strip()
    if scan.ip and where and where != region:
        scan.status = "error"
        scan.detail = (
            f"{scan.slug}'s VM is in {where}, not {region}: nothing changed; run with --region "
            f"{where}, or correct the row's region"
        )
        return scan
    inst = vms.of("", scan.ip)
    if not scan.ip or inst is None:
        scan.status = "error"
        scan.detail = f"no live VM of the scope at its ip {scan.ip or '(none)'}: nothing changed"
        return scan
    iid = str(inst.get("InstanceId"))
    why = owner_problem(scan.slug, inst, host=row.get("host", ""))
    if not why and claimed.get(iid, scan.slug) != scan.slug:
        why = f"{claimed[iid]}'s instance already"
    tag = tags_of(dict(inst)).get("participant", "")
    others = [s for key, s in claimed.items() if s != scan.slug and key == tag_key(tag, s)]
    if not why and others:
        why = f"{others[0]}'s by its tag, which {others[0]}'s host records"
    if not why and is_spare_name(tag):
        why = SPARE_AT_IP.format(tag=tag)
    if why:
        scan.status, scan.detail = "error", f"the VM {iid} at its ip is {why}: nothing changed"
        return scan
    pinned, there = known.get(scan.ip), known.get(iid)
    key = pinned.split(" ", 1)[1] if pinned else ""
    printed = (row.get("host_keys") or "").split()
    # a pin the row's console fingerprints contradict, at its address or already under its
    # instance, which SSH would use from now on (Codex rounds 3 and 4 on #1322)
    for where, line in (("at its ip", pinned), (f"under {iid}", there)):
        if line and printed and host_key_fingerprint(line) not in printed:
            scan.status, scan.fingerprint = "MISMATCH", host_key_fingerprint(line)
            scan.detail = (
                f"the key pinned {where} is not one its console printed ({', '.join(printed)}), "
                "maybe an earlier VM's: nothing changed"
            )
            return scan
    if pinned and there and there.split(" ", 1)[1] != key:  # never over another pin (Codex)
        scan.status, scan.fingerprint = "CHANGED", host_key_fingerprint(pinned)
        scan.detail = (
            f"{iid} has another key pinned already, {host_key_fingerprint(there)}: nothing changed"
        )
        return scan
    row["instance"] = scan.name = iid
    claimed[iid] = scan.slug
    if pinned is None:
        scan.status, scan.detail = "rekeyed", "no key pinned at its ip: scan it next"
        return scan
    scan.line = f"{iid} {key}"
    scan.status, scan.fingerprint = "rekeyed", host_key_fingerprint(pinned)
    scan.detail = f"its key at {scan.ip}, now under {iid}"
    return scan


#: `--rekey`'s word for a row that changed in the roster file while it ran (`changed_meanwhile`).
ROW_MOVED = "its row changed meanwhile (a hand-over?)"
MEANWHILE = f"{ROW_MOVED}: nothing changed; rekey again"


def changed_meanwhile(path: str, rows: list[dict[str, str]], scans: list[Scan]) -> None:
    """`--rekey`'s rows that changed in the roster file since this run read it, their `ip`,
    `instance`, `region` or `host_keys`, or whose instance another row names now, undone: no
    `instance` set, no key copied (Codex rounds 2, 3 and 5 on #1322). A spare handed over
    meanwhile gave the row another VM, at another address; the instance found at the old one is
    no longer the row's. Fingerprints launch.py recorded meanwhile may contradict the pin
    `rekey_row` checked against the old ones. The write that follows is guarded too, on the same
    cells, the `instance` empty (`guard`, `held`)."""
    try:
        now = {slug_of(r): r for r in read_roster(path, ips=False) if slug_of(r)}
    except (OSError, ValueError):
        return  # the write that follows reports it, and writes nothing
    mine = {slug_of(r): r for r in rows}
    for scan in scans:
        row = now.get(scan.slug)
        named = {instance_of(r) for s, r in now.items() if s != scan.slug}
        if scan.status != "rekeyed" or (
            row is not None
            and held(row) == held(mine[scan.slug]) | {"ip": scan.ip, "instance": ""}
            and scan.name not in named
        ):
            continue
        mine[scan.slug]["instance"] = ""
        scan.status, scan.line, scan.fingerprint, scan.detail = "error", "", "", MEANWHILE


def held(row: Mapping[str, str]) -> dict[str, str]:
    """The cells `--rekey` takes a row's VM by, which must not change while it runs: its `ip`,
    `instance`, `region` and console fingerprints (`host_keys`)."""
    return {c: (row.get(c) or "").strip() for c in ("ip", "instance", "region", "host_keys")}


@contextlib.contextmanager
def pins_locked(path: pathlib.Path) -> Iterator[None]:
    """`known_hosts`' lock, which every scan_hosts.py run holds while it reads the pins again and
    writes its own (Codex round 4 on #1322): another run's pins written meanwhile stay."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def pins_changed(
    path: pathlib.Path, known: Mapping[str, str], rows: list[dict[str, str]], scans: list[Scan]
) -> None:
    """`--rekey`'s rows whose pins, at the address or under the instance, another run changed
    since this one read them, undone, as `changed_meanwhile` does: the key copied would be one
    the file no longer has there (Codex round 4 on #1322). Under `pins_locked`."""
    now = read_known_hosts(path)
    mine = {slug_of(r): r for r in rows}
    for scan in scans:
        if scan.status == "rekeyed" and any(
            now.get(name) != known.get(name) for name in (scan.ip, scan.name)
        ):
            mine[scan.slug]["instance"] = ""
            scan.status, scan.line, scan.fingerprint = "error", "", ""
            scan.detail = "its pins changed meanwhile (another scan): nothing changed; rekey again"


def save_instances(
    path: str, changes: Mapping[str, Mapping[str, str]], guard: Mapping[str, Mapping[str, str]]
) -> set[str] | None:
    """`--rekey`'s `changes` merged into the roster file: the slugs whose row it names by its
    instance now, as the merge itself reports them, never from a second read, which may fail
    though the save did not (#1411); None when nothing was written, said on stderr. A row that
    left the file, one its `guard` refuses, and one whose instance another row names meanwhile
    are not among them (Codex rounds 3, 4 and 7 on #1322)."""
    refused: list[str] = []
    try:
        gone = merge_roster_changes(
            path, changes, guard=guard, refused=refused, unique=("instance",)
        )
    except (OSError, ValueError) as exc:
        print(f"roster NOT written: {exc}. Fix {path} and rerun scan_hosts.py --rekey: no row "
              "was named by its instance", file=sys.stderr)  # fmt: skip
        return None
    return set(changes) - set(gone) - set(refused)


def pins_left(path: pathlib.Path, scans: list[Scan], why: Exception) -> None:
    """The pins of this run that couldn't be taken back from `known_hosts`, one line a row, with
    the command that removes each (#1411): that line alone, where `ssh-keygen -R` would take the
    instance's keys of other types too (Codex on #1675); a line has no character that sed reads
    as more than itself, and `-i.bak` is GNU's and BSD's. A pin left is no new trust, the key
    pinned at the address copied under its VM's instance; but SSH would use it for a row that
    names it."""
    print(
        f"{path} couldn't be written ({why}): the pin of each row below stays under an instance "
        "its row doesn't name. Once it can be written, as this user:",
        file=sys.stderr,
    )
    for scan in scans:
        command = shlex.join(["sed", "-i.bak", rf"\|^{scan.line}$|d", str(path)])
        print(f"  {scan.slug}: {command}", file=sys.stderr)


def render(scans: list[Scan]) -> str:
    return format_table(
        ["participant", "ip", "key", "console", "fingerprint", "detail"],
        [
            [s.slug, s.ip or "-", s.status, s.console or "-", s.fingerprint or "-", s.detail]
            for s in scans
        ],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="scan_hosts.py",
        description="Record the VMs' SSH host keys for pinning (README.md §0).",
    )
    parser.add_argument("--roster", required=True)
    parser.add_argument("--known-hosts", default=str(DEFAULT_KNOWN_HOSTS))
    parser.add_argument("--only", action="append", metavar="SLUG")
    parser.add_argument("--parallel", type=int, default=8)
    parser.add_argument(
        "--replace", action="store_true", help="accept a key that differs from the recorded one"
    )
    parser.add_argument(
        "--rekey", action="store_true", help="name each row's VM by its instance, its key "
        "pinned under it as at its address (#917; needs --region and --scope-tag)",
    )  # fmt: skip
    add_lookup(parser)  # #917
    args = parser.parse_args(argv)
    try:
        everyone = load_roster(args.roster)
        rows = select_rows(everyone, args.only)
        before = column_snapshot(everyone, ("instance",))
        # `--rekey` reads EC2 for every row; a scan, for those named by their instance
        addresses = lookup(args, rows, always=args.rekey)
    except ValueError as exc:
        print(f"roster: {exc}", file=sys.stderr)
        return 1
    path = pathlib.Path(args.known_hosts).expanduser()
    known = read_known_hosts(path)
    if args.rekey:
        assert addresses is not None  # `lookup` refuses a run without one
        try:
            vms = Vms(addresses.read())
        except Exception as exc:  # botocore's, or the network's: nothing changes (Codex round 7)
            print(f"rekey: EC2's read of the workshop's VMs failed ({exc}): nothing changed",
                  file=sys.stderr)  # fmt: skip
            return 1
        claimed = named_vms(everyone)
        scans = [rekey_row(row, vms, known, claimed, addresses.region) for row in rows]
    else:
        scans = run_parallel(
            rows,
            lambda row: scan_row(
                row, subprocess_runner, known, replace=args.replace, addresses=addresses
            ),
            parallel=args.parallel,
            on_error=lambda row, exc: Scan(
                slug=slug_of(row), status="error", detail=f"{type(exc).__name__}: {exc}"
            ),
        )
    if args.rekey:  # Codex rounds 2 and 3 on #1322: never over a row changed meanwhile
        changed_meanwhile(args.roster, everyone, scans)
    with contextlib.ExitStack() as lock:
        try:  # only this run's pins written, into the file as it is now
            lock.enter_context(pins_locked(path))
            if args.rekey:
                pins_changed(path, known, everyone, scans)
            written = {scan.name: scan.line for scan in scans if scan.line}
            if written:
                write_known_hosts(path, {**read_known_hosts(path), **written})
        except (OSError, ValueError) as exc:  # the roster's save comes after (#1411)
            print(f"known_hosts NOT written: {exc}. No key was recorded, and the roster is as it "
                  f"was. Once {path} can be written, as this user, run the same command again",
                  file=sys.stderr)  # fmt: skip
            return 1
        if args.rekey:
            # the cells it read, the instance still empty (Codex rounds 3 and 5 on #1322)
            mine = {slug_of(r): r for r in everyone}
            guard = {
                s.slug: held(mine[s.slug]) | {"ip": s.ip, "instance": ""}
                for s in scans
                if s.status == "rekeyed"
            }
            # the roster too, under the same lock: a row it doesn't name by its instance gets
            # back the pins it had, none from this run (Codex rounds 6 and 7 on #1322)
            named = save_instances(args.roster, roster_changes(everyone, before), guard)
            lost = [s for s in scans if s.status == "rekeyed" and s.slug not in (named or ())]
            # one its instance had already, the same key (`rekey_row`), stays as it was
            back = [s for s in lost if s.line and s.name not in known]
            stay: set[str] = set()  # the rows whose pin couldn't be taken back (#1411)
            if back:
                names = {s.name for s in back}
                try:
                    pins = {n: at for n, at in read_known_hosts(path).items() if n not in names}
                    write_known_hosts(path, pins, drop=names)
                except (OSError, ValueError) as exc:
                    stay = {s.slug for s in back}
                    pins_left(path, back, exc)
            for scan in lost:  # changed between the check above and the write
                if scan.slug in stay:
                    scan.detail = f"{ROW_MOVED}: not named, but its pin under {scan.name} stays"
                else:
                    written.pop(scan.name, None)
                    scan.detail = MEANWHILE
                scan.status, scan.line, scan.fingerprint = "error", "", ""
            if named is None:
                return 1
    print(render(scans))
    verified = sum(s.console == "verified" for s in scans)
    print(f"\n{len(written)} key(s) written to {path}; {verified} matched the console.")
    unverified = [s.slug for s in scans if s.console == "unverified"]
    if unverified:
        print(
            f"WARNING not verified (no host_keys in the roster): {', '.join(unverified)}. "
            "Compare each fingerprint with `aws ec2 get-console-output --latest --instance-id … "
            "--output text`, between the BEGIN/END SSH HOST KEY FINGERPRINTS lines, or rerun "
            "launch.py, which records them while the console still has them.",
            file=sys.stderr,
        )
    bad = [s for s in scans if s.status in ("CHANGED", "MISMATCH", "unreachable", "error")]
    if bad:
        print(f"\n{len(bad)} host(s) need attention", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
