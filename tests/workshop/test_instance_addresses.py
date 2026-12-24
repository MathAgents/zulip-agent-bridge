"""#917: a VM the roster names by its instance is reached at the address EC2 shows for it now
(`admin_common.Addresses`, read before the connections, never kept across runs), its host key
pinned under the instance (`Host`, `HostKeyAlias`), in every script that connects to VMs."""

from __future__ import annotations

import copy
import json
import pathlib
import re

import admin_common as ac
import aws_common
import collect_exports
import final_sync
import join_server
import provision_repos
import push_config as pc
import pytest
import scan_hosts
import status
import trust_fix

from .test_admin_push import ALICE, KH, FakeRunner, _release_is_this_checkout, out_dir

__all__ = ["_release_is_this_checkout", "out_dir"]  # the fixtures, by name

IID = "i-0123456789abcdef0"
NOW = "198.51.100.30"  # the address AWS gave alice's VM at its latest start
ROW = {"slug": "alice", "github": "alice", "repo": "alice/thesis", "zulip_user_id": "101",
       "host": "ws-alice", "ip": ALICE, "instance": IID, "region": "us-west-2",
       "repo_status": "ok"}  # fmt: skip


def vm(state: str = "running", *, ip: str = NOW, participant: str = "alice") -> dict:
    return {"InstanceId": IID, "State": {"Name": state},
            "PublicIpAddress": ip if state == "running" else None,
            "Tags": [{"Key": "participant", "Value": participant}]}  # fmt: skip


class Reads:
    """The lookup's DescribeInstances: each read answers the next of `answers` (the last one
    again once they run out), and is counted."""

    def __init__(self, *answers: list[dict]) -> None:
        self.answers, self.count = list(answers), 0

    def __call__(self) -> list[dict]:
        self.count += 1
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def test_an_address_is_read_once_and_again_for_a_vm_that_wasnt_running():
    """Read at the first row that needs it; a VM not running then (stopped, or pending without
    an address yet) is read again at its next need, as a run that started it meanwhile has it;
    one running keeps its read for the run."""
    reads = Reads([vm("stopped")], [vm("pending", ip="")], [vm()], [vm(ip="198.51.100.99")])
    addresses = ac.Addresses(reads, "us-west-2")
    for _ in range(2):
        with pytest.raises(ValueError, match=f"alice's VM {IID} is (stopped|pending): it has an"):
            ac.host_of(ROW, addresses)
    host = ac.host_of(ROW, addresses)
    assert (host, host.alias, reads.count) == (NOW, IID, 3)
    assert ac.host_of(ROW, addresses) == NOW and reads.count == 3  # running: kept for the run
    addresses.forget(IID)  # started since (`start_stop`'s readiness): read again
    assert ac.host_of(ROW, addresses) == "198.51.100.99" and reads.count == 4


def test_a_pass_over_a_stopped_fleet_reads_it_once():
    """Codex on #1322: each row's first need takes the run's read; only a later need of a VM
    that read had stopped reads again."""
    fleet = [{**vm("stopped"), "InstanceId": f"i-{n:017x}"} for n in range(50)]
    reads = Reads(fleet)
    addresses = ac.Addresses(reads, "us-west-2")
    for n in range(50):
        with pytest.raises(ValueError, match="is stopped"):
            ac.host_of({**ROW, "instance": f"i-{n:017x}"}, addresses)
    assert reads.count == 1
    with pytest.raises(ValueError, match="is stopped"):
        ac.host_of({**ROW, "instance": f"i-{0:017x}"}, addresses)
    assert reads.count == 2
    assert not addresses.still_at(f"i-{1:017x}", NOW) and reads.count == 3


def test_a_vm_started_since_an_old_read_is_read_again_at_its_first_need():
    """The review of #1322 (N1): bob's VM was stopped at the run's read, made at alice's need,
    and started since by someone else (the waker). At its first need, a read more than
    `STALE_READ_S` old is taken again, and bob's VM is reached; a newer one is kept, so a pass
    over a stopped fleet reads once a minute at most."""
    bob = {**ROW, "slug": "bob", "instance": "i-0b0b0b0b", "host": "ws-bob"}
    stopped = {**vm("stopped", participant="bob"), "InstanceId": "i-0b0b0b0b"}
    up = {**vm(ip="198.51.100.41", participant="bob"), "InstanceId": "i-0b0b0b0b"}
    now = [0.0]
    reads = Reads([vm(), stopped], [vm(), up])
    addresses = ac.Addresses(reads, "us-west-2", clock=lambda: now[0])
    assert ac.host_of(ROW, addresses) == NOW and reads.count == 1  # alice's need: the read
    now[0] = ac.STALE_READ_S - 1
    with pytest.raises(ValueError, match="bob's VM i-0b0b0b0b is stopped"):
        ac.host_of(bob, addresses)  # a read under a minute old: kept
    assert reads.count == 1
    fresh = ac.Addresses(Reads([vm(), stopped], [vm(), up]), "us-west-2", clock=lambda: now[0])
    now[0] = 0.0
    assert ac.host_of(ROW, fresh) == NOW
    now[0] = ac.STALE_READ_S + 1
    assert ac.host_of(bob, fresh) == "198.51.100.41"  # older: read again, bob's VM is up


def test_a_vm_read_running_is_read_again_once_the_read_is_old():
    """#1410, item 2: alice's VM, running at the run's read, stopped and started since (idle
    stop, then the waker), is reached at its new address once the read is over `STALE_READ_S`
    old, by its instance, pinned under it; a newer read is kept."""
    now, there = [0.0], "198.51.100.99"
    reads = Reads([vm()], [vm(ip=there)])
    addresses = ac.Addresses(reads, "us-west-2", clock=lambda: now[0])
    assert ac.host_of(ROW, addresses) == NOW
    now[0] = ac.STALE_READ_S
    assert ac.host_of(ROW, addresses) == NOW and reads.count == 1
    now[0] += 1
    host = ac.host_of(ROW, addresses)
    assert (host, host.alias, reads.count) == (there, IID, 2)
    # the new read is checked as the first was: another participant's now, never reached
    handed = Reads([vm()], [vm(ip=there, participant="bob")])
    addresses = ac.Addresses(handed, "us-west-2", clock=lambda: now[0])
    assert ac.host_of(ROW, addresses) == NOW
    now[0] += ac.STALE_READ_S + 1
    with pytest.raises(ac.Misnamed, match="is tagged participant=bob, not alice"):
        ac.host_of(ROW, addresses)


def test_a_later_read_that_fails_is_not_the_runs():
    """#1410: more reads must not refuse more rows. A later read that fails (EC2 throttled)
    leaves a VM last read running where it was, tried again a minute later; a stopped one's
    need, and `still_at`, which vouches for a scanned key, fail; the next read serves all."""
    bob = {**ROW, "slug": "bob", "instance": "i-0b0b0b0b", "host": "ws-bob"}
    fleet = [vm(), {**vm("stopped", participant="bob"), "InstanceId": "i-0b0b0b0b"}]
    now, count, down = [0.0], [0], [False]

    def read() -> list[dict]:
        count[0] += 1
        if down[0]:
            raise OSError("RequestLimitExceeded")
        return fleet

    addresses = ac.Addresses(read, "us-west-2", clock=lambda: now[0])
    assert ac.host_of(ROW, addresses) == NOW
    down[0], now[0] = True, ac.STALE_READ_S + 1
    for _ in range(3):
        assert ac.host_of(ROW, addresses) == NOW
    assert count[0] == 2  # one try, not one a row
    addresses.vm("i-0b0b0b0b")  # its first need, from the read there is
    with pytest.raises(ac.Unchecked, match="EC2's read of the workshop's VMs failed"):
        ac.host_of(bob, addresses)
    with pytest.raises(ValueError, match="RequestLimitExceeded"):
        addresses.still_at(IID, NOW)
    down[0], fleet[0] = False, vm(ip="198.51.100.99")
    now[0] += ac.STALE_READ_S + 1
    assert ac.host_of(ROW, addresses) == "198.51.100.99"


THERE = "198.51.100.99"
LOST = {
    "refused": f"ssh: connect to host {NOW} port 22: Connection refused\r\n",
    "another VM's key": "@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@\r\n"
    "Host key verification failed.\r\n",
}


def restarted(lost: str, *after: dict) -> tuple[ac.ConnectRetry, list[list[str]], ac.Host]:
    """A run's runner, its commands, and alice's address by a read made just before her VM was
    stopped and started: the old address fails with `lost`, any other works. `after`: what every
    later read shows."""
    calls: list[list[str]] = []

    def runner(argv, **kw):
        calls.append(list(argv))
        gone = ac.ssh_host(argv) == NOW and lost
        return ac.RunResult(255, "", lost) if gone else ac.RunResult(0, "", "")

    addresses = ac.Addresses(Reads([vm()], list(after)), "us-west-2", clock=lambda: 0.0)
    return ac.ConnectRetry(runner, sleep=lambda s: None), calls, ac.host_of(ROW, addresses)


@pytest.mark.parametrize("lost", LOST.values(), ids=LOST.keys())
def test_a_vm_whose_connection_fails_before_the_login_is_read_again(lost):
    """#1410, item 2: within `STALE_READ_S` of the read, alice's VM no longer answers at its
    address, or another VM does, whose key the pin refuses. EC2 is read again, and the command
    goes to the VM's new address, its key pinned under the same instance, as her row's later
    commands do, with no more reads; only then has anything run."""
    retry, calls, host = restarted(lost, vm(ip=THERE))
    res = retry(ac.ssh_argv(host, "true", known_hosts=KH))
    assert res.ok and res.note == f"ssh: its VM is at {THERE} now, no longer at {NOW}"
    assert retry(ac.scp_argv("/x", host, "/y", known_hosts=KH)).ok
    assert calls[1] == ac.ssh_argv(ac.Host(THERE, IID), "true", known_hosts=KH)
    assert calls[2] == ac.scp_argv("/x", ac.Host(THERE, IID), "/y", known_hosts=KH)
    assert len(calls) == 3 and all(f"HostKeyAlias={IID}" in argv for argv in calls)


def test_the_trust_fixs_recovery_commands_go_where_its_repair_ran():
    """Codex round 1 on #1667: the probe is followed to the VM's new address, and the repair's
    connection is then lost: the commands printed to look into it go there too, never to the
    address the VM lost."""
    retry, calls, _ = restarted(LOST["refused"], vm(ip=THERE))
    first, cut = retry.runner, ac.RunResult(255, "", "Connection closed by remote host.")
    retry.runner = lambda argv, **kw: (
        calls.append(argv) or cut if argv[-1].startswith(trust_fix.REMOTE_CMD) else first(argv)
    )
    addresses = ac.Addresses(Reads([vm()], [vm(ip=THERE)]), "us-west-2", clock=lambda: 0.0)
    said = trust_fix.fix_vm(ROW, retry, apply=True, script="x", known_hosts=KH,
                            addresses=addresses)  # fmt: skip
    assert said.cut and [ac.ssh_host(argv) for argv in calls] == [NOW, THERE, THERE]
    printed = "\n".join(trust_fix.recovery(said, type("Args", (), {"known_hosts": KH})()))
    assert f"ubuntu@{THERE}" in printed and NOW not in printed


@pytest.mark.parametrize(
    "after",
    [[vm()], [vm("stopped")], [vm(ip=THERE, participant="bob")], []],
    ids=["still there", "stopped", "another's now", "gone"],
)
def test_a_failed_connection_is_followed_only_to_a_vm_that_is_still_the_rows(after):
    """#1410: the new read passes every check of the first, or nothing else is tried: the row
    fails with ssh's error at the first address, as before."""
    retry, calls, host = restarted(LOST["another VM's key"], *after)
    res = retry(ac.ssh_argv(host, "true", known_hosts=KH))
    assert res.exit_code == 255 and "verification failed" in res.stderr and not res.note
    assert len(calls) == 1


@pytest.mark.parametrize(
    "first",
    [(0, ""), (255, f"Connection to {NOW} closed by remote host.\r\n"), (-1, "timed out")],
    ids=["ran", "cut", "timed out"],
)
def test_a_vm_restarted_in_the_middle_of_its_rows_work_is_not_followed(first):
    """#1410: once a command of the run may have logged in to it, a VM stopped and started since
    is no longer as the row's work left it, and may be its participant's: its next command
    fails, as before."""
    retry, calls, host = restarted("", vm(ip=THERE))
    retry.runner = lambda argv, **kw: calls.append(argv) or ac.RunResult(first[0], "", first[1])
    assert retry(ac.ssh_argv(host, "true", known_hosts=KH)).exit_code == first[0]
    retry.runner = lambda argv, **kw: calls.append(argv) or ac.RunResult(255, "", LOST["refused"])
    assert retry(ac.ssh_argv(host, "true", known_hosts=KH)).exit_code == 255
    assert {ac.ssh_host(argv) for argv in calls} == {NOW}


def test_an_address_from_ec2_that_isnt_one_is_never_connected_to():
    """The review of #1322 (N2): EC2's answer is taken as an address, never a name, as a row's
    `ip` is; anything else refuses the row."""
    for bad in ("ws-alice.example.org", "-oProxyCommand=x", "198.51.100.300"):
        addresses = ac.Addresses(lambda b=bad: [vm(ip=b)], "us-west-2")
        with pytest.raises(ValueError, match=r"EC2 gave .*, not an address"):
            ac.host_of(ROW, addresses)
    assert (
        ac.host_of(ROW, ac.Addresses(lambda: [vm(ip="2001:db8::7")], "us-west-2")) == "2001:db8::7"
    )


def test_each_refusal_says_whether_it_is_the_rosters_or_not_told_now():
    """#996's reconciler reads `--auto-result`: a row named by its instance refused before any
    connection is `Unchecked` when its VM can't be told now (EC2's read failed, its region's,
    the VM stopped or pending, running with no address: `skipped`, `unread`), `Misnamed` or
    `Shared` when the roster names it wrongly (another region, not a live VM of the scope,
    another participant's tag, another row's too: `refused`, `roster`). All are `Refused`."""

    def failing() -> list[dict]:
        raise OSError("Connect timeout")

    other = {**vm(), "Tags": [{"Key": "participant", "Value": "dave"}]}
    cases = [
        (failing, ROW, ac.Unchecked), (lambda: [vm("stopped")], ROW, ac.Unchecked),
        (lambda: [vm("pending", ip="")], ROW, ac.Unchecked),
        (lambda: [vm(ip="")], ROW, ac.Unchecked),
        (lambda: [vm()], {**ROW, "region": "us-east-2"}, ac.Misnamed),
        (lambda: [], ROW, ac.Misnamed), (lambda: [other], ROW, ac.Misnamed),
    ]  # fmt: skip
    for read, row, kind in cases:
        with pytest.raises(kind) as caught:
            ac.host_of(row, ac.Addresses(read, "us-west-2"))
        assert isinstance(caught.value, ac.Refused) and type(caught.value) is kind
        assert pc.refusal_kind(caught.value) == ("unread" if kind is ac.Unchecked else "roster")
    blind = ac.Addresses(lambda: [], "", unread={"us-west-2": "UnauthorizedOperation"})
    with pytest.raises(ac.Unchecked, match="EC2's read of its region failed"):
        ac.host_of(ROW, blind)
    shared = ac.Addresses(lambda: [vm()], "us-west-2", {IID: "alice", NOW: "carol"})
    with pytest.raises(ac.Shared) as caught:
        ac.host_of(ROW, shared)
    assert pc.refusal_kind(caught.value) == "roster" and pc.refusal_kind(ValueError("x")) == ""


def test_a_vm_rekeyed_at_an_elastic_ip_on_another_interface_is_reached_there():
    """Codex round 2 on #1322: a VM launched before #917, named by its instance since
    `scan_hosts.py --rekey`, its Elastic IP on an interface other than its first, has no
    `PublicIpAddress`: it is reached at the roster's `ip` while EC2 lists that on the instance,
    and a key scanned there is its (`still_at`); never at an `ip` EC2 doesn't list on it."""
    inst = {**vm(ip=""), "NetworkInterfaces": [{}, {"Association": {"PublicIp": ALICE}}]}
    addresses = ac.Addresses(lambda: [inst], "us-west-2")
    host = ac.host_of(ROW, addresses)
    assert (host, host.alias) == (ALICE, IID) and addresses.still_at(IID, ALICE)
    with pytest.raises(ValueError, match=f"alice's VM {IID} is running, with no public address"):
        ac.host_of({**ROW, "ip": NOW}, addresses)


def test_a_failed_read_fails_every_row_of_the_run_without_reading_again():
    """Codex round 2 on #1322: EC2 unreachable: one read, whose error each row that needs an
    address gets, rather than each worker in turn waiting out its timeout."""
    calls = []

    def read() -> list[dict]:
        calls.append(1)
        raise OSError("Connect timeout on endpoint URL")  # as botocore's ConnectTimeoutError

    addresses = ac.Addresses(read, "us-west-2")
    for n in range(30):
        with pytest.raises(ValueError, match="EC2's read of the workshop's VMs failed: Connect"):
            ac.host_of({**ROW, "instance": f"i-{n:017x}"}, addresses)
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("row", "vms", "why"),
    [
        (ROW, [vm(participant="bob")], "is tagged participant=bob, not alice: fix the roster"),
        (ROW, [], "is not a live VM of the workshop's scope"),
        ({**ROW, "region": "us-east-2"}, [vm()], "is in us-east-2, not us-west-2"),
    ],
)
def test_a_row_whose_instance_isnt_its_vm_here_is_never_reached(row, vms, why):
    """A mistyped `instance` that names another participant's VM, or none, or a row of another
    region: refused before anything connects."""
    with pytest.raises(ValueError, match=why):
        ac.host_of(row, ac.Addresses(lambda: vms, "us-west-2"))


def test_a_spare_handed_over_by_hand_or_a_tag_from_before_slugs_is_the_rows():
    for participant, host in (("zab-spare-3", "ws-alice"), ("Alice", "ws-Alice")):
        addresses = ac.Addresses(lambda p=participant: [vm(participant=p)], "us-west-2")
        assert ac.host_of({**ROW, "host": host}, addresses) == NOW


def test_without_a_lookup_a_row_named_by_its_instance_has_no_address():
    with pytest.raises(ValueError, match=f"alice's VM {IID}: its address is read from EC2"):
        ac.host_of(ROW)
    legacy = {k: v for k, v in ROW.items() if k != "instance"}
    assert ac.host_of(legacy) == ALICE and not getattr(ac.host_of(legacy), "alias", "")
    placeholder = ac.host_of(ROW, ac.Placeholders())  # a dry run that connects nowhere
    assert (placeholder, placeholder.alias) == (IID, IID)


def test_the_lookup_is_made_only_for_a_roster_that_names_an_instance(monkeypatch):
    """A fleet launched before #917 needs neither boto3 nor a credential; one with a row named
    by its instance needs the region and the scope, and reads the scope's VMs."""
    made: list[tuple] = []

    class Ec2:
        def __init__(self, region, *, config):
            made.append((region, config))

        def find_instances(self, tags, states):
            made.append((tags, states))
            return [
                vm(),
                {
                    **vm(),
                    "InstanceId": "i-0server000000000",
                    "Tags": [
                        {"Key": "participant", "Value": "alice"},
                        {"Key": "zab-admin", "Value": "x"},
                    ],
                },
            ]

    monkeypatch.setattr(aws_common, "Ec2", Ec2)
    legacy = {k: v for k, v in ROW.items() if k != "instance"}
    opts = type("Opts", (), {"region": "", "scope_tag": []})()
    assert ac.lookup(opts, [legacy]) is None and not made
    # one line, with the values' form and boto3 (the review of #1322, N6)
    with pytest.raises(ValueError, match=r"add --region <the workshop's region> and a --scope-tag "
                       r"KEY=VALUE for each of its scope tags, and run it with boto3"):  # fmt: skip
        ac.lookup(opts, [legacy, ROW])
    opts.region, opts.scope_tag = "us-west-2", ["workshop=w"]
    addresses = ac.lookup(opts, [ROW])
    assert addresses is not None and ac.host_of(ROW, addresses) == NOW
    assert made[0][0] == "us-west-2" and made[1][0] == {"workshop": "w"}
    assert [i["InstanceId"] for i in addresses.read()] == [IID]  # never the admin server


def test_a_rollout_reaches_the_vm_where_ec2_says_its_key_pinned_under_the_instance(out_dir):
    """Every ssh and scp of push_config.py's rollout goes to the address EC2 shows, with the
    host key pinned under the instance; never to the roster's `ip`, the address it had."""
    runner = FakeRunner(owners={NOW: FakeRunner().__call__(
        ["ssh", "ubuntu@" + ALICE, "--", pc.OWNER_CMD]).stdout})  # fmt: skip
    runner.calls.clear()
    opts = pc.Options(tag="v0.1.0rc1", out_dir=out_dir, known_hosts=KH,
                      addresses=ac.Addresses(lambda: [vm()], "us-west-2"))  # fmt: skip
    result = pc.rollout_vm(ROW, opts, runner)
    assert result.ok, result.failures
    assert result.host == NOW and len(runner.calls) > 10
    for argv in runner.calls:
        assert f"HostKeyAlias={IID}" in argv and "CheckHostIP=no" in argv
        assert "UpdateHostKeys=no" in argv  # no key of the VM's choice recorded (N2)
        target = argv[-1] if argv[0] == "scp" else argv[-3]
        assert target.split("@", 1)[1].split(":", 1)[0] == NOW


def test_an_if_idle_rollout_reads_where_ec2_says_the_daemon_and_the_state_too(out_dir):
    """#1312 under #917 (the step 2b notes of #1322's and #1327's reviews): an `--if-idle`
    rollout of a row named by its instance, as the admin server's automatic update sends it.
    Every ssh and scp, the use check, the daemon's read (`daemon_read_cmd`), the bridge's state
    (`BRIDGE_STATE_CMD`) and the gate's among them, goes to the address EC2 shows, its key
    pinned under the instance, `CheckHostIP=no` and `UpdateHostKeys=no`."""
    from .test_admin_push import READ, Checks, gate

    owner = FakeRunner().__call__(["ssh", "ubuntu@" + ALICE, "--", pc.OWNER_CMD]).stdout
    runner = Checks(gates={NOW: [gate()]}, owners={NOW: owner})
    opts = pc.Options(tag="v0.2.27", out_dir=out_dir, known_hosts=KH, if_idle=10, auto_result=True,
                      addresses=ac.Addresses(lambda: [vm()], "us-west-2"))  # fmt: skip
    result = pc.rollout_vm(ROW, opts, runner)
    assert result.ok and result.host == NOW, result.failures
    remotes = [argv[-1] for argv in runner.calls if argv[0] == "ssh"]
    assert {READ, pc.BRIDGE_STATE_CMD, pc.GATE_CLOSE_CMD, ac.IN_USE_CMD} <= set(remotes)
    for argv in runner.calls:
        assert f"HostKeyAlias={IID}" in argv and "CheckHostIP=no" in argv, argv
        assert "UpdateHostKeys=no" in argv, argv
        target = argv[-1] if argv[0] == "scp" else argv[-3]
        assert target.split("@", 1)[1].split(":", 1)[0] == NOW, argv
    assert json.loads(pc.auto_line(result)[len(pc.AUTO) :])["outcome"] == "updated"


@pytest.mark.parametrize(
    ("read", "kind", "outcome"),
    [
        (lambda: [vm("stopped")], "unread", "skipped"),  # not told now: try again later
        (lambda: [vm(participant="dave")], "roster", "refused"),  # another's: the roster's
        (None, "roster", "refused"),  # another row's too
    ],
)
def test_an_if_idle_row_refused_before_any_read_is_skipped_or_refused(out_dir, read, kind, outcome):
    """A stopped VM, another participant's, or one another row names too: refused before any
    connection, nothing read, and `--auto-result` says it as #996's reconciler counts it
    (`refusal_kind`): `skipped`/`unread`, or `refused`/`roster`, never a failed install."""
    from .test_admin_push import Checks

    runner = Checks()
    named = {IID: "alice", NOW: "carol"} if read is None else {}
    addresses = ac.Addresses(read or (lambda: [vm()]), "us-west-2", named)
    opts = pc.Options(tag="v0.2.27", out_dir=out_dir, known_hosts=KH, if_idle=10,
                      auto_result=True, addresses=addresses)  # fmt: skip
    for step in (pc.rollout_vm, pc.steps_vm):
        result = step(ROW, opts, runner)
        assert result.failures and result.refused == kind and not runner.calls
        line = json.loads(pc.auto_line(result)[len(pc.AUTO) :])
        assert (line["outcome"], line["kind"], line["later"]) == (outcome, kind, [])
        assert line["reason"] == result.failures[0][:300]


def test_an_if_idle_run_refused_before_any_row_prints_no_auto_result(
    tmp_path, out_dir, monkeypatch, capsys
):
    """A roster that names a VM by its instance, sent without `--region` and `--scope-tag`:
    the run is refused before any row (exit 2), with no `auto result:` line, which #996's
    reconciler counts as unread for every row it named (workshop/admin/README.md §2)."""
    from .test_admin_push import ROSTER, Checks

    roster = tmp_path / "roster.csv"
    roster.write_text(
        ROSTER.replace("github,", "instance,github,", 1)
        .replace("\nalice,", f"\n{IID},alice,", 1)
        .replace("\nbob,", "\n,bob,", 1)
    )
    monkeypatch.setattr(pc, "subprocess_runner", Checks())
    args = ["--roster", str(roster), "--out-dir", str(out_dir), "--tag", "v0.1.0rc4",
            "--known-hosts", KH, "--if-idle", "10", "--auto-result"]  # fmt: skip
    assert pc.main(args) == 2
    said = capsys.readouterr()
    assert pc.AUTO not in said.out and said.err.startswith("refusing: the roster names a VM by")


@pytest.mark.parametrize(
    "reach",
    [
        lambda runner, a: trust_fix.fix_vm(ROW, runner, apply=False, script="x",
                                           known_hosts=KH, addresses=a).problem,
        lambda runner, a: final_sync.sync_vm(ROW, runner, dry_run=True, script="x",
                                             known_hosts=KH, addresses=a).problems[0],
        lambda runner, a: join_server.join(ROW, "k", "/id", KH, dry_run=True, remove=False,
                                           runner=runner, addresses=a)[2],
        lambda runner, a: provision_repos.provision_row(  # its own repository's row
            {**ROW, "repo": ""}, provision_repos.Options(addresses=a, known_hosts=KH), None, "",
            runner, None,
        ).failures[0],
        lambda runner, a: collect_exports.collect(
            ROW, runner, out_dir=pathlib.Path("/nonexistent"), script="x", known_hosts=KH,
            limit=1, reserve=0, dry_run=False, addresses=a,
        ).problems[0],
    ],
    ids=["trust_fix", "final_sync", "join_server", "provision_repos", "collect_exports"],
)  # fmt: skip
def test_every_script_that_connects_reaches_the_vm_where_ec2_says(reach):
    """Each one's first connection goes to the address EC2 shows, its key pinned under the
    instance; each one's failure here is the fake VM's refusal, after that connection."""
    calls: list[list[str]] = []

    def runner(argv, **kw):
        calls.append(list(argv))
        return ac.RunResult(1, "", "refused by the fake VM")

    said = reach(runner, ac.Addresses(lambda: [vm()], "us-west-2"))
    assert calls, said
    argv = calls[0]
    assert f"HostKeyAlias={IID}" in argv and argv[argv.index("--") - 1] == f"ubuntu@{NOW}"


#: Bob's row, launched before #917, at the address alice's VM has now: the whole roster names
#: that VM twice, alice's row by its instance, bob's at its address (`aws_common.named_vms`).
BOB = {**ROW, "slug": "bob", "github": "bob", "repo": "bob/thesis", "zulip_user_id": "102",
       "host": "ws-bob", "ip": NOW, "instance": ""}  # fmt: skip
NAMED = {IID: "alice", NOW: "bob"}


@pytest.mark.parametrize(
    "reach",
    [
        lambda runner, a, row: trust_fix.fix_vm(row, runner, apply=False, script="x",
                                                known_hosts=KH, addresses=a).problem,
        lambda runner, a, row: final_sync.sync_vm(row, runner, dry_run=True, script="x",
                                                  known_hosts=KH, addresses=a).problems[0],
        lambda runner, a, row: join_server.join(row, "k", "/id", KH, dry_run=True, remove=False,
                                                runner=runner, addresses=a)[2],
        lambda runner, a, row: provision_repos.provision_row(
            {**row, "repo": ""}, provision_repos.Options(addresses=a, known_hosts=KH), None, "",
            runner, None,
        ).failures[0],
        lambda runner, a, row: collect_exports.collect(
            row, runner, out_dir=pathlib.Path("/nonexistent"), script="x", known_hosts=KH,
            limit=1, reserve=0, dry_run=False, addresses=a,
        ).problems[0],
        lambda runner, a, row: " ".join(pc.rollout_vm(
            row, pc.Options(tag="v0.1.0rc1", out_dir="/nonexistent", known_hosts=KH,
                            addresses=a), runner,
        ).failures),
        lambda runner, a, row: status.gather_vm(row, runner, known_hosts=KH,
                                                addresses=a).last_error,
        lambda runner, a, row: scan_hosts.scan_row(dict(row), runner, {}, replace=False,
                                                   addresses=a).detail,
    ],
    ids=["trust_fix", "final_sync", "join_server", "provision_repos", "collect_exports",
         "push_config", "status", "scan_hosts"],
)  # fmt: skip
@pytest.mark.parametrize("row", [ROW, BOB], ids=["by its instance", "at its address"])
def test_no_script_reaches_a_vm_that_two_rows_name(reach, row):
    """Codex round 6 on #1311 and #1322, README.md §4's "One VM, one row": alice's row names her
    VM by its instance, and bob's, launched before #917, reaches it at the address it has now.
    Every script that connects refuses both rows, whichever its run takes, before connecting
    to anything, and says why; check_duplicates can't see it, the two `ip`s differing."""
    calls: list[list[str]] = []

    def runner(argv, **kw):
        calls.append(list(argv))
        return ac.RunResult(0, "", "")

    try:
        said = reach(runner, ac.Addresses(lambda: [vm()], "us-west-2", NAMED), row)
    except ac.Shared as exc:  # join_server.py's `run_parallel` reports it as the row's FAILED
        said = str(exc)
    other = "bob" if row is ROW else "alice"
    assert f"VM {IID} is also {other}'s in the roster: fix the roster" in str(said), said
    assert not calls


def test_a_vm_two_rows_name_is_said_once_its_rows_are_read_and_status_is_unreachable():
    """README.md §4: what an organizer sees. `!status` reads bob's row as unreachable, the
    reason its last error; a row of its own VM, or two rows named by their instances that kept
    one former address, are read as before."""
    addresses = ac.Addresses(lambda: [vm()], "us-west-2", NAMED)
    st = status.gather_vm(BOB, lambda argv, **kw: ac.RunResult(1, "", ""), known_hosts=KH,
                          addresses=addresses)  # fmt: skip
    assert st.bridge == "unreachable" and "is also alice's in the roster" in st.last_error
    alone = ac.Addresses(lambda: [vm()], "us-west-2", {IID: "alice", ALICE: "carol"})
    assert ac.host_of(ROW, alone) == NOW  # carol's `ip` is no VM's: nothing shared
    twins = ac.Addresses(lambda: [vm()], "us-west-2", {IID: "alice", "i-0other": "dave"})
    assert ac.host_of(ROW, twins) == NOW


def test_a_roster_that_names_any_vm_by_its_instance_reads_ec2_for_every_row(tmp_path):
    """The lookup goes by the whole roster at `--roster`, `--only` or not: a run of bob's row
    alone, launched before #917, reads EC2 too, to see whether his address is another row's
    VM, and needs the region and the scope for it."""
    roster = tmp_path / "roster.csv"
    roster.write_text(f"slug,email,host,ip,instance\nalice,a@x.org,ws-alice,{ALICE},{IID}\n"
                      f"bob,b@x.org,ws-bob,{NOW},\n")  # fmt: skip
    opts = type("Opts", (), {"roster": str(roster), "region": "", "scope_tag": []})()
    bob = {"slug": "bob", "ip": NOW}
    with pytest.raises(ValueError, match="the roster names a VM by its instance"):
        ac.lookup(opts, [bob])
    roster.write_text(f"slug,email,host,ip\nbob,b@x.org,ws-bob,{NOW}\n")
    assert ac.lookup(opts, [bob]) is None  # a fleet launched before: as before


def test_a_row_named_by_its_address_is_refused_when_ec2_cant_tell_its_vm(tmp_path):
    """Codex round 7 on #1322, README.md §4: in a roster that names a VM by its instance, a
    row named by its address whose VM EC2 can't show is refused, never reached at its stored
    address: the read failed, its VM is in another region, no VM of the scope has its address,
    or the VM there is another participant's. Its own VM there: reached, as before. A roster
    that names no VM by its instance keeps main's behaviour."""
    carol = {**BOB, "slug": "carol", "ip": "198.51.100.77", "host": "ws-carol"}
    named = {IID: "alice", carol["ip"]: "carol"}

    def failing() -> list[dict]:
        raise OSError("Connect timeout")

    other = {**vm(participant="dave"), "InstanceId": "i-0d0d0d0d0d0d0d0d0", "PublicIpAddress":
             carol["ip"]}  # fmt: skip
    # the roster's to fix (`Misnamed`), or not told now (`Unchecked`): `--auto-result`'s
    # `roster` and `unread` (`push_config.refusal_kind`)
    for read, row, kind, why in [
        (lambda: [vm()], carol, ac.Misnamed,
         "no VM of the workshop's scope has its address 198.51.100.77"),
        (lambda: [vm()], {**carol, "region": "us-east-2"}, ac.Misnamed,
         "its VM is in us-east-2, not us-west-2: run with --region us-east-2"),
        (failing, carol, ac.Unchecked, "EC2's read of the workshop's VMs failed: Connect timeout"),
        (lambda: [vm(), other], carol, ac.Misnamed, "is tagged participant=dave, not carol"),
    ]:  # fmt: skip
        with pytest.raises(kind, match=re.escape(why)):
            ac.host_of(row, ac.Addresses(read, "us-west-2", named))
    own = {**other, "Tags": [{"Key": "participant", "Value": "carol"}]}
    assert ac.host_of(carol, ac.Addresses(lambda: [vm(), own], "us-west-2", named)) == carol["ip"]
    # #1550: a row with no VM at all, which `--start-stopped` asks before `host_of` reads its
    # `ip`, is told so, its region named only when it records another: never "its VM is in"
    for region, why in [("", ""), ("us-west-2", ""), ("us-east-2", ", recorded for us-east-2")]:
        none = {**carol, "ip": "", "region": region}
        with pytest.raises(ac.Misnamed) as refused:
            ac.Addresses(lambda: [vm()], "us-west-2", named).shared(none)
        assert str(refused.value) == f"no VM in the roster (no ip or instance){why}"
        with pytest.raises(ac.Misnamed, match=r"^no VM in the roster"):  # the host kept or not
            ac.Addresses(lambda: [vm()], "us-west-2", named).shared({**none, "host": ""})
    legacy = ac.Addresses(failing, "us-west-2", {carol["ip"]: "carol"})  # no `instance` at all
    assert ac.host_of(carol, legacy) == carol["ip"]
    # status.py's: a region whose read failed says so, for a row named by its instance too
    blind = ac.Addresses(lambda: [], "", named, unread={"us-west-2": "UnauthorizedOperation"})
    for row in (ROW, carol):
        with pytest.raises(ValueError, match=r"EC2's read of (its region|us-west-2) failed"):
            ac.host_of(row, blind)


def test_the_lookup_refuses_when_the_roster_no_longer_reads(tmp_path):
    """Codex round 7 on #1322: the whole roster tells which VM each row reaches; when it
    doesn't read again, the run refuses, never taking its `--only` rows alone."""
    opts = type("Opts", (), {"roster": str(tmp_path / "gone.csv"), "region": "us-west-2",
                             "scope_tag": ["workshop=w"]})()  # fmt: skip
    with pytest.raises(ValueError, match="the roster doesn't read again"):
        ac.lookup(opts, [BOB])


def test_start_stopped_on_a_roster_named_by_addresses_keeps_the_check(monkeypatch, tmp_path):
    """Codex round 7 on #1322: with no `instance` in the roster there is no lookup, and
    `start_stop` makes its own, of the scope it starts VMs in: two rows at two Elastic IPs of
    one VM are refused, `--only alice` or not, as #1311 refused them."""
    import aws_common as aws
    import idle_stop as idle

    from .test_power import FakeEc2

    ec2 = FakeEc2()
    ec2.add("i-alice", "203.0.113.1", "stopped",
            {"workshop": "w", "participant": "alice", "Name": "ws-alice"})  # fmt: skip
    ec2.instances[0]["NetworkInterfaces"] = [{"Association": {"PublicIp": "203.0.113.7"}}]
    monkeypatch.setattr(aws, "Ec2", lambda region, config: ec2)
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,email,host,ip\nalice,a@x.org,ws-alice,203.0.113.1\n"
                      "bob,b@x.org,ws-bob,203.0.113.7\n")  # fmt: skip
    opts = type("Opts", (), {"start_stopped": 2, "region": "us-west-2", "scope_tag":
                             ["workshop=w"], "known_hosts": KH, "roster": str(roster),
                             "halted_in": ""})()  # fmt: skip
    alice = {"slug": "alice", "ip": "203.0.113.1", "host": "ws-alice"}
    made = ac.start_stop(opts, [alice], FakeRunner(), log=print)
    assert made.unread_reasons == idle.UNREAD and "alice" not in made.vms
    assert made.shared["alice"] == "its VM i-alice is also bob's in the roster: fix the roster"


def test_a_vm_this_run_starts_is_read_again_though_the_read_had_it_running(monkeypatch, tmp_path):
    """The review of #1322 (N3): alice's VM was running at the run's read, has stopped since,
    and this run starts it (`--start-stopped`), at another address. `start_stop`'s readiness
    forgets the read (`Addresses.forget`): its login check and its work reach the VM where it
    answers now, never at the address it lost, which the read-again rule (a VM not running at
    the read) alone would keep."""
    import aws_common as aws

    from .test_power import FakeEc2

    class Ec2(FakeEc2):
        def start(self, ids):
            super().start(ids)
            for inst in self.instances:
                inst["PublicIpAddress"] = "198.51.100.77"  # AWS's, at this start

    ec2 = Ec2()
    ec2.add(IID, NOW, "running", {"workshop": "w", "participant": "alice", "Name": "ws-alice"})
    monkeypatch.setattr(aws, "Ec2", lambda region, config: ec2)
    roster = tmp_path / "roster.csv"
    roster.write_text(f"slug,email,host,ip,instance\nalice,a@x.org,ws-alice,{ALICE},{IID}\n")
    opts = type("Opts", (), {"start_stopped": 1, "region": "us-west-2", "scope_tag":
                             ["workshop=w"], "known_hosts": KH, "roster": str(roster),
                             "halted_in": ""})()  # fmt: skip
    addresses = ac.Addresses(lambda: [dict(i) for i in ec2.instances], "us-west-2", {IID: "alice"})
    assert ac.host_of(ROW, addresses) == NOW  # the run's read: running there
    ec2.instances[0].update(State={"Name": "stopped"}, PublicIpAddress=None)  # stopped since
    runner = FakeRunner()
    made = ac.start_stop(opts, [ROW], runner, log=print, sleep=lambda s: None, addresses=addresses)
    made.answers = lambda ip: True  # its port 22, which a test never probes
    said = made.around(ROW, lambda: str(ac.host_of(ROW, addresses)), lambda why: why)
    assert said == "198.51.100.77" and ("start", [IID]) in ec2.changes()
    reached = [argv[argv.index("--") - 1] for argv in runner.calls]
    assert reached and set(reached) == {"ubuntu@198.51.100.77"}


def starting(monkeypatch, tmp_path, state: str, *, at: str = THERE, region: str = "us-west-2",
             roster: str = "", ip: str = NOW):  # fmt: skip
    """`ac.start_stop` as a run makes it, on alice's VM named by its instance, in `state` at the
    run's read, `at` its address after a start; the fake EC2, the run's addresses, its runner."""
    import aws_common as aws

    from .test_start_stop import Ec2 as Starting
    from .test_start_stop import facts

    class Ec2(Starting):
        def start(self, ids):
            said = super().start(ids)
            self.instances[0]["PublicIpAddress"] = at
            return said

    class Runner(FakeRunner):
        def __call__(self, argv, **kw):
            if argv[-1] == ac.IN_USE_CMD:
                self.calls.append(argv)
                return ac.RunResult(0, json.dumps(facts()) + "\n", "")
            return super().__call__(argv, **kw)

    ec2, row = Ec2(), {**ROW, "region": region}
    ec2.add(IID, ip, state, {"workshop": "w", "participant": "alice", "Name": "ws-alice"})
    if state != "running":
        ec2.instances[0]["PublicIpAddress"] = None
    monkeypatch.setattr(aws, "Ec2", lambda region, config: ec2)
    path = tmp_path / "roster.csv"
    path.write_text(f"slug,email,host,ip,instance\nalice,a@x.org,ws-alice,{ALICE},{IID}\n{roster}")
    opts = type("Opts", (), {"start_stopped": 1, "region": "us-west-2", "scope_tag":
                             ["workshop=w"], "known_hosts": KH, "roster": str(path),
                             "halted_in": ""})()  # fmt: skip
    addresses = ac.lookup(opts, [row])
    addresses.clock = lambda: 0.0  # every need within the run's first minute
    slept: list[float] = []
    # the run's read is this one's, as each row's `shared` asks (`StartStop.__init__`)
    made = ac.start_stop(opts, [row], Runner(), log=print, sleep=slept.append,
                         addresses=addresses)  # fmt: skip
    made.answers = lambda ip: True  # its port 22, which a test never probes
    return made, row, ec2, addresses, slept


def test_a_row_recorded_for_another_region_is_refused_before_its_vm_is_started(
    monkeypatch, tmp_path
):
    """#1410, item 1: `host`'s reason, `Misnamed` for `--auto-result`, and nothing started."""
    made, row, ec2, _, _ = starting(monkeypatch, tmp_path, "stopped", region="us-east-2")
    said = made.around(row, lambda: "worked", lambda why: why)
    assert said == f"alice's VM {IID} is in us-east-2, not us-west-2"
    assert pc.start_refusal_kind(made.raised["alice"]) == "roster" and ec2.changes() == []


@pytest.mark.parametrize("raced", [False, True], ids=["before its turn", "at its start"])
def test_a_vm_the_waker_started_in_the_runs_first_minute_is_worked_on_and_left(
    monkeypatch, tmp_path, raced
):
    """#1410, item 3: alice's VM, stopped at the run's read, is started by the waker within the
    minute, before her row's turn or just before this run's own start. Its work reaches it where
    it answers now, never "is stopped", and this run never stops it."""
    made, row, ec2, addresses, _ = starting(monkeypatch, tmp_path, "stopped")
    if raced:
        ec2.first[IID] = "pending"  # EC2's `PreviousState`: the waker's start came first
    else:
        ec2.instances[0].update(State={"Name": "running"}, PublicIpAddress=THERE)
    said = made.around(row, lambda: str(ac.host_of(row, addresses)), lambda why: why)
    assert said == THERE and made.cells["alice"] == "running"
    assert ("stop", [IID]) not in ec2.changes()


def test_a_vm_that_becomes_another_rows_after_its_start_is_said_at_once(monkeypatch, tmp_path):
    """#1410, item 3: AWS gives alice's VM, at this run's start, the address carol's row still
    keeps: the VM is both rows', so refused with that reason, not after `START_WAIT_S` of tries,
    with no connection made, and stopped again, as any VM that this run can't work on."""
    made, row, ec2, _, slept = starting(
        monkeypatch, tmp_path, "stopped", roster=f"carol,c@x.org,ws-carol,{THERE},\n"
    )
    said = made.around(row, lambda: "worked", lambda why: why)
    assert said == (f"started, but alice's VM {IID} is also carol's in the roster: fix the roster: "
                    "stopped again")  # fmt: skip
    assert ec2.changes() == [("start", [IID]), ("stop", [IID])]
    assert len(slept) <= 1  # the poll that found it pending, none after it ran
    # `push_config.py --auto-result`: the roster's to fix, as when refused before the start
    assert "alice" in made.shared and pc.start_refusal_kind(made.raised.get("alice")) == "roster"


def test_a_vm_that_is_another_rows_too_is_refused_before_its_port_is_tried(monkeypatch, tmp_path):
    """Codex round 3 on #1667: the same, its port 22 never answering: the roster's reason at
    once, never the connection's after five minutes."""
    made, row, ec2, _, slept = starting(
        monkeypatch, tmp_path, "stopped", roster=f"carol,c@x.org,ws-carol,{THERE},\n"
    )
    tried: list[str] = []
    made.answers = lambda ip: bool(tried.append(ip))
    said = made.around(row, lambda: "worked", lambda why: why)
    assert "is also carol's in the roster" in said and not tried and len(slept) <= 1
    assert ec2.changes() == [("start", [IID]), ("stop", [IID])]


#: An address at someone else's start: another, AWS's, or the same, an Elastic IP's.
AGAIN = pytest.mark.parametrize("again", ["198.51.100.123", THERE], ids=["AWS's", "Elastic IP"])


def restart(ec2, at: str) -> None:
    """Someone else stops the VM and starts it again (`FakeEc2.launch`: a new `LaunchTime`)."""
    ec2.launch(ec2.instances[0])
    ec2.instances[0].update(State={"Name": "running"}, PublicIpAddress=at)


@AGAIN
def test_a_vm_started_again_during_its_rows_work_is_left_running(monkeypatch, tmp_path, again):
    """#1410: this run starts alice's VM; during its work it is stopped, and started by the
    waker. Its zab reads idle there, its participant's message not taken in yet, but that start
    isn't this run's: left running, whether its address changed or not."""
    made, row, ec2, addresses, _ = starting(monkeypatch, tmp_path, "stopped")

    def work() -> str:
        restart(ec2, again)
        addresses.clock = lambda: ac.STALE_READ_S + 1
        return "done"

    assert made.around(row, work, lambda why: why) == "done"
    assert made.cells["alice"] == (
        "started, left running: someone else started it again since; if nobody uses it: !stop alice"
    )
    assert ("stop", [IID]) not in ec2.changes()


@AGAIN
@pytest.mark.parametrize("why", ["no login in time", "another row's too"])
def test_a_vm_started_again_before_a_failed_readiness_is_left_running(
    monkeypatch, tmp_path, again, why
):
    """Codex rounds 2 and 3 on #1667: someone starts the VM again before it lets a login in, and
    it then lets none in, or is another row's too at its address, found by a read later than the
    one that saw it up: its row is refused, and the VM left running."""
    shared = why == "another row's too"
    roster = f"carol,c@x.org,ws-carol,{again},\n" if shared else ""
    made, row, ec2, addresses, _ = starting(monkeypatch, tmp_path, "stopped", roster=roster)
    ticks = iter(range(10**6))
    made.clock = lambda: 30.0 * next(ticks)
    read, once = addresses.read, []

    def later():  # between `_up`'s read and `taken`'s
        if not once:
            once.append(restart(ec2, again))
        return read()

    addresses.read = later
    monkeypatch.setattr(ac, "lets_in", lambda runner, host, kh: False)
    said = made.around(row, lambda: "worked", lambda why: why)
    assert said.startswith("started, left running: ")
    assert said.endswith("; someone else started it again since; if nobody uses it: !stop alice")
    assert ("also carol's in the roster" if shared else "lets no login in") in said
    assert ("stop", [IID]) not in ec2.changes()
    assert made.summary().endswith("; left running: alice; failed: alice")  # its work never ran


def test_two_rows_at_two_elastic_ips_of_one_vm_are_refused_where_ec2_is_read():
    """Codex round 7 on #1322: a roster that names no VM by its instance, two rows at two
    Elastic IPs of one VM: where EC2 is read (status.py, `--start-stopped`), both are refused;
    a row of its own VM, as before."""
    two = {
        **vm(participant="alice"),
        "NetworkInterfaces": [
            {"Association": {"PublicIp": ALICE}},
            {"Association": {"PublicIp": "203.0.113.70"}},
        ],
    }
    named = {ALICE: "alice", "203.0.113.70": "bob"}
    alice = {**BOB, "slug": "alice", "ip": ALICE, "host": "ws-alice"}
    with pytest.raises(ac.Shared, match=f"alice's VM {IID} is also bob's in the roster"):
        ac.host_of(alice, ac.Addresses(lambda: [two], "us-west-2", named))
    assert ac.host_of(alice, ac.Addresses(lambda: [two], "us-west-2", {ALICE: "alice"})) == ALICE


# ------------------------------------------------ the trust fix's row a VM it can't tell now


def unread() -> list[dict]:
    raise OSError("Connect timeout")


STOPPED = f"alice's VM {IID} is stopped: it has an address only while it runs"
BOB_IID, BOB_AT = "i-0fedcba9876543210", "198.51.100.31"


@pytest.mark.parametrize(
    ("read", "row", "named", "cell"),
    [
        (lambda: [vm("stopped")], ROW, None, f"not reached: {STOPPED}"),
        (unread, ROW, None, "not reached: EC2's read of the workshop's VMs failed: Connect"),
        (unread, BOB, {IID: "alice"}, "not reached: EC2's read of the workshop's VMs failed"),
        (lambda: [vm()], ROW, NAMED, f"alice's VM {IID} is also bob's in the roster: fix the"),
        (lambda: [vm(participant="dave")], ROW, None, f"alice's VM {IID} is tagged participant"),
        (lambda: [vm()], {**BOB, "ip": BOB_AT}, {IID: "alice"},
         f"no VM of the workshop's scope has its address {BOB_AT} in EC2"),
    ],
    ids=["stopped", "EC2 unread", "at its address, EC2 unread", "Shared", "Misnamed",
         "at its address, Misnamed"],
)  # fmt: skip
def test_the_trust_fix_row_of_a_vm_it_cant_tell_now_is_not_reached(read, row, named, cell):
    """A24 at the stack's top: a VM that can't be told now (`Unchecked`: stopped, EC2 unread)
    reads `not reached: ` and why, as a stopped VM at its Elastic IP did before #917 (ssh's
    error then), once, never `<slug> not reached: ` again; a row the roster names wrongly
    (`Shared`, `Misnamed`) reads its refusal, never `not reached`, which no `!start` cures, nor
    the `<slug> not reached: ` of an address row's (Codex round 1 on #1401). Nothing connects."""
    calls: list[list[str]] = []
    runner = lambda argv, **kw: calls.append(argv) or ac.RunResult(0, "", "")  # noqa: E731
    addresses = ac.Addresses(read, "us-west-2", named or {})
    said = trust_fix.fix_vm(row, runner, apply=False, script="x", known_hosts=KH,
                            addresses=addresses)  # fmt: skip
    assert said.problem.startswith(cell) and not calls, said
    assert said.problem.count("not reached") == cell.startswith("not reached"), said.problem


def trust_fix_run(monkeypatch, tmp_path, *extra: str, read=None) -> int:
    """trust_fix.py as the bot runs it (`--admin-bot --start-stopped 6`), on alice's VM named by
    its instance and stopped, and bob's running, both read from a fake EC2 whose start gives
    alice's VM a new address; its in-use read says idle since the start. Carol's row has no VM.
    `read`: the run's own read, in place of the fake's. `trust_fix_run.ec2` and `.reached`, each
    remote fix's ssh argv, are kept for the test."""
    import aws_common as aws

    from .test_power import vm as tags
    from .test_start_stop import Ec2 as Starting
    from .test_start_stop import facts
    from .test_trust_fix import Runner as TrustRunner

    class Ec2(Starting):  # its start answers each VM's `PreviousState`, as EC2's
        def start(self, ids):
            said = super().start(ids)
            for inst in self.instances:
                if inst["InstanceId"] in ids:
                    inst["PublicIpAddress"] = "198.51.100.77"  # AWS's, at this start
            return said

    ec2 = Ec2()
    ec2.add(IID, "", "stopped", tags("alice", workshop="w"))
    ec2.add(BOB_IID, BOB_AT, "running", tags("bob", workshop="w"))
    for inst in ec2.instances:
        if inst["State"]["Name"] == "stopped":
            inst["PublicIpAddress"] = None
    monkeypatch.setattr(aws, "Ec2", lambda region, config: ec2)
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,email,host,ip,instance\n"
                      f"alice,a@example.org,ws-alice,{ALICE},{IID}\n"
                      f"bob,b@example.org,ws-bob,,{BOB_IID}\n"
                      "carol,c@example.org,ws-carol,,\n")  # fmt: skip
    named = {IID: "alice", BOB_IID: "bob"}
    # a copy whole: a start must not change what an earlier read said (#1409)
    read = read or (lambda: copy.deepcopy(ec2.instances))
    monkeypatch.setattr(trust_fix, "lookup", lambda args, rows: ac.Addresses(
        read, "us-west-2", named))  # fmt: skip
    report = {"apply": "--apply" in extra, "steps": {}, "check": ["uv 0.13.7"], "ok": True}
    runner = TrustRunner(report)

    reached: list[list[str]] = []

    def answers(argv, **kw):
        if argv[-1].startswith(trust_fix.REMOTE_CMD):
            reached.append(list(argv))
        if argv[-1] == ac.IN_USE_CMD:  # idle since its start: stopped again
            runner.calls.append((argv[-1], None))
            return ac.RunResult(0, json.dumps(facts()) + "\n", "")
        return TrustRunner.__call__(runner, argv, **kw)

    monkeypatch.setattr(trust_fix, "subprocess_runner", answers)

    def start_stop(*a, **kw):
        made = ac.start_stop(*a, **kw, sleep=ec2.time.sleep)
        made.clock = ec2.time.monotonic  # a VM never up fails at once, not after 300 s (#1409)
        made.answers = lambda ip: True  # its port 22, which a test never probes
        return made

    monkeypatch.setattr(trust_fix, "start_stop", start_stop)
    monkeypatch.setattr(trust_fix.sys, "argv", ["/srv/trust_fix.py"])
    monkeypatch.delenv("SUDO_USER", raising=False)
    flags = ["--start-stopped", "6", "--region", "us-west-2", "--scope-tag", "workshop=w"]
    trust_fix_run.ec2, trust_fix_run.reached = ec2, reached  # type: ignore[attr-defined]
    return trust_fix.main(["--roster", str(roster), "--known-hosts", KH, "--admin-bot",
                           *flags, *extra])  # fmt: skip


def test_the_trust_fix_plan_reads_a_stopped_vm_named_by_its_instance_not_reached(
    monkeypatch, tmp_path, capsys
):
    """A24's plan at the stack's top: `!trust-fix all`'s dry run, zab-test-a stopped and named
    by its instance, zab-test-b running: a's `check` cell reads `not reached: ` and EC2's why,
    the last line names it not done, b's row is read, and the bot's plan exits 0."""
    assert trust_fix_run(monkeypatch, tmp_path) == 0
    out = capsys.readouterr().out
    row = next(line for line in out.splitlines() if line.startswith("alice "))
    assert row.rstrip().endswith(f"not reached: {STOPPED}"), row
    assert "1 VM(s) reached (dry run: nothing changed); not done: alice; 1 row(s) without" in out
    assert ("start", [IID]) not in trust_fix_run.ec2.changes()  # type: ignore[attr-defined]


def test_the_trust_fix_starts_a_stopped_vm_named_by_its_instance_fixes_it_and_stops_it(
    monkeypatch, tmp_path, capsys
):
    """A24's apply at the stack's top: zab-test-a, stopped and named by its instance, is started
    (`--start-stopped`), fixed at the address AWS gave it at that start, its key pinned under
    its instance, and stopped again, nobody having used it; its `power` cell says so. Carol's
    row, with no VM, is skipped, as in the plan (#1409)."""
    assert trust_fix_run(monkeypatch, tmp_path, "--apply") == 0
    out = capsys.readouterr().out
    ec2, reached = trust_fix_run.ec2, trust_fix_run.reached  # type: ignore[attr-defined]
    alice = [argv for argv in reached if argv[argv.index("--") - 1] == "ubuntu@198.51.100.77"]
    assert alice and all(f"HostKeyAlias={IID}" in argv for argv in alice), reached
    assert ("start", [IID]) in ec2.changes() and ("stop", [IID]) in ec2.changes(), out
    assert "\ndone: alice (198.51.100.77): ok" in out, out
    row = next(line for line in out.splitlines() if line.startswith("alice "))
    assert "198.51.100.77" in row and row.rstrip().endswith("started, stopped again"), row
    assert "2 VM(s) fixed and checked; 1 row(s) without a VM" in out, out


def test_the_trust_fix_apply_reads_a_vm_ec2_couldnt_tell_not_reached_as_its_plan_does(
    monkeypatch, tmp_path, capsys
):
    """#1409, item 1: the run's read of EC2 fails, while `power.StartStop`'s own, in the apply,
    doesn't, and refuses each row before any start: the row reads `not reached: ` and why, as in
    the plan and README §10. Nothing is started or reached."""
    cell = "not reached: EC2's read of the workshop's VMs failed: Connect timeout"
    assert trust_fix_run(monkeypatch, tmp_path, read=unread) == 0
    plan = capsys.readouterr().out
    assert trust_fix_run(monkeypatch, tmp_path, "--apply", read=unread) == 1
    out = capsys.readouterr().out
    assert "start/stop off" not in out  # its own read worked
    for slug in ("alice", "bob"):
        for table in (plan, out):
            row = next(line for line in table.splitlines() if line.startswith(f"{slug} "))
            assert f"  {cell}" in row, row
        assert f"\ndone: {slug} (-): {cell}\n" in out
    assert not trust_fix_run.reached and not trust_fix_run.ec2.changes()  # type: ignore
