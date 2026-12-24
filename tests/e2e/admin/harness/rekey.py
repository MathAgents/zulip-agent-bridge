"""A36: a kept VM named by its instance (#917), rehearsed on A18's `zab-test-c` (docs/ADMIN.md
§7): the fleets kept from before #917 have Elastic IPs and rows named by them, and
`scan_hosts.py --rekey` names a row by its instance before its VM loses that address (#917).

**The preconditions,** which the release under test no longer makes:
- A VM with an Elastic IP, its row named by it. `launch.py` of a release before #917
  (`BEFORE_917`), from the development machine as A18's laptop runs it, gives an existing VM
  without one its tagged address, as a rerun after a launch cut short always did; then the
  server's row is put as such a fleet's are (`AS_BEFORE_917`: its `ip` the Elastic IP, no
  `instance`, its key pinned at the address alone, by the server's own scan).
- A release of that address while the VM is stopped, which no script of the release makes
  (#917: a kept VM keeps its address): through the rig's gate (`release`), the scenarios' one
  change to AWS, on a test workshop's address only (`gate._check_change`).

What runs on the server is a fixed script with its inputs as arguments (`AS_BEFORE_917`,
`UNPIN`, `RECORDED`; CONTRIBUTING.md, rule 3), or the release's own `scan_hosts.py`
(`scan_argv`). What runs from the laptop is the commit under test's `workshop/`, never the
working tree's (`workshop_of`; #1411, item 7). The helpers are tested offline
(`test_harness_rekey.py`).
"""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from e2e.admin.harness.gate import tags_of
from e2e.admin.harness.kept import NOWHERE, SLUG, TRANSITION_S, row_of, tail
from e2e.admin.harness.rig import E2E2
from e2e.admin.harness.settle import until
from e2e.harness.config import CHECKOUT
from e2e.harness.vm import Result

#: The last release whose `launch.py` gives every VM an Elastic IP (`ensure_elastic_ip`), and
#: an existing VM without one its tagged address on a rerun: the kept fleets' (#917).
BEFORE_917 = "v0.2.25"
#: The server's files of the second workshop, and the release's interpreter.
WS = f"/var/lib/zab-admin/ws/{E2E2.name}"
ROSTER, KNOWN_HOSTS = f"{WS}/roster.csv", f"{WS}/out/known_hosts"
PYTHON = "/opt/zab-admin/current/.venv/bin/python"
SCAN_HOSTS = "/opt/zab-admin/current/workshop/admin/scan_hosts.py"

#: As `zab-admin` (`python3 -I -c`), with the Elastic IP and the instance as arguments: the
#: second workshop's row of zab-test-c as a fleet launched before #917 has it, named by its
#: Elastic IP (its `ip`), no `instance`, and the pins under that instance gone, so that the
#: server's scan pins its key at the address alone, as before #917. Only while the row still
#: names that instance; each file written whole and in place of the old (its mode kept), the
#: pins under `known_hosts`' lock, as scan_hosts.py takes it.
AS_BEFORE_917 = r"""
import csv, fcntl, io, ipaddress, json, os, re, sys, tempfile
ip, iid = sys.argv[1:]
ip = str(ipaddress.ip_address(ip))
if not re.fullmatch(r"i-(?:[0-9a-f]{8}|[0-9a-f]{17})", iid):
    sys.exit(f"not an instance ID: {iid!r}")
ws = "/var/lib/zab-admin/ws/zab-admin-e2e2"
roster, known = ws + "/roster.csv", ws + "/out/known_hosts"


def replace(path, text):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".a36.", suffix=".tmp")
    with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)


with open(roster, newline="", encoding="utf-8-sig") as f:
    reader = csv.DictReader(f)
    fields, rows = list(reader.fieldnames), list(reader)
hits = [r for r in rows if (r.get("slug") or "").strip() == "zab-test-c"]
if len(hits) != 1 or (hits[0].get("instance") or "").strip() != iid:
    sys.exit(f"zab-test-c's row doesn't name {iid}: left alone")
hits[0]["ip"], hits[0]["instance"] = ip, ""
out = io.StringIO()
writer = csv.DictWriter(out, fieldnames=fields, restval="", lineterminator="\n")
writer.writeheader()
writer.writerows(rows)
replace(roster, out.getvalue())
with open(known + ".lock", "a", encoding="utf-8") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    with open(known, encoding="utf-8") as f:
        lines = f.read().splitlines()
    kept = [line for line in lines if line.split()[:1] != [iid]]
    replace(known, "".join(line + "\n" for line in kept))
print(json.dumps({"ip": ip, "unpinned": len(lines) - len(kept)}))
"""

#: As `zab-admin` (`python3 -I -c`), with an address as its argument: the second workshop's
#: pins at that address gone, under `known_hosts`' lock; how many.
UNPIN = r"""
import fcntl, ipaddress, os, sys, tempfile
ip = str(ipaddress.ip_address(sys.argv[1]))
known = "/var/lib/zab-admin/ws/zab-admin-e2e2/out/known_hosts"
with open(known + ".lock", "a", encoding="utf-8") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    with open(known, encoding="utf-8") as f:
        lines = f.read().splitlines()
    kept = [line for line in lines if line.split()[:1] != [ip]]
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(known), prefix=".a36.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("".join(line + "\n" for line in kept))
    os.chmod(tmp, os.stat(known).st_mode & 0o777)
    os.replace(tmp, known)
print(len(lines) - len(kept))
"""

#: A scan of the address in `argv[2]` by the release's own scan_hosts.py, in the directory
#: `argv[1]`: its command, through its runner. `RECORDED`'s control.
CONTROL = r"""
import sys
sys.path[0] = sys.argv[1]
import scan_hosts
scan_hosts.subprocess_runner(scan_hosts.keyscan_argv(sys.argv[2]), timeout_s=30)
"""

#: As `zab-admin` (`python3 -I -c`), with `CONTROL`, an address that is no VM's, and a
#: `scan_argv` as arguments: that command with an `ssh-keyscan` first on its PATH that writes
#: its arguments down and scans nothing; then the control, one scan of the address by the same
#: release's scan_hosts.py, which must be written down too, or the record proves nothing. As
#: JSON: what the command printed and its exit code, and each one's calls of `ssh-keyscan`.
RECORDED = r"""
import json, os, subprocess, sys, tempfile
control, nowhere, *argv = sys.argv[1:]
with tempfile.TemporaryDirectory(prefix="zab-a36.") as d:
    wrapper, calls = d + "/ssh-keyscan", d + "/calls"
    with open(wrapper, "w") as f:
        f.write('#!/bin/sh\nprintf "%s\\n" "$*" >>"${0%/*}/calls"\nexit 1\n')
    os.chmod(wrapper, 0o700)
    env = {**os.environ, "PATH": d + ":" + os.environ["PATH"]}

    def run(argv):
        open(calls, "w").close()
        done = subprocess.run(argv, env=env, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)
        with open(calls) as f:
            return done, f.read().splitlines()

    done, scans = run(argv)
    _, seen = run([*argv[:3], "-c", control, os.path.dirname(argv[3]), nowhere])
print(json.dumps({"exit": done.returncode, "stdout": done.stdout, "stderr": done.stderr,
                  "scans": scans, "control": seen}))
"""


def scan_argv(region: str, *, rekey: bool = False) -> list[str]:
    """The server's `scan_hosts.py` for zab-test-c, as `zab-admin` runs it from the release
    (`Server.as_admin`), with the lookup's flags as the bot passes them: a scan, or `--rekey`."""
    scope = [a for k, v in E2E2.tags.items() for a in ("--scope-tag", f"{k}={v}")]
    return [
        PYTHON, "-E", "-s", SCAN_HOSTS, "--roster", ROSTER, "--known-hosts", KNOWN_HOSTS,
        "--only", SLUG, "--region", region, *scope, *(["--rekey"] if rekey else []),
    ]  # fmt: skip


async def scanned(server: Any, region: str) -> tuple[dict[str, str], Result]:
    """The server's own scan of zab-test-c: its row, and the run. Again while the row says
    `unreachable`, for sshd may come up a little after EC2 shows the VM at its address, within
    `TRANSITION_S`; any other answer is the scan's, a `MISMATCH` among them (#1411, item 3)."""

    def scan() -> tuple[dict[str, str], Result]:
        done = server.as_admin(*scan_argv(region))
        return row_of(done, "participant"), done

    return await until(scan, lambda got: got[0]["key"] != "unreachable",
                       what=f"the scan of {SLUG}", within=TRANSITION_S, every=10)  # fmt: skip


def rekeyed(server: Any, region: str) -> tuple[Result, list[str]]:
    """The server's `scan_hosts.py --rekey` for zab-test-c, and the arguments of each
    `ssh-keyscan` it ran, as `RECORDED` wrote them down (#1411, item 6): fails if its control
    wasn't written down."""
    done = server.as_admin("/usr/bin/python3", "-I", "-c", RECORDED, CONTROL, NOWHERE,
                           *scan_argv(region, rekey=True))  # fmt: skip
    if not done.ok:
        raise AssertionError(f"the recorded --rekey: {tail(done)}")
    got = json.loads(done.stdout)
    if [call.split()[-1:] for call in got["control"]] != [[NOWHERE]]:
        raise AssertionError(
            f"a scan of {NOWHERE} by the release's scan_hosts.py was recorded as "
            f"{got['control']}: the record can't show that --rekey scans nothing"
        )
    return Result(got["exit"], got["stdout"], got["stderr"]), got["scans"]


def pins(text: str) -> dict[str, str]:
    """`known_hosts`' ed25519 lines by the name they are pinned under (an address or an
    instance), as scan_hosts.py reads them."""
    found = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[1] == "ssh-ed25519" and not parts[0].startswith(("#", "@")):
            found[parts[0]] = " ".join(parts[:3])
    return found


def copied(found: Mapping[str, str], ip: str, iid: str) -> bool:
    """Whether the pin under `iid` is the one at `ip`, byte for byte but its name: `--rekey`'s
    copy, no new trust."""
    at, under = found.get(ip), found.get(iid)
    return bool(at and under) and under == f"{iid} {at.split(' ', 1)[1]}"


def copied_alone(before: str, after: str, ip: str, iid: str) -> bool:
    """Whether `after`, `known_hosts`' text after a `--rekey`, is `before`'s lines and one more,
    the ed25519 pin at `ip` under `iid`, byte for byte but its name: no other line under the
    instance, of any key type, which SSH's `HostKeyAlias` lookup would trust too (review round
    1 of #1361, B1). Line order aside: scan_hosts.py appends its entries sorted."""
    at = pins(before).get(ip)
    if not at:
        return False
    copy = f"{iid} {at.split(' ', 1)[1]}"
    return sorted(after.splitlines()) == sorted([*before.splitlines(), copy])


def elastic_ip(addresses: list[dict[str, Any]], iid: str) -> dict[str, Any]:
    """The one test workshop's Elastic IP on `iid` (`AwsRig.addresses`), tagged as a launch
    before #917 tagged it: the second workshop's scope and zab-test-c."""
    found = [a for a in addresses if a.get("InstanceId") == iid]
    if len(found) != 1:
        raise AssertionError(
            f"{len(found)} Elastic IPs on {iid}: {[a.get('PublicIp') for a in found]}"
        )
    tags = tags_of(found[0])
    wanted = {**E2E2.tags, "participant": SLUG}
    if any(tags.get(k) != v for k, v in wanted.items()):
        raise AssertionError(f"{found[0].get('PublicIp')}'s tags: {tags}")
    return found[0]


def release(
    aws: Any, allocation: str, iid: str, *, tries: int = 30, pause: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
) -> None:  # fmt: skip
    """The Elastic IP `allocation`, which part 1 found on zab-test-c's VM `iid`, off that VM
    and released, through the rig's gate (`aws` an `AwsRig` whose gate writes). Nothing changes
    unless EC2, read just before, still shows that allocation associated with that instance
    (#1411, item 4). Each change is guarded by the address as described just before it: the
    release once EC2 shows it free of its association, read again every `pause` seconds,
    `tries` times at most (Codex round 1 on #1361)."""

    def read() -> list[dict[str, Any]]:
        return [a for a in aws.addresses() if a.get("AllocationId") == allocation]

    found = read()
    if len(found) != 1:
        raise AssertionError(f"{len(found)} test workshop Elastic IPs are {allocation}")
    address = found[0]
    if address.get("InstanceId") != iid or not address.get("AssociationId"):
        raise AssertionError(
            f"{allocation} is on {address.get('InstanceId') or 'no instance'}, not {iid}: kept"
        )
    aws.aws.ec2("disassociate_address", guarded=address,
                AssociationId=address["AssociationId"])  # fmt: skip
    for _ in range(tries):
        fresh = read()
        if len(fresh) == 1 and not fresh[0].get("AssociationId"):
            break
        sleep(pause)
    else:
        raise AssertionError(f"{allocation} still associated {tries * pause:g} s on: kept")
    aws.aws.ec2("release_address", guarded=fresh[0], AllocationId=allocation)


Git = Callable[[list[str]], bytes]


def _git(argv: list[str]) -> bytes:
    return subprocess.run(argv, capture_output=True, check=True, timeout=120).stdout  # noqa: S603


def workshop_of(into: Path, rev: str, git: Git = _git) -> Path:
    """`workshop/` of `rev`, a commit or a tag of this checkout, unpacked under `into` (a new
    directory): the root a `Laptop` runs its scripts from (`Laptop.script(root=…)`), whatever
    the working tree holds. A checkout without `rev` (a tag, in a shallow clone) says so."""
    try:
        data = git(["git", "-C", str(CHECKOUT), "archive", "--format=tar", rev, "--", "workshop"])
    except subprocess.CalledProcessError as exc:
        raise AssertionError(
            f"no {rev} in {CHECKOUT}: fetch the release tags first ({exc})"
        ) from None
    into.mkdir(mode=0o700)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(into, filter="data")
    return into


def old_workshop(into: Path, tag: str = BEFORE_917, git: Git = _git) -> Path:
    """`workshop_of` release `tag`, whose `launch.py` must give a VM an Elastic IP."""
    launch = workshop_of(into, tag, git) / "workshop" / "aws" / "launch.py"
    if "ensure_elastic_ip" not in launch.read_text(encoding="utf-8"):
        raise AssertionError(
            f"{tag}'s launch.py gives no VM an Elastic IP: not a release before #917"
        )
    return into
