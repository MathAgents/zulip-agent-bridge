"""Reads of the test VM or the admin server that a "less than" or a "none" check follows, offline:
one that fails is an error, never 0 or nothing found (#1430)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from e2e import test_scenarios_features as features
from e2e import test_scenarios_jobs as jobs
from e2e.admin import test_scenarios_3_late_joiner as late
from e2e.admin import test_scenarios_5_roster_sync as sync
from e2e.admin import test_scenarios_8_later as later
from e2e.admin import test_scenarios_9_checks as checks
from e2e.admin.harness.server import Server
from e2e.harness import report
from e2e.harness.cleanup import Leftover
from e2e.harness.rig_failure import RigFailure
from e2e.harness.vm import RemoteError, Result, Vm

CUT = "Connection to 192.0.2.1 closed by remote host."
GONE = "du: cannot access '/w/x': No such file or directory\n"
UNREAD = "du: cannot read directory '/w/x': Input/output error\n"


def answering(code: int, out: str = "", err: str = "") -> Vm:
    vm = Vm("192.0.2.1", key=Path("k"), known_hosts=Path("h"),
            runner=lambda argv, seconds: Result(code, out, err))  # fmt: skip
    vm._uid = 1000  # `as_agent` asks the VM for it
    return vm


@pytest.mark.parametrize(
    ("code", "out", "err", "found"),
    [
        (0, "41\t/w\n", "", 41),
        (1, "41\t/w\n", GONE, 41),  # a file that went meanwhile
        (1, "", GONE, AssertionError),  # not there, where it must be: 0 with `absent`, below
        (1, "3\t/w\n", GONE + UNREAD, AssertionError),  # a total that leaves something out
        (1, "", "sudo: a password is required", AssertionError),
        (255, "", CUT, RigFailure),
        (124, "", "timed out after 120 s", RigFailure),
    ],
)
def test_a_du_that_failed_is_never_0(code, out, err, found):
    vm = answering(code, out, err)
    if isinstance(found, int):
        assert features.megabytes(vm, "/w") == found
        return
    with pytest.raises(found, match=f"/w not measured: exit {code}: "):
        features.megabytes(vm, "/w")
    if err == GONE:
        assert features.megabytes(vm, "/w", absent=True) == 0
        return
    with pytest.raises(found):  # not there yet is one thing, not measured another
        features.megabytes(vm, "/w", absent=True)


@pytest.mark.parametrize(
    "read",
    [features.warm_state, lambda vm: features.files_at(vm, "/home/agent", "x"), jobs.units],
)
def test_a_failed_read_never_reads_as_nothing_there(read):
    with pytest.raises(RemoteError, match="closed by remote host"):
        read(answering(255, err=CUT))
    assert not read(answering(0))


@pytest.mark.parametrize("script", [features.TRANSCRIPTS, features.ROLLOUTS])
def test_a_list_of_files_that_find_could_not_make_is_an_error(script, tmp_path):
    argv = ["bash", "-c", script.replace("/home/agent", str(tmp_path))]
    assert subprocess.run(argv, capture_output=True, check=False).returncode == 1  # noqa: S603


def admin(runner) -> Server:
    rig = SimpleNamespace(ssh_key=Path("k"), known_hosts=Path("h"))
    return Server("192.0.2.1", rig, runner=lambda argv, *_: runner(argv[-1]))


@pytest.mark.parametrize("read", [late.read_waker, sync.rows_of])
def test_a_failed_read_of_the_admin_servers_files_is_never_an_empty_one(read):
    for failed in (Result(255, "", CUT), Result(1, "", "cat: /x: No such file or directory")):
        with pytest.raises(RemoteError):
            read(admin(lambda _, failed=failed: failed))
    assert read(admin(lambda _: Result(0, "", ""))) == {}


@pytest.mark.parametrize(
    ("kept", "archived"),
    [
        (Result(0, '{"channels": {"alerts": 7}}', ""), ["streams/7"]),
        (Result(1, "", "cat: {}: No such file or directory"), []),  # the script never began
        (Result(1, "", "sudo: a password is required"), None),
        (Result(255, "", CUT), None),
    ],
)
async def test_a16_says_that_it_could_not_read_its_channels(monkeypatch, kept, archived):
    path, asked = "/var/lib/zab-admin/ws/zab-dev-e3-0/new-workshop.json", []

    async def request(method: str, endpoint: str) -> dict:
        asked.append(endpoint)
        return {"bots": []}

    async def restarted(*_) -> None:
        pass

    monkeypatch.setattr(later, "restart", restarted)
    admins = SimpleNamespace(user=SimpleNamespace(client=SimpleNamespace(request=request)))
    found = Result(kept.returncode, kept.stdout, kept.stderr.replace("{}", path))
    server = admin(lambda remote: found if path in remote else Result(0, "", ""))
    if archived is None:
        with pytest.raises(Leftover, match=f"channels, unknown: {path}: exit {kept.returncode}"):
            await later._forget(admins, server, "zab-dev-e3-0", "")
        return
    await later._forget(admins, server, "zab-dev-e3-0", "")
    assert asked == ["bots", *archived]


THERE = Result(0, "999\n", "")


@pytest.mark.parametrize(
    ("there", "got", "note"),
    [
        (THERE, Result(7, "000", "curl: (7) Failed to connect"), "IMDS as caddy: refused"),
        (THERE, Result(28, "000", "curl: (28) Timeout was reached"), "IMDS as caddy: refused"),
        (Result(1, "", "id: 'caddy': no such user"), THERE, "caddy: not installed on this release"),
        (THERE, Result(0, "200", ""), None),
        (THERE, Result(0, "403", ""), None),  # an answer: nothing stopped the request
        (THERE, Result(28, "200", "curl: (28) Operation timed out"), None),  # its body cut
        (THERE, Result(1, "", "sudo: a password is required"), None),
        (THERE, Result(255, "", CUT), None),
        (Result(255, "", CUT), Result(7, "000", ""), None),
    ],
)
def test_only_curls_own_word_is_a_refusal_of_the_metadata(there, got, note):
    def runner(remote: str) -> Result:
        if remote.startswith("id "):
            return there
        return Result(0, "200", "") if "-u zab-admin " in remote else got

    row = report.ScenarioResult(13, "Checks")
    if note:
        checks.test_imds_only_for_the_key_holders(row, admin(runner))
        assert row.notes[0] == note
        return
    with pytest.raises(AssertionError, match="caddy"):
        checks.test_imds_only_for_the_key_holders(row, admin(runner))
