"""#1760: a VM launched before slugs carries its participant's GitHub login as its `participant`
tag, which the row's `host` records (`ws-<login>`). Here bob's login is `alice`, another row's
slug: his VM reads as hers by its tag, and no script takes it for hers."""

from __future__ import annotations

import copy
import itertools

import admin_common
import aws_common as ac
import launch
import power
import protect
import push_waker
import pytest
import scan_hosts
import teardown

from . import test_aws
from .scope import FLEET_SCOPE, REGION

HERS, HIS = "i-0a11ce00", "i-0b0b0000"
HER_IP, HIS_IP = "203.0.113.5", "203.0.113.6"


def vm(iid: str, tag: str, ip: str, state: str = "running") -> dict:
    return {
        "InstanceId": iid,
        "State": {"Name": state},
        "PublicIpAddress": ip,
        "Tags": ac.tag_list(launch.participant_tags(tag, FLEET_SCOPE)),
    }


def row(slug: str, host: str, ip: str = "", instance: str = "") -> dict[str, str]:
    email, region = f"{slug}@example.org", REGION if ip else ""
    return dict(slug=slug, email=email, host=host, ip=ip, instance=instance, region=region)


class Ec2(test_aws.FakeEc2):
    """Two VMs: hers, tagged with her login from before slugs, and his, tagged with `login`."""

    def __init__(self, login: str = "alice", state: str = "running") -> None:
        super().__init__({HERS: vm(HERS, "AliceL", HER_IP), HIS: vm(HIS, login, HIS_IP, state)})

    def find_instances(self, tags, states, *, ids=None, deadline=None, clock=None):
        return copy.deepcopy(super().find_instances(tags, states, ids=ids))

    def start(self, ids):
        self.calls.append(("start", list(ids)))

    def acted(self) -> list[tuple]:
        return [c for c in self.calls if not c[0].startswith("find_") and c[0] != "protection"]


def swapped(login: str = "alice") -> list[dict[str, str]]:
    """Alice's `instance` names his VM, and his row hers: his `host` alone says whose it is."""
    return [row("alice", "ws-AliceL", HIS_IP, HIS), row("bob", f"ws-{login}", HER_IP, HERS)]


def saved(tmp_path, rows) -> str:
    ac.write_roster(path := str(tmp_path / "roster.csv"), rows)
    return path


def torn_down(ec2, path, log, **kw) -> int:
    kw = {"only": ["alice"], "region": REGION, "yes": True, "roster": path} | kw
    return teardown.teardown(ec2, FLEET_SCOPE, log=log.append, **kw)


NO_VM = row("bob", "ws-alice")  # his row's VM cells empty: his `host` alone is left to say so
EITHERS = "it is tagged participant=alice, which bob's `host` records: a deployer checks whose VM"


@pytest.mark.parametrize(
    ("rows", "by", "fix"),
    [
        (swapped(), f"alice (its instance {HIS}); bob (its host ws-alice)", EITHERS),
        ([swapped()[0], NO_VM], f"alice (its instance {HIS}); bob (its host ws-alice)", EITHERS),
        ([row("alice", "ws-AliceL", HER_IP, HERS), NO_VM], "bob (its host ws-alice)",
         "bob's row alone names it, tagged participant=alice: check whose VM it is"),
    ],
    ids=["swapped", "no VM cells", "no VM cells, hers right"],
)  # fmt: skip
@pytest.mark.parametrize("dry_run", [True, False])
def test_teardown_never_ends_a_vm_that_another_rows_host_names(tmp_path, rows, by, fix, dry_run):
    """`teardown.py --only alice` finds his VM by its tag, and no cell but his `host` says whose
    it is: refused in the dry run and the apply, nothing terminated, released or written."""
    ec2, path, log = Ec2(), saved(tmp_path, rows), []
    before = (tmp_path / "roster.csv").read_text()
    assert torn_down(ec2, path, log, dry_run=dry_run) == teardown.NOTHING_ENDED, log
    assert log[0].startswith(
        f"refused: {HIS} (participant alice) is named in the roster by {by}, a row outside this "
        f"run among them: never terminated then; {fix}"
    ), log[0]
    assert ec2.acted() == [] and (tmp_path / "roster.csv").read_text() == before


def test_teardown_says_which_vm_no_row_names(tmp_path):
    """The review of #1720: alice's row names another VM, and no row the one with her tag. A stray
    goes with her teardown, as before; a line says that it may be somebody else's. None where her
    row names it, or no VM. The line is the first, since a plan shows 40 alone."""

    def plan(*cells) -> list[str]:
        path, log = saved(tmp_path, [row("alice", "ws-AliceL", *cells), row("bob", "ws-bob")]), []
        assert torn_down(Ec2(), path, log, dry_run=True) == 0
        return log

    assert f"terminate {HIS} " in (rest := plan())[0] and plan(HIS_IP, HIS) == rest
    for cells in ((HER_IP, HERS), (HER_IP,)):  # by its `instance`, or before #917 by its `ip`
        check, *others = plan(*cells)
        assert check.startswith(
            f"check {HIS}: this run ends it, tagged as alice's, but no row names it, and alice's "
            f"names {cells[-1]}: a stray, or another participant's VM"
        )
        assert others == rest


def test_teardown_and_protection_off_read_the_hosts_again(tmp_path):
    """Before teardown's own call too: his `host` comes to record the tag while its question
    waits. And `protect.py --off`, `!retire`'s step before it (#1404), refuses the same VM."""
    ec2, path, log = Ec2(), saved(tmp_path, swapped("BobL")), []

    def meanwhile(question: str) -> str:
        saved(tmp_path, swapped("alice"))
        return "y"

    assert torn_down(ec2, path, log, yes=False, confirm=meanwhile) == teardown.NOTHING_ENDED
    assert "bob (its host ws-alice)" in log[-2] and ec2.acted() == [], log
    ec2.attributes[HIS] = [True, "stop"]
    assert protect.protect(ec2, FLEET_SCOPE, only=["alice"], off=True, log=log.append,
                           roster=path) == protect.NAMED  # fmt: skip
    assert "bob (its host ws-alice), a row outside this run among them" in log[-2], log
    assert ec2.attributes[HIS] == [True, "stop"]


def by_power(ec2, rows) -> str:
    log: list[str] = []
    chosen = power.select(rows, {}, only=["alice"], region=REGION, scope=FLEET_SCOPE)
    power.power(ec2, chosen.targets, FLEET_SCOPE, start=True, log=log.append,
                claimed=chosen.claimed)  # fmt: skip
    return log[0]


def by_ssh(ec2, rows) -> str:  # every script that connects, by the run's `lookup`
    vms = list(ec2.instances.values())
    where = admin_common.Addresses(lambda: vms, REGION, named=ac.named_vms(rows))
    return admin_common.host_of(rows[0], where)


def by_start_stopped(ec2, rows) -> str:
    made = power.StartStop(ec2, FLEET_SCOPE, rows[:1], at_once=1, in_use=lambda row: [],
                           unread_reasons=(), named=ac.named_vms(rows))  # fmt: skip
    return made.shared.get("alice") or f"found {made.vms['alice']}"


def by_waker(ec2, rows) -> None:
    push_waker.check_owned(ec2.instances[HIS], rows[0], "alice", rows)


def by_rekey(ec2, rows) -> str:
    hers = rows[0] | {"instance": ""}  # his VM at her `ip`: `--rekey` would record his ID
    vms, named = ac.Vms(ec2.instances.values()), ac.named_vms([hers, *rows[1:]])
    scan = scan_hosts.rekey_row(hers, vms, {}, named, REGION)
    assert (scan.status == "error") == (hers["instance"] == "")
    return scan.detail


@pytest.mark.parametrize("site", [by_power, by_ssh, by_start_stopped, by_waker, by_rekey])
def test_no_script_takes_a_vm_for_a_row_by_a_tag_that_anothers_host_records(site):
    """Beside it his login is `BobL`, so that the tag `alice` is hers alone: hers, as before."""

    def said(ec2, rows) -> str:
        try:
            return str(site(ec2, rows))
        except ValueError as exc:
            return str(exc)

    ec2 = Ec2(state="stopped" if site in (by_power, by_start_stopped) else "running")
    refusal = said(ec2, swapped())
    assert HIS in refusal and "bob's" in refusal, refusal
    if site not in (by_start_stopped, by_rekey):  # whose text is a cell of her row's
        assert "alice" in refusal, refusal
    assert ec2.acted() == []
    assert "bob" not in said(ec2, [swapped()[0], row("bob", "ws-BobL")])


def test_the_row_whose_host_records_the_tag_keeps_its_vm():
    """Every cell right: his VM is his by his `host`, as before."""
    rows = [row("alice", "ws-AliceL", HER_IP, HERS), row("bob", "ws-alice", HIS_IP, HIS)]
    assert [by_ssh(Ec2(), rows), by_ssh(Ec2(), rows[::-1])] == [HER_IP, HIS_IP]


def test_a_login_that_is_the_slug_but_for_its_case_is_no_pair(tmp_path):
    """Every cell right, and bob's login `Alice`, as GitHub writes it: her VM is tagged `alice`,
    which his `host` doesn't record, as EC2 and `owner_problem` read a tag. Each command takes
    hers for her, as before #1760 (the review of #1765)."""
    rows = [row("alice", "ws-alice", HER_IP, HERS), row("bob", "ws-Alice", HIS_IP, HIS)]
    ec2, path, log, summary = Ec2("Alice"), saved(tmp_path, rows), [], launch.Summary()
    ec2.instances[HERS] = vm(HERS, "alice", HER_IP)
    assert torn_down(ec2, path, log, dry_run=True) == 0, log
    ends = f"terminate {HERS} ws-alice (running, participant alice)"
    assert log == [ends, "dry run: nothing changed"]
    push_waker.check_owned(ec2.instances[HERS], rows[0], "alice", rows)
    assert [by_ssh(ec2, rows), by_ssh(ec2, rows[::-1])] == [HER_IP, HIS_IP]
    assert "FAILED" not in by_power(ec2, rows)
    launch.launch(rows, ec2, test_aws.opts(region=REGION), summary=summary, log=log.append,
                  ssh_ready=lambda ip: True)  # fmt: skip
    assert summary.existing == ["alice"] and not (summary.failed or summary.launched)


@pytest.mark.parametrize("first", ["alice", "bob"])
@pytest.mark.parametrize("cells", [(HIS_IP, HIS), ()], ids=["his cells right", "his host alone"])
@pytest.mark.parametrize("tags", [("alice",), ("alice", "bob"), ("carol",)], ids="+".join)
def test_launch_leaves_both_rows_that_one_tag_may_mean(tmp_path, tags, cells, first):
    """Her row without a VM was given his, found by the tag. Both rows fail, unchanged, nothing
    launched: so where no VM has the tag now, since a new one would read as his; and where one
    tagged `bob` would have his `host` written anew, which alone says whose the other is (Codex
    round 1 on #1765). Hers fails again from the roster saved then (round 2)."""
    ec2, log = Ec2(tags[0]), []
    ec2.instances |= {HIS + tag: vm(HIS + tag, tag, "") for tag in tags[1:]}
    rows = [row("alice", ""), row("bob", "ws-alice", *cells)][:: 1 if first == "alice" else -1]
    path, before = saved(tmp_path, rows), [(r["host"], r["instance"]) for r in rows]
    for only, failed in ((None, ["alice", "bob"]), (["alice"], ["alice"]), (["bob"], ["bob"])):
        summary, rows = launch.Summary(), ac.read_roster(path)
        launch.launch(rows, ec2, test_aws.opts(only=only, region=REGION), summary=summary,
                      log=log.append, ssh_ready=lambda ip: True)  # fmt: skip
        assert sorted(summary.failed) == failed and not summary.old_vms
        for why in summary.failed.values():
            assert why.startswith("bob's host records participant=alice, and alice is another row")
        assert [(r["host"], r["instance"]) for r in rows] == before and ec2.acted() == []
        saved(tmp_path, rows)


HOSTS = ("", "ws-{0}", "ws-{0}L", "ws-zab-spare-1", "ws-Carol")
TAGS = ("alice", "AliceL", "bob", "BobL", "zab-spare-1", "Carol")


def test_a_roster_without_such_a_pair_passes_as_before(monkeypatch):
    """Every `host` of the two rows against every tag: a VM that passed for alice, by its tag and
    by the rows that name it, passes still, unless bob's `host` records that tag."""
    refused = set()
    for hers, his, tag in itertools.product(HOSTS, (*HOSTS, "ws-alice", "ws-Alice", "alice"), TAGS):
        rows = [row("alice", hers.format("Alice"), HIS_IP, HIS), row("bob", his.format("Bob"))]
        inst = vm(HIS, tag, HIS_IP)
        if ac.owner_problem("alice", inst, host=rows[0]["host"]):
            continue  # not hers by its tag: refused before, and now

        def taken(rows=rows, inst=inst) -> bool:
            owners = [ac.claims(ac.Vms([inst]), ac.named_vms(r))[HIS] for r in (rows, rows[::-1])]
            assert (owners[0] != ["alice"]) == bool(ac.Naming(rows).outside(inst, ["alice"]))
            assert sorted(owners[0]) == sorted(owners[1])  # in any order of the rows
            return owners[0] == ["alice"]

        with monkeypatch.context() as before:
            before.setattr(ac, "recorded_tag", lambda row: "")
            assert taken()
        if not taken():
            refused.add((rows[1]["host"], tag))
    assert refused == {("ws-alice", "alice"), ("ws-Carol", "Carol")}
