"""A26's reading of the bots' words (#998), offline: the growth's line the scenario waits for
is the one `autogrow.alert` writes, and the size it expects is `grow_disk.py --auto-cap`'s
step. The review of #1045's notes: the topic, the 6 hours as the script names them, the marks
the no-restart check compares, the skip before any VM starts, and the console's sizes. #1272:
the growth's price, bounded from both sides against the real `costs`, and the projection the
console's VM page shows."""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

from e2e.admin import test_scenarios_4_grow_disk_auto as auto
from e2e.admin import test_scenarios_8_console as console
from e2e.admin.harness.rig import E2E
from e2e.harness.vm import Result
from zab.admin import autogrow, collector, pages
from zab.admin.costs import GP3_GB_MONTH, History

WORKSHOP = Path(__file__).resolve().parents[3] / "workshop"
if str(WORKSHOP / "aws") not in sys.path:
    sys.path.insert(0, str(WORKSHOP / "aws"))

import grow_disk  # noqa: E402


def grown(**fields):
    r = {"outcome": "grown", "instance": "i-0abc", "from": 80, "to": 120, "fs": "grown",
         "used": 58, "again": None, "reason": ""} | fields  # fmt: skip
    return autogrow.alert(auto.B, 90.0, 1794700000.0, r, autogrow.Vm())


def test_the_growths_line_is_the_bots():
    found = auto.GREW.match(grown())
    assert found, grown()
    assert found.groups() == ("80", "120", "90", "58", f"{40 * GP3_GB_MONTH:,.2f}")
    assert auto.GREW.match(grown(**{"from": 100, "to": 150, "used": 61}))
    # Not the online growth: still above the threshold, the VM stopped meanwhile, or the file
    # system alone. Each is a failure of A26, which names the line.
    assert auto.GREW.match(grown(used=88)) is None
    assert auto.GREW.match(grown(fs="next boot")) is None
    assert auto.GREW.match(grown(**{"from": 120})) is None


@pytest.mark.parametrize(("size", "step"), [(80, 120), (100, 150), (81, 122), (300, 400)])
def test_the_expected_size_is_the_scripts_step(size, step):
    """Half again, rounded up to whole GB, at most `CAP_GB`, as `grow_disk.py --auto-cap`."""
    assert auto.grown_size(size) == step


def test_the_topic_and_the_six_hours_are_the_specs():
    """N6: ADMIN §3.4's topic, a literal in A26, is the bots'; so are EBS's 6 hours."""
    assert auto.TOPIC == autogrow.TOPIC == "disk"
    assert auto.EBS_EVERY.total_seconds() == autogrow.EVERY == grow_disk.MODIFY_EVERY_S
    assert auto.SNAPSHOT == str(collector.Paths().console / "snapshot.json")
    assert auto.STATE == str(collector.Paths().own / "state.json")


class Ec2:
    """`grow_disk.py`'s EC2 for zab-test-b, its volume grown to 120 GB at `started`."""

    def __init__(self, started: dt.datetime) -> None:
        self.started = started

    def find_instances(self, tags, states):
        tagged = [{"Key": k, "Value": v} for k, v in tags.items()]
        root = {"DeviceName": "/dev/sda1", "Ebs": {"VolumeId": "vol-0def"}}
        return [{"InstanceId": "i-0abc", "State": {"Name": "running"},
                 "PublicIpAddress": "198.51.100.2", "RootDeviceName": "/dev/sda1",
                 "BlockDeviceMappings": [root], "Tags": tagged}]  # fmt: skip

    def volumes(self, ids):
        return [{"VolumeId": "vol-0def", "Size": 120, "VolumeType": "gp3",
                 "Attachments": [{"InstanceId": "i-0abc"}],
                 "Tags": [{"Key": "workshop", "Value": "zab-admin-e2e"}]}]  # fmt: skip

    def volume_modifications(self, vid):
        return [{"StartTime": self.started, "ModificationState": "optimizing"}]


@pytest.mark.parametrize("minute", [0, 59])
def test_the_refusal_names_the_modifications_start_plus_six_hours(minute):
    """N1: `!grow-disk` within the 6 hours names when EBS allows the next, as A26 expects it
    from EC2's start time: to the minute, whatever the seconds, and on the next day here."""
    started = dt.datetime(2026, 11, 14, 21, minute, 47, tzinfo=dt.UTC)
    out: list[str] = []
    rows = [{"slug": auto.B, "ip": "198.51.100.2"}]
    code = grow_disk.run(rows, Ec2(started), slug=auto.B, size=122, dry_run=True, log=out.append,
                         scope={"workshop": "zab-admin-e2e"},
                         now=lambda: started + dt.timedelta(minutes=5))  # fmt: skip
    assert code == 1 and auto.again_from(started) in out[0], out
    assert auto.again_from(started).endswith(f"2026-11-15 03:{minute:02d} UTC")
    other = started + dt.timedelta(minutes=1)
    assert auto.again_from(other) not in out[0]


class Vm:
    """The server, as A26's `on_vm` reaches zab-test-b: `MARKS`'s output."""

    def __init__(self, stdout: str, code: int = 0) -> None:
        self.stdout, self.code = stdout, code

    def as_admin(self, *argv, timeout=300, input=None):
        assert auto.MARKS in argv
        return Result(self.code, self.stdout, "")


WHOLE = "0b3c\n5021.47\nMainPID=4242\nNRestarts=0\nActiveState=active\n"


@pytest.mark.parametrize(
    ("stdout", "known"),
    [
        (WHOLE, True),
        (WHOLE.replace("MainPID=4242", "MainPID=0"), False),  # a unit with no process
        (WHOLE.replace("NRestarts=0\n", ""), False),  # a property left out
        (WHOLE.replace("MainPID=4242\n", ""), False),
        (WHOLE.replace("active", "activating"), False),
        (WHOLE.replace("5021.47", ""), False),
        ("", False),  # no answer: {}
    ],
)
def test_the_no_restart_check_compares_known_marks(stdout, known):
    """N7: the marks before the growth have everything compared after it, so that two missing
    values never compare equal."""
    found = auto.marks(Vm(stdout), "198.51.100.2")
    assert auto.bridge_known(found) is known, found
    assert auto.bridge_known(auto.marks(Vm(WHOLE, code=255), "198.51.100.2")) is False


class Aws:
    """EC2 as the rig reads it: zab-test-b's volume's modifications."""

    def __init__(self, started: dt.datetime | None) -> None:
        self.aws, self.started = self, started

    def ec2(self, op, **kw):
        assert op == "describe_volumes_modifications", op
        assert kw == {"Filters": [{"Name": "volume-id", "Values": ["vol-0def"]}]}, kw
        found = [{"StartTime": self.started, "ModificationState": "completed", "TargetSize": 120}]
        return {"VolumesModifications": found if self.started else []}


class Started(Exception):
    """`room_for` reached: the part would start or stop VMs."""


@pytest.mark.parametrize("hours", [1, 7, None])
async def test_a26_skips_before_it_starts_or_stops_any_vm(monkeypatch, hours):
    """N4: within EBS's 6 hours of the volume's last change, the part skips, naming the time,
    before `room_for` may start zab-test-b; past them, or never changed, it goes on to it."""
    now = dt.datetime.now(dt.UTC)
    aws = Aws(None if hours is None else now - dt.timedelta(hours=hours))
    monkeypatch.setattr(auto, "talk", lambda *args: "talk")
    monkeypatch.setattr(auto, "volume_of", lambda rig, slug: {"VolumeId": "vol-0def", "Size": 80})

    async def room_for(t, rig, **kw):
        raise Started(kw)

    monkeypatch.setattr(auto, "room_for", room_for)
    run = auto.test_a26_a_filling_disk_grows_by_itself_online.__wrapped__  # not `requires`'
    expected = pytest.skip.Exception if hours == 1 else Started
    with pytest.raises(expected) as stopped:
        await run(None, None, None, None, None, aws, "n")
    if hours == 1:
        allowed = aws.started + auto.EBS_EVERY
        assert f"next growth from {allowed:%H:%M} UTC" in str(stopped.value)
        assert "--scenarios go,A26" in str(stopped.value)


class Files:
    """The server's files, as A26 reads them as root: the collector's state and snapshot."""

    def __init__(self, state: str = "", snapshot: str = "") -> None:
        self.files = {auto.STATE: state, auto.SNAPSHOT: snapshot}

    def read(self, path: str) -> str:
        return self.files[path]


T0 = 1.8e9  # the VM's creation and launch


def seen(*sizes: tuple[float, int]) -> History:
    """zab-test-b's cost history after the collector's passes at these times, each reading the
    volume at that size."""
    history, vm = History(), {"type": "t3.medium", "state": "running", "launched": T0,
                              "created": T0}  # fmt: skip
    for at, gb in sizes:
        history.observe("i-0abc", E2E.name, auto.B, vm | {"volume_gb": gb}, at)
    return history


def test_the_growth_is_timed_by_the_pass_that_took_it():
    """N8, Codex rounds 1 and 2: the history's change from the launched size to the grown one,
    at the time of the pass that read it. A first size is backdated to the VM's creation, so a
    history whose first read is already the grown size times nothing (Codex's reproduction)."""
    history = seen((T0 + 60, 80), (T0 + 900, 120))
    files = Files(json.dumps({"history": history.to_json(), "status": {}}))
    entry = auto.history_of(files, "i-0abc")
    assert auto.grew_at(entry, 80, 120) == T0 + 900 and history.seen["i-0abc"].volume_gb == 120
    assert auto.grew_at(entry, 100, 120) is None and auto.grew_at(entry, 80, 150) is None
    late = seen((T0 + 3000, 120)).to_json()["i-0abc"]
    assert late["volumes"] == [[T0, 120]] and auto.grew_at(late, 80, 120) is None
    assert auto.history_of(files, "i-9") == {} and auto.history_of(Files(), "i-0abc") == {}


def test_the_published_estimate_is_the_grown_sizes():
    """N8, Codex round 2: the snapshot's VM and its history from one pass (the history's `last`
    is the snapshot's `at`); the estimate as the collector publishes it (`_workshop`), at the
    grown size, above the launched size's. Reads that met two passes are none."""
    at = T0 + 4 * 86400
    history = seen((T0 + 60, 80), (T0 + 900, 120), (at, 120))
    published = history.seen["i-0abc"].cost(at, True, "us-east-1").to_json()
    vm = {"slug": auto.B, "instance": "i-0abc", "cost": published}
    snapshot = {"at": at, "workshops": {E2E.name: {"region": "us-east-1", "vms": [vm]}}}
    state = json.dumps({"history": history.to_json(), "status": {}})
    found, entry = auto.one_pass(Files(state, json.dumps(snapshot)), "i-0abc")
    assert (found["at"], found["region"], found["cost"]) == (at, "us-east-1", published)
    assert auto.estimate(entry, at, "us-east-1") == published
    assert auto.estimate(entry, at, "us-east-1", 80)["projected"] < published["projected"]
    assert auto.one_pass(Files(state, json.dumps(snapshot | {"at": at - 60})), "i-0abc") is None
    # Codex round 3: a region outside `costs.REGIONS` publishes no dollars, and A26 compares
    # the rest (its hours) alone
    unpriced = history.seen["i-0abc"].cost(at, True, "eu-west-1").to_json()
    assert unpriced["projected"] is None and auto.estimate(entry, at, "eu-west-1") == unpriced


def gap(entry: dict, at: float, size: int, grown: int) -> float:
    """How far the real estimate's difference from the launched size's is from A26's own sum."""
    grew = auto.grew_at(entry, size, grown)
    assert grew is not None
    published = auto.estimate(entry, at, "us-east-1")["projected"]
    smaller = auto.estimate(entry, at, "us-east-1", size)["projected"]
    return published - smaller - auto.growth_price(at, grew, size, grown)


def test_the_growths_price_is_bounded_from_both_sides():
    """#1272 (Codex on #1264): what the growth adds to the month's projection, by A26's own
    sum, is the volume's price for each hour from the growth, or from the month's start for a
    growth before it, to the month's end; the real
    `costs` stays within two roundings to the cent of it (`PRICE_SLACK`), for growths at many
    times of a month. An estimate two cents above it fails, as one two cents below does, and so
    does one that priced the growth from the VM's creation."""
    worst = 0.0
    for day in range(0, 27, 3):
        for hour in (0.25, 5, 17.5):
            grew = T0 + day * 86400 + hour * 3600
            for later in (600, 7200, 86400):
                at = grew + later
                entry = seen((T0 + 60, 80), (grew, 120), (at, 120)).to_json()["i-0abc"]
                worst = max(worst, abs(gap(entry, at, 80, 120)))
    assert worst <= auto.PRICE_SLACK, worst
    at, grew = T0 + 4 * 86400, T0 + 2 * 86400
    entry = seen((T0 + 60, 80), (grew, 120), (at, 120)).to_json()["i-0abc"]
    published = auto.estimate(entry, at, "us-east-1")["projected"]
    smaller = auto.estimate(entry, at, "us-east-1", 80)["projected"]
    expected = auto.growth_price(at, grew, 80, 120)
    assert auto.priced_right(published, smaller, expected)
    assert not auto.priced_right(published + 0.02, smaller, expected)  # an overcharge
    assert not auto.priced_right(published - 0.02, smaller, expected)
    # the growth priced from the VM's creation, two days early: an overcharge of about $0.21
    early = auto.estimate({**entry, "volumes": [[T0, 120]]}, at, "us-east-1")["projected"]
    assert early - published > 0.2 and not auto.priced_right(early, smaller, expected)


def test_a_growth_before_the_month_is_priced_from_its_start():
    """#1272: the month's projection holds only the month's hours, so a growth in the month
    before counts from the month's start, as the real `costs` counts it."""
    start = dt.datetime(2027, 2, 1, tzinfo=dt.UTC).timestamp()
    grew, at = start - 3600, start + 2 * 86400
    entry = seen((T0 + 60, 80), (grew, 120), (at, 120)).to_json()["i-0abc"]
    assert auto.growth_price(at, grew, 80, 120) == auto.growth_price(at, start, 80, 120)
    assert abs(gap(entry, at, 80, 120)) <= auto.PRICE_SLACK
    month = 28 * 24 * 40 * GP3_GB_MONTH / 730  # February 2027's 28 days, of 40 GB
    assert auto.growth_price(at, grew, 80, 120) == pytest.approx(month)


GOLDEN = Path(__file__).resolve().parents[2] / "admin" / "golden" / "collector-snapshot.json"
NOW = 1_800_000_000.0 + 120


def snapshot_of(size_kib: int) -> dict:
    """The golden snapshot as zab-admin-e2e's, its first VM zab-test-b, read at 87% of a root
    of `size_kib` (df's 1024-blocks)."""
    found = json.loads(GOLDEN.read_text())
    section = found["workshops"][E2E.name] = found["workshops"].pop("harvard-2026")
    vm = section["vms"][0]
    vm["slug"], vm["status"]["disk_percent"] = auto.B, 87
    used = int(size_kib * 0.87)
    vm["status"]["disk"] = {"size_bytes": size_kib * 1024, "used_bytes": used * 1024,
                            "available_bytes": (size_kib - used) * 1024}  # fmt: skip
    return found


async def test_the_console_serves_the_grown_size_in_zab_test_bs_row(monkeypatch):
    """N8, Codex round 1: the label A26 checks is the one the served page has in zab-test-b's
    own row, as the snapshot it was rendered from gives it; a page that shows another size
    there fails. #1272 (Codex on #1264): so is the projection zab-test-b's own page shows, the
    snapshot's `cost.projected` as `pages` formats it; a page that shows another fails."""
    snap, served = snapshot_of(123_729_920), {}  # df's 1024-blocks of a grown 120 GiB root

    def ask(server, method, path, *, cookie=""):
        section = served.get("snap", snap)["workshops"][E2E.name]
        if path == f"/w/{E2E.name}/":
            return 200, {}, pages.workshop(E2E.name, section, [], NOW, user="Drew")
        section = served.get("vm", served.get("snap", snap))["workshops"][E2E.name]
        return 200, {}, pages.vm(E2E.name, section, auto.B, NOW, user="Drew")

    async def link_by_dm(user, bot, after):
        return "f" * 64

    class Talk:
        async def say(self, text):
            assert text == "!console"
            return 7

        async def reply(self, sent, pattern):
            return {}

    class Server:
        def read(self, path):
            assert path == console.SNAPSHOT, path
            return json.dumps(snap)

    monkeypatch.setattr(console, "ask", ask)
    monkeypatch.setattr(console, "link_by_dm", link_by_dm)
    monkeypatch.setattr(console, "sign_in", lambda server, token: "c=1")
    assert snap["workshops"][E2E.name]["vms"][0]["cost"]["projected"] == 9.54  # the golden's
    shows = await auto.console_shows(Talk(), None, Server(), 21)
    assert shows == ("103 of 118 GB (87%)", "$10")
    other = snapshot_of(123_729_920)  # the VM's page shows another projection than the snapshot
    other["workshops"][E2E.name]["vms"][0]["cost"]["projected"] = 14.51
    served["vm"] = other
    with pytest.raises(AssertionError, match=r"projection on its console page: '\$15', not"):
        await auto.console_shows(Talk(), None, Server(), 21)
    del other["workshops"][E2E.name]["vms"][0]["cost"]["projected"]  # its page then shows `?`
    with pytest.raises(AssertionError, match=r"projection on its console page: '\?', not"):
        await auto.console_shows(Talk(), None, Server(), 21)
    del served["vm"]
    served["snap"] = snapshot_of(83_000_000)  # the page shows the size before the growth
    with pytest.raises(AssertionError, match="Disk column on the console"):
        await auto.console_shows(Talk(), None, Server(), 21)


def test_the_shown_projection_is_the_vm_pages_cost_row():
    """#1272: the projection A26 reads is the one in the VM page's Cost row (`pages.vm`), `?`
    for none; a page without that row has none."""
    section = snapshot_of(123_729_920)["workshops"][E2E.name]
    assert auto.shown_projection(pages.vm(E2E.name, section, auto.B, NOW, user="D")) == "$10"
    section["vms"][0]["cost"] = {"month": 1234.5, "projected": 2049.6}
    assert auto.shown_projection(pages.vm(E2E.name, section, auto.B, NOW, user="D")) == "$2,050"
    section["vms"][0]["cost"] = {}
    assert auto.shown_projection(pages.vm(E2E.name, section, auto.B, NOW, user="D")) == "?"
    assert auto.shown_projection("<table><tr><td>Disk</td><td>1 GB</td></tr></table>") is None
