"""`workshop/aws/adopt_spare.py --retag` (#1522; `!roster retag`, docs/ADMIN.md §3.3): the row's
VM, its volume and its Elastic IP tagged as the row's, against a fake EC2. The cases are the
case table's, posted on #1522 before the code, each near miss beside the case it is near."""

from __future__ import annotations

import dataclasses
import json
import re

import adopt_spare as ad
import aws_common as ac
import pytest

from zab.admin.actions import NOTHING, Fleet, Layout, Row, build
from zab.admin.config import RELEASE_PATTERNS, parse_admin_config
from zab.admin.grammar import Command

from .scope import FLEET_SCOPE as SCOPE
from .scope import with_scope
from .test_power import ADMIN_TOML

VM, OTHER = "i-0a11ce00", "i-0b0b0000"
UNSEEN = "(unseen)"  # `Rig.run`: an apply with no dry run just before it
IP, OTHER_IP = "203.0.113.5", "203.0.113.6"
BY_INSTANCE = f"alice's VM {VM}: found by the row's instance\n"
BY_IP = f"alice's VM {VM}: found by the row's ip and host: the row has no instance\n"
BY_TAG = BY_IP.replace("ip and host", "ip, and its tag is the row's")


def vm(iid: str, tag: str | None, ip: str, state: str = "running", **more: str) -> dict:
    tags = {**SCOPE, **({} if tag is None else {"participant": tag, "Name": f"ws-{tag}"}), **more}
    return {
        "InstanceId": iid,
        "State": {"Name": state},
        "Tags": ac.tag_list({k: v for k, v in tags.items() if v}),
        "BlockDeviceMappings": [{"DeviceName": "/dev/sda1", "Ebs": {"VolumeId": f"vol-{iid}"}}],
        "NetworkInterfaces": [{"Association": {"PublicIp": ip}}] if ip else [],
    }


def on(*vms: dict) -> list[dict]:
    return [{"InstanceId": i["InstanceId"], "State": "attached"} for i in vms]


class FakeEc2:
    def __init__(self) -> None:
        self.instances = [vm(VM, "AliceL", IP), vm(OTHER, "bob", OTHER_IP)]
        self.lost: set[str] = set()  # volumes and addresses without the scope tags
        self.disks: dict[str, list] = {}  # a volume's attachments, where not its VM's alone
        self.own: dict[str, dict[str, str]] = {}  # a volume's or an address's tags, once its own
        self.tagged: list[tuple[list[str], dict[str, str]]] = []
        self.fail: set[str] = set()  # resources CreateTags refuses
        self.error = ""

    def _on(self, inst, rid):  # as launch.py tags them: the instance's, until tagged alone
        return [] if rid in self.lost else ac.tag_list(self.own.get(rid, ac.tags_of(inst)))

    def find_instances(self, wanted, states):
        if self.error:
            raise RuntimeError(self.error)
        return [
            i for i in self.instances if ac.has_tags(i, wanted) and i["State"]["Name"] in states
        ]

    def volumes(self, ids):
        found = [(i, v) for i in self.instances for v in ad.volume_ids(i)]
        return [
            {"VolumeId": v, "Tags": self._on(i, v), "Attachments": self.disks.get(v, on(i))}
            for i, v in found if v in ids
        ]  # fmt: skip

    def addresses_on(self, iid):
        (inst,) = [i for i in self.instances if i["InstanceId"] == iid]
        rid = f"eipalloc-{iid}"
        return [
            {"AllocationId": rid, "InstanceId": iid, "Tags": self._on(inst, rid)}
            for nic in inst["NetworkInterfaces"]
        ]

    def create_tags(self, ids, new):
        if self.fail & set(ids):
            raise RuntimeError("UnauthorizedOperation")
        self.tagged.append((list(ids), dict(new)))
        for i in self.instances:
            iid = i["InstanceId"]
            for rid in (f"vol-{iid}", f"eipalloc-{iid}"):
                self.own.setdefault(rid, ac.tags_of(i))
                if rid in ids:
                    self.own[rid] = {**self.own[rid], **new}
            if iid in ids:
                i["Tags"] = ac.tag_list({**ac.tags_of(i), **new})


VOL, EIP = f"vol-{VM}", f"eipalloc-{VM}"
WANT = {"participant": "alice", "Name": "ws-alice"}
WAS = "participant='AliceL' → alice, Name='ws-AliceL' → ws-alice"


class Rig:
    def __init__(self, tmp_path, capsys) -> None:
        self.ec2, self.dir, self.capsys = FakeEc2(), tmp_path, capsys
        self.rows = {
            "alice": {"host": "ws-AliceL", "ip": IP, "region": "us-west-2", "instance": VM},
            "bob": {"host": "ws-bob", "ip": OTHER_IP, "region": "us-west-2", "instance": OTHER},
        }
        self.spares: dict | None = {}

    def run(self, *flags: str) -> tuple[int, str, str]:
        """One run of the script. One that writes, unless it has `UNSEEN` for a flag, comes after
        a dry run on the same state, as the runner's recheck does: it writes `--changes`."""
        if "--dry-run" not in flags and UNSEEN not in flags:
            assert self.run("--dry-run", *flags)[0] in (0, 1, NOTHING)
        flags = tuple(f for f in flags if f != UNSEEN)
        roster, spares = self.dir / "roster.csv", self.dir / "spares.json"
        columns = ("host", "ip", "region", "instance")
        lines = [",".join([slug, *(row[c] for c in columns)]) for slug, row in self.rows.items()]
        roster.write_text("\n".join(["slug," + ",".join(columns), *lines]) + "\n")
        if self.spares is not None:
            spares.write_text(json.dumps(self.spares))
        before = roster.read_text()
        argv = ["--retag", "--roster", str(roster), "--slug", "alice", "--spares-file"]
        changes = ("--changes", str(self.dir / "P-7" / "roster-retag.txt"))
        code = with_scope(ad.main, [*argv, str(spares), *changes, *flags])
        assert roster.read_text() == before  # `instance` is `scan_hosts.py --rekey`'s to record
        assert spares.exists() == (self.spares is not None)
        said = self.capsys.readouterr()
        return code, said.out, said.err

    def by_ip(self) -> None:
        """alice's row as before #917: no `instance`, her VM's Elastic IP."""
        self.rows["alice"]["instance"] = ""


@pytest.fixture
def rig(tmp_path, capsys, monkeypatch):
    rig = Rig(tmp_path, capsys)
    monkeypatch.setattr(ad, "Ec2", lambda region, **config: rig.ec2)
    return rig


@pytest.mark.parametrize("old", [False, True])
@pytest.mark.parametrize("state", ["running", "stopped"])
def test_the_rows_vm_is_tagged_as_the_rows(rig, old, state):
    """The VM, its volume and its address, by the row's `instance` or, for a row without one, by
    its `ip` and `host`, the plan saying which; the VM last, `Name` and `participant` alone (the
    role's `Retag` allows no other key). A second run has nothing to change."""
    if old:
        rig.by_ip()
    rig.ec2.instances[0]["State"]["Name"] = state
    how = BY_IP if old else BY_INSTANCE
    lines = how + "".join(f"tag {rid}: {WAS}\n" for rid in (EIP, VOL, VM))
    assert rig.run("--dry-run") == (0, lines + "(dry run: nothing changed)\n", "")
    assert rig.ec2.tagged == []
    assert rig.run() == (0, lines + f"tagged {EIP}, {VOL}\ntagged {VM}\n", "")
    assert rig.ec2.tagged == [([EIP, VOL], WANT), ([VM], WANT)]
    done = f"{EIP}, {VOL}, {VM}: tagged participant=alice, Name=ws-alice already: nothing to change"
    how = BY_TAG if old else BY_INSTANCE  # its `host` still names the tag it had
    assert rig.run("--dry-run") == (NOTHING, f"{how}{done}\n", "")
    assert rig.run() == (0, f"{how}{done}\n", "") and len(rig.ec2.tagged) == 2


@pytest.mark.parametrize("host", ["", "ws-bob"])
@pytest.mark.parametrize("tag", ["Alice", " alice ", "ALICE"])
def test_a_tag_wrong_by_case_or_spaces_is_corrected(rig, tag, host):
    """In any case, with spaces or without; another row's empty `host` records no tag."""
    rig.rows["bob"]["host"] = host
    rig.ec2.instances[0] = vm(VM, tag, IP)
    rig.ec2.own[VOL] = {**SCOPE, "participant": ""}
    code, out, _ = rig.run()
    assert code == 0 and f"tag {VM}: participant={tag!r} → alice" in out


@pytest.mark.parametrize(
    ("own", "said"),
    [
        ({EIP: {"participant": "AliceL"}}, f"tag {EIP}: participant='AliceL' → alice\n"),
        ({VOL: {"Name": "x"}}, f"tag {VOL}: Name='x' → ws-alice\n"),
        ({VOL: {"participant": ""}}, f"tag {VOL}: participant='' → alice\n"),
    ],
)
def test_only_what_is_wrong_is_tagged(rig, own, said):
    rig.ec2.instances[0] = vm(VM, "alice", IP)
    rig.ec2.own = {rid: {**SCOPE, **WANT, **tags} for rid, tags in own.items()}
    assert rig.run()[1] == f"{BY_INSTANCE}{said}tagged {next(iter(own))}\n"
    assert [ids for ids, _ in rig.ec2.tagged] == [list(own)]


@pytest.mark.parametrize("old", [False, True])
@pytest.mark.parametrize("fails", [EIP, VM])
def test_a_run_cut_short_is_finished_by_the_same_command(rig, old, fails):
    """The VM is tagged last, so the row still finds it by its old tag, by `ip` and `host` too."""
    if old:
        rig.by_ip()
    rig.ec2.fail = {fails}
    code, _, err = rig.run()
    batch = f"{EIP}, {VOL}" if fails == EIP else VM
    assert (code, err) == (1, f"FAILED: {batch} not tagged (RuntimeError: UnauthorizedOperation): "
                              "request it again, which tags what is left\n")  # fmt: skip
    assert ac.tags_of(rig.ec2.instances[0])["participant"] == "AliceL"
    rig.ec2.fail, rig.ec2.tagged = set(), []
    assert rig.run()[0] == 0
    assert [ids for ids, _ in rig.ec2.tagged] == ([[EIP, VOL]] if fails == EIP else []) + [[VM]]
    assert rig.run("--dry-run")[0] == NOTHING


def _row(slug="alice", **cells):
    return lambda rig: rig.rows[slug].update(cells)


def _vm(n, *args, **more):
    return lambda rig: rig.ec2.instances.__setitem__(n, vm(*args, **more))


def _also(*args, **more):
    return lambda rig: rig.ec2.instances.append(vm(*args, **more))


def _set(what, value):
    return lambda rig: setattr(rig if what == "spares" else rig.ec2, what, value)


NO_LIVE = f"alice's VM {VM} is no live VM in us-west-2 with "
OLD = "alice's row has no instance, and "
REFUSED = {
    # the row's `instance`, never the VM at its `ip` instead
    "terminated": ([_vm(0, VM, "AliceL", IP, "terminated")], NO_LIVE),
    "shutting down": ([_vm(0, VM, "AliceL", IP, "shutting-down")], NO_LIVE),
    "out of scope": ([_vm(0, VM, "AliceL", IP, workshop="other-2026")], NO_LIVE),
    "an instance gone, a VM at its ip": (
        [_row(instance="i-0dead000")], "alice's VM i-0dead000 is no live VM"
    ),
    "another region": ([_row(region="us-east-2")], "alice's VM is in us-east-2, not us-west-2"),
    # what the VM is
    "no tag": ([_vm(0, VM, None, IP)], f"alice's VM {VM} has no participant tag"),
    "a blank tag": ([_vm(0, VM, " ", IP)], f"alice's VM {VM} has no participant tag"),
    "the server": ([_vm(0, VM, "AliceL", IP, **{"zab-admin": "x"})], "has tagged zab-admin"),
    # whose it is
    "another row's ip": (  # alice's own `ip` cell empty: two rows at one are another fault
        [_row(ip=""), _row("bob", instance="", ip=IP)],
        f"{VM} is named in the roster by alice (its instance {VM}); bob (its ip {IP}): ",
    ),
    "a spare": (
        [_set("spares", {"w/r/zab-spare-1": {"instance_id": VM}})],
        f"{VM} is the spare w/r/zab-spare-1 of spares.json, which isn't marked adopted_by alice",
    ),
    "a spare another row adopted": (
        [_set("spares", {"w/r/zab-spare-1": {"instance_id": VM, "adopted_by": "bob"}})],
        "isn't marked adopted_by alice",
    ),
    "a spare by its address": (
        [_set("spares", {"w/r/zab-spare-1": {"ip": IP}})], "isn't marked adopted_by alice"
    ),
    "another row's tag": (
        [_vm(0, VM, "bob", IP)],
        f"{VM} is tagged participant=bob, another row's: the row of alice or of bob may name the "
        "wrong VM",
    ),
    "another row's tag, in another case": (
        [_vm(0, VM, " Bob", IP), _row("bob", host="")], "participant=bob, another"
    ),
    # from before slugs, each row's `host` its own VM's tag: the two `instance` cells swapped
    "another row's tag, its login": (
        [
            _vm(1, OTHER, "BobL", OTHER_IP), _row(instance=OTHER),
            _row("bob", host="ws-BobL", instance=VM),
        ],
        f"{OTHER} is named in the roster by alice (its instance {OTHER}); bob (its host ws-BobL): "
        "it is tagged participant=BobL, which bob's `host` records",
    ),
    "an address tagged as another row's, its login": (
        [_row("bob", host="ws-BobL"), _set("own", {EIP: {**SCOPE, "participant": "BobL"}})],
        f"{EIP} is tagged participant=bobl, another row's",
    ),
    # a blank in the tag, and so in the `host` that records it (Codex 8009144616 on #1720)
    "another row's tag, its login after a blank": (
        [
            _vm(1, OTHER, " BobL", OTHER_IP), _row(instance=OTHER),
            _row("bob", host="ws- BobL", instance=VM),
        ],
        f"{OTHER} is named in the roster by alice (its instance {OTHER}); bob (its host ws- BobL)",
    ),
    "an address tagged as another row's, its login after a blank": (
        [_row("bob", host="ws- BobL"), _set("own", {EIP: {**SCOPE, "participant": " BobL"}})],
        f"{EIP} is tagged participant=bobl, another row's",
    ),
    # the same, where bob's login is alice's slug but for its case (Codex on #1720): without the
    # refusal, `!teardown alice` would end bob's VM
    "another row's tag, its login the slug": (
        [
            _vm(1, OTHER, "Alice", OTHER_IP), _row(instance=OTHER),
            _row("bob", host="ws-Alice", instance=VM),
        ],
        "bob (its host ws-Alice): it is tagged participant=Alice, which bob's `host` records",
    ),
    "a volume tagged as another row's, its login the slug": (
        [_row("bob", host="ws-Alice"), _set("own", {VOL: {**SCOPE, "participant": "Alice"}})],
        "bob's host records participant=alice too",
    ),
    "the row's tags, which another row's host records too": (  # `NOTHING` without that `host`
        [_vm(0, VM, "alice", IP), _row("bob", host="ws-alice")],
        "bob (its host ws-alice): it is tagged participant=alice, which bob's `host` records",
    ),
    # refused before the first write, not by the retry of a run cut short (Codex on #1720)
    "every tag old, and another row's host records the slug": (
        [_row("bob", host="ws-alice")],
        "bob's host records participant=alice too, the tag to give: the row of alice or of bob may "
        "name the wrong VM: a deployer checks both",
    ),
    "a volume tagged as another row's": (
        [_set("own", {VOL: {**SCOPE, "participant": "bob"}})], f"{VOL} is tagged participant=bob"
    ),
    "a spare's tag": ([_vm(0, VM, "zab-spare-1", IP)], "a spare handed over by hand keeps that"),
    "two VMs": (
        [_also("i-0c0c0000", "alice", "203.0.113.7", "stopped")],
        "i-0c0c0000 (participant='alice') is tagged as alice's too: a deployer checks which VM",
    ),
    "two VMs, in another case": ([_also("i-0c0c0000", "ALICE ", "")], "(participant='ALICE ')"),
    # the `instance` names a VM whose own row is gone, beside the row's VM (review of #1720)
    "another VM with the tag that the row's host records": (
        [_also("i-0c0c0000", "carol", "203.0.113.7"), _row(instance="i-0c0c0000")],
        f"{VM} has the tag that alice's own host records, participant=alicel: the row may name the "
        "wrong VM: a deployer checks which one is alice's",
    ),
    "another VM with that tag, after a blank": (
        [
            _vm(0, VM, " AliceL", IP), _also("i-0c0c0000", "carol", "203.0.113.7"),
            _row(host="ws- AliceL", instance="i-0c0c0000"),
        ],
        f"{VM} has the tag that alice's own host records, participant=alicel",
    ),
    "a volume on another's VM too": (
        [lambda rig: rig.ec2.disks.update({VOL: on(*rig.ec2.instances)})],
        f"EC2 shows {VOL} on {VM}, {OTHER}, not on {VM} alone: a deployer checks whose it is",
    ),
    "a volume moved to another's VM": (
        [lambda rig: rig.ec2.disks.update({VOL: on(rig.ec2.instances[1])})],
        f"EC2 shows {VOL} on {OTHER}, not on {VM} alone",
    ),
    "a volume detached": ([_set("disks", {VOL: []})], f"EC2 shows {VOL} on no VM, not on {VM}"),
    # what the role may tag
    "a volume without a scope tag": ([_set("lost", {VOL})], f"{VOL}, on {VM}, lacks one of"),
    "an address without a scope tag": ([_set("lost", {EIP})], f"{EIP}, on {VM}, lacks one of"),
    # ... in any case, before the advice to give it the scope tags
    "a volume of the server's": (
        [_set("own", {VOL: {"participant": "AliceL", "Zab-Admin": "1"}})],
        f"{VOL}, on {VM}, is tagged zab-admin, as only the admin server's own are",
    ),
    "an address of the server's": (
        [_set("own", {EIP: {**SCOPE, "zab-admin": ""}})], f"{EIP}, on {VM}, is tagged zab-admin"
    ),
    "an address tagged zab-admin, its tags right": (  # `NOTHING` without the check
        [_vm(0, VM, "alice", IP), _set("own", {EIP: {**SCOPE, **WANT, "Zab-Admin": "server"}})],
        f"{EIP}, on {VM}, is tagged zab-admin, as only the admin server's own are",
    ),
    "a volume EC2 doesn't show": (
        [lambda rig: setattr(rig.ec2, "volumes", lambda ids: [])], f"{VOL}, on {VM}, lacks one of"
    ),
    "no volume yet": (
        [lambda rig: rig.ec2.instances[0].update(BlockDeviceMappings=[])],
        f"EC2 shows no volume on {VM} yet: request again in a minute",
    ),
    "EC2 fails": ([_set("error", "ExpiredToken")], "the EC2 lookup failed: RuntimeError: Expired"),
}  # fmt: skip
NEAR_MISSES = {  # a row without an `instance`, whose `ip` and `host` don't both name the VM
    "host names another tag": (
        [_row(host="ws-alice")],
        f"{OLD}its host (ws-alice) doesn't name the tag of the VM {VM} at its ip, "
        "participant=AliceL: a deployer checks whose VM it is",
    ),
    "host names it in another case": ([_row(host="ws-alicel")], "doesn't name the tag of the VM"),
    "host empty": ([_row(host="")], f"{OLD}its host (empty) doesn't name the tag"),
    "its ip on another row's VM": (
        [_row(ip=OTHER_IP), _row("bob", ip="")],
        f"{OLD}its host (ws-AliceL) doesn't name the tag of the VM {OTHER} at its ip, "
        "participant=bob",
    ),
    "its ip on another row's VM, which host names": (
        [_row(ip=OTHER_IP, host="ws-bob"), _row("bob", ip="")],
        f"{OTHER} is named in the roster by alice (its ip {OTHER_IP}); bob (its instance {OTHER})",
    ),
    "two rows with that ip": (
        [_row("bob", instance="", ip=IP)], f"duplicate ip '{IP}': rows alice and bob. "
    ),
    "two rows with that ip, one with an instance": (
        [_row("bob", ip=IP)], f"duplicate ip '{IP}': rows alice and bob. One of them kept an "
    ),
    "its ip on no VM": (
        [_vm(0, VM, "AliceL", "203.0.113.99")], f"{OLD}EC2 shows its ip {IP} on no live VM in us-"
    ),
    "its ip on a VM out of scope": (
        [_vm(0, VM, "AliceL", IP, workshop="other-2026")], "on no live VM in us-west-2 with "
    ),
    "its ip on two VMs": (
        [_also("i-0c0c0000", "AliceL", IP)], f"EC2 shows its ip {IP} on {VM}, i-0c0c0000 in us-"
    ),
    "no ip": ([_row(ip="")], "alice's row names no VM: it has no instance and no ip"),
    "a spare's tag": ([_vm(0, VM, "zab-spare-1", IP)], "a spare handed over by hand keeps that"),
}  # fmt: skip


@pytest.mark.parametrize(
    ("old", "changes", "why"),
    [(False, *case) for case in REFUSED.values()]
    + [(True, *case) for case in NEAR_MISSES.values()],
    ids=[*REFUSED, *(f"no instance: {name}" for name in NEAR_MISSES)],
)
def test_a_vm_not_shown_to_be_the_rows_alone_is_refused(rig, old, changes, why):
    if old:
        rig.by_ip()
    for change in changes:
        change(rig)
    for flags in (["--dry-run"], []):
        code, out, err = rig.run(*flags)
        assert (code, out) == (1, "") and err.startswith("refusing: ") and why in err, err
    assert rig.ec2.tagged == []


def test_the_plans_text_never_depends_on_ec2s_order(rig, monkeypatch):
    """Two volumes, which EC2 may list either way: the plan is hashed on this text."""
    disks = [{"Ebs": {"VolumeId": vid}} for vid in ("vol-b", "vol-a")]
    rig.ec2.instances[0]["BlockDeviceMappings"] = disks
    said = []
    for order in (("vol-a", "vol-b"), ("vol-b", "vol-a")):
        alice = rig.ec2.instances[0]
        there = [{"VolumeId": v, "Tags": alice["Tags"], "Attachments": on(alice)} for v in order]
        monkeypatch.setattr(rig.ec2, "volumes", lambda ids, there=there: there)
        said.append(rig.run("--dry-run"))
    assert said[0] == said[1] and said[0][1].count("tag vol-") == 2


def test_the_apply_tags_only_what_the_last_recheck_showed(rig):
    """Codex on #1720: a volume attached after the runner's recheck, though the scope's and
    tagged as the VM was, is one no approver saw. No file of approved changes: refused too."""
    code, _, err = rig.run(UNSEEN)
    assert (code, rig.ec2.tagged) == (1, []) and "the approved changes: No such file" in err
    assert rig.run("--dry-run")[0] == 0
    disks = rig.ec2.instances[0]["BlockDeviceMappings"]
    disks.append({"Ebs": {"VolumeId": "vol-late"}})
    code, out, err = rig.run(UNSEEN)
    assert (code, rig.ec2.tagged) == (1, []) and "tag vol-late: " in out
    assert err == (
        "refusing: the row, its VM or the tags changed since the plan was last checked, so these "
        "are not the approved changes: request !roster retag alice again\n"
    )
    disks.pop()
    assert rig.run(UNSEEN)[0] == 0 and rig.ec2.tagged[-1] == ([VM], WANT)
    with pytest.raises(SystemExit):  # never without the file's name
        with_scope(ad.main, ["--retag", "--roster", "r", "--slug", "alice"])


@pytest.mark.parametrize("host", ["", "ws-AliceL", "ws-alice"])
def test_a_tag_that_is_the_rows_already_is_said_so_not_the_host(rig, host):
    """A row without an `instance` whose VM has its slug, its address alone tagged otherwise:
    the plan never says that its `host` named the VM (Codex on #1720)."""
    rig.by_ip()
    rig.rows["alice"]["host"] = host
    rig.ec2.instances[0]["Tags"] = ac.tag_list({**SCOPE, **WANT})
    rig.ec2.own[EIP] = {**SCOPE, "participant": "AliceL", "Name": "ws-AliceL"}
    rig.ec2.instances.append(vm("i-0c0c0000", None, ""))  # no one's: an empty `host` names no tag
    assert rig.run() == (0, BY_TAG + f"tag {EIP}: {WAS}\ntagged {EIP}\n", "")


def test_a_stray_ip_never_decides_for_a_row_with_an_instance(rig):
    """The `ip` of a row that has an `instance` is where its VM was: it is not looked at."""
    rig.rows["alice"]["ip"] = OTHER_IP
    assert rig.run()[0] == 0 and rig.ec2.tagged[-1][0] == [VM]


@pytest.mark.parametrize("spares", [None, {"w/r/s": {"instance_id": VM, "adopted_by": "alice"}}])
def test_a_spare_the_row_adopted_and_a_workshop_without_spares(rig, spares):
    rig.spares = spares
    assert rig.run()[0] == 0


def test_a_spares_file_that_doesnt_read_is_refused(rig, monkeypatch):
    monkeypatch.setattr(json, "dumps", lambda _: "{")
    code, _, err = rig.run()
    assert code == 1 and "spares.json is not valid JSON" in err and rig.ec2.tagged == []


def test_the_bots_list_runs(rig, tmp_path, capsys):
    """`!roster retag alice`'s argument lists, as `zab.admin.actions` builds them, are ones the
    script takes, with both of the fleet's scope tags."""
    (workshop,) = parse_admin_config(ADMIN_TOML).workshops
    roster = tmp_path / "roster.csv"
    roster.write_text(f"slug,host,ip,instance\nalice,ws-AliceL,{IP},\n")
    workshop = dataclasses.replace(workshop, roster=str(roster), out_dir=str(tmp_path))
    fleet = Fleet(workshop, (Row("alice", IP),), (), re.compile(RELEASE_PATTERNS["final"]))
    for inst in rig.ec2.instances:
        inst["Tags"] = ac.tag_list({**ac.tags_of(inst), "zab-scope": "mathagents"})
    layout = Layout(runs=str(tmp_path / "runs"))
    (step,) = build(Command("roster retag", slug="alice"), fleet, layout=layout, plan="P-7").steps
    assert step.argv[5].endswith("/workshop/aws/adopt_spare.py")  # python -E -s -B -u <script>
    assert ad.main(list(step.dry_run[6:])) == 0 and rig.ec2.tagged == []
    assert ad.main(list(step.argv[6:])) == 0, capsys.readouterr().err
    assert rig.ec2.tagged[-1] == ([VM], WANT)
    assert ad.main(list(step.dry_run[6:])) == NOTHING
