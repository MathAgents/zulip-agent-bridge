"""`workshop/aws/power.py` (docs/ADMIN.md §3 action 6, §3.2; issue #325) against a fake EC2."""

from __future__ import annotations

import copy
import datetime
import json
import threading
from types import SimpleNamespace

import aws_common as ac
import power
import pytest

from .scope import with_tag

ROSTER = """slug,email,host,ip,region
alice,alice@example.org,ws-alice,203.0.113.1,us-west-2
bob,bob@example.org,ws-bob,203.0.113.2,us-west-2
carol,carol@example.org,,,
dave,dave@example.org,ws-dave,198.51.100.4,us-east-2
"""
W = {"workshop": "nt-agents-2026"}
#: The admin server, tagged with the fleet's scope by mistake: no `participant` tag.
SERVER = {"Name": "zab-admin", **W, "zab-admin": "nt"}
SPARES = {
    "nt-agents-2026/us-west-2/zab-spare-1": {"name": "zab-spare-1", "ip": "203.0.113.11"},
    "nt-agents-2026/us-west-2/zab-spare-2": {
        "name": "zab-spare-2",
        "ip": "203.0.113.12",
        "adopted_by": "erin",
    },
    "nt-agents-2026/us-east-2/zab-spare-1": {"name": "zab-spare-1", "ip": "198.51.100.11"},
    "other-event/us-west-2/zab-spare-3": {"name": "zab-spare-3", "ip": "203.0.113.13"},
}
NO_VM = "FAILED: no live instance with workshop=nt-agents-2026 and a participant tag has it"


def vm(name: str, **extra: str) -> dict[str, str]:
    return {"Name": f"ws-{name}", **W, "participant": name, **extra}


class FakeTime:
    """`power.time`: a clock that only `sleep` moves (and a test's own probe)."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        assert s > 0
        self.now += s


class FakeEc2:
    """Time passes between lookups: after each one, a VM `pending` runs and one `stopping`
    stops, unless it is `slow`. Each start gives a VM a new `LaunchTime`, as EC2's does
    (DECISIONS' verification log, 2026-12-23)."""

    def __init__(self) -> None:
        self.instances: list[dict] = []
        self.calls: list[tuple] = []
        self.dry = False  # a mutation fails the test
        self.broken: set[str] = set()  # start/stop fails
        self.slow: set[str] = set()  # never gets where it is going
        self.after: dict[str, str] = {}  # the state a start/stop leaves, instead of the usual
        self.down = False  # the lookup fails
        self.down_after = 0  # ... from the lookup after this many (0: all of them)
        self.no_ssh: set[str] = set()  # addresses whose port 22 never answers
        self.ssh_checks: list[str] = []
        self.time = FakeTime()
        self.starts = 0

    def launch(self, inst: dict) -> None:
        """A start's new `LaunchTime`, this run's or someone else's."""
        self.starts += 1
        day = datetime.datetime(2026, 12, 23, tzinfo=datetime.UTC)
        inst["LaunchTime"] = day + datetime.timedelta(minutes=self.starts)

    def ssh_ready(self, ip: str) -> bool:
        if self.dry:
            pytest.fail("a dry run waited for SSH")
        self.ssh_checks.append(ip)
        return ip not in self.no_ssh

    def add(self, iid: str, ip: str, state: str, tags: dict[str, str]) -> None:
        inst = {"InstanceId": iid, "State": {"Name": state}, "PublicIpAddress": ip}
        self.instances.append({**inst, "Tags": ac.tag_list(tags)})
        self.launch(self.instances[-1])

    def state(self, iid: str) -> str:
        return next(i["State"]["Name"] for i in self.instances if i["InstanceId"] == iid)

    def find_instances(self, tags, states, *, deadline=None, clock=None):
        self.calls.append(("find_instances", dict(tags), states))
        if self.down and len(self.lookups()) > self.down_after:
            raise RuntimeError("ExpiredToken: the security token included in the request\nmore")
        found = [i for i in self.instances if ac.has_tags(i, tags) and i["State"]["Name"] in states]
        found = copy.deepcopy(found)
        for inst in self.instances:
            moved = {"pending": "running", "stopping": "stopped"}.get(inst["State"]["Name"])
            if moved and inst["InstanceId"] not in self.slow:
                inst["State"]["Name"] = moved
        return found

    def lookups(self) -> list[tuple]:
        return [c for c in self.calls if c[0] == "find_instances"]

    def _change(self, call: str, ids: list[str], new: str, broken: set[str]) -> None:
        if self.dry:
            pytest.fail(f"a dry run called {call}")
        self.calls.append((call, list(ids)))
        for inst in self.instances:
            if inst["InstanceId"] in ids:
                if inst["InstanceId"] in broken:
                    raise RuntimeError("IncorrectInstanceState: not now\nsecond line")
                if call == "start":
                    self.launch(inst)
                inst["State"]["Name"] = self.after.get(inst["InstanceId"], new)

    def start(self, ids):
        self._change("start", ids, "pending", self.broken)

    def stop(self, ids):
        self._change("stop", ids, "stopping", self.broken)

    def changes(self) -> list[tuple]:
        return [c for c in self.calls if c[0] != "find_instances"]


def fleet() -> FakeEc2:
    ec2 = FakeEc2()
    ec2.add("i-0a11ce00", "203.0.113.1", "running", vm("alice"))
    ec2.add("i-0b0b0b0b", "203.0.113.2", "stopped", vm("bob"))
    ec2.add("i-05a4e001", "203.0.113.11", "running", vm("zab-spare-1"))
    ec2.add("i-server", "203.0.113.99", "running", SERVER)
    return ec2


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """(argv prefix, fake EC2, regions Ec2 was made for, roster path, spares path)."""
    roster = tmp_path / "roster.csv"
    roster.write_text(ROSTER)
    spares = tmp_path / "spares.json"
    spares.write_text(json.dumps(SPARES))
    ec2 = fleet()
    regions: list[str] = []

    def connect(region, **kw):
        assert kw == {"config": power.EC2_CONFIG}  # every call gives up soon (#334)
        regions.append(region)
        return ec2

    monkeypatch.setattr(power, "Ec2", connect)
    monkeypatch.setattr(power, "ssh_answers", ec2.ssh_ready)  # no network
    monkeypatch.setattr(power, "time", ec2.time)  # no sleeping
    monkeypatch.setattr(power, "SPARES_FILE", tmp_path / "out" / "spares.json")  # none
    argv = ["--roster", str(roster), "--spares-file", str(spares), "--region", "us-west-2"]
    return argv, ec2, regions, roster, spares


def lines(capsys) -> list[str]:
    return capsys.readouterr().out.splitlines()


ROW_SKIPS = [
    "skip carol: no ip in the roster (no VM yet)",
    "skip dave: its VM is in us-east-2, not us-west-2",
]
SPARE_SKIPS = ["skip zab-spare-2: adopted by erin: name that participant"]


# ------------------------------------------------------------------------------ selection


def test_all_and_spares_stop_the_fleet_and_never_the_server(setup, capsys):
    argv, ec2, regions, _, _ = setup
    assert with_tag(power.main, [*argv, "--stop", "--all", "--spares"]) == 0
    assert lines(capsys) == [
        "scope: workshop=nt-agents-2026; region us-west-2",
        *ROW_SKIPS,
        *SPARE_SKIPS,
        "alice i-0a11ce00 (running): stop requested",
        "bob i-0b0b0b0b (stopped): unchanged",
        "zab-spare-1 i-05a4e001 (running): stop requested",
        "stop 2, unchanged 1, failed 0",
    ]
    assert ec2.changes() == [("stop", ["i-0a11ce00"]), ("stop", ["i-05a4e001"])]
    assert ec2.state("i-server") == "running" and regions == ["us-west-2"]
    assert ec2.calls[0] == ("find_instances", W, power.LIVE_STATES)  # every scope tag


def test_all_never_includes_the_spares_and_spares_never_the_rows(setup, capsys):
    """ADMIN §2.2: `all` means every participant row and never the spares."""
    argv, ec2, _, _, _ = setup
    assert with_tag(power.main, [*argv, "--stop", "--all"]) == 0
    assert lines(capsys)[1:] == [
        *ROW_SKIPS,
        "alice i-0a11ce00 (running): stop requested",
        "bob i-0b0b0b0b (stopped): unchanged",
        "stop 1, unchanged 1, failed 0",
    ]
    assert with_tag(power.main, [*argv, "--stop", "--spares"]) == 0
    assert lines(capsys)[1:] == [
        *SPARE_SKIPS,
        "zab-spare-1 i-05a4e001 (running): stop requested",
        "stop 1, unchanged 0, failed 0",
    ]
    assert ec2.changes() == [("stop", ["i-0a11ce00"]), ("stop", ["i-05a4e001"])]


def test_all_leaves_out_a_row_whose_teardown_cleared_its_ip(setup, capsys):
    """#604, #606: a row a teardown ended keeps its `host`, and its `ip` is cleared. `--all`
    takes only rows with an ip, so it skips that row by itself; which is why the admin bot
    passes `--all` even with rows retired, once none of them keeps an ip (`_build_power`). Its
    line says that the roster records no VM and keeps its host, never that it has none yet
    (#1550), nor that its VM is gone, which the roster can't tell (Codex round 3 on #1555)."""
    argv, ec2, _, roster, _ = setup
    roster.write_text(ROSTER.replace("ws-alice,203.0.113.1,", "ws-alice,,"))
    assert with_tag(power.main, [*argv, "--stop", "--all"]) == 0
    assert lines(capsys)[1:] == [
        "skip alice: no ip in the roster (no VM recorded, its host kept)",
        *ROW_SKIPS,
        "bob i-0b0b0b0b (stopped): unchanged",
        "stop 0, unchanged 1, failed 0",
    ]
    assert ec2.changes() == [] and ec2.state("i-0a11ce00") == "running"


@pytest.mark.parametrize("extra", [[], ["--only", "alice", "--all"], ["--only", "x", "--spares"]])
def test_no_selection_or_only_with_all_is_a_usage_error(setup, capsys, extra):
    """There is no implicit "everyone" (ADMIN §2.2), and `--only` stands alone."""
    argv, ec2, regions, _, _ = setup
    with pytest.raises(SystemExit) as exc:
        with_tag(power.main, [*argv, "--stop", *extra])
    assert exc.value.code == 2 and regions == [] and ec2.calls == []
    assert "--all" in capsys.readouterr().err


def test_a_dry_run_prints_the_same_lines_and_changes_nothing(setup, capsys):
    argv, ec2, _, _, _ = setup
    ec2.dry = True
    assert with_tag(power.main, [*argv, "--stop", "--all", "--spares", "--wait", "--dry-run"]) == 0
    assert lines(capsys)[1:] == [
        *ROW_SKIPS,
        *SPARE_SKIPS,
        "alice i-0a11ce00 (running): would stop",
        "bob i-0b0b0b0b (stopped): unchanged",
        "zab-spare-1 i-05a4e001 (running): would stop",
        "would stop 2, unchanged 1, failed 0",
        "dry run: nothing changed",
    ]
    assert (
        with_tag(power.main, [*argv, "--start", "--all", "--wait", "--dry-run"]) == 0
    )  # no SSH wait
    assert lines(capsys)[-3:] == [
        "bob i-0b0b0b0b (stopped): would start",
        "would start 1, unchanged 1, failed 0",
        "dry run: nothing changed",
    ]
    assert ec2.changes() == [] and ec2.state("i-0a11ce00") == "running" and not ec2.ssh_checks


def test_only_is_repeatable_and_takes_spares(setup, capsys):
    argv, ec2, _, _, _ = setup
    ec2.instances[2]["State"]["Name"] = "stopped"
    rc = with_tag(
        power.main, [*argv, "--start", "--only", "zab-spare-1", "--only", "bob", "--wait"]
    )
    assert rc == 0
    assert lines(capsys)[1:] == [
        "zab-spare-1 i-05a4e001 (stopped): start requested",
        "bob i-0b0b0b0b (stopped): start requested",
        "zab-spare-1 i-05a4e001: running, SSH answers",
        "bob i-0b0b0b0b: running, SSH answers",
        "start 2, unchanged 0, failed 0",
    ]
    assert ec2.changes() == [("start", ["i-05a4e001"]), ("start", ["i-0b0b0b0b"])]
    assert sorted(ec2.ssh_checks) == ["203.0.113.11", "203.0.113.2"]
    assert len(ec2.lookups()) == 3 and ec2.time.now == power.POLL_S  # both pending, then up


def test_start_wait_needs_ssh_and_covers_a_vm_already_on_its_way(setup, capsys):
    """The month-end (ADMIN §11.5): `--start --only <slug> --wait` returns once the VM runs and
    SSH answers, whether this run started it or the waker already had (`pending`). A VM that
    fails the wait counts as failed only (#334)."""
    argv, ec2, _, _, _ = setup
    ec2.instances[0]["State"]["Name"] = "pending"
    ec2.no_ssh.add("203.0.113.1")
    assert (
        with_tag(power.main, [*argv, "--start", "--only", "alice", "--only", "bob", "--wait"]) == 1
    )
    assert lines(capsys)[1:] == [
        "alice i-0a11ce00 (pending): unchanged",
        "bob i-0b0b0b0b (stopped): start requested",
        "bob i-0b0b0b0b: running, SSH answers",
        "alice i-0a11ce00: FAILED waiting: running, but SSH at 203.0.113.1 does not answer after "
        "10 minutes",
        "start 1, unchanged 0, failed 1",
    ]
    assert ec2.changes() == [("start", ["i-0b0b0b0b"])]
    assert ec2.time.now == power.WAIT_S  # the fake probe takes no time


@pytest.mark.parametrize(
    "only,message",
    [
        (["carol"], "carol: no ip in the roster (no VM yet)"),
        (["dave"], "dave: its VM is in us-east-2, not us-west-2"),
        (["zab-spare-2"], "zab-spare-2: adopted by erin: name that participant"),
        (["zab-spare-3"], "no such roster row, nor a spare nt-agents-2026/us-west-2/zab-spare-3"),
        (["zab-spare-9"], "no such roster row, nor a spare"),
        (["nobody"], "nobody: no such roster row"),
        (["alice", "carol", "nobody"], "carol: no ip in the roster (no VM yet); nobody: no such"),
    ],
)
def test_a_bad_only_is_refused_before_any_aws_call(setup, capsys, only, message):
    argv, ec2, regions, _, _ = setup
    extra = [arg for name in only for arg in ("--only", name)]
    assert with_tag(power.main, [*argv, "--stop", *extra]) == 1
    assert message in capsys.readouterr().err
    assert regions == [] and ec2.calls == []


def test_a_spares_json_entry_that_is_not_a_spare_name_is_never_a_spare(setup, capsys):
    argv, ec2, regions, _, spares = setup
    spares.write_text(json.dumps({"nt-agents-2026/us-west-2/frank": {"ip": "203.0.113.1"}}))
    assert with_tag(power.main, [*argv, "--stop", "--only", "frank"]) == 1
    assert "frank: no such roster row, nor a spare" in capsys.readouterr().err
    assert with_tag(power.main, [*argv, "--stop", "--spares"]) == 0
    assert lines(capsys)[1:] == [
        "skip frank: no such roster row, nor a spare nt-agents-2026/us-west-2/frank in spares.json",
        "nothing to do",
    ]
    assert regions == [] and ec2.calls == []


def test_a_spare_whose_address_a_row_uses_is_refused(setup, capsys):
    """Handed over by hand (push_config --adopt-spare without adopt_spare.py): stopping
    `zab-spare-1` would stop alice's VM, so it must be named as alice."""
    argv, ec2, regions, roster, _ = setup
    roster.write_text(ROSTER.replace("ws-alice,203.0.113.1", "ws-alice,203.0.113.11"))
    assert with_tag(power.main, [*argv, "--stop", "--only", "zab-spare-1"]) == 1
    assert "zab-spare-1: its address is alice's now (handed over): name alice" in (
        capsys.readouterr().err
    )
    assert regions == [] and ec2.calls == []
    assert with_tag(power.main, [*argv, "--stop", "--spares"]) == 0
    assert "skip zab-spare-1: its address is alice's now (handed over): name alice" in (
        lines(capsys)
    )
    assert with_tag(power.main, [*argv, "--stop", "--all"]) == 0
    assert "alice i-05a4e001 (running): stop requested" in lines(capsys)
    assert ec2.changes() == [("stop", ["i-05a4e001"])]


def test_a_spare_whose_host_keys_a_row_holds_is_refused(setup, capsys):
    """#1406, item 3: zab-spare-1 was handed to alice by hand before #917, never marked, and has
    lost its Elastic IP since. Her row holds its fingerprints alone, as `adopt_spare.py` checks
    (Codex round 8 on #1327): `--spares` stopped her VM."""
    argv, ec2, _, roster, spares = setup
    head, alice, *rest = ROSTER.splitlines()
    roster.write_text("\n".join([f"{head},host_keys", f"{alice},SHA256:a SHA256:b", *rest]) + "\n")
    entry = {"name": "zab-spare-1", "ip": "203.0.113.11", "instance_id": "i-05a4e001"}
    key, why = "nt-agents-2026/us-west-2/zab-spare-1", "alice's now (handed over): name alice"
    spares.write_text(json.dumps({key: {**entry, "host_keys": "SHA256:b SHA256:c"}}))
    assert with_tag(power.main, [*argv, "--stop", "--only", "zab-spare-1"]) == 1
    assert f"zab-spare-1: its host keys are {why}" in capsys.readouterr().err
    assert with_tag(power.main, [*argv, "--stop", "--spares"]) == 0
    assert f"skip zab-spare-1: its host keys are {why}" in lines(capsys) and not ec2.calls[1:]
    spares.write_text(json.dumps({key: {**entry, "host_keys": "SHA256:c"}}))
    assert with_tag(power.main, [*argv, "--stop", "--spares"]) == 0
    assert ec2.changes() == [("stop", ["i-05a4e001"])]


def test_a_spare_recorded_without_an_address_is_found_by_its_instance(setup, capsys):
    """#1406, item 2: a stopped spare has none since #917, and is started by its instance."""
    argv, ec2, _, _, spares = setup
    key, entry = "nt-agents-2026/us-west-2/zab-spare-1", {"name": "zab-spare-1", "ip": ""}
    spares.write_text(json.dumps({key: entry}))
    assert with_tag(power.main, [*argv, "--start", "--only", "zab-spare-1"]) == 1
    assert "zab-spare-1: no instance or address in spares.json" in capsys.readouterr().err
    ec2.instances[2]["State"]["Name"] = "stopped"
    ec2.instances[2].pop("PublicIpAddress")
    spares.write_text(json.dumps({key: {**entry, "instance_id": "i-05a4e001"}}))
    assert with_tag(power.main, [*argv, "--start", "--only", "zab-spare-1"]) == 0
    assert ec2.changes() == [("start", ["i-05a4e001"])]


@pytest.mark.parametrize("backwards", [False, True])
def test_a_spare_at_an_address_a_row_kept_is_never_that_rows_vm(setup, capsys, backwards):
    """#1406 (the review of #1700, point 4): alice's row, from before `instance`, kept the
    Elastic IP released with her VM, and AWS gave it to zab-spare-1 at a start. The owner check
    takes a VM with a spare's tag for the row that names it, as after a hand-over by hand, so
    `!stop alice` stopped the spare. Refused when `spares.json` has the spare unmarked and its
    fingerprints and the row's share none; with either's missing, or one shared, as before; and
    never a row whose `instance` names the spare, whatever fingerprints it kept (#1734's N1)."""
    argv, ec2, _, roster, spares = setup
    if backwards:
        ec2.instances.reverse()
    head, alice, *rest = ROSTER.replace("203.0.113.1,", "203.0.113.11,").splitlines()
    key = "nt-agents-2026/us-west-2/zab-spare-1"
    entry = {"name": "zab-spare-1", "ip": "198.51.100.8", "instance_id": "i-05a4e001"}

    def stop(theirs: str, instance: str = "", **more: str) -> str:
        mine = f"{alice},{theirs},{instance}"
        roster.write_text("\n".join([f"{head},host_keys,instance", mine, *rest]) + "\n")
        spares.write_text(json.dumps({key: {**entry, **more}}))
        with_tag(power.main, [*argv, "--stop", "--only", "alice", "--dry-run"])
        return lines(capsys)[1]

    assert stop("SHA256:a", host_keys="SHA256:s") == (
        "alice i-05a4e001 (running): FAILED: the VM at its ip 203.0.113.11 is zab-spare-1, by its "
        "host keys: alice kept an address released with its own VM; clear its `ip` in the roster"
    )
    would = "alice i-05a4e001 (running): would stop"
    assert stop("SHA256:s", host_keys="SHA256:s SHA256:t") == would  # by hand (ORGANIZERS §7.2)
    assert stop("SHA256:a") == would and stop("", host_keys="SHA256:s") == would  # can't be told
    assert stop("SHA256:a", host_keys="SHA256:s", adopted_by="alice") == would  # marked
    assert stop("SHA256:a", "i-05a4e001", host_keys="SHA256:s") == would


def test_two_rows_with_one_ip_refuse_the_roster_whole(setup, capsys):
    """The review of 591686e: erin was given zab-spare-1 by hand (never marked adopted), then
    its address was pasted into alice's row too. Neither row may act on that VM: the roster is
    refused whole, as every script refuses it (#1406), before any AWS call."""
    argv, ec2, regions, roster, _ = setup
    shared = ROSTER.replace("ws-alice,203.0.113.1", "ws-alice,203.0.113.11")
    roster.write_text(shared + "erin,erin@example.org,ws-erin,203.0.113.11,us-west-2\n")
    for what in (["--only", "alice"], ["--all"], ["--spares"]):
        assert with_tag(power.main, [*argv, "--stop", *what]) == 1
        said = capsys.readouterr()
        assert said.err.startswith("refusing: duplicate ip '203.0.113.11': rows alice and erin. ")
        assert not said.out
    assert regions == [] and ec2.calls == []


def test_the_region_is_required_and_a_row_without_one_is_an_early_one(setup, capsys):
    """#808: `--region` is required; the script no longer takes it from the roster, where an
    empty region column read as us-west-2. A row with a VM and no region recorded is one
    launched before launch.py recorded it, in us-west-2, as status.py reads it."""
    argv, _, regions, roster, _ = setup
    with pytest.raises(SystemExit):
        with_tag(power.main, [*argv[:-2], "--stop", "--all"])
    assert "the following arguments are required: --region" in capsys.readouterr().err
    assert regions == []
    without_dave = "".join(ROSTER.splitlines(keepends=True)[:4])
    roster.write_text(without_dave.replace("203.0.113.1,us-west-2", "203.0.113.1,"))
    assert with_tag(power.main, [*argv, "--stop", "--all", "--dry-run"]) == 0
    assert regions == ["us-west-2"] and power.UNRECORDED_REGION == "us-west-2"
    assert "alice" in capsys.readouterr().out


#: #1536: a fleet outside us-west-2: the first fleet's row (alice), one by its instance recorded
#: in us-west-2 (bob), one with no VM yet (carol), dave's VM here, a row excluded before the
#: launch (erin), and one a teardown ended, its host and region kept (frank, #1550's words)
EAST = """slug,email,host,ip,instance,region,excluded
alice,alice@example.org,ws-alice,203.0.113.1,,,
bob,bob@example.org,ws-bob,,i-0b0b0b0b,us-west-2,
carol,carol@example.org,,,,,
dave,dave@example.org,ws-dave,198.51.100.4,i-0d0d0d0d,us-east-2,
erin,erin@example.org,,,,,yes
frank,frank@example.org,ws-frank,,,us-west-2,
"""


def test_a_row_without_a_vm_is_skipped_for_that_never_for_a_region(setup, capsys):
    """#1536: a row with no VM (no `ip`, no `instance`) was skipped by its region first, an
    empty one read as the first fleet's (`UNRECORDED_REGION`): `its VM is in us-west-2, not
    us-east-2` for a row excluded before the launch. It says why it has none instead, and a
    row with a VM in another region keeps its words; no skip is a failure. A row whose `host` a
    teardown kept says so, never "yet" (#1550), in either region."""
    argv, ec2, regions, roster, _ = setup
    roster.write_text(EAST)
    ec2.add("i-0d0d0d0d", "198.51.100.4", "running", vm("dave"))
    east = [*argv[:-1], "us-east-2"]
    assert with_tag(power.main, [*east, "--stop", "--all"]) == 0
    assert lines(capsys) == [
        "scope: workshop=nt-agents-2026; region us-east-2",
        "skip alice: its VM is in us-west-2, not us-east-2",
        "skip bob: its VM is in us-west-2, not us-east-2",
        "skip carol: no ip in the roster (no VM yet)",
        "skip erin: excluded from the roster (!roster remove), no VM",
        "skip frank: no ip in the roster (no VM recorded, its host kept)",
        "dave i-0d0d0d0d (running): stop requested",
        "stop 1, unchanged 0, failed 0",
    ]
    assert ec2.changes() == [("stop", ["i-0d0d0d0d"])] and regions == ["us-east-2"]
    only = ["--only", "erin", "--only", "carol", "--only", "frank"]
    assert with_tag(power.main, [*east, "--start", *only]) == 1
    assert capsys.readouterr().err == (
        "refusing: erin: excluded from the roster (!roster remove), no VM; "
        "carol: no ip in the roster (no VM yet); frank: no ip in the roster (no VM recorded, its "
        "host kept)\n"
    )
    assert regions == ["us-east-2"]  # refused before any AWS call
    roster.write_text(EAST.replace("ws-frank,,,us-west-2,", "ws-frank,,,us-east-2,"))  # the run's
    assert with_tag(power.main, [*east, "--stop", "--only", "frank"]) == 1
    assert "frank: no ip in the roster (no VM recorded, its host kept)\n" in capsys.readouterr().err


def test_a_missing_spares_file_is_an_error_only_when_named(setup, capsys):
    argv, ec2, regions, roster, spares = setup
    spares.unlink()
    for selection in (["--spares"], ["--all", "--spares"], ["--only", "zab-spare-1"]):
        assert with_tag(power.main, [*argv, "--stop", *selection]) == 1
        assert f"--spares-file {spares} not found" in capsys.readouterr().err
        assert regions == []
    default = [arg for arg in argv if arg not in ("--spares-file", str(spares))]
    roster.write_text("slug,email\ncarol,carol@example.org\n")
    assert (
        with_tag(power.main, [*default, "--start", "--all", "--spares"]) == 0
    )  # none launched yet
    assert lines(capsys)[1:] == ["skip carol: no ip in the roster (no VM yet)", "nothing to do"]
    assert regions == [] and ec2.calls == []


@pytest.mark.parametrize("selection", [["--all"], ["--only", "alice"], ["--only", "bob"]])
def test_rows_alone_need_no_spares_file(setup, capsys, selection):
    """A workshop launched without spares has no spares.json (launch.py writes it only for
    spares), and the admin bot always names it (ADMIN §2.6): a selection of rows only works
    (#333)."""
    argv, _, regions, _, spares = setup
    spares.unlink()
    assert with_tag(power.main, [*argv, "--stop", *selection, "--dry-run"]) == 0, (
        capsys.readouterr().err
    )
    assert regions == ["us-west-2"]
    assert any(line.startswith(("alice ", "bob ")) for line in lines(capsys))


# ------------------------------------------------------- never an instance without the tag


def test_the_server_is_never_selected_even_at_a_roster_address(setup, capsys):
    """A roster `ip` that is the server's, or a spare's address that is a leftover AMI builder's
    (`build_ami.py --keep`), finds nothing: neither has a `participant` tag. Nor does a VM whose
    tag is blank."""
    argv, ec2, _, roster, spares = setup
    roster.write_text(ROSTER.replace("203.0.113.1,", "203.0.113.99,"))
    ec2.add("i-builder", "203.0.113.98", "stopped", {"Name": "zab-ami-build", **W, "role": "x"})
    data = dict(SPARES)
    data["nt-agents-2026/us-west-2/zab-spare-1"] = {"name": "zab-spare-1", "ip": "203.0.113.98"}
    spares.write_text(json.dumps(data))
    ec2.instances[1]["Tags"] = ac.tag_list({**vm("bob"), "participant": " "})
    rc = with_tag(
        power.main, [*argv, "--start", "--only", "alice", "--only", "zab-spare-1", "--only", "bob"]
    )
    assert rc == 1
    assert lines(capsys)[1:] == [
        f"alice 203.0.113.99: {NO_VM}",
        f"zab-spare-1 203.0.113.98: {NO_VM}",
        f"bob 203.0.113.2: {NO_VM}",
        "start 0, unchanged 0, failed 3",
    ]
    assert ec2.changes() == [] and ec2.state("i-server") == "running"
    assert ec2.state("i-builder") == "stopped"


@pytest.mark.parametrize("key", ["zab-admin", "ZAB-ADMIN", "Zab-Admin"])
def test_the_server_is_never_selected_even_tagged_as_a_participant(setup, capsys, key):
    """Defence in depth for a manual run, where no IAM deny applies: a `zab-admin` tag wins, in
    any case, as in the bot's own rule (`starter.fleet_vm`; the review of #354)."""
    argv, ec2, _, _, _ = setup
    ec2.instances[0]["Tags"] = ac.tag_list(vm("alice", **{key: "nt"}))
    assert with_tag(power.main, [*argv, "--stop", "--only", "alice"]) == 1
    assert lines(capsys)[1] == f"alice 203.0.113.1: {NO_VM}"
    assert ec2.changes() == [] and ec2.state("i-0a11ce00") == "running"


def test_another_workshops_vm_is_never_matched(setup, capsys):
    argv, ec2, _, _, _ = setup
    ec2.instances[0]["Tags"] = ac.tag_list({**vm("alice"), "workshop": "another-event"})
    assert with_tag(power.main, [*argv, "--stop", "--only", "alice"]) == 1
    assert lines(capsys)[1] == f"alice 203.0.113.1: {NO_VM}"
    assert ec2.changes() == []


def test_a_two_tag_scope_needs_both_tags(setup, capsys):
    """The rig's scope (`zab-role=test`, `workshop=zab-test`): one lookup with both tags, and a
    VM carrying only one of them is not matched."""
    argv, ec2, _, _, spares = setup
    rig = {"zab-role": "test", "workshop": "zab-test"}
    ec2.instances[0]["Tags"] = ac.tag_list({**vm("alice"), **rig})
    ec2.instances[1]["Tags"] = ac.tag_list({**vm("bob"), "workshop": "zab-test"})
    ec2.instances[2]["Tags"] = ac.tag_list({**vm("zab-spare-1"), **rig})
    key = f"{ac.scope_label(rig)}/us-west-2/zab-spare-1"
    spares.write_text(json.dumps({key: {"name": "zab-spare-1", "ip": "203.0.113.11"}}))
    tags = ["--tag", "zab-role=test", "--tag", "workshop=zab-test"]
    assert with_tag(power.main, [*argv, *tags, "--stop", "--all", "--spares"]) == 1
    assert lines(capsys)[3:] == [
        "alice i-0a11ce00 (running): stop requested",
        "bob 203.0.113.2: FAILED: no live instance with zab-role=test, workshop=zab-test and a "
        "participant tag has it",
        "zab-spare-1 i-05a4e001 (running): stop requested",
        "stop 2, unchanged 0, failed 1",
    ]
    assert ec2.calls[0] == ("find_instances", rig, power.LIVE_STATES)


def test_a_wrong_ip_never_stops_another_participant(setup, capsys):
    """The VM at a row's address must carry its slug, the tag its `host` records (before slugs),
    or a spare's (a hand-over by hand, as status.py allows); a spare's must carry its own."""
    argv, ec2, _, roster, _ = setup
    ec2.add("i-frank", "203.0.113.50", "running", vm("frank"))  # not in this roster
    roster.write_text(ROSTER.replace("ws-alice,203.0.113.1", "ws-alice,203.0.113.50"))
    ec2.instances[2]["Tags"] = ac.tag_list(vm("zab-spare-4"))  # not spare-1's VM
    assert with_tag(power.main, [*argv, "--stop", "--only", "alice", "--only", "zab-spare-1"]) == 1
    assert lines(capsys)[1:3] == [
        "alice i-frank (running): FAILED: the VM at 203.0.113.50 is tagged participant=frank, "
        "not alice",
        "zab-spare-1 i-05a4e001 (running): FAILED: the VM at 203.0.113.11 is tagged "
        "participant=zab-spare-4, not zab-spare-1",
    ]
    assert ec2.changes() == []


def test_a_spare_handed_over_by_hand_and_a_tag_from_before_slugs_are_accepted(setup, capsys):
    argv, ec2, _, roster, _ = setup
    roster.write_text(
        ROSTER.replace("ws-alice,203.0.113.1", "ws-alice,203.0.113.11").replace(
            "ws-bob,203.0.113.2", "ws-Bob,203.0.113.2"
        )
    )
    ec2.instances[1]["Tags"] = ac.tag_list(vm("Bob"))
    assert with_tag(power.main, [*argv, "--start", "--only", "alice", "--only", "bob"]) == 0
    assert lines(capsys)[1:3] == [
        "alice i-05a4e001 (running): unchanged",  # the spare she was given, tagged zab-spare-1
        "bob i-0b0b0b0b (stopped): start requested",  # tagged Bob, as his `host` records
    ]
    assert ec2.changes() == [("start", ["i-0b0b0b0b"])]


INSTANCES = (  # #917: each row's VM named by its instance; alice's `ip`, a former address, bob's
    ROSTER.replace("ip,region\n", "ip,region,instance\n")
    .replace("203.0.113.1,us-west-2", "203.0.113.2,us-west-2,i-0a11ce00")
    .replace("203.0.113.2,us-west-2\n", "203.0.113.2,us-west-2,i-0b0b0b0b\n")
)


def test_a_row_with_an_instance_is_found_by_it_and_reached_where_ec2_says(setup, capsys):
    """#917: the roster's `instance` names the row's VM, and its `ip` is only the address that VM
    had, which AWS gives another once it stops (bob's here): never matched. `--wait` tries port
    22 at the address EC2 shows after the start, a new one. Two rows naming one instance are a
    roster error; two that kept one former address are not."""
    argv, ec2, _, roster, spares = setup
    roster.write_text(INSTANCES)
    alice = ec2.instances[0]
    alice["State"]["Name"], alice["PublicIpAddress"] = "stopped", ""
    started = ec2.start

    def start(ids):
        started(ids)
        alice["PublicIpAddress"] = "198.51.100.77"  # AWS's, new at this start

    ec2.start = start
    assert with_tag(power.main, [*argv, "--start", "--only", "alice", "--wait"]) == 0
    assert lines(capsys)[1:] == [
        "alice i-0a11ce00 (stopped): start requested",
        "alice i-0a11ce00: running, SSH answers",
        "start 1, unchanged 0, failed 0",
    ]
    assert ec2.changes() == [("start", ["i-0a11ce00"])] and ec2.ssh_checks == ["198.51.100.77"]
    # a spare whose instance a row names was handed over (ORGANIZERS §7.2), whatever its address
    entry = {"name": "zab-spare-1", "ip": "203.0.113.11", "instance_id": "i-0b0b0b0b"}
    spares.write_text(json.dumps({"nt-agents-2026/us-west-2/zab-spare-1": entry}))
    assert with_tag(power.main, [*argv, "--stop", "--only", "zab-spare-1"]) == 1
    assert "zab-spare-1: its instance is bob's now (handed over): name bob" in (
        capsys.readouterr().err
    )
    roster.write_text(INSTANCES.replace(",i-0a11ce00", ",i-0b0b0b0b"))
    assert with_tag(power.main, [*argv, "--stop", "--only", "alice"]) == 1
    # refused at its read now, as every script's (Codex round 8 on #1322)
    assert "refusing: duplicate instance 'i-0b0b0b0b'" in capsys.readouterr().err


def test_a_spare_found_at_its_address_whose_instance_a_row_names_is_never_stopped(setup, capsys):
    """Codex round 2 on #1311: zab-spare-1's entry, from before #154, has no `instance_id`; its
    VM, still tagged as the spare, is alice's by hand, her row naming its instance."""
    argv, ec2, _, roster, _ = setup
    roster.write_text(INSTANCES.replace(",i-0a11ce00", ",i-05a4e001"))
    assert with_tag(power.main, [*argv, "--stop", "--spares"]) == 1
    assert lines(capsys)[-2:] == [
        "zab-spare-1 i-05a4e001 (running): FAILED: its instance is alice's now (handed over): "
        "name alice",
        "stop 0, unchanged 0, failed 1",
    ]
    assert ec2.changes() == []


def test_an_elastic_ip_on_another_interface_is_tried_where_it_is():
    """Codex rounds 2 and 3 on #1311: a VM launched before #917, its Elastic IP on an interface
    other than its first, is tried at the roster's address, where its key is pinned, while EC2
    lists that among the instance's, with a public address on its first or not; a recorded
    address it no longer has, never (a VM named by its instance: AWS's, at its start)."""
    eip, other, now = "203.0.113.40", "203.0.113.41", "198.51.100.42"
    inst = {"InstanceId": "i-a", "NetworkInterfaces": [{"Association": {"PublicIp": eip}}]}
    assert ac.reachable_at(inst, eip) == eip and ac.reachable_at(inst, other) == ""
    assert ac.reachable_at({**inst, "PublicIpAddress": now}, eip) == eip
    assert ac.reachable_at({**inst, "PublicIpAddress": now}, other) == now
    assert ac.reachable_at(None, eip) == ""
    # Codex round 5: one on a secondary private address is listed under it alone
    second = {"PrivateIpAddresses": [{}, {"Association": {"PublicIp": other}}]}
    assert ac.instance_ips({"NetworkInterfaces": [second]}) == {other}
    assert ac.reachable_at({"InstanceId": "i-a", "NetworkInterfaces": [second]}, other) == other


def test_a_vm_two_rows_name_is_never_acted_on_for_one_alone(setup, capsys):
    """Codex round 4 on #1311: alice names zab-spare-1's VM by its instance (handed over by
    hand), and bob's row, launched before #917, by the address it has now: a spare's tag, which
    either row's may carry. Bob alone never stops alice's VM; the two together, once."""
    argv, ec2, _, roster, _ = setup
    roster.write_text("slug,email,host,ip,region,instance\n"
                      "alice,a@example.org,ws-alice,203.0.113.70,us-west-2,i-05a4e001\n"
                      "bob,b@example.org,ws-bob,203.0.113.11,us-west-2,\n")  # fmt: skip
    assert with_tag(power.main, [*argv, "--stop", "--only", "bob"]) == 1
    why = "the VM i-05a4e001 is also alice's in the roster: fix the roster"
    assert f"bob i-05a4e001 (running): FAILED: {why}" in capsys.readouterr().out
    assert ec2.changes() == []
    assert with_tag(power.main, [*argv, "--stop", "--only", "alice", "--only", "bob"]) == 0
    assert "bob i-05a4e001: the same VM as alice, above" in capsys.readouterr().out
    assert ec2.changes() == [("stop", ["i-05a4e001"])]


def test_a_spare_whose_vm_a_row_holds_at_its_elastic_ip_is_never_stopped(setup, capsys):
    """Codex round 3 on #1311: zab-spare-1's entry names its instance at an address it no
    longer has; alice's row, launched before #917, holds the Elastic IP it has now."""
    argv, ec2, _, _, spares = setup
    ec2.instances[2]["PublicIpAddress"] = "203.0.113.1"  # i-05a4e001, at alice's address now
    ec2.instances[0]["PublicIpAddress"] = "203.0.113.70"
    entry = {"name": "zab-spare-1", "ip": "203.0.113.11", "instance_id": "i-05a4e001"}
    spares.write_text(json.dumps({"nt-agents-2026/us-west-2/zab-spare-1": entry}))
    assert with_tag(power.main, [*argv, "--stop", "--only", "zab-spare-1"]) == 1
    assert "zab-spare-1 i-05a4e001 (running): FAILED: its instance is alice's now" in (
        capsys.readouterr().out
    )
    assert ec2.changes() == []


# ------------------------------------------------------------------------- states and errors


@pytest.mark.parametrize("start,state", [(True, "pending"), (False, "stopping")])
def test_a_vm_on_its_way_there_is_left_alone(setup, capsys, start, state):
    argv, ec2, _, _, _ = setup
    ec2.instances[0]["State"]["Name"] = state
    assert with_tag(power.main, [*argv, "--start" if start else "--stop", "--only", "alice"]) == 0
    assert lines(capsys)[1] == f"alice i-0a11ce00 ({state}): unchanged"
    assert ec2.changes() == []


def test_a_vm_on_its_way_to_the_other_state_fails_and_the_others_still_run(setup, capsys):
    argv, ec2, _, _, _ = setup
    ec2.instances[0]["State"]["Name"] = "stopping"
    assert with_tag(power.main, [*argv, "--start", "--only", "alice", "--only", "bob"]) == 1
    assert lines(capsys)[1:] == [
        "alice i-0a11ce00 (stopping): FAILED: it is stopping: rerun once it is stopped",
        "bob i-0b0b0b0b (stopped): start requested",
        "start 1, unchanged 0, failed 1",
    ]
    ec2.calls.clear()
    assert with_tag(power.main, [*argv, "--stop", "--only", "bob"]) == 1  # now pending
    want = "bob i-0b0b0b0b (pending): FAILED: it is pending: rerun once it is running"
    assert lines(capsys)[1] == want
    assert ec2.changes() == []


def test_an_api_error_is_reported_and_only_the_vms_served_are_waited_for(setup, capsys):
    argv, ec2, _, _, _ = setup
    ec2.broken.add("i-0a11ce00")
    assert with_tag(power.main, [*argv, "--stop", "--all", "--spares", "--wait"]) == 1
    assert lines(capsys)[4:] == [
        "alice i-0a11ce00 (running): FAILED: RuntimeError: IncorrectInstanceState: not now",
        "bob i-0b0b0b0b (stopped): unchanged",
        "zab-spare-1 i-05a4e001 (running): stop requested",
        "bob i-0b0b0b0b: stopped",
        "zab-spare-1 i-05a4e001: stopped",
        "stop 1, unchanged 1, failed 1",
    ]
    assert len(ec2.lookups()) == 3  # the selection; bob stopped, the spare stopping; both
    assert not ec2.ssh_checks  # a stop never waits for SSH


@pytest.mark.parametrize(
    "verb,after,why",
    [
        ("--stop", None, "stopping, not stopped, after 10 minutes"),  # slow
        ("--stop", "pending", "it is pending, on its way to running"),  # the waker
        ("--stop", "terminated", "it is gone: no live instance with workshop=nt-agents-2026"),
        ("--start", "stopped", "stopped, not running, after 10 minutes"),  # read again
    ],
)
def test_a_failed_wait_is_counted_as_failed_only(setup, capsys, verb, after, why):
    argv, ec2, _, _, _ = setup
    iid, slug = ("i-0a11ce00", "alice") if verb == "--stop" else ("i-0b0b0b0b", "bob")
    ec2.slow.add(iid)
    if after:
        ec2.after[iid] = after
    assert with_tag(power.main, [*argv, verb, "--only", "alice", "--only", "bob", "--wait"]) == 1
    out = lines(capsys)
    (line,) = [line for line in out if "FAILED" in line]
    assert line.startswith(f"{slug} {iid}: FAILED waiting: {why}")
    assert out[-1] == f"{verb[2:]} 0, unchanged 1, failed 1"
    at_once = after in ("pending", "terminated")  # in the first round: no sleep at all
    assert ec2.time.now == (0 if at_once else power.WAIT_S)


def test_a_failed_lookup_while_waiting_fails_each_vm_left(setup, capsys):
    argv, ec2, _, _, _ = setup
    ec2.down, ec2.down_after = True, 1
    assert with_tag(power.main, [*argv, "--stop", "--all", "--spares", "--wait"]) == 1
    expired = "RuntimeError: ExpiredToken: the security token included in the request"
    assert lines(capsys)[-4:] == [
        f"alice i-0a11ce00: FAILED waiting: the EC2 lookup: {expired}",
        f"bob i-0b0b0b0b: FAILED waiting: the EC2 lookup: {expired}",
        f"zab-spare-1 i-05a4e001: FAILED waiting: the EC2 lookup: {expired}",
        "stop 0, unchanged 0, failed 3",
    ]


@pytest.mark.parametrize(
    "round_s,up", [(4.0, ["p40", "p44", "p41"]), (power.WAIT_S + 60, ["p40", "p44"])]
)
def test_one_deadline_bounds_the_wait_however_many_vms_fail(monkeypatch, round_s, up):
    """#334: 45 VMs, 40 of whose port 22 never answers (from a laptop the security group doesn't
    admit) and two never running. Before, each was waited for in turn, up to 10 + 5 minutes
    apiece: hours. Now the wait ends within one round of the one deadline, a round of SSH tries
    taking `round_s`: 4 s (a try times out at 5; 4 cuts the last sleep short), or longer than
    the deadline. Every VM is read, and every running one tried."""
    ec2 = FakeEc2()
    monkeypatch.setattr(power, "time", ec2.time)
    targets = []
    for n in range(45):  # the odd ones stopped, so started by the run; the even ones running
        name, ip = f"p{n:02d}", f"198.51.100.{n + 1}"
        ec2.add(f"i-{name}", ip, "stopped" if n % 2 else "running", vm(name))
        targets.append(power.Target(name, ip))
    ec2.instances[42]["State"]["Name"] = "pending"  # already on its way: unchanged
    ec2.slow |= {"i-p42", "i-p43"}  # both pending for ever
    rounds: list[list[str]] = []

    def probe(ips):
        rounds.append(list(ips))
        ec2.time.now += round_s  # every try at once, none longer than a round
        return {ip for ip in ips if int(ip.rsplit(".", 1)[1]) > 40}  # p40 and up answer

    out: list[str] = []
    rc = power.power(ec2, targets, W, start=True, wait=True, log=out.append, probe=probe)
    assert rc == 1
    assert ec2.time.now <= power.WAIT_S + round_s  # the bound that ADMIN §3 states
    assert rounds[0] == [t.ip for t in targets[::2] if t.name != "p42"]  # all running at once
    assert len(ec2.lookups()) == len(rounds) + 1  # the selection, then one lookup a round
    waits = out[45:-1]  # one line per VM after its 45 request lines: answered or failed
    assert sorted(line.split()[0] for line in waits) == [t.name for t in targets]
    assert [line.split()[0] for line in waits if "SSH answers" in line] == up
    failed = sum("FAILED waiting" in line for line in waits)
    assert failed == 45 - len(up)
    started = int("p41" in up)  # each VM counted once (22 started, 23 unchanged)
    assert out[-1] == f"start {started}, unchanged 2, failed {failed}"
    late = "after 10 minutes"
    assert (
        f"p00 i-p00: FAILED waiting: running, but SSH at 198.51.100.1 does not answer {late}" in out
    )
    assert f"p42 i-p42: FAILED waiting: pending, not running, {late}" in out


def test_a_lookup_of_many_pages_stops_at_the_deadline(monkeypatch):
    """Codex on #503: `EC2_CONFIG` bounds each request, not a lookup of many pages. The real
    `find_instances` asks for no page once the deadline has passed, and `settle` fails every
    VM still waiting rather than call one gone: ten pages of 50 s end one page past the
    deadline, not after 1,005 s."""
    clock = FakeTime()
    monkeypatch.setattr(power, "time", clock)
    tags = ac.tag_list(vm("alice"))
    alice = {"InstanceId": "i-0a11ce00", "State": {"Name": "running"}, "Tags": tags}
    asked: list[int] = []

    def client(pages: int) -> ac.Ec2:
        def paginate(**kw):  # lazy, as botocore's: a page is asked for when it is needed
            for n in range(pages):
                asked.append(n)
                clock.now += 50
                more = {"NextToken": str(n + 1)} if n < pages - 1 else {}
                yield {"Reservations": [{"Instances": [alice] if n == pages - 1 else []}], **more}

        ec2 = object.__new__(ac.Ec2)
        ec2._ec2 = SimpleNamespace(get_paginator=lambda name: SimpleNamespace(paginate=paginate))
        return ec2

    ec2 = client(10)
    out: list[str] = []
    served = [power.Served("alice", "i-0a11ce00", "203.0.113.1", requested=False)]
    failed = power.settle(ec2, W, served, start=True, log=out.append, probe=lambda ips: set())
    assert failed == served and clock.now == 605 <= power.WAIT_S + 50  # one page past it
    assert asked == [*range(10), 0, 1]  # all ten in the first round; none past the deadline
    timeout = "TimeoutError: the lookup's pages ran past the wait's deadline"
    assert out == [f"alice i-0a11ce00: FAILED waiting: the EC2 lookup: {timeout}"]
    assert ec2.find_instances(W, power.LIVE_STATES) == [alice]  # no deadline: every page
    asked.clear()
    with pytest.raises(TimeoutError):  # a deadline already past: the first page, then no more
        ec2.find_instances(W, power.LIVE_STATES, deadline=0, clock=clock.monotonic)
    assert asked == [0]
    one = client(1).find_instances(W, power.LIVE_STATES, deadline=0, clock=clock.monotonic)
    assert one == [alice]  # a last page past the deadline is still a whole answer


def test_answering_tries_every_address_at_once(monkeypatch):
    """A round of SSH tries takes one try's 5 s, not 5 s an address: each fake try below waits
    for all the others, which would time out if they ran one after another."""
    ips = [f"198.51.100.{n}" for n in range(1, 41)]
    together = threading.Barrier(len(ips), timeout=10)

    def try_once(ip):
        together.wait()
        return ip.endswith("0")

    monkeypatch.setattr(power, "ssh_answers", try_once)
    assert power.answering(ips) == {ip for ip in ips if ip.endswith("0")}
    assert power.answering([]) == set()


def test_ssh_answers_is_one_tcp_try_at_port_22():
    tried = []

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def refused(addr, timeout):
        tried.append((addr, timeout))
        raise ConnectionRefusedError

    assert ac.ssh_answers("192.0.2.1", connect=lambda a, t: Conn()) is True
    assert ac.ssh_answers("192.0.2.1", connect=refused) is False
    assert tried == [(("192.0.2.1", 22), 5.0)]


def test_a_failed_lookup_is_one_line_not_a_traceback(setup, capsys):
    argv, ec2, _, _, _ = setup
    ec2.down = True
    assert with_tag(power.main, [*argv, "--stop", "--all"]) == 1
    assert lines(capsys)[-1] == (
        "FAILED: the EC2 lookup: RuntimeError: ExpiredToken: the security token included in the "
        "request"
    )
    assert ec2.changes() == []


def test_one_vm_at_two_addresses_is_acted_on_once(setup, capsys):
    argv, ec2, _, roster, _ = setup
    nic = {"Association": {"PublicIp": "203.0.113.21"}}
    ec2.instances[0]["NetworkInterfaces"] = [nic]
    roster.write_text(ROSTER + "alice2,alice2@example.org,ws-alice,203.0.113.21,us-west-2\n")
    assert with_tag(power.main, [*argv, "--stop", "--only", "alice", "--only", "alice2"]) == 0
    assert lines(capsys)[1:3] == [
        "alice i-0a11ce00 (running): stop requested",
        "alice2 i-0a11ce00: the same VM as alice, above",
    ]
    assert ec2.changes() == [("stop", ["i-0a11ce00"])]


# ------------------------------------------------------------------------------ the real Ec2


class _Waiter:
    def __init__(self, log, name):
        self.log, self.name = log, name

    def wait(self, **kw):
        self.log.append((self.name, kw))


class _Boto:
    def __init__(self):
        self.log: list[tuple] = []

    def start_instances(self, **kw):
        self.log.append(("start_instances", kw))

    def stop_instances(self, **kw):
        self.log.append(("stop_instances", kw))

    def get_waiter(self, name):
        return _Waiter(self.log, name)


def test_the_real_client_starts_and_stops_by_id():
    ec2 = object.__new__(ac.Ec2)
    ec2._ec2 = _Boto()
    ec2.start(["i-1"])
    ec2.stop(["i-2"])
    ec2.wait_running("i-1")
    assert ec2._ec2.log == [
        ("start_instances", {"InstanceIds": ["i-1"]}),
        ("stop_instances", {"InstanceIds": ["i-2"]}),
        ("instance_running", {"InstanceIds": ["i-1"]}),
    ]


def test_power_pys_client_gives_up_within_a_minute(monkeypatch):
    """#334: a round of `--wait` is one lookup, so power.py's client (`EC2_CONFIG`) gives up
    within about a minute, not botocore's 5 tries of 60 s and 60 s; the other scripts' clients
    keep botocore's defaults. The README and ADMIN §3 state these numbers."""
    import sys
    import types

    made = []
    boto3 = types.ModuleType("boto3")

    def client(name, **kw):
        made.append(copy.deepcopy((name, kw)))
        if "config" in kw:  # as botocore's client does, into the dict its Config keeps
            kw["config"][1]["retries"]["mode"] = "legacy"
        return object()

    boto3.client = client
    boto3.DEFAULT_SESSION = types.SimpleNamespace(get_credentials=lambda: "found")
    config = types.ModuleType("botocore.config")
    config.Config = lambda **kw: ("Config", kw)
    monkeypatch.setitem(sys.modules, "boto3", boto3)
    monkeypatch.setitem(sys.modules, "botocore", types.ModuleType("botocore"))
    monkeypatch.setitem(sys.modules, "botocore.config", config)
    ac.Ec2("us-east-1", config=power.EC2_CONFIG)
    ac.Ec2("us-east-1")
    assert made == [
        ("ec2", {"region_name": "us-east-1", "config": ("Config", power.EC2_CONFIG)}),
        ("ec2", {"region_name": "us-east-1"}),
    ]
    tries, connect, read = 2, 10, 20  # as documented, and the constant never written into
    assert power.EC2_CONFIG == {
        "connect_timeout": connect,
        "read_timeout": read,
        "retries": {"total_max_attempts": tries},
    }
    round_s = tries * (connect + read) + 1 + 5  # a lookup, its one backoff, 128 silent tries
    assert power.WAIT_S + round_s < 11.5 * 60 < 15 * 60  # "about 11 minutes" (ADMIN §2.4)


def test_instance_ips_reads_the_address_of_a_stopped_vm_too():
    nic = {"Association": {"PublicIp": "203.0.113.7"}}
    assert ac.instance_ips({"PublicIpAddress": "203.0.113.7", "NetworkInterfaces": [nic]}) == {
        "203.0.113.7"
    }
    assert ac.instance_ips({"NetworkInterfaces": [nic, {}]}) == {"203.0.113.7"}
    assert ac.instance_ips({}) == set()


def test_error_line_is_one_capped_line():
    assert ac.error_line(RuntimeError("a\nb")) == "RuntimeError: a"
    assert ac.error_line(ValueError("")) == "ValueError: "
    assert len(ac.error_line(RuntimeError("x" * 500))) == len("RuntimeError: ") + 200


ADMIN_TOML = """\
provider = "aws"
admins = [101]
deployers = [101]
destructive_approvals = 1
[global]
scope = "mathagents"
regions = ["us-west-2"]
instance_types = ["m7a.2xlarge"]
[[workshop]]
name = "nt-agents-2026"
github_org = "MathAgents"
refserve_url = "https://files.mathagents.org"
roster = "/var/lib/zab-admin/ws/nt-agents-2026/roster.csv"
out_dir = "/var/lib/zab-admin/ws/nt-agents-2026/out"
[workshop.bot]
zuliprc = "/etc/zab-admin/secrets/nt.zuliprc"
user_id = 900
channels = [40]
[workshop.aws]
region = "us-west-2"
ami = "ami-0123456789abcdef0"
security_group = "sg-0123456789abcdef0"
instance_types = ["m7a.2xlarge"]
key_name = "zab-admin-nt"
admin_keys = ["/etc/zab-admin/break-glass/drew.pub"]
"""


def test_the_admin_bots_lists_run_on_a_fleet_launched_without_spares(tmp_path, monkeypatch, capsys):
    """#333: the lists `zab.admin.actions` builds for !start and !stop name `--spares-file`
    (ADMIN §2.6), which `launch.py` writes only when it launches spares. On such a fleet they
    run, as dry runs and for real, and `!stop spares` can't even be built."""
    import dataclasses
    import re

    from zab.admin import actions
    from zab.admin.config import RELEASE_PATTERNS, parse_admin_config
    from zab.admin.grammar import Command, Selection

    out = tmp_path / "out"
    out.mkdir()  # no spares.json
    roster = tmp_path / "roster.csv"
    roster.write_text("\n".join(ROSTER.splitlines()[:4]) + "\n")  # alice, bob, carol
    (workshop,) = parse_admin_config(ADMIN_TOML).workshops
    workshop = dataclasses.replace(workshop, roster=str(roster), out_dir=str(out))
    rows = (actions.Row("alice", "203.0.113.1"), actions.Row("bob", "203.0.113.2"))
    pattern = re.compile(RELEASE_PATTERNS["final"])
    fleet = actions.Fleet(workshop, (*rows, actions.Row("carol")), (), pattern)
    ec2 = FakeEc2()
    scoped = {"zab-scope": "mathagents"}  # #422: the bot's lists ask for the fleet-wide scope
    ec2.add("i-0a11ce00", "203.0.113.1", "running", vm("alice", **scoped))
    ec2.add("i-0b0b0b0b", "203.0.113.2", "stopped", vm("bob", **scoped))
    monkeypatch.setattr(power, "Ec2", lambda region, **kw: ec2)
    monkeypatch.setattr(power, "ssh_answers", ec2.ssh_ready)
    for verb, selection in (("stop", Selection(all=True)), ("start", Selection(slugs=("bob",)))):
        step = actions.build(Command(verb, selection=selection), fleet).steps[0]
        assert step.argv[5].endswith("/workshop/aws/power.py")  # python -E -s -B -u <script>
        ec2.dry = True
        assert with_tag(power.main, list(step.dry_run[6:])) == 0, capsys.readouterr().err
        ec2.dry = False
        assert with_tag(power.main, list(step.argv[6:])) == 0, capsys.readouterr().err
    assert ec2.changes() == [("stop", ["i-0a11ce00"]), ("start", ["i-0b0b0b0b"])]
    with pytest.raises(actions.ActionError, match="selects nothing"):
        actions.build(Command("stop", selection=Selection(spares=True)), fleet)
