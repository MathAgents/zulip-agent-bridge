"""`scale_rig.py` still runs, on four VMs (#918, which has its figures at 500)."""

from __future__ import annotations

import json
import resource

import pytest

from . import scale_rig

SMALL = ["--vms", "4", "--workshops", "2"]


@pytest.fixture(autouse=True)
def _files():
    """The rig raises its process's open-file limit."""
    limits = resource.getrlimit(resource.RLIMIT_NOFILE)
    yield
    resource.setrlimit(resource.RLIMIT_NOFILE, limits)


def run(capsys: pytest.CaptureFixture, *argv: str) -> dict:
    scale_rig.main([*argv, *SMALL])
    return json.loads(capsys.readouterr().out)


def test_the_collectors_passes(capsys: pytest.CaptureFixture) -> None:
    """The first pass reads each VM's protection, the second the workshops, and the protection of
    one VM at most, should its turn come in that minute (`Collector._protected`). It takes a second
    or two: the collector runs in a process of its own, whose memory is the figure."""
    found = run(capsys, "collector", "--passes", "2", "--ec2", "0")
    first, second = (p["ec2_calls"] for p in found["passes"])
    assert first == 8 and second in (2, 3)  # 2 workshops, 2 of volumes, 4 VMs
    assert found["snapshot_kb"] > 0 and found["peak_mb"] > 0


@pytest.mark.parametrize("wakes", [["0"], ["5"], ["4", "5"], []])  # none given: 50, 100 and 250
def test_a_burst_has_a_vm_for_each_wake(
    wakes: list[str], capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refused before any run: the wakes past the VMs' number could never come (#918)."""
    monkeypatch.setattr(scale_rig, "waker", lambda *_: pytest.fail("a run began"))
    with pytest.raises(SystemExit):
        scale_rig.main(["burst", *(["--wakes", *wakes] if wakes else []), *SMALL])
    assert "--wakes: each from 1 to --vms, 4" in capsys.readouterr().err


@pytest.mark.slow  # 10 s each, mostly QUIET, past the ⏰s' own wait of 5 s (`GRACE`)
@pytest.mark.parametrize("argv", [
    ["outage", "--how", "restart"], ["outage", "--how", "queues"], ["outage", "--how", "expired"],
    ["burst", "--wakes", "4"],
], ids=" ".join)  # fmt: skip
def test_the_wakers_parts(
    argv: list[str], capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a pull request, `test_catchup.py` and `test_starter_mode.py` hold what these parts run."""
    for name, seconds in (("QUIET", 8.0), ("SETTLE", 0.1)):
        monkeypatch.setattr(scale_rig, name, seconds)
    found = run(capsys, *argv, "--members", "20", "--away", "0.5", "--zulip", "0")
    assert (found["started"], found["acks"], found["aws_refused"]) == (4, 4, 0)
    assert found["users_reads"] > 0 and found["fds"] > 8 and found["pool_queue"] >= 0
