"""The setup's decision and `run.py --fresh-server` (#1468), offline.

A bootstrap, and the deletion of the rig's key pairs before it, only on a server this run
launched (it found none, or `--fresh-server` replaced it), with no read of it. On a server the
run found, `current` read as deploy.sh reads it, with a stand-in for the read
(`FakeServer.current`): a release, an upgrade; none, or a read that failed, a stop, before
anything is deleted or deployed. Then the read itself, the real script run here on a `current`
laid out as a server's, and the replacement of the rig's server against a fake EC2, with the
gate's one exception for it."""

from __future__ import annotations

import datetime as dt
import os
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from e2e.admin.fakes import FakeEc2, FakeError, FakeIam, FakeZulip
from e2e.admin.harness import rig as rigs
from e2e.admin.harness.aws_rig import LIVE, tag_filters, tag_list
from e2e.admin.harness.gate import NotTestInfrastructure
from e2e.admin.harness.server import CURRENT, READ_CURRENT, NotRead, Server
from e2e.admin.test_harness_aws import KEY, make
from e2e.admin.test_harness_setup import (
    SHA,
    FakeAws,
    FakeServer,
    FakeSetup,
    inputs,
    make_setup,
    reports,
    run_main,
)
from e2e.admin.test_harness_setup import env as env
from e2e.harness import report
from e2e.harness.vm import Result

IP = "198.51.100.10"  # the server FakeEc2 launches
OLD_IP = "198.51.100.9"  # one it has already, once started
OLD = "i-0000000000000old"
LAUNCHED = dt.datetime(2026, 12, 1, 9, 30, tzinfo=dt.UTC)
REPLACED = f"{OLD} (stopped, launched 2026-12-01 09:30Z)"
STOP = "so the setup stops here: no key pair deleted, nothing deployed"
FRESH = "--fresh-server replaces the server"


class Ec2(FakeEc2):
    """FakeEc2 that writes its changes into the setup's own log of events, in order, and
    refuses a launch of a server while another one is not yet terminated."""

    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self.events = events
        self.key_pairs = [
            {"KeyPairId": f"key-{ws.name}", "KeyName": ws.key_name, "Tags": tag_list(ws.tags)}
            for ws in rigs.WORKSHOPS
        ]

    def run_instances(self, **p):
        alive = [i["InstanceId"] for i in self.instances if "zab-admin" in str(i["Tags"])
                 and i["State"]["Name"] != "terminated"]  # fmt: skip
        assert alive == [], f"a server launched beside {alive}"
        found = super().run_instances(**p)
        self.events.append(f"launch {found['Instances'][0]['InstanceId']}")
        return found

    def terminate_instances(self, **p):
        super().terminate_instances(**p)
        self.events.append(f"terminate {' '.join(p['InstanceIds'])}")

    def delete_key_pair(self, **p):
        super().delete_key_pair(**p)
        self.events.append(f"delete {p['KeyPairId']}")


def rig_with(tmp_path, server: FakeServer, *, old: str | None = "stopped", dry=False):
    """The rig, its server `old` (its state; None: no server), the #263 test VM beside it, and
    `server` standing for the server the setup reaches."""
    rig = inputs(tmp_path)
    rig.dir.mkdir(parents=True)
    ec2 = Ec2(server.events)
    if old:
        ec2.add_instance(OLD, rigs.SERVER_TAGS, state=old)
        ec2.instances[-1]["LaunchTime"] = LAUNCHED
        ec2.protected.add(OLD)
        rig.host_key.write_text("ssh-ed25519 AAAA old-server\n")  # its pin
    ec2.add_instance("i-0000000000000263", {"workshop": "zab-test", "zab-role": "test"})
    zulip = FakeZulip(11, users=[{"user_id": 11, "email": "t@zulip.example"}])
    setup, _, lines, _ = make_setup(tmp_path, rig, dry=dry, ec2=ec2, iam=FakeIam(), zulip=zulip,
                                    server=server, events=server.events)  # fmt: skip
    return setup, ec2, lines, rig


def states(ec2: FakeEc2) -> dict[str, str]:
    return {i["InstanceId"]: i["State"]["Name"] for i in ec2.instances}


# ----------------------------------------------------------------- the decisions


def test_a_found_server_that_is_not_read_stops_the_setup(tmp_path):
    """#1468 item 1: a read that failed returned None, as a server with no release does, and
    the setup deleted the rig's key pairs before deploy.sh refused the bootstrap. Now it stops
    before anything is deleted, and says the read failed."""
    server = FakeServer([])
    server.unread = f"{OLD_IP}: {CURRENT} not read: exit 255: ssh: connect to host: timed out"
    setup, ec2, _, _ = rig_with(tmp_path, server)
    with pytest.raises(NotRead) as caught:
        setup.run(SHA)
    assert str(caught.value) == f"{server.unread}. What {OLD} runs is unknown, {STOP}. {FRESH}"
    assert server.events == [f"ssh {OLD_IP}", "read"]  # no sweep, tag, deletion or deploy
    assert "delete_key_pair" not in ec2.writes() and len(ec2.key_pairs) == 2


def test_a_found_server_that_runs_no_release_stops_the_setup(tmp_path):
    """#1468 item 2: a server the run found, whose `current` names none (launched by an aborted
    run and never bootstrapped, or its first deploy cut, maybe after its build: #1464's third
    path), is never bootstrapped over. The setup stops before anything is deleted, and says so."""
    server = FakeServer([])
    setup, ec2, _, _ = rig_with(tmp_path, server)
    with pytest.raises(RuntimeError) as caught:
        setup.run(SHA)
    assert str(caught.value) == (
        f"{OLD} runs no release ({CURRENT} names none), and a bootstrap goes only on a server "
        f"this run launched, {STOP}. {FRESH}"
    )
    assert server.events == [f"ssh {OLD_IP}", "read"]
    assert "delete_key_pair" not in ec2.writes() and len(ec2.key_pairs) == 2


def test_a_found_server_that_runs_a_release_is_upgraded(tmp_path):
    server = FakeServer([], running="v0.2.4rc1")
    setup, ec2, lines, _ = rig_with(tmp_path, server)
    setup.run(SHA)
    assert (
        "deploy v0.2.4rc2" in server.events and "# the server runs v0.2.4rc1: an upgrade" in lines
    )
    assert server.events.index("read") < server.events.index("sweep")
    assert "delete_key_pair" not in ec2.writes()


def test_a_server_this_run_launched_is_bootstrapped_unread(tmp_path):
    """The run found no server and launched one: a bootstrap, the rig's key pairs deleted
    first, and no read of the server enters the decision (a read that would fail is never
    made)."""
    server = FakeServer([])
    server.unread = "never read"
    setup, _, lines, _ = rig_with(tmp_path, server, old=None)
    setup.run(SHA)
    assert "read" not in server.events
    deleted = [e for e in server.events if e.startswith("delete ")]
    assert deleted == ["delete key-zab-admin-e2e", "delete key-zab-admin-e2e2"]
    assert server.events.index(deleted[-1]) < server.events.index("deploy --bootstrap v0.2.4rc1")
    assert "# the server was launched by this run: a bootstrap" in lines


#: The EC2 writes that act on a server, a fleet's instance or a key pair
ON_INSTANCES = {"modify_instance_attribute", "terminate_instances", "run_instances",
                "start_instances", "stop_instances", "delete_key_pair"}  # fmt: skip


@pytest.mark.parametrize("fresh", [False, True], ids=["a run", "a --fresh-server run"])
def test_two_servers_stop_the_setup_before_either_is_touched(tmp_path, fresh):
    """Review of #1479, N2: two instances with the server's tags. `server()`'s `LookupError`
    is what keeps `--fresh-server` from terminating one and launching a third beside the other
    (and a run from starting either); it comes before any write on an instance or a key
    pair, and before any connection."""
    server = FakeServer([])
    setup, ec2, _, _ = rig_with(tmp_path, server)
    ec2.add_instance("i-0000000000second", rigs.SERVER_TAGS)
    with pytest.raises(LookupError, match=f"more than one test admin server: {OLD}, i-0000"):
        setup.run(SHA, fresh_server=fresh)
    assert not ON_INSTANCES & set(ec2.writes()) and server.events == []
    assert states(ec2) == {OLD: "stopped", "i-0000000000000263": "running",
                           "i-0000000000second": "running"}  # fmt: skip


def test_a_dry_run_on_a_found_server_plans_no_key_pair_deletion(tmp_path):
    """Review of #1479, N4: on a server the run found, the dry run's plan is an upgrade, or a
    stop: no `delete_key_pair`, no `--bootstrap`, no replacement."""
    server = FakeServer([], running="v0.2.4rc1")
    setup, ec2, lines, _ = rig_with(tmp_path, server, dry=True)
    setup.run(SHA)
    plan = "\n".join(lines)
    assert "would local deploy.sh (an upgrade, or a stop if it runs no release)" in plan
    for never in ("delete_key_pair", "--bootstrap", "terminate_instances", "run_instances"):
        assert never not in plan, never
    assert ec2.writes() == [] and server.events == []


# ------------------------------------------------------------------- the read itself


def lay_out(root: Path, case: str) -> None:
    """`root/current` as deploy.sh leaves it in `case`: a link to `/opt/zab-admin/releases/<V>`
    (the absolute path deploy.sh writes), or else."""
    root.mkdir(parents=True)
    targets = {"a release": f"{CURRENT.rsplit('/', 1)[0]}/releases/v0.2.4rc2",
               "elsewhere": "/srv/zab-admin/releases/v0.2.4rc2",
               "releases itself": f"{CURRENT.rsplit('/', 1)[0]}/releases/",
               "deeper": f"{CURRENT.rsplit('/', 1)[0]}/releases/v0.2.4rc2/src",
               "relative": "v0.2.4rc2",
               "no version": f"{CURRENT.rsplit('/', 1)[0]}/releases/v01.2.3",
               "a carriage return": f"{CURRENT.rsplit('/', 1)[0]}/releases/v0.2.4rc2\r",
               }  # fmt: skip
    if case in targets:
        (root / "current").symlink_to(targets[case])
    elif case == "a file":
        (root / "current").write_text("v0.2.4rc2\n")


def server_here(root: Path, said: Result | None = None, path: Path | None = None) -> Server:
    """`Server` with a runner that checks the command it was given, then runs its script here,
    by this Python, on `root/current` (or `path`), without ssh (or answers `said`)."""

    def runner(argv, timeout, input=None):
        assert shlex.split(argv[-1]) == ["python3", "-I", "-c", READ_CURRENT, CURRENT]
        if said is not None:
            return said
        here = [sys.executable, "-I", "-c", READ_CURRENT, str(path or root / "current")]
        done = subprocess.run(here, capture_output=True, text=True, timeout=30, check=False)  # noqa: S603
        return Result(done.returncode, done.stdout, done.stderr)

    rig = SimpleNamespace(ssh_key=Path("/k/key.pem"), known_hosts=Path("/k/kh"))
    server = Server(IP, rig, runner=runner, log=lambda line: None)
    server.vm.sleep = lambda seconds: None  # a connect failure's tries, at once
    return server


@pytest.mark.parametrize(
    ("case", "found"),
    [("none", None), ("a release", "v0.2.4rc2"), ("a file", None)],
    ids=["no current", "a link to a release", "a file, as deploy.sh reads it"],
)  # fmt: skip
def test_the_read_is_deploy_shs(tmp_path, case, found):
    lay_out(tmp_path / "opt", case)
    assert server_here(tmp_path / "opt").current() == found


@pytest.mark.parametrize(
    "case",
    ["elsewhere", "releases itself", "deeper", "relative", "no version", "a carriage return"],
)
def test_a_current_that_names_no_release_is_never_read_as_one(tmp_path, case):
    """deploy.sh refuses a `current` outside `/opt/zab-admin/releases/` (`current is …`), and
    a name its `VERSION_RE` refuses (Codex round 1 on #1479), a trailing carriage return
    included, which a text read would drop (Codex 7607309780); the setup stops before it,
    before it sweeps or installs anything."""
    lay_out(tmp_path / "opt", case)
    with pytest.raises(NotRead, match=f"{CURRENT} names '.*', not a release"):
        server_here(tmp_path / "opt").current()


@pytest.mark.parametrize(
    "said",
    [f"{CURRENT}\n", "7\n", '"unterminated\n', "[" * 200_000 + "\n"],  # the last: #1430
    ids=["a bare path", "a number", "unterminated", "nested too deep"],
)
def test_an_answer_not_a_json_string_is_never_read_as_a_release(tmp_path, said):
    """The read prints the target JSON-encoded: a bare path, another JSON value, or a broken
    one is refused."""
    with pytest.raises(NotRead, match=f"{CURRENT} read as "):
        server_here(tmp_path, Result(0, said, "")).current()


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches any directory")
def test_a_current_that_cannot_be_looked_up_is_never_read_as_none(tmp_path):
    """`[ -L ]` is false for a link whose directory the reader can't search, or under a file;
    deploy.sh's read then says `none`. This read says the lookup failed (Codex round 1 on
    #1479), so the setup says the read failed, not that the server runs no release."""
    lay_out(tmp_path / "opt", "a release")
    (tmp_path / "file").write_text("")
    with pytest.raises(NotRead, match="not read: exit 1: NotADirectoryError"):
        server_here(tmp_path, path=tmp_path / "file" / "current").current()
    (tmp_path / "opt").chmod(0)
    try:
        with pytest.raises(NotRead, match="not read: exit 1: PermissionError"):
            server_here(tmp_path / "opt").current()
    finally:
        (tmp_path / "opt").chmod(0o700)


#: What a read that failed says (exit, stdout, stderr) → the refusal's end
UNREAD = {
    "ssh never connected": (Result(255, "", f"ssh: connect to host {IP} port 22: Connection "
                                            "timed out\n"), "exit 255: ssh: connect to host"),
    "a lookup refused": (Result(1, "", "PermissionError: [Errno 13] Permission denied\n"),
                         "exit 1: PermissionError"),
    "nothing at all": (Result(0, "", ""), "exit 0: nothing"),
    "a line, then cut": (Result(255, "none\n", "Connection closed\n"), "exit 255: Connection"),
    "two lines": (Result(0, "none\nnone\n", ""), "exit 0: none"),
}  # fmt: skip


@pytest.mark.parametrize("case", list(UNREAD))
def test_a_failed_read_is_never_taken_for_none(tmp_path, case):
    said, says = UNREAD[case]
    with pytest.raises(NotRead) as caught:
        server_here(tmp_path, said).current()
    with pytest.raises(NotRead):  # the scenarios' read too (#1430)
        server_here(tmp_path, said).running()
    assert says in str(caught.value) and str(caught.value).startswith(f"{IP}: {CURRENT} not read")


# ------------------------------------------------------------------ --fresh-server


def test_fresh_server_replaces_the_rigs_server_then_bootstraps_a_new_one(tmp_path):
    """#1468 item 3: the rig's server, found by its tags, unprotected and terminated, and read
    until EC2 shows it terminated before the new one is launched (never two servers: the
    rig's three instances, ADMIN §7); the #263 test VM untouched; the old pin dropped and the
    new server's taken from its console; then a bootstrap. These are the EC2 calls, in order."""
    server = FakeServer([])
    setup, ec2, lines, rig = rig_with(tmp_path, server)
    rigged = setup.run(SHA, fresh_server=True)
    first = next(n for n, (op, p) in enumerate(ec2.calls)
                 if op == "describe_instances" and "Filters" in p)  # fmt: skip
    launch = next(n for n, (op, _) in enumerate(ec2.calls) if op == "run_instances")
    lookup = [*tag_filters(rigs.SERVER_TAGS), {"Name": "instance-state-name", "Values": list(LIVE)}]
    protection = {"InstanceId": OLD, "Attribute": "disableApiTermination"}
    assert ec2.calls[first : launch - 1] == [
        ("describe_instances", {"Filters": lookup}),
        ("describe_addresses", {"Filters": [{"Name": "instance-id", "Values": [OLD]}]}),
        ("describe_instance_attribute", protection),
        ("modify_instance_attribute", {"InstanceId": OLD,
                                       "DisableApiTermination": {"Value": False}}),
        ("describe_instance_attribute", protection),
        ("terminate_instances", {"InstanceIds": [OLD]}),
        ("describe_instances", {"InstanceIds": [OLD]}),
    ]  # fmt: skip
    assert ec2.calls[launch - 1][0] == "describe_images"  # the Ubuntu image it launches from
    new = rigged.server
    assert server.events[:3] == [f"terminate {OLD}", f"launch {new}", f"ssh {IP}"]
    assert "deploy --bootstrap v0.2.4rc1" in server.events and "read" not in server.events
    assert states(ec2) == {OLD: "terminated", "i-0000000000000263": "running", new: "running"}
    assert rigged.replaced == REPLACED and new != OLD
    said = f"# --fresh-server: the rig's server {REPLACED} terminated; a new one is launched"
    assert said in lines
    assert setup.timeline.lines[0].endswith(f": --fresh-server: {REPLACED} terminated")
    assert rig.host_key.read_text().strip() == KEY  # the new server's, from its console
    assert rig.known_hosts.read_text() == f"{IP} {KEY}\n"


def test_fresh_server_without_a_server_launches_one(tmp_path):
    server = FakeServer([])
    setup, ec2, lines, _ = rig_with(tmp_path, server, old=None)
    rigged = setup.run(SHA, fresh_server=True)
    assert "terminate_instances" not in ec2.writes() and rigged.replaced == ""
    assert "# --fresh-server: the rig has no server to replace; a new one is launched" in lines
    assert "deploy --bootstrap v0.2.4rc1" in server.events


def test_fresh_servers_dry_run_plans_the_replacement_and_makes_none(tmp_path):
    server = FakeServer([])
    setup, ec2, lines, _ = rig_with(tmp_path, server, dry=True)
    setup.run(SHA, fresh_server=True)
    assert ec2.writes() == [] and server.events == []
    plan = "\n".join(lines)
    for change in (f"modify_instance_attribute InstanceId={OLD}", "terminate_instances "
                   f'InstanceIds=["{OLD}"]', "run_instances", "delete_key_pair",
                   "local deploy.sh --bootstrap"):  # fmt: skip
        assert change in plan, change
    assert f"# --fresh-server: the rig's server {REPLACED} would be terminated" in plan


@pytest.mark.parametrize("old", ["running", "stopped", None])
@pytest.mark.parametrize("fresh", [False, True], ids=["a run", "a --fresh-server run"])
def test_a_dry_runs_teardown_stops_the_server_its_plan_leaves(tmp_path, old, fresh):
    """#1430: the teardown's plan read EC2 again, which shows the server as before the plan: it
    left out a new server's stop and a started one's, or stopped the one already planned for
    termination."""
    from e2e.admin.run import teardown

    setup, ec2, lines, _ = rig_with(tmp_path, FakeServer([]), old=old, dry=True)
    setup.run(SHA, fresh_server=fresh)
    assert teardown(setup.aws, keep_server=False) == []
    left = OLD if old and not fresh else "<new server>"
    stops = [line for line in lines if "stop_instances" in line]
    assert stops == [f'  would ec2 stop_instances InstanceIds=["{left}"]']
    lines.clear()
    assert teardown(setup.aws, keep_server=True) == []
    assert not [line for line in lines if "stop_instances" in line] and ec2.writes() == []


def test_a_server_with_an_elastic_ip_is_not_replaced(tmp_path):
    """The rig never gives its server one (`launch_server`); one put there by hand would stay
    allocated after the terminate: refused before any change."""
    aws, ec2, _, _ = make(tmp_path)
    ec2.add_instance(OLD, rigs.SERVER_TAGS, state="stopped")
    ec2.addresses = [{"AllocationId": "eipalloc-1", "InstanceId": OLD, "Tags": []}]
    with pytest.raises(RuntimeError, match=r"Elastic IP \(eipalloc-1\).*not replaced"):
        aws.replace_server(aws.server())
    assert ec2.writes() == [] and states(ec2) == {OLD: "stopped"}


#: what a run says of the rig's server left unprotected, `why` aside (#1479, 7606502542)
PUT_BACK = (f"put it back with: aws ec2 modify-instance-attribute --region us-east-1 "
            f"--instance-id {OLD} --disable-api-termination")  # fmt: skip


@pytest.mark.parametrize("error", [FakeError("UnauthorizedOperation"), KeyboardInterrupt()],
                         ids=["refused", "interrupted"])  # fmt: skip
def test_a_replacement_cut_before_its_terminate_says_the_server_is_unprotected(tmp_path, error):
    """The protection lifted, then the terminate refused (not as `OperationNotPermitted`, which
    is tried again) or the run cut: the server stays, unprotected, and nothing puts the
    protection back. `left_unprotected` says so, with the command, for the run's last line
    (`test_a_cut_replacement_is_the_runs_last_line`). A kill says nothing: the next run's
    start-up does (`test_a_found_server_reading_unprotected_is_said_and_left`)."""
    aws, ec2, _, _ = make(tmp_path)
    ec2.add_instance(OLD, rigs.SERVER_TAGS, state="stopped")
    ec2.protected.add(OLD)

    def refused(**p):
        ec2.calls.append(("terminate_instances", p))
        raise error

    ec2.terminate_instances = refused
    with pytest.raises(type(error)):
        aws.replace_server(aws.server())
    assert ec2.writes() == ["modify_instance_attribute", "terminate_instances"]
    assert states(ec2) == {OLD: "stopped"} and ec2.protected == set()
    assert aws.left_unprotected == (
        f"the rig's server {OLD} is left without termination protection (the replacement "
        f"stopped after lifting it); {PUT_BACK}"
    )


class ServerError(FakeError):
    """A 5xx: whether EC2 made the change is unknown."""

    def __init__(self) -> None:
        super().__init__("InternalError")
        self.response["ResponseMetadata"] = {"HTTPStatusCode": 500}


class Retried(FakeError):
    """A 4xx to boto3's second try, the first one's answer lost."""

    def __init__(self) -> None:
        super().__init__("RequestExpired")
        self.response["ResponseMetadata"] = {"HTTPStatusCode": 400, "RetryAttempts": 1}


@pytest.mark.parametrize(
    "error",
    [KeyboardInterrupt(), TimeoutError(), ServerError(), Retried()],
    ids=["interrupted", "no answer", "a server error", "refused at a second try"],
)
def test_a_replacement_cut_while_ec2_answers_the_lift_says_so(tmp_path, error):
    """#1430: the lift sent, and taken, but no answer says so: the run printed no last line."""
    aws, ec2, _, _ = make(tmp_path)
    ec2.add_instance(OLD, rigs.SERVER_TAGS, state="stopped")
    ec2.protected.add(OLD)
    lift = ec2.modify_instance_attribute

    def cut(**p):
        lift(**p)
        raise error

    ec2.modify_instance_attribute = cut
    with pytest.raises(type(error)):
        aws.replace_server(aws.server())
    assert ec2.writes() == ["modify_instance_attribute"] and ec2.protected == set()
    assert aws.left_unprotected == (
        f"the rig's server {OLD} is left without termination protection (the replacement stopped "
        f"at its lift, unconfirmed: it may still be on); {PUT_BACK}"
    )


def test_a_replacement_refused_before_its_lift_says_nothing(tmp_path):
    aws, ec2, _, _ = make(tmp_path)
    ec2.add_instance(OLD, rigs.SERVER_TAGS, state="stopped")
    ec2.protected.add(OLD)

    def refused(**p):
        ec2.calls.append(("modify_instance_attribute", p))
        raise FakeError("UnauthorizedOperation")

    ec2.modify_instance_attribute = refused
    with pytest.raises(FakeError):
        aws.replace_server(aws.server())
    assert aws.left_unprotected == "" and ec2.protected == {OLD}


@pytest.mark.parametrize("protected", [False, True], ids=["unprotected", "protected"])
def test_a_found_server_reading_unprotected_is_said_and_left(tmp_path, protected):
    """A run that reuses the server reads its protection once: off, one line of its start-up
    says so, with the command; nothing changes it either way (the rule decided on #1479,
    7606502542: the harness lifts it only on the way to a terminate)."""
    server = FakeServer([], running="v0.2.4rc1")
    setup, ec2, _, _ = rig_with(tmp_path, server)
    if not protected:
        ec2.protected.discard(OLD)
    setup.run(SHA)
    assert "modify_instance_attribute" not in ec2.writes()
    assert (OLD in ec2.protected) is protected
    said = [line for line in setup.timeline.lines if "without termination protection" in line]
    assert said == ([] if protected else [said[0]])
    if not protected:
        assert said[0].endswith(f": the rig's server {OLD} is left without termination "
                                f"protection (it reads so); {PUT_BACK}")  # fmt: skip
    assert "deploy v0.2.4rc2" in server.events


def test_a_server_with_a_fleet_tag_is_not_the_rigs(tmp_path):
    """Codex round 3 on #1479: `server()` refuses what the gate's `rig_server` refuses (the
    server's tags and a `workshop` or `participant` tag), so the setup and the teardown stop
    before they change it."""
    from e2e.admin.run import teardown

    aws, ec2, _, _ = make(tmp_path)
    ec2.add_instance(OLD, {**rigs.SERVER_TAGS, "workshop": "zab-admin-e2e"})
    with pytest.raises(NotTestInfrastructure, match=f"{OLD} carries the server's tags and a"):
        aws.server()
    problems = teardown(aws, keep_server=False)
    assert any(p.startswith("teardown: the server was not stopped: ") for p in problems)
    assert ec2.writes() == [] and states(ec2) == {OLD: "running"}


@pytest.mark.parametrize("fresh", [False, True], ids=["a run", "a --fresh-server run"])
def test_a_server_found_ending_is_waited_for_then_a_new_one_bootstrapped(tmp_path, fresh):
    """Codex round 2 on #1479: a replacement cut after EC2 took its terminate leaves the server
    `shutting-down`, which `server()` finds. The next setup, with `--fresh-server` or without,
    waits until EC2 shows it terminated, then launches a new one (the fake refuses a launch
    beside it) and bootstraps it, as for a rig with no server."""
    server = FakeServer([])
    setup, ec2, lines, _ = rig_with(tmp_path, server, old="shutting-down")
    reads = ec2.describe_instances

    def later(**p):  # a wait's read (by ID) shows it ending; EC2 then ends it
        found = reads(**p)
        if "InstanceIds" in p:
            ec2._set([OLD], "terminated")
        return found

    ec2.describe_instances = later
    rigged = setup.run(SHA, fresh_server=fresh)
    assert server.events[:2] == [f"launch {rigged.server}", f"ssh {IP}"]
    assert "deploy --bootstrap v0.2.4rc1" in server.events and "read" not in server.events
    assert f"# the rig's server {OLD} is ending: a new one is launched" in lines
    assert "terminate_instances" not in ec2.writes() and rigged.replaced == ""


def test_a_replacement_cut_while_its_server_ends_is_torn_down_as_ending(tmp_path):
    """Codex round 1 on #1479: interrupted while it waits for `terminated`, after EC2 took the
    terminate, the replacement puts no protection back, and the teardown, which finds the server
    `shutting-down`, waits for it to be terminated rather than 900 s for a stop it can't make."""
    aws, ec2, _, _ = make(tmp_path)
    ec2.add_instance(OLD, rigs.SERVER_TAGS, state="stopped")
    ec2.protected.add(OLD)
    terminate = ec2.terminate_instances

    def ending(**p):  # EC2 shows it ending, then terminated a read later
        terminate(**p)
        ec2._set([OLD], "shutting-down")

    def cut(iid, target, timeout=900):
        raise KeyboardInterrupt

    ec2.terminate_instances, aws.wait = ending, cut
    with pytest.raises(KeyboardInterrupt):
        aws.replace_server(aws.server())
    assert ec2.writes() == ["modify_instance_attribute", "terminate_instances"]
    del aws.wait
    reads = ec2.describe_instances

    def later(**p):  # a wait's read (by ID) shows it ending; EC2 then ends it
        found = reads(**p)
        if "InstanceIds" in p:
            ec2._set([OLD], "terminated")
        return found

    ec2.describe_instances = later
    from e2e.admin.run import teardown

    assert teardown(aws, keep_server=False) == []
    assert "stop_instances" not in ec2.writes() and states(ec2) == {OLD: "terminated"}


@pytest.mark.parametrize(
    "tags",
    [{**rigs.E2E.tags, "participant": "zab-test-a"},
     {**rigs.SERVER_TAGS, "workshop": "zab-admin-e2e"},
     {**rigs.SERVER_TAGS, "participant": "zab-test-a"}],
    ids=["a fake participant", "the server's tags and a workshop", "and a participant"],
)  # fmt: skip
def test_only_the_rigs_server_is_replaced(tmp_path, tags):
    """`replace_server` refuses, before any call, what the gate's `rig_server` refuses: it
    would otherwise put protection on it after the gate refused the lift or the terminate
    (Codex rounds 1 and 2 on #1472)."""
    aws, ec2, _, _ = make(tmp_path)
    ec2.add_instance("i-a", tags)
    with pytest.raises(NotTestInfrastructure, match="i-a is not the rig's server"):
        aws.replace_server(ec2.instances[0])
    assert ec2.calls == [] and ec2.protected == set()


SERVER = {"InstanceId": OLD, "Tags": tag_list(rigs.SERVER_TAGS)}
UNPROTECT = {"InstanceId": OLD, "DisableApiTermination": {"Value": False}}
#: What `replacing` never lets through: (op, guarded, parameters)
REFUSED = {
    "an instance without the server's name": (
        "terminate_instances",
        {"InstanceId": OLD, "Tags": tag_list({"zab-role": "test", "zab-admin": "e2e"})},
        {"InstanceIds": [OLD]},
    ),
    "a fake participant": (
        "terminate_instances",
        {"InstanceId": OLD, "Tags": tag_list({**rigs.E2E.tags, "participant": "zab-test-a"})},
        {"InstanceIds": [OLD]},
    ),
    "the server with a workshop tag": (
        "terminate_instances",
        {"InstanceId": OLD, "Tags": tag_list({**rigs.SERVER_TAGS, "workshop": "zab-admin-e2e"})},
        {"InstanceIds": [OLD]},
    ),
    "another instance than the one checked": (
        "terminate_instances", SERVER, {"InstanceIds": ["i-0000000000000263"]},
    ),
    "a stop": ("stop_instances", SERVER, {"InstanceIds": [OLD]}),
    "protection put back": (
        "modify_instance_attribute", SERVER, {"InstanceId": OLD,
                                              "DisableApiTermination": {"Value": True}},
    ),
    "another attribute beside it": (
        "modify_instance_attribute", SERVER, {**UNPROTECT, "SourceDestCheck": {"Value": False}},
    ),
    "a read": ("describe_instances", SERVER, {"InstanceIds": [OLD]}),
    "a launch": ("run_instances", None, {"TagSpecifications": [
        {"ResourceType": "instance", "Tags": tag_list(rigs.SERVER_TAGS)}]}),
}  # fmt: skip


@pytest.mark.parametrize("case", list(REFUSED))
def test_the_gate_lets_replacing_end_the_rigs_server_alone(tmp_path, case):
    aws, ec2, _, _ = make(tmp_path)
    op, guarded, params = REFUSED[case]
    with pytest.raises(NotTestInfrastructure):
        aws.aws.ec2(op, guarded=guarded, replacing=True, **params)
    assert ec2.calls == []
    with pytest.raises(NotTestInfrastructure, match="admin server"):  # never without it
        aws.aws.ec2("terminate_instances", guarded=SERVER, InstanceIds=[OLD])
    aws.aws.ec2("modify_instance_attribute", guarded=SERVER, replacing=True, **UNPROTECT)
    aws.aws.ec2("terminate_instances", guarded=SERVER, replacing=True, InstanceIds=[OLD])
    assert ec2.writes() == ["modify_instance_attribute", "terminate_instances"]


# ------------------------------------------------------------------------- run.py


def test_run_py_asks_for_a_fresh_server_and_reports_the_one_replaced(env):
    setup = FakeSetup(replaced=REPLACED)
    assert run_main(["--scenarios", "A10", "--fresh-server"], aws=FakeAws(), setup=setup) == 0
    assert setup.fresh == [True]
    (path,) = reports(env)
    assert report.Report.read(path).vm["replaced"] == REPLACED
    assert f"replaced {REPLACED}" in path.with_name("summary.md").read_text()
    plain = FakeSetup()
    assert run_main(["--scenarios", "A10"], aws=FakeAws(), setup=plain) == 0
    assert plain.fresh == [False]


def test_run_py_refuses_fresh_server_with_teardown(env, capsys):
    aws, setup = FakeAws(), FakeSetup()
    assert run_main(["--teardown", "--fresh-server"], aws=aws, setup=setup) == 2
    assert aws.calls == [] and setup.fresh == []
    assert "--fresh-server sets a server up: not with --teardown" in capsys.readouterr().err


def test_a_cut_replacement_is_the_runs_last_line(env, capsys):
    """A `--fresh-server` that stopped after the lift (`AwsRig.left_unprotected`): a run
    problem, and the run's last line, after the summary and its paths (#1479, 7606502542)."""
    aws = FakeAws()
    aws.left_unprotected = f"the rig's server {OLD} is left without … ; {PUT_BACK}"
    assert run_main(["--scenarios", "A10", "--fresh-server"], aws=aws,
                    setup=FakeSetup(fail=True)) == 1  # fmt: skip
    assert capsys.readouterr().out.splitlines()[-1] == f"admin-e2e: {aws.left_unprotected}"
    assert aws.left_unprotected in report.Report.read(reports(env)[0]).problems
