"""A36's harness (`harness/rekey.py`), offline (#917; docs/ADMIN.md §7): the server's fixed
scripts that put zab-test-c's row as a fleet launched before #917 has it and take a pin away,
run here on files of their own; the pins read as scan_hosts.py reads them, and `--rekey`'s copy
told from a new trust; the release of an Elastic IP through the rig's gate, which allows it only
on a test workshop's address; the old release's `workshop/` unpacked from a tag; and the argument
lists of the laptop's launch.py and the server's scan_hosts.py. Then A36's parts themselves, on
fakes (#1411): the scan again while sshd isn't up, the release of part 1's allocation, `--rekey`
beside a recording `ssh-keyscan`, and the commit under test's launch.py."""

from __future__ import annotations

import base64
import csv
import io
import json
import stat
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from e2e.admin import test_scenarios_8_the_kept_fleet as a36
from e2e.admin.harness import gate, rekey, settle
from e2e.admin.harness.gate import Aws, Gate, NotTestInfrastructure
from e2e.admin.harness.kept import SLUG, Laptop
from e2e.admin.harness.rig import E2E, E2E2
from e2e.harness.config import CHECKOUT
from e2e.harness.vm import Result

IP, IID = "198.51.100.9", "i-0123456789abcdef0"
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGx0ZXN0a2V5Zm9ydGhlYTM2b2ZmbGluZQ"
OTHER = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIG90aGVyLWtleS1mb3ItdGhlLWEzNi10ZXN0"


def run_server_script(script: str, tmp: Path, *args: str) -> subprocess.CompletedProcess:
    """A fixed script of `rekey` as the server runs it (`python3 -I -c`), on `tmp`'s files in
    place of the second workshop's."""
    script = script.replace("/var/lib/zab-admin/ws/zab-admin-e2e2", str(tmp))
    assert str(tmp) in script
    return subprocess.run(  # noqa: S603 - this repository's own fixed script
        [sys.executable, "-I", "-c", script, *args], capture_output=True, text=True, timeout=60,
        cwd=tmp,
    )  # fmt: skip


def workshop(tmp: Path, instance: str = IID) -> tuple[Path, Path]:
    roster, known = tmp / "roster.csv", tmp / "out" / "known_hosts"
    roster.write_text(
        "slug,email,ip,instance,host_keys\n"
        f"{SLUG},c@example.com,203.0.113.40,{instance},SHA256:c\n"
        "zab-test-d,d@example.com,192.0.2.11,,\n"
    )
    roster.chmod(0o640)
    known.parent.mkdir(exist_ok=True)
    known.write_text(f"# kept\n{IID} {KEY}\n203.0.113.41 {OTHER}\n")
    known.chmod(0o600)
    return roster, known


def test_the_row_is_put_as_before_917_and_its_instance_unpinned(tmp_path):
    """`AS_BEFORE_917`: zab-test-c's row named by the Elastic IP, its `instance` cleared, every
    other cell and row kept; the pins under its instance gone, every other line kept; the
    files' modes kept, no temporary left. Only while the row names that instance; an address
    that isn't one is refused."""
    roster, known = workshop(tmp_path)
    done = run_server_script(rekey.AS_BEFORE_917, tmp_path, IP, IID)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"ip": IP, "unpinned": 1}
    rows = list(csv.DictReader(io.StringIO(roster.read_text())))
    assert [(r["slug"], r["ip"], r["instance"], r["host_keys"]) for r in rows] == [
        (SLUG, IP, "", "SHA256:c"), ("zab-test-d", "192.0.2.11", "", ""),
    ]  # fmt: skip
    assert known.read_text() == f"# kept\n203.0.113.41 {OTHER}\n"
    assert stat.S_IMODE(roster.stat().st_mode) == 0o640
    assert stat.S_IMODE(known.stat().st_mode) == 0o600
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out", "roster.csv"]
    before = roster.read_text()
    done = run_server_script(rekey.AS_BEFORE_917, tmp_path, IP, IID)  # no instance any more
    assert done.returncode == 1 and "doesn't name" in done.stderr and roster.read_text() == before
    workshop(tmp_path)
    for bad in (("example.com", IID), (IP, "i-*")):
        assert run_server_script(rekey.AS_BEFORE_917, tmp_path, *bad).returncode == 1, bad


def test_unpin_takes_the_pins_at_one_address_only(tmp_path):
    _, known = workshop(tmp_path)
    done = run_server_script(rekey.UNPIN, tmp_path, "203.0.113.41")
    assert (done.returncode, done.stdout.strip()) == (0, "1"), done.stderr
    assert known.read_text() == f"# kept\n{IID} {KEY}\n"
    assert stat.S_IMODE(known.stat().st_mode) == 0o600
    assert run_server_script(rekey.UNPIN, tmp_path, "203.0.113.41").stdout.strip() == "0"
    assert run_server_script(rekey.UNPIN, tmp_path, "ws-zab-test-c").returncode == 1
    assert sorted(p.name for p in known.parent.iterdir()) == ["known_hosts", "known_hosts.lock"]


def test_rekeys_copy_is_the_address_pin_byte_for_byte():
    """`copied`: the line under the instance is the one at the address, but its name; another
    key under it, or no line at either, is not a copy."""
    text = f"# c\n{IP} {KEY}\n{IID} {KEY}\n@revoked {IP} {OTHER}\n203.0.113.5 ssh-rsa AAAA\n"
    found = rekey.pins(text)
    assert found == {IP: f"{IP} {KEY}", IID: f"{IID} {KEY}"}
    assert rekey.copied(found, IP, IID)
    assert not rekey.copied({**found, IID: f"{IID} {OTHER}"}, IP, IID)
    assert not rekey.copied({IP: found[IP]}, IP, IID) and not rekey.copied({}, IP, IID)


def test_the_rekey_adds_the_copy_alone_whatever_its_key_type():
    """Review round 1 of #1361, B1: SSH trusts every line under the alias, of any key type, so
    the first `--rekey` passes only when it added the copy and nothing else: never another
    ed25519 key before the copy, nor an ecdsa line, which `pins()` alone wouldn't see."""
    before = f"# kept\n{IP} {KEY}\n203.0.113.41 {OTHER}\n"
    good = f"# kept\n203.0.113.41 {OTHER}\n{IID} {KEY}\n{IP} {KEY}\n"
    assert rekey.copied_alone(before, good, IP, IID)
    ecdsa = f"{IID} ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTY="
    for bad in (
        f"{IID} {OTHER}\n" + good,  # another ed25519 key, before the copy
        good + ecdsa + "\n",  # another key type
        before,  # no copy
        good.replace(f"203.0.113.41 {OTHER}", f"203.0.113.41 {KEY}"),  # another line changed
    ):
        assert rekey.copied(rekey.pins(bad), IP, IID) or bad == before  # what pins() saw
        assert not rekey.copied_alone(before, bad, IP, IID), bad
    assert not rekey.copied_alone("", good, IP, IID)  # nothing pinned at the address


def test_the_elastic_ip_is_the_vms_tagged_as_a_launch_before_917_tagged_it():
    tags = [{"Key": k, "Value": v} for k, v in {**E2E2.tags, "participant": SLUG}.items()]
    mine = {"PublicIp": IP, "InstanceId": IID, "AllocationId": "eipalloc-1", "Tags": tags}
    other = {"PublicIp": "198.51.100.8", "InstanceId": "i-0fedcba9876543210", "Tags": tags}
    assert rekey.elastic_ip([other, mine], IID) is mine
    with pytest.raises(AssertionError, match="0 Elastic IPs"):
        rekey.elastic_ip([other], IID)
    with pytest.raises(AssertionError, match="tags"):
        rekey.elastic_ip([{**mine, "Tags": tags[:-1]}], IID)


class Ec2:
    """boto3's EC2 client as the gate calls it: each change recorded."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def __getattr__(self, op: str):
        return lambda **params: self.calls.append((op, params)) or {}


def address(workshop: str = E2E2.name, **extra: str) -> dict:
    tags = {"zab-role": "test", "zab-scope": "admin-e2e", "workshop": workshop, **extra}
    listed = [{"Key": k, "Value": v} for k, v in tags.items()]
    return {"PublicIp": IP, "AllocationId": "eipalloc-1", "AssociationId": "eipassoc-1",
            "InstanceId": IID, "Tags": listed}  # fmt: skip


def test_the_gate_takes_a_test_workshops_address_off_its_vm_only():
    """A36's release (`rekey.release`): `disassociate_address` names the association of the
    address checked, a test workshop's, never another's, nor the server's or another workshop's
    address; then `release_address`, as the teardown's, of the allocation given alone."""
    ec2 = Ec2()
    free = {k: v for k, v in address().items() if k not in ("AssociationId", "InstanceId")}
    reads = iter([[address()], [address()], [free]])  # its association gone at the third read
    aws = SimpleNamespace(aws=Aws(Gate(dry_run=False, out=lambda line: None), ec2, None),
                          addresses=lambda: next(reads))  # fmt: skip
    slept: list[float] = []
    rekey.release(aws, "eipalloc-1", IID, sleep=slept.append)
    assert ec2.calls == [
        ("disassociate_address", {"AssociationId": "eipassoc-1"}),
        ("release_address", {"AllocationId": "eipalloc-1"}),
    ] and slept == [2.0]  # released once EC2 showed it free (Codex round 1 on #1361)
    ec2.calls.clear()
    stuck = SimpleNamespace(aws=aws.aws, addresses=lambda: [address()])
    with pytest.raises(AssertionError, match="still associated 6 s on: kept"):
        rekey.release(stuck, "eipalloc-1", IID, tries=3, sleep=lambda s: None)
    assert [c[0] for c in ec2.calls] == ["disassociate_address"]  # never released
    check = gate._check_change
    with pytest.raises(NotTestInfrastructure, match="not eipalloc-1's association"):
        check("ec2", "disassociate_address", {"AssociationId": "eipassoc-2"}, address())
    with pytest.raises(NotTestInfrastructure, match="not eipalloc-1's association"):
        check("ec2", "disassociate_address", {"AssociationId": "eipassoc-1", "PublicIp": IP},
              address())  # fmt: skip
    for bad in (address("zab-test"), address(E2E.name, **{"zab-admin": "e2e"})):
        with pytest.raises(NotTestInfrastructure, match="not a test workshop's Elastic IP"):
            check("ec2", "disassociate_address", {"AssociationId": "eipassoc-1"}, bad)
    untagged = {**address(), "Tags": []}
    with pytest.raises(NotTestInfrastructure, match="zab-role=test"):
        check("ec2", "disassociate_address", {"AssociationId": "eipassoc-1"}, untagged)


OTHER_VM = "i-0fedcba9876543210"


@pytest.mark.parametrize(
    ("listed", "why"),
    [
        ([], "0 test workshop Elastic IPs are eipalloc-1"),
        # the address of part 1, now another allocation's (#1411, item 4)
        ([{**address(), "AllocationId": "eipalloc-2"}], "0 test workshop Elastic IPs"),
        ([{**address(), "InstanceId": OTHER_VM}], f"is on {OTHER_VM}, not {IID}: kept"),
        ([{k: v for k, v in address().items() if k not in ("AssociationId", "InstanceId")}],
         f"is on no instance, not {IID}: kept"),
        ([{k: v for k, v in address().items() if k != "AssociationId"}], "kept"),
    ],
)  # fmt: skip
def test_the_release_takes_part_1s_allocation_off_part_1s_vm_only(listed, why):
    """Anything but part 1's allocation, associated with part 1's instance, is left as it is:
    neither disassociated nor released."""
    ec2 = Ec2()
    writer = Aws(Gate(dry_run=False, out=lambda line: None), ec2, None)
    with pytest.raises(AssertionError, match=why):
        rekey.release(SimpleNamespace(aws=writer, addresses=lambda: listed), "eipalloc-1", IID)
    assert ec2.calls == []


def tar_of(files: dict[str, str]) -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(text.encode())
            tar.addfile(info, io.BytesIO(text.encode()))
    return data.getvalue()


def test_the_old_release_is_unpacked_from_its_tag(tmp_path):
    """`old_workshop`: `git archive` of the tag's `workshop/`, unpacked; refused when its
    launch.py gives no VM an Elastic IP (a release since #917), or the checkout lacks the tag."""
    seen: list[list[str]] = []

    def git(argv: list[str]) -> bytes:
        seen.append(argv)
        return tar_of({"workshop/aws/launch.py": "def ensure_elastic_ip(): ...\n",
                       "workshop/aws/aws_common.py": "\n"})  # fmt: skip

    root = rekey.old_workshop(tmp_path / "old", git=git)
    assert (root / "workshop" / "aws" / "aws_common.py").is_file()
    assert seen == [["git", "-C", str(CHECKOUT), "archive", "--format=tar", rekey.BEFORE_917,
                     "--", "workshop"]]  # fmt: skip
    since = tar_of({"workshop/aws/launch.py": "def elastic_ip(): ...\n"})
    with pytest.raises(AssertionError, match="not a release before #917"):
        rekey.old_workshop(tmp_path / "new", git=lambda argv: since)

    def missing(argv: list[str]) -> bytes:
        raise subprocess.CalledProcessError(128, argv)

    with pytest.raises(AssertionError, match="fetch the release tags"):
        rekey.old_workshop(tmp_path / "none", git=missing)


def test_the_release_before_917_gives_a_vm_an_elastic_ip(tmp_path):
    """`BEFORE_917` from this checkout's tags, as A36 unpacks it: its launch.py reconciles an
    existing VM's Elastic IP (`ensure_elastic_ip`). Skipped in a checkout without the tag."""
    argv = ["git", "-C", str(CHECKOUT), "rev-parse", "-q", "--verify",
            f"refs/tags/{rekey.BEFORE_917}"]  # fmt: skip
    known = subprocess.run(argv, capture_output=True, check=False)  # noqa: S603
    if known.returncode:
        pytest.skip(f"no {rekey.BEFORE_917} tag in this checkout (a shallow clone)")
    root = rekey.old_workshop(tmp_path / "old")
    assert "allocate_address" in (root / "workshop" / "aws" / "launch.py").read_text()


def test_the_laptop_runs_another_releases_launch_on_another_roster(tmp_path):
    """`Laptop.launch(root=…, roster=…)`: that release's launch.py, on that roster, with A18's
    flags; the server's scan_hosts.py for zab-test-c, with the lookup's flags, `--rekey` or not."""
    calls: list[list[str]] = []
    rig = SimpleNamespace(region="us-east-1", key_pair="zab-test")
    laptop = Laptop(tmp_path, rig, run=lambda argv, env, timeout: calls.append(argv))
    laptop.launch(ami="ami-1", group="sg-1", ssh_from=["198.51.100.1/32"], root=tmp_path / "old",
                  roster=tmp_path / "copy.csv")  # fmt: skip
    argv = calls[-1]
    assert argv[1] == str(tmp_path / "old" / "workshop" / "aws" / "launch.py")
    assert argv[argv.index("--roster") + 1] == str(tmp_path / "copy.csv")
    assert ["--only", SLUG] == argv[argv.index("--only") : argv.index("--only") + 2]
    laptop.launch(ami="ami-1", group="sg-1", ssh_from=["198.51.100.1/32"])
    assert calls[-1][1] == str(CHECKOUT / "workshop" / "aws" / "launch.py")
    assert calls[-1][calls[-1].index("--roster") + 1] == str(laptop.roster)
    scan = rekey.scan_argv("us-east-1")
    assert scan[:4] == [rekey.PYTHON, "-E", "-s", rekey.SCAN_HOSTS] and "--rekey" not in scan
    assert (
        scan[scan.index("--only") + 1] == SLUG and scan[scan.index("--region") + 1] == "us-east-1"
    )
    tags = [scan[i + 1] for i, a in enumerate(scan) if a == "--scope-tag"]
    assert tags == [f"{k}={v}" for k, v in E2E2.tags.items()]
    assert rekey.scan_argv("us-east-1", rekey=True)[-1] == "--rekey"
    assert rekey.ROSTER == f"/var/lib/zab-admin/ws/{E2E2.name}/roster.csv"


# ------------------------------------------------------------------ A36's parts, on fakes (#1411)


def printed(key: str, console: str = "-", detail: str = "") -> Result:
    """scan_hosts.py's run for zab-test-c, one row."""
    rows = [["participant", "ip", "key", "console", "detail"], ["-" * 13] * 5,
            [SLUG, IP, key, console, detail]]  # fmt: skip
    text = "\n".join("  ".join(cell.ljust(13) for cell in row).rstrip() for row in rows)
    return Result(int(key in ("unreachable", "MISMATCH")), text + "\n", "")


@pytest.fixture
def slept(monkeypatch) -> list[float]:
    """`until`'s pauses: its clock moves by them alone."""
    pauses: list[float] = []

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(settle, "clock", lambda: sum(pauses))
    monkeypatch.setattr(settle, "sleep", sleep)
    return pauses


class Part:
    """What A36's async parts run on: the bot's commands, EC2's states and `!status` answered."""

    region, ip, ami, groups, commit = "us-east-1", "192.0.2.1", "ami-1", {E2E2.name: "sg-1"}, "HEAD"
    release = "v0.0.1rc1"

    def __init__(self, monkeypatch, done: dict[str, object]) -> None:
        self.notes: list[str] = []
        self.done, self.vm = done, {"InstanceId": IID, "PublicIpAddress": IP}

        async def nothing(*args, **kw) -> None: ...

        monkeypatch.setattr(a36, "DONE", done)
        monkeypatch.setattr("e2e.admin.conftest.DONE", done)
        monkeypatch.setattr(a36, "talk", lambda *args: SimpleNamespace(run=nothing))
        monkeypatch.setattr(a36, "in_state", nothing)
        monkeypatch.setattr(a36, "statuses", nothing)
        monkeypatch.setattr(a36, "state", lambda aws: "running")
        monkeypatch.setattr(a36, "vm_of", lambda aws: self.vm)


async def first_part(monkeypatch, scans: list[Result]) -> dict[str, object]:
    """A36's part 1 with the server's scans answered in turn; what it recorded."""
    part = Part(monkeypatch, {"kept_joined": True})
    monkeypatch.setattr(rekey, "old_workshop", lambda into: into)
    monkeypatch.setattr(a36, "a36_launch", lambda *args: Result(0, "not launching", ""))
    mine = address(participant=SLUG)
    server = SimpleNamespace(
        read=lambda path: "",
        as_admin=lambda *argv, **kw: (
            scans.pop(0) if rekey.SCAN_HOSTS in argv else Result(0, "", "")
        ),
    )
    await a36.test_a36_a_kept_vm_named_by_its_elastic_ip(
        part, part, part, server, SimpleNamespace(addresses=lambda: [mine]), None,
        SimpleNamespace(dir=Path("/nowhere")), "n",
    )  # fmt: skip
    return part.done


async def test_part_1_scans_again_while_sshd_isnt_up(monkeypatch, slept):
    """Item 3: `unreachable` twice, then the key. Part 1 records the allocation and the
    instance that the release will need (item 4)."""
    scans = [printed("unreachable"), printed("unreachable"), printed("added", "verified")]
    done = await first_part(monkeypatch, scans)
    assert done["a36_kept"] == {"ip": IP, "instance": IID, "allocation": "eipalloc-1"}
    assert slept == [10, 10] and not scans


async def test_part_1_judges_any_other_answer_at_once(monkeypatch, slept):
    """Item 3: a key the console didn't print fails at the first scan, and so does one nothing
    vouches for; a VM that never answers fails after `TRANSITION_S`."""
    for bad in (("MISMATCH", "-", "not the key"), ("added", "unverified")):
        scans = [printed(*bad), printed("added", "verified")]
        with pytest.raises(AssertionError, match=f"'key': '{bad[0]}'.*'console': '{bad[1]}'"):
            await first_part(monkeypatch, scans)
        assert not slept and len(scans) == 1, bad
    with pytest.raises(AssertionError, match=f"the scan of {SLUG}: still .* after 300 s"):
        await first_part(monkeypatch, [printed("unreachable")] * 40)
    assert sum(slept) == a36.TRANSITION_S


async def test_part_5_releases_part_1s_allocation(monkeypatch):
    """Item 4: the allocation and the instance recorded by part 1, whatever its address; then
    zab-test-c at an address of Amazon's."""
    part = Part(monkeypatch, {"a36_kept": {"ip": IP, "instance": IID, "allocation": "eipalloc-1"},
                              "a36_by_instance": True})  # fmt: skip
    part.vm = {"InstanceId": IID, "PublicIpAddress": "203.0.113.77",
               "NetworkInterfaces": [{"Association": {"IpOwnerId": "amazon"}}]}  # fmt: skip
    released: list[tuple] = []
    monkeypatch.setattr(rekey, "release", lambda *args: released.append(args))
    server = SimpleNamespace(read=lambda path: "")
    await a36.test_a36_its_elastic_ip_released_while_stopped(
        part, part, server, SimpleNamespace(addresses=lambda: []), None, ("the writer", []), "n"
    )
    assert released == [("the writer", "eipalloc-1", IID)] and part.done["a36_released"]


#: The release's scan_hosts.py on the server, here: the real one, EC2's answer given. `{more}`
#: is a fault of it.
STAND_IN = """import sys
sys.path.insert(0, {admin!r})
import importlib.util
spec = importlib.util.spec_from_file_location("the_scan_hosts", {admin!r} + "/scan_hosts.py")
real = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = real
spec.loader.exec_module(real)
from the_scan_hosts import *
vm = {{"InstanceId": {iid!r}, "PublicIpAddress": {ip!r}, "State": {{"Name": "running"}},
      "Tags": [{{"Key": "participant", "Value": {slug!r}}}]}}
real.lookup = lambda *args, **kw: real.Addresses(lambda: [vm], "us-east-1")
{more}
if __name__ == "__main__":
    raise SystemExit(real.main())
"""


class Here:
    """The server's `read` and `as_admin`, on files here."""

    def as_admin(self, *argv: str) -> Result:
        assert argv[0] in ("/usr/bin/python3", rekey.PYTHON)
        env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
        done = subprocess.run(  # noqa: S603 - this repository's own fixed scripts
            [sys.executable, *argv[1:]], capture_output=True, text=True, timeout=60, env=env,
        )  # fmt: skip
        return Result(done.returncode, done.stdout, done.stderr)

    def read(self, path: str) -> str:
        return Path(path).read_text()


def rekey_part(tmp: Path, monkeypatch, more: str = "") -> dict[str, object]:
    """A36's part 2 with the release's scan_hosts.py on files here, `more` added to it."""
    roster, known = workshop(tmp, instance="")
    roster.write_text(roster.read_text().replace("203.0.113.40", IP).replace("SHA256:c", ""))
    blob = base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0 " + bytes(32)).decode()  # a whole key
    known.write_text(f"# kept\n{IP} ssh-ed25519 {blob}\n")
    script = tmp / "scan_hosts.py"
    script.write_text(STAND_IN.format(admin=str(CHECKOUT / "workshop" / "admin"), iid=IID, ip=IP,
                                      slug=SLUG, more=more))  # fmt: skip
    for name, value in (("ROSTER", roster), ("KNOWN_HOSTS", known), ("SCAN_HOSTS", script),
                        ("PYTHON", sys.executable)):  # fmt: skip
        monkeypatch.setattr(rekey, name, str(value))
    part = Part(monkeypatch, {"a36_kept": {"ip": IP, "instance": IID}})
    a36.test_a36_rekey_copies_the_pin_under_the_instance(part, part, Here())
    return part.done


def test_part_2_passes_on_a_rekey_that_scans_nothing(tmp_path, monkeypatch):
    """Item 6: the real `--rekey`, beside the recording `ssh-keyscan`, whose control was
    written down."""
    assert rekey_part(tmp_path, monkeypatch)["a36_rekeyed"]


#: `--rekey` scans the address first: at every run, or when the row is named by its instance.
SCANS = """
once, real.rekey_row = real.rekey_row, lambda row, *args: (
    {when} real.subprocess_runner(real.keyscan_argv({ip!r})), once(row, *args))[1]
"""


@pytest.mark.parametrize(
    ("more", "why"),
    [
        (SCANS.format(when="", ip=IP), f"^--rekey ran ssh-keyscan: .*-- {IP}"),
        (SCANS.format(when="row['instance'] and", ip=IP), "the second --rekey ran ssh-keyscan"),
        # an ssh-keyscan the wrapper isn't in the way of: the control isn't written down either
        ("keyscan_argv = real.keyscan_argv = lambda ip: ['/bin/true', ip]",
         r"recorded as \[\]: the record can't show"),
    ],
    ids=["a scan", "a scan the second time", "no record"],
)  # fmt: skip
def test_part_2_fails_on_a_rekey_that_scans_or_a_record_that_proves_nothing(
    tmp_path, monkeypatch, more, why
):
    """Item 6: each `--rekey` prints what it always did, so only the record tells."""
    with pytest.raises(AssertionError, match=why):
        rekey_part(tmp_path, monkeypatch, more)


def test_the_last_parts_run_the_commits_launch(tmp_path, monkeypatch):
    """Item 7: `committed` is the commit under test's `workshop/`, whatever the working tree
    holds, and both launches run its launch.py."""
    asked: list[list[str]] = []

    def git(argv: list[str]) -> bytes:
        asked.append(argv)
        return tar_of({"workshop/aws/launch.py": "the commit's\n"})

    monkeypatch.setattr(rekey.workshop_of, "__defaults__", (git,))
    ran: list[list[str]] = []
    said = [
        Result(0, f"exists: {IID}\nlaunched 0, ", ""),
        Result(1, "launched 0, ", f"its Elastic IP {IP} is no longer on its VM {IID}"),
    ]

    def run(argv, env, timeout) -> Result:
        ran.append(argv)
        return said.pop(0)

    part = Part(monkeypatch, {"a36_kept": {"ip": IP, "instance": IID}, "a36_released": True})
    laptop = Laptop(tmp_path, SimpleNamespace(region="us-east-1", key_pair="zab-test"), run=run)
    root = a36.committed.__wrapped__(laptop, SimpleNamespace(commit="0" * 40))
    assert asked[0][-3:] == ["0" * 40, "--", "workshop"]
    aws = SimpleNamespace(vpc=lambda: None, ssh_sources=lambda vpc: [], fleet=lambda: [part.vm])
    server = SimpleNamespace(read=lambda path: f"slug,ip,instance\n{SLUG},{IP},{IID}\n")
    a36.test_a36_launch_leaves_the_rekeyed_row_alone(part, part, server, aws, laptop, root)
    a36.test_a36_a_row_whose_elastic_ip_went_without_rekey_fails_launch(
        part, part, server, aws, laptop, root
    )
    launch = root / "workshop" / "aws" / "launch.py"
    assert [argv[1] for argv in ran] == [str(launch)] * 2 and len(asked) == 1
    assert launch.read_text() == "the commit's\n"


def test_the_commits_launch_runs_outside_the_checkout(tmp_path):
    """Item 7: launch.py of HEAD, unpacked with `workshop/` alone, needs no other file of the
    repository to start. Skipped outside a git checkout."""
    argv = ["git", "-C", str(CHECKOUT), "rev-parse", "-q", "--verify", "HEAD"]
    if subprocess.run(argv, capture_output=True, check=False).returncode:  # noqa: S603
        pytest.skip("no git checkout here")
    root = rekey.workshop_of(tmp_path / "committed", "HEAD")
    done = subprocess.run(  # noqa: S603 - this repository's own script
        [sys.executable, str(root / "workshop" / "aws" / "launch.py"), "--help"],
        capture_output=True, text=True, timeout=60, cwd=tmp_path,
    )  # fmt: skip
    assert done.returncode == 0 and "--spares-file" in done.stdout, done.stderr
