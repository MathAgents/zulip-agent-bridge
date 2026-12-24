"""The admin runner's refusals and what they count, offline with a fake EC2 listing (#1444)."""

from __future__ import annotations

import datetime as dt
import fcntl
from types import SimpleNamespace

import pytest

from e2e import run as participant_run
from e2e.admin.harness import rig as rigs
from e2e.admin.harness.files_host import ENVS
from e2e.admin.harness.settle import until_blocking
from e2e.admin.test_harness_aws import make
from e2e.admin.test_harness_setup import FakeAws, FakeSetup, env, run_main  # noqa: F401 - `env`
from e2e.harness import limit
from e2e.harness.aws import TestEc2

HOST = {"zab-role": "test", "Name": "zab-test-files-cold"}
VM = {**rigs.E2E.tags, "participant": "zab-test-a"}
TEST_VM = {"zab-role": "test", "workshop": "zab-test", "participant": "zab-test"}
WAKER = {"zab-role": "test", "Name": "zab-test-waker", "workshop": "zab-test"}
#: an image build's tags may name a workshop, the rig's own scope among them
BUILD = {**rigs.E2E.tags, "Name": "zab-ami-build", "role": "ami-build"}
SPLIT = ("Run `--scenarios A2,A3,A4,A10,A10b --require A4,A10` with the host stopped and "
         "ZAB_ADMIN_E2E_FILES_HOST unset; then `--scenarios A10,A10b,A28 --require A10b,A28` with "
         "it up beside the server alone, no scenario VM. Nothing was started")  # fmt: skip


@pytest.fixture(autouse=True)
def no_host(monkeypatch):
    monkeypatch.delenv(ENVS[0], raising=False)


LAST = dt.datetime(2027, 1, 3, 23, 59, 59, tzinfo=dt.UTC)
AFTER = LAST + dt.timedelta(seconds=1)
UTCNOW = limit.utcnow  # the real clock, which the tests replace


@pytest.fixture(autouse=True)
def after(monkeypatch):
    """The lasting rule, from Jan 4, 2027; `both` sets the last second of the other (#1711)."""
    monkeypatch.setattr(limit, "utcnow", lambda: AFTER)


@pytest.fixture
def both(after, monkeypatch):
    monkeypatch.setattr(limit, "utcnow", lambda: LAST)


def listing(*tags: dict[str, str]) -> list[dict]:
    return [{"InstanceId": f"i-{n:08x}", "PublicIpAddress": "198.51.100.9",
             "Tags": [{"Key": k, "Value": v} for k, v in each.items()]}
            for n, each in enumerate(tags)]  # fmt: skip


def test_the_kinds_and_the_rigs_names_agree():
    assert limit.ADMIN_WORKSHOPS == tuple(ws.name for ws in rigs.WORKSHOPS)
    server = {**limit.SERVER_TAGS, "zab-role": "test"}
    assert server == rigs.SERVER_TAGS
    # what `AwsRig.server` doesn't find is no server of the rig's (Codex round 2 on #1625)
    odd = [{**server, "Name": "renamed"}, {**server, **rigs.E2E.tags}, {**VM, "zab-admin": "x"}]
    assert [limit.kind(i) for i in listing(*odd)] == [limit.OTHER] * 3
    every = [rigs.SERVER_TAGS, VM, HOST, WAKER, TEST_VM, BUILD, {"zab-role": "test"}]
    assert [limit.kind(i) for i in listing(*every)] == [
        limit.SERVER, limit.SCENARIO_VM, limit.FILES_HOST, limit.WAKER, limit.TEST_VM,
        limit.BUILD, limit.OTHER,
    ]  # fmt: skip


def refused(capsys, *argv: str, up=()) -> str:
    """What the runner says as it refuses `argv`, having set up and torn down nothing."""
    aws, setup = FakeAws(up=up), FakeSetup()
    assert run_main(argv, aws=aws, setup=setup) == 2
    assert aws.calls == [] and setup.fresh == []
    err = capsys.readouterr().err
    assert err.startswith("admin-e2e: refused: ") and "i-0" not in err and "198.51" not in err
    return err.removeprefix("admin-e2e: refused: ").strip()


def test_scenario_vms_beside_a_files_host_are_refused_with_the_split(env, capsys, monkeypatch):  # noqa: F811
    """The selection that had four instances up twice (Dec 7 and 9): with the host up, or named
    for the run and started later; in a dry run too. No empty report directory is left."""
    spec = ("--scenarios", "A2,A3,A4,A10,A10b,A28")
    said = refused(capsys, *spec, up=listing(rigs.SERVER_TAGS, HOST))
    assert said == (
        "1 test files host up, and scenario VMs for A4: with the server, more than 3 test "
        f"instances could be up at once (docs/ADMIN.md §7, Cost and time). {SPLIT}"
    )
    monkeypatch.setenv(ENVS[0], "203-0-113-5.sslip.io")
    said = refused(capsys, *spec, "--dry-run")
    assert said.startswith("a test files host configured for this run, and scenario VMs for A4:")
    assert said.endswith(SPLIT)
    assert list((env / ".local" / "state" / "zab-admin-e2e").iterdir()) == []


@pytest.mark.parametrize("label", ["A18", "A20", "A37", "go"])
def test_any_scenario_with_vms_is_refused_beside_the_host(env, capsys, label):  # noqa: F811
    said = refused(capsys, "--scenarios", label, "--require", label, up=listing(HOST))
    first = ",".join(rigs.label(n) for n in rigs.select(label))
    assert f"Run `--scenarios {first} --require {first}` with the host stopped" in said
    assert "A28" not in said  # nothing of it was selected


@pytest.mark.parametrize("tags, said", [
    ((TEST_VM, WAKER), "1 participant test VM, 1 test waker up: the admin rig runs beside no"),
    ((rigs.SERVER_TAGS, BUILD, BUILD), "2 image build instances up: the admin rig runs beside"),
    (({"zab-role": "test"},), "1 other test instance up: the admin rig runs beside no other"),
    ((HOST, HOST, HOST), "3 test files hosts up: with the server, more than 3 test instances"),
    # left by a cut run: the setup starts the server before it ends them (Codex round 1)
    ((VM, VM, HOST), "2 admin scenario VMs, 1 test files host up: with the server, more than 3"),
    ((rigs.SERVER_TAGS, VM, VM, VM), "3 admin scenario VMs up: with the server, more than 3"),
])  # fmt: skip
def test_what_the_admin_rig_never_runs_beside(env, capsys, tags, said):  # noqa: F811
    for argv in (("--scenarios", "A10"), ("--setup-only",)):
        assert refused(capsys, *argv, up=listing(*tags)).startswith(said)


def test_a_listing_that_fails_is_refused(env, capsys):  # noqa: F811
    said = refused(capsys, "--scenarios", "A10", up=RuntimeError("no answer"))
    assert said.startswith("the test instances up could not be listed: RuntimeError: no answer")


def test_what_runs(env, monkeypatch):  # noqa: F811
    """The split's second half beside the host; the rig's own leftovers, which the setup ends;
    `--setup-only`, whatever the default selection; and a teardown beside anything."""
    monkeypatch.setenv(ENVS[0], "203-0-113-5.sslip.io")
    up = listing(rigs.SERVER_TAGS, VM, HOST)
    for argv in (["--scenarios", "A10,A10b,A28"], ["--setup-only"]):
        aws = FakeAws(up=up)
        run_main(argv, aws=aws, setup=(setup := FakeSetup()))
        assert setup.fresh == [False] and "terminate" in aws.calls
    aws = FakeAws(up=listing(TEST_VM, BUILD))
    assert run_main(["--teardown"], aws=aws, setup=FakeSetup()) == 0
    assert "terminate" in aws.calls


def test_one_run_at_a_time_whatever_the_report_directory(env, capsys, monkeypatch, tmp_path):  # noqa: F811
    """#1430: the lock was in the report directory, so two runs with two shared one server."""
    monkeypatch.setenv("ZAB_ADMIN_E2E_REPORT_DIR", str(tmp_path / "elsewhere"))
    with participant_run.rig_locks("participant"):  # another run's, of either rig
        assert "another run, of either rig, is going" in refused(capsys, "--scenarios", "A10")
    assert run_main(["--scenarios", "A10"], aws=FakeAws(), setup=FakeSetup()) == 0
    with participant_run.rig_locks("participant"):  # let go of at its end
        pass


def test_every_test_instance_counts_until_it_is_gone(tmp_path):
    aws, ec2, *_ = make(tmp_path)
    for state in ("pending", "running", "stopping", "shutting-down", "stopped", "terminated"):
        ec2.add_instance(f"i-{state}", HOST, state)
    ec2.add_instance("i-prod", {"workshop": "zab-admin-e2e"})  # not test infrastructure
    counted = ["i-pending", "i-running", "i-stopping", "i-shutting-down"]
    assert [i["InstanceId"] for i in aws.test_instances()] == counted
    whole = ec2.describe_instances

    def paged(NextToken=None, **p):  # one instance a page (Codex round 1 on #1625)
        found = whole(**p)["Reservations"][0]["Instances"]
        n = int(NextToken or 0)
        more = {"NextToken": str(n + 1)} if n + 1 < len(found) else {}
        return {"Reservations": [{"Instances": found[n : n + 1]}], **more}

    ec2.describe_instances = paged
    assert [i["InstanceId"] for i in aws.test_instances()] == counted


def test_the_participant_rig_lists_the_same(tmp_path):
    """`TestEc2.test_instances`: by the test tag and the states alone, not the test VM's scope,
    every page."""
    asked = []

    class Client:
        def get_paginator(self, op):
            assert op == "describe_instances"
            return self

        def paginate(self, Filters):
            asked.append(Filters)
            one, two = listing(HOST, rigs.SERVER_TAGS)
            return [{"Reservations": [{"Instances": [i]}]} for i in (one, two)]

    ec2 = TestEc2("us-east-1", {"zab-role": "test", "workshop": "zab-test"}, client=Client())
    assert limit.shown(ec2.test_instances(limit.COUNTED)) == "1 admin rig server, 1 test files host"
    assert asked == [[{"Name": "tag:zab-role", "Values": ["test"]},
                      {"Name": "instance-state-name", "Values": list(limit.COUNTED)}]]  # fmt: skip


def test_the_crowd_waits_for_what_is_leaving_and_no_longer(tmp_path):
    """A VM the scenario before stopped counts until it has stopped; one that stays is enough to
    skip at once; one that never stops counts at the wait's end."""
    aws, ec2, *_ = make(tmp_path)
    ec2.add_instance("i-s", rigs.SERVER_TAGS)
    ec2.add_instance("i-a", VM, "stopping")
    reads = []

    def sleep(seconds):
        reads.append(seconds)
        if len(reads) == 2:
            ec2._set(["i-a"], "stopped")

    ticks = iter(range(0, 10**6, 60))
    aws.sleep, aws.clock = sleep, lambda: next(ticks)
    assert aws.crowd("zab-test-b") == "" and len(reads) == 2
    ec2._set(["i-a"], "stopping")
    assert aws.crowd("zab-test-a") == "" and len(reads) == 2  # its own: never waited for
    ec2.add_instance("i-w", {**TEST_VM, "participant": "zab-test-a"})  # another rig's, not ours
    assert aws.crowd("zab-test-a") == "1 participant test VM" and len(reads) == 2
    ec2._set(["i-w"], "stopping")
    assert aws.crowd("zab-test-a") == "1 participant test VM" and len(reads) > 2


def test_a_start_leaves_out_the_very_vms_it_reuses(tmp_path):
    """#1625's Codex (7964867150): a start left out every scenario VM of the participants' names,
    so with another workshop's `zab-test-a` up it brought a fourth instance up."""
    b = {**rigs.E2E.tags, "participant": "zab-test-b"}
    elsewhere = {**rigs.E2E2.tags, "participant": "zab-test-a"}
    spare = {**rigs.E2E.tags, "participant": "zab-spare-1"}
    one, two = "1 admin scenario VM", "2 admin scenario VMs"
    for n, (up, said) in enumerate((
        ([(VM, "stopped"), (b, "running")], ""),
        ([(VM, "running"), (b, "running")], ""),
        ([(VM, "stopped"), (b, "running"), (elsewhere, "running")], one),
        ([(b, "running"), (elsewhere, "running")], one),  # none of its own to start
        ([(VM, "stopped"), (VM, "running"), (b, "running")], one),  # which one is the row's?
        ([(VM, "running"), (VM, "running")], two),
        ([(VM, "running"), (VM, "shutting-down")], one),  # the one before it, never gone here
        ([(VM, "stopped"), (spare, "running")], one),
        ([({**BUILD, "participant": "zab-test-a"}, "running")], "1 image build instance"),
    )):  # fmt: skip
        (where := tmp_path / str(n)).mkdir()
        aws, ec2, *_ = make(where)
        aws.clock = iter(range(0, 10**6, 60)).__next__
        ec2.add_instance("i-srv", rigs.SERVER_TAGS)
        for k, (tags, state) in enumerate(up):
            ec2.add_instance(f"i-{k}", tags, state)
        assert aws.crowd("zab-test-a", "zab-test-b") == said, up


async def test_a9_counts_before_it_starts_zab_test_b(tmp_path, monkeypatch):
    """#1625's N3: with a spare left up, the part skips with nothing started."""
    from e2e.admin import test_scenarios_8_the_end as end

    aws, ec2, *_ = make(tmp_path)
    ec2.add_instance("i-a", VM, "stopped")
    ec2.add_instance("i-b", {**VM, "participant": "zab-test-b"}, "stopped")
    ec2.add_instance("i-s", {**VM, "participant": "zab-spare-1"})
    monkeypatch.setattr(end, "talk", lambda *where: None)  # a command sent would fail
    with pytest.raises(pytest.skip.Exception, match="1 admin scenario VM up before zab-test-b's"):
        await end.test_a9_a_spare_comes_and_goes.__wrapped__(
            None, SimpleNamespace(), None, aws, None, "n")  # fmt: skip
    assert ec2.writes() == []


@pytest.mark.parametrize("now, vm, then, listed, said", [
    (LAST, "running", "stopping", "", ""),  # the participant run's, going beside this one
    (LAST, "stopped", "pending", "", ""),
    (LAST, "running", "shutting-down", "", "the rig's other instances"),
    (LAST, "running", "terminated", "", "the rig's other instances"),
    (LAST, "running", "stopping", "terminate i-0d zab-test (running, participant zab-test)\n",
     "the teardown's own list"),
    (AFTER, "stopped", "stopped", "", ""),
    (AFTER, "stopped", "running", "", "the rig's other instances"),  # this run is alone
])  # fmt: skip
async def test_a9_and_the_participants_vm(tmp_path, monkeypatch, now, vm, then, listed, said):
    """#1715's Codex (8003114879): A9 compared that VM's state before and after its spare's
    teardown, so a participant run that stopped it in between failed A9."""
    from e2e.admin import test_scenarios_8_the_end as end

    monkeypatch.setattr(limit, "utcnow", lambda: now)
    aws, ec2, *_ = make(tmp_path)
    ec2.add_instance("i-srv", rigs.SERVER_TAGS)
    ec2.add_instance("i-a", VM, "stopped")
    ec2.add_instance("i-b", {**VM, "participant": "zab-test-b"})
    ec2.add_instance("i-0d", TEST_VM, vm)
    ends = "terminate i-0c ws (running, participant zab-spare-1)\n"
    plan = SimpleNamespace(targets=["zab-spare-1"], phrase="teardown 1",
                           text=f"{end.ending.TWO_OR_AN_ADMIN}\n{ends}")  # fmt: skip

    async def launched(command, **_):
        ec2.add_instance("i-0c", {**VM, "participant": "zab-spare-1"})
        ec2.instances[-1]["PublicIpAddress"] = "198.51.100.7"
        return SimpleNamespace(targets=["zab-test-b", "zab-spare-1"]), ""

    async def asked(t, command):
        return plan, ""

    async def approved(*_):
        ec2._set(["i-0c"], "terminated")
        ec2._set(["i-0d"], then)
        return f"{ends}{listed}spares.json: x/zab-spare-1 removed (its instance i-0c terminated)"

    def spares(path):
        up = ec2.instances[-1]["State"]["Name"] == "running"
        return '{"x/zab-spare-1": {"ip": "198.51.100.7"}}' if up else "{}"

    monkeypatch.setattr(end, "talk", lambda *_: SimpleNamespace(run=launched))
    monkeypatch.setattr(end.ending, "after_the_guard", asked)
    monkeypatch.setattr(end, "approved_alone", approved)
    monkeypatch.setattr(end, "applied", lambda *_: None)
    monkeypatch.setattr(end, "last_seq", lambda _: 0)
    scenario = SimpleNamespace(notes=[])
    part = end.test_a9_a_spare_comes_and_goes.__wrapped__(
        scenario, SimpleNamespace(), SimpleNamespace(read=spares), aws, None, "n")  # fmt: skip
    if said:
        with pytest.raises(AssertionError, match=said):
            await part
    else:
        await part
        assert ("still there" in scenario.notes[0]) is (now is LAST)


def leaving(found: list[dict], state: str) -> list[dict]:
    return [{**i, "State": {"Name": state}} for i in found]


@pytest.mark.parametrize("state", ["stopping", "shutting-down"])
def test_the_runner_waits_for_a_test_vm_that_is_stopping(env, capsys, state):  # noqa: F811
    """#1625's N2: the participant runner doesn't wait for its VM's stop, so an admin run right
    after it was refused. It waits; what stays is refused at once, and one never gone at the
    wait's end."""
    reads: list[int] = []

    class Slow(FakeAws):
        gone_after = 3

        def test_instances(self):
            reads.append(1)
            return [] if len(reads) > self.gone_after else list(self.up)

        def until(self, read, wanted, **bound):
            ticks = iter(range(0, 10**6, 60))
            return until_blocking(read, wanted, sleep=lambda s: None, clock=ticks.__next__,
                                  **bound)  # fmt: skip

    going = leaving(listing(TEST_VM), state)
    assert run_main(["--scenarios", "A10"], aws=Slow(up=going), setup=FakeSetup()) == 0
    out = capsys.readouterr().out
    assert out.count("admin-e2e: waiting for 1 participant test VM to stop\n") == 1
    for up, bounded in ((going, False), ([*going, *listing(BUILD)], True)):
        reads.clear()
        Slow.gone_after = 10**6
        aws, setup = Slow(up=up), FakeSetup()
        assert run_main(["--scenarios", "A10"], aws=aws, setup=setup) == 2
        assert aws.calls == [] and setup.fresh == [] and (len(reads) == 1) is bounded
        assert "1 participant test VM" in capsys.readouterr().err


def test_a_launch_leaves_no_vm_out_of_the_count(tmp_path):
    """Codex rounds 3 and 4 on #1625: `launch.py` launches beside a VM of the same participant that
    is ending, in another workshop or without its scope tag, and reuses one of two: each counts."""
    unscoped = {k: v for k, v in VM.items() if k != "zab-scope"}
    assert unscoped != VM
    elsewhere = {**rigs.E2E2.tags, "participant": "zab-test-a"}
    for n, (up, one, two) in enumerate((
        ([], "", ""),
        ([(VM, "running")], "", "1 admin scenario VM"),
        ([(VM, "shutting-down")], "", "1 admin scenario VM"),
        ([(unscoped, "running")], "", "1 admin scenario VM"),
        ([(elsewhere, "running")], "", "1 admin scenario VM"),
        ([(VM, "running"), (VM, "running")], *["2 admin scenario VMs"] * 2),
        ([(VM, "stopped"), (VM, "stopped")], "", ""),
        ([(HOST, "running")], *["1 test files host"] * 2),
    )):  # fmt: skip
        (where := tmp_path / str(n)).mkdir()
        aws, ec2, *_ = make(where)
        aws.clock = iter(range(0, 10**6, 60)).__next__
        ec2.add_instance("i-srv", rigs.SERVER_TAGS)
        for k, (tags, state) in enumerate(up):
            ec2.add_instance(f"i-{k}", tags, state)
        assert (aws.crowd(launching=1), aws.crowd(launching=2)) == (one, two), up
    with pytest.raises(ValueError):
        aws.crowd("zab-test-a", launching=1)


async def test_a_spares_launch_counts_first(tmp_path):
    """A20's launch, after `room_for`, which leaves the spare's name out: two VMs up, no launch."""
    from e2e.admin import test_scenarios_3_late_joiner as joiner

    aws, ec2, *_ = make(tmp_path)
    for n in "ab":
        ec2.add_instance(f"i-{n}", {**VM, "participant": f"zab-test-{n}"})
    with pytest.raises(pytest.skip.Exception, match=r": 2 admin scenario VMs up before"):
        await joiner.launch_spare(None, aws)


# ----------------------------------------------- a run of each rig, through Jan 3, 2027 (#1711)

NOTHING = {"zab-role": "test"}


def admin_says(*tags, vms=("A4",), configured=False) -> str:
    return limit.admin_refusal(listing(*tags), list(vms), configured=configured, split="Split")


def test_the_last_day_is_jan_3_utc(monkeypatch):
    assert UTCNOW().tzinfo is dt.UTC  # not the machine's own zone
    for now, both in ((LAST, True), (AFTER, False)):
        monkeypatch.setattr(limit, "utcnow", lambda now=now: now)
        assert limit.both_rigs() is both
        assert (admin_says(TEST_VM, WAKER) == "") is both
        assert (limit.participant_refusal(listing(rigs.SERVER_TAGS, VM, VM), "i-t") == "") is both


@pytest.mark.parametrize("tags, configured, said", [
    ((), False, ""),
    ((TEST_VM,), False, ""),
    ((WAKER,), False, ""),
    ((TEST_VM, WAKER), False, ""),
    ((rigs.SERVER_TAGS, VM, VM, TEST_VM, WAKER), False, ""),  # five
    # the files host: the participants' unless this run names it
    ((HOST,), False, ""),
    ((TEST_VM, HOST), False, ""),
    ((rigs.SERVER_TAGS, HOST, TEST_VM, WAKER), True, ""),
    ((TEST_VM, WAKER, HOST), False, "1 participant test VM, 1 test files host, 1 test waker up: the"
                                    " admin rig runs beside no image build, and of the"),
    # the test VM's place is kept while it is stopped (Codex round 1 on #1715)
    ((WAKER, HOST), False, "1 test files host, 1 test waker up: the admin rig runs beside no"),
    ((WAKER, HOST), True, ""),
    ((TEST_VM, TEST_VM), False, "2 participant test VMs up: the admin rig runs beside no image"),
    ((rigs.SERVER_TAGS, HOST, VM, VM, TEST_VM), True, "2 admin scenario VMs, 1 test files host up:"
                                                      " with the server, more than 3"),
    ((VM, VM, VM, TEST_VM), False, "3 admin scenario VMs up: with the server, more than 3"),
    ((VM, VM, VM, TEST_VM, WAKER), False, "3 admin scenario VMs, 1 participant test VM, 1 test "
                                          "waker up: with the server, more than 5"),
    ((BUILD,), False, "1 image build instance up: the admin rig runs beside no image build"),
    ((BUILD, TEST_VM), False, "1 image build instance up: the admin rig runs beside no image"),
    ((NOTHING, TEST_VM), False, "1 other test instance up: the admin rig runs beside no image"),
])  # fmt: skip
def test_an_admin_run_beside_a_participant_run(both, tags, configured, said):
    """The case table's admin column: with scenario VMs, or the files host named and none."""
    vms = () if configured else ("A4",)
    found = admin_says(*tags, vms=vms, configured=configured)
    assert found.startswith(said) and bool(found) is bool(said)


def test_scenario_vms_and_a_named_host_stay_apart(both):
    said = "1 test files host up, and scenario VMs for A4: with the server, more than 3"
    assert admin_says(HOST, TEST_VM, configured=True).startswith(said)


def test_the_admin_runner_beside_the_participants(env, capsys, both):  # noqa: F811
    """End to end: it runs beside them, under their lock; a second admin run doesn't."""
    argv = ["--scenarios", "A10"]
    with participant_run.rig_locks("participant", files_host=True):
        aws = FakeAws(up=listing(TEST_VM, HOST))
        assert run_main(argv, aws=aws, setup=FakeSetup()) == 0
    with participant_run.rig_locks("admin"):
        assert refused(capsys, *argv).startswith("another run of the admin rig is going")


def test_the_files_host_is_one_runs(env, capsys, both, monkeypatch):  # noqa: F811
    """An admin run that names it is refused while a participant run has it, and holds it for its
    whole run; a teardown acts on none."""
    monkeypatch.setenv(ENVS[0], "203-0-113-5.sslip.io")
    argv, held = ["--scenarios", "A10,A10b,A28"], []

    class Watching(FakeSetup):
        def run(self, sha, **kw):
            held.append(participant_run.files_host_taken())
            return super().run(sha, **kw)

    with participant_run.rig_locks("participant", files_host=True):
        assert refused(capsys, *argv).startswith("another run has the test files host")
        assert run_main(["--teardown"], aws=FakeAws(), setup=FakeSetup()) == 0
    run_main(argv, aws=FakeAws(), setup=Watching())
    assert held == [True] and not participant_run.files_host_taken()


def test_no_run_goes_beside_one_of_an_older_harness(env, capsys, both):  # noqa: F811
    """It holds `rig.lock` whole, and would refuse its next step beside this one; nor can it start
    beside a new run, which it doesn't see: two admin runs would share a server."""
    participant_run.lock_dir().mkdir(parents=True)
    with open(participant_run.lock_dir() / "rig.lock", "a") as old:
        fcntl.flock(old, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for argv in (["--scenarios", "A10"], ["--teardown"]):
            said = refused(capsys, *argv)
            assert said.startswith("a run of a harness from before #1711 is going (rig.lock)")
    for rig in ("admin", "participant"):
        with (participant_run.rig_locks(rig), pytest.raises(BlockingIOError),
              open(participant_run.lock_dir() / "rig.lock", "a") as old):  # fmt: skip
            fcntl.flock(old, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_a_run_from_before_the_end_keeps_the_next_out(env, capsys, both, monkeypatch):  # noqa: F811
    """One of Jan 3 still going on Jan 4: a run of either rig waits, as it does today."""
    with participant_run.rig_locks("participant"):
        monkeypatch.setattr(limit, "utcnow", lambda: AFTER)
        said = refused(capsys, "--scenarios", "A10")
        assert said.startswith("another run, of either rig, is going (rig.lock)")


def test_the_crowd_leaves_the_participants_their_two(tmp_path, monkeypatch, both):
    """A participant run that starts in the middle of an admin run takes none of its room, its VM
    stopping or not; more than its two do, and so does everything from Jan 4."""
    aws, ec2, *_ = make(tmp_path)
    aws.clock = iter(range(0, 10**6, 60)).__next__
    ec2.add_instance("i-s", rigs.SERVER_TAGS)
    ec2.add_instance("i-t", TEST_VM, "stopping")
    ec2.add_instance("i-h", HOST)
    assert aws.crowd(launching=2) == aws.crowd("zab-test-a") == ""
    monkeypatch.setenv(ENVS[0], "203-0-113-5.sslip.io")  # this run's own host then
    assert aws.crowd(launching=1) == "1 test files host"
    monkeypatch.delenv(ENVS[0])
    ec2.add_instance("i-a", VM)
    assert aws.crowd(launching=1) == "" and aws.crowd(launching=2) == "1 admin scenario VM"
    ec2.add_instance("i-w", WAKER)
    assert "1 test waker" in aws.crowd(launching=1)
    ec2._set(["i-t"], "stopped")  # it comes back: its place is kept (Codex round 1 on #1715)
    assert "1 test waker" in aws.crowd(launching=1)
    ec2._set(["i-t"], "running")
    ec2._set(["i-w"], "stopped")
    ec2.add_instance("i-b", BUILD)
    assert aws.crowd("zab-test-a") == "1 image build instance"
    ec2._set(["i-b"], "stopped")
    monkeypatch.setattr(limit, "utcnow", lambda: AFTER)
    assert "1 participant test VM" in aws.crowd("zab-test-a")
