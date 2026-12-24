"""The files host's update helper, Helper III: the switch, the checks after it, the rollback, the
recovery, the record and the status (`files-host/switch.py`; #993, the design's §4 steps 1 and 4
to 7; README *Updating a running server*, steps 6 and 7, and *Rollback*), offline, through
`test_adminserver_files_update`'s `FilesHost` and `FakeHost` (its module doc says what they
stand for)."""

import json
import os
import re
import shutil
import subprocess

import pytest

from workshop.test_adminserver_deploy import ROOT, _tools_missing
from workshop.test_adminserver_deploy import index as index  # the fixtures
from workshop.test_adminserver_files_update import HOST, ORG, hostmod, refused, switch, upd
from workshop.test_adminserver_files_update import host as host

pytestmark = [
    pytest.mark.skipif(bool(_tools_missing()), reason=_tools_missing() or "ok"),
    pytest.mark.deploy_rig,  # root's code on the files host, under its Python 3.12 (#988)
]
OLD_UNIT = "[Service]\nExecStart=/the/running/one\n"  # FilesHost's installed unit


def names(path) -> list[str]:
    return sorted(p.name for p in path.iterdir())


def status(host) -> dict:
    path = host.root / "var/lib/zab-files-update/status/status.json"
    assert path.stat().st_mode & 0o777 == 0o644 and path.parent.stat().st_mode & 0o777 == 0o755
    return json.loads(path.read_text())


def records(host) -> list[dict]:
    path = host.root / "var/lib/zab-files-update/deploys.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def unit(host) -> str:
    return (host.root / "etc/systemd/system/zab-files.service").read_text()


def test_a_release_that_passes_is_switched_checked_and_recorded(host):
    found = host.run()
    assert (found["ok"], found["phase"], found["message"]) == (True, "done", "switched and checked")
    commit = host.rig.git("rev-parse", "v0.3.1^{commit}")
    old = host.root / "opt/zab-files.old"
    assert (host.running / "REVISION").read_text() == commit + "\n"
    assert names(old) == ["src", "zab-files.service.installed"] and not host.staged.exists()
    assert (old / "zab-files.service.installed").read_text() == OLD_UNIT
    assert unit(host) == (ROOT / "workshop/adminserver/files-host/zab-files.service").read_text()
    assert ("restart", "zab-files") in host.system.units
    selftests = [c for c in host.system.calls if c[0] == "the selftest"]
    assert [c[1][1] for c in selftests] == [
        f"{host.paths.staged}/workshop/files/selftest.sh",
        f"{host.paths.running}/workshop/files/selftest.sh",  # the new release's, once it runs
    ]
    assert selftests[1][1][6] == f"https://{HOST}"
    assert len(found["first_checks"]) == 2  # the gone and share checks, 5½ minutes on
    said = status(host)
    assert said == {"version": 1, "plan": "P-7", "phase": "done", "updated": said["updated"],
                    "running": {"release": "v0.3.1", "commit": commit,
                                "files_tree": found["files_tree"]}}  # fmt: skip
    (line,) = records(host)
    assert line["first_checks"] == found["first_checks"]  # Codex, round 3: kept, root's
    assert (line["plan"], line["phase"], line["release"], line["from"]) == (
        "P-7", "done", "v0.3.1", "v0.3.0")  # fmt: skip


def test_each_phase_is_said_as_it_starts(host, monkeypatch):
    phases = []
    real = switch.status
    monkeypatch.setattr(switch, "status", lambda *a: (phases.append(a[3]), real(*a))[1])
    assert host.run()["ok"] is True
    assert phases == ["checking the request", "staging", "testing the staged release",
                      "switching", switch.CHECKED, "done"]  # fmt: skip


@pytest.mark.parametrize(
    ("part", "check"),
    [
        ("restart", "the unit"),
        ("inactive-new", "the unit"),
        ("css-new", "files.css"),
        ("rendering", "the journal"),
        ("selftest-new", "the selftest failed (exit 1)"),
    ],
)
def test_a_check_after_the_switch_that_fails_rolls_back(host, part, check):
    """README step 7's checks, each failed: the release before, with its saved unit, back in
    place and restarted; the failed one kept as `.failed`."""
    host.system.fail.add(part)
    found = host.run()
    assert (found["ok"], found["phase"]) == (False, f"rolled back: {check}"), found
    assert names(host.running) == ["src", "zab-files.service.installed"]
    failed = host.root / "opt/zab-files.failed"
    assert (failed / "REVISION").exists() and not (host.root / "opt/zab-files.old").exists()
    assert unit(host) == OLD_UNIT
    assert host.system.restarts == 2 and host.system.active["zab-files"]  # put back, running
    assert status(host)["phase"] == f"rolled back: {check}"
    assert status(host)["running"]["release"] == "v0.3.0"
    assert records(host)[-1]["phase"] == f"rolled back: {check}"


def test_a_rollback_that_fails_is_broken(host):
    host.system.fail |= {"selftest-new", "rollback"}
    found = host.run()
    assert (found["ok"], found["phase"]) == (False, "broken"), found
    assert "the release put back didn't restart" in found["message"]
    assert status(host)["phase"] == "broken"


def test_a_first_gone_check_with_unknowns_is_reported_not_rolled_back(host):
    host.system.fail.add("unknown")
    found = host.run()
    assert (found["ok"], found["phase"]) == (True, "done")
    assert "the first gone check needs a look" in found["message"]
    assert (host.running / "REVISION").exists()


def test_a_refused_request_is_recorded_and_said_in_fixed_words(host):
    found = host.run(expires="2026-11-22T19:00:00Z")
    refused(found, "expired")
    assert status(host)["phase"] == "refused"
    assert "expired" not in json.dumps(status(host))  # its reason goes to the root-only record
    assert "expired" in records(host)[-1]["message"]
    refused(host.run(expires="2026-11-22T19:00:00Z"), "taken before")
    assert len(records(host)) == 1  # a replay is said once, at first


def test_a_switch_cut_between_its_renames_is_undone(host):
    """`.old` and `.new`, no /opt/zab-files: the unit wasn't changed yet, so `.old` goes back,
    with or without a request; its service started and asked to answer, under the switch's own
    marker, which goes once it has (#1376)."""
    host.running.rename(host.root / "opt/zab-files.old")
    host.staged.mkdir()
    assert upd.recover(host.paths, host.system) == "a switch cut between its renames was undone"
    assert names(host.running) == ["src"]
    assert host.system.units == [("start", "zab-files"), ("is-active", "zab-files")]
    assert not (host.root / "var/lib/zab-files-update/switch-pending").exists()
    assert upd.recover(host.paths, host.system) == ""


@pytest.mark.parametrize("staged_too", [False, True], ids=["alone", "beside a staged release"])
def test_a_rollback_cut_between_its_renames_is_finished(host, staged_too):
    """`.failed` and `.old`, no /opt/zab-files: from the second rename on, as a rollback with
    its marker, `cut`, and its checks (#1376). With `.new` there too (a release staged beside a
    rollback by hand), the switch's branch would match as well: the rollback's is asked first,
    since `.failed` is a rollback's alone, and only it puts the saved unit back (#1441 item 5)."""
    old = host.root / "opt/zab-files.old"
    host.running.rename(old)
    (old / "zab-files.service.installed").write_text(OLD_UNIT)
    (host.root / "opt/zab-files.failed").mkdir()
    if staged_too:
        host.staged.mkdir()
    (host.root / "etc/systemd/system/zab-files.service").write_text("[Service]\nnew one\n")
    said = upd.recover(host.paths, host.system)
    assert said == "a rollback cut between its renames was finished"
    assert unit(host) == OLD_UNIT and host.system.units == [
        ("daemon-reload",), ("restart", "zab-files"), ("is-active", "zab-files")]  # fmt: skip
    assert not (host.root / "var/lib/zab-files-update/rollback-pending").exists()
    assert status(host)["phase"] == "rolled back: cut"


def test_a_missing_release_nothing_explains_is_broken_and_a_request_waits(host):
    host.running.rename(host.root / "opt/elsewhere")
    with pytest.raises(switch.Broken, match="no cut switch or rollback explains it"):
        upd.recover(host.paths, host.system)
    found = host.run()
    assert (found["ok"], found["phase"]) == (False, "broken"), found
    assert not (host.root / "var/lib/zab-files-update/taken.jsonl").exists()


def test_a_request_after_a_cut_switch_waits_for_the_next_run(host):
    """#1121's Codex review, round 3: this run's code may be the directory it just renamed, so
    the request stays untaken, for the next run, from the release that runs now."""
    host.running.rename(host.root / "opt/zab-files.old")
    host.staged.mkdir()
    refused(host.run(), "recovered first (above): the next run takes the request")
    assert not (host.root / "var/lib/zab-files-update/taken.jsonl").exists()
    found = host.run()
    assert found["ok"] is True and found["phase"] == "done", found
    assert os.path.isdir(host.root / "opt/zab-files.old")  # the recovered one, now the one before


def test_a_failure_installing_the_new_unit_rolls_back(host, monkeypatch):
    """#1121's Codex review, P1: once the directories moved, any failure rolls back, not only a
    refusal: here the new unit's install, an OSError."""
    real, calls = switch._install, []

    def install(source, target):
        calls.append(target)
        if len(calls) == 2:  # the save of the running unit, then the new unit's install
            raise PermissionError(13, "Permission denied", target)
        real(source, target)

    monkeypatch.setattr(switch, "_install", install)
    found = host.run()
    assert (found["ok"], found["phase"]) == (False, "rolled back: PermissionError"), found
    assert names(host.running) == ["src", "zab-files.service.installed"] and unit(host) == OLD_UNIT


def test_a_hung_or_missing_systemctl_is_a_failure_never_an_exception(host, monkeypatch):
    """#1121's Codex review, P1: systemctl and journalctl that time out, or that aren't there,
    answer False and no lines, so that the switch's checks fail and roll back."""
    system = hostmod.System(host.paths, systemctl_path="/nonexistent/systemctl",
                            journalctl_path="/nonexistent/journalctl")  # fmt: skip
    assert system.systemctl("restart", "zab-files") is False and system.journal("zab-files") == []

    def hung(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw.get("timeout", 0))

    monkeypatch.setattr(hostmod.subprocess, "run", hung)
    assert hostmod.System(host.paths).systemctl("restart", "zab-files") is False
    assert hostmod.System(host.paths).journal("zab-files") == []


def test_the_rollbacks_journal_is_its_own_invocations(host):
    """#1121's Codex review, P2: the failed release's `rendering off`, logged the same second,
    is not the restored service's: its check reads its own invocation alone."""
    host.system.fail.add("rendering")
    host.system.clock = 100.0
    found = host.run()
    assert found["phase"] == "rolled back: the journal", found
    assert status(host)["phase"] == "rolled back: the journal"


def test_a_run_that_died_mid_switch_is_said_before_its_replay(host, monkeypatch):
    """#1121's Codex review, round 2: the helper dies between the switch's renames, its request
    taken and the status at `switching`. The next run recovers and says it, under that plan,
    before the request, now a replay, which says nothing."""
    real = os.rename

    def dies(source, target):
        real(source, target)
        if str(target).endswith("zab-files.old"):
            raise SystemExit("killed")  # nothing catches it: the process ends here

    monkeypatch.setattr(switch.os, "rename", dies)
    with pytest.raises(SystemExit):
        host.run()
    monkeypatch.setattr(switch.os, "rename", real)
    assert status(host)["phase"] == "switching" and not host.running.exists()
    refused(host.run(), "recovered first (above)")  # the recovery said; no request read
    assert (status(host)["plan"], status(host)["phase"]) == ("P-7", "rolled back: cut")
    assert host.running.is_dir() and host.run().get("replayed") is True  # then, a replay
    assert status(host)["phase"] == "rolled back: cut"  # which says nothing
    assert status(host)["running"]["release"] == "v0.3.0"
    assert records(host)[-1]["message"] == "a switch cut between its renames was undone"


def test_a_run_that_died_in_another_phase_is_interrupted(host):
    switch.status(host.paths, {}, "P-7", "testing the staged release", "2026-11-22T20:00:00Z")
    assert upd.recover(host.paths, host.system) == (
        "the run before died while testing the staged release"
    )
    assert (status(host)["plan"], status(host)["phase"]) == ("P-7", "interrupted")
    assert upd.recover(host.paths, host.system) == ""  # said once


@pytest.mark.parametrize("cut", [False, True])
def test_the_launcher_runs_the_helper_from_old_when_the_release_is_cut(tmp_path, cut):
    """#1121's Codex review, round 3: the unit's command finds the helper in /opt/zab-files, or
    in /opt/zab-files.old when a cut switch left no /opt/zab-files."""
    opt = tmp_path / "opt"
    tree = opt / ("zab-files.old" if cut else "zab-files")
    script = tree / "workshop/adminserver/files-host/update.py"
    script.parent.mkdir(parents=True)
    script.write_text("import sys\nprint(__file__, sys.argv[1:])\n")
    argv = ["/usr/bin/python3", "-I", "-B", "-S", "-c", upd.LAUNCHER, str(opt), "--help"]
    done = subprocess.run(argv, capture_output=True, text=True, check=True)  # noqa: S603
    assert done.stdout.strip() == f"{script} ['--help']"


def _kill_at(cut: str, host, monkeypatch) -> None:
    """Kill the helper (SystemExit, which nothing catches) at `cut`, a step of the rollback that
    the selftest's failure after the switch starts: only while its marker is there."""
    marker = host.root / "var/lib/zab-files-update/rollback-pending"
    real_rmtree, real_rename = switch.shutil.rmtree, os.rename
    real_install, real_systemctl = switch._install, host.system.systemctl

    def rmtree(path, *args, **kw):
        real_rmtree(path, *args, **kw)
        if cut == "marker" and marker.exists() and str(path).endswith(".failed"):
            raise SystemExit(cut)

    def rename(source, target):
        real_rename(source, target)
        moved = {"first rename": ".failed", "second rename": "/zab-files"}
        if marker.exists() and cut in moved and str(target).endswith(moved[cut]):
            raise SystemExit(cut)

    def install(source, target):
        real_install(source, target)
        if cut == "unit" and marker.exists():
            raise SystemExit(cut)

    def systemctl(*args):
        done = real_systemctl(*args)
        if cut == "restart" and marker.exists() and args == ("restart", "zab-files"):
            raise SystemExit(cut)
        return done

    monkeypatch.setattr(switch.shutil, "rmtree", rmtree)
    monkeypatch.setattr(switch.os, "rename", rename)
    monkeypatch.setattr(switch, "_install", install)
    monkeypatch.setattr(host.system, "systemctl", systemctl)


@pytest.mark.parametrize("cut", ["marker", "first rename", "second rename", "unit", "restart"])
def test_a_rollback_cut_at_any_step_is_finished_by_the_next_run(host, monkeypatch, cut):
    """#1121's Codex review, round 4: a rollback killed after its marker, after either rename,
    after the unit's install or after its restart is finished by the next run's recovery,
    /opt/zab-files there or not, and the status says what was rolled back for."""
    host.system.fail.add("selftest-new")
    _kill_at(cut, host, monkeypatch)
    with pytest.raises(SystemExit):
        host.run()
    monkeypatch.undo()
    marker = host.root / "var/lib/zab-files-update/rollback-pending"
    assert marker.exists()
    said = upd.recover(host.paths, host.system)
    assert said == "a rollback cut before it was done was finished"
    assert names(host.running) == ["src", "zab-files.service.installed"]  # the release before
    assert (host.root / "opt/zab-files.failed/REVISION").exists() and unit(host) == OLD_UNIT
    assert host.system.active["zab-files"] and not marker.exists()
    check = "rolled back: the selftest failed (exit 1)"
    assert (status(host)["plan"], status(host)["phase"]) == ("P-7", check)
    assert status(host)["running"]["release"] == "v0.3.0"
    assert records(host)[-1]["message"] == said
    assert upd.recover(host.paths, host.system) == ""  # done, and said once


def test_a_rollback_that_cant_be_finished_stays_pending_and_broken(host, monkeypatch):
    """The finish fails (the restart, again): `broken` in the status, the marker kept, so that
    the run after, once the restart works, finishes it."""
    host.system.fail.add("selftest-new")
    _kill_at("second rename", host, monkeypatch)
    with pytest.raises(SystemExit):
        host.run()
    monkeypatch.undo()
    host.system.fail.add("rollback")
    with pytest.raises(switch.Broken, match="the release put back didn't restart"):
        upd.recover(host.paths, host.system)
    assert status(host)["phase"] == "broken"
    assert (host.root / "var/lib/zab-files-update/rollback-pending").exists()
    host.system.fail.discard("rollback")
    assert upd.recover(host.paths, host.system) == "a rollback cut before it was done was finished"
    assert status(host)["phase"] == "rolled back: the selftest failed (exit 1)"


def _kill_switch_at(cut: str, host, monkeypatch) -> None:
    """Kill the helper at `cut`, a step of a switch whose checks would pass, while its marker
    is there and no rollback's is."""
    state = host.root / "var/lib/zab-files-update"
    real_rename, real_install = os.rename, switch._install
    real_systemctl, real_run = host.system.systemctl, host.system.run

    def switching() -> bool:
        return (state / "switch-pending").exists() and not (state / "rollback-pending").exists()

    def rename(source, target):
        if cut == "marker" and switching() and str(target).endswith(".old"):
            raise SystemExit(cut)  # before the first rename
        real_rename(source, target)
        moved = {"first rename": ".old", "second rename": "/zab-files"}
        if switching() and cut in moved and str(target).endswith(moved[cut]):
            raise SystemExit(cut)

    def install(source, target):
        real_install(source, target)
        if cut == "unit" and switching() and str(target).endswith("system/zab-files.service"):
            raise SystemExit(cut)

    def systemctl(*args):
        done = real_systemctl(*args)
        if cut == "restart" and switching() and args == ("restart", "zab-files"):
            raise SystemExit(cut)
        return done

    def run(argv, what, **kw):
        done = real_run(argv, what, **kw)
        if cut == "checked" and switching() and what == "the selftest" and host.system.restarts:
            raise SystemExit(cut)  # every check passed; the marker not yet removed
        return done

    monkeypatch.setattr(switch.os, "rename", rename)
    monkeypatch.setattr(switch, "_install", install)
    monkeypatch.setattr(host.system, "systemctl", systemctl)
    monkeypatch.setattr(host.system, "run", run)


@pytest.mark.parametrize(
    ("cut", "said"),
    [
        ("marker", "a switch cut before its renames changed nothing"),
        ("first rename", "a switch cut between its renames was undone"),
        ("second rename", "a switch cut before its checks passed was rolled back"),
        ("unit", "a switch cut before its checks passed was rolled back"),
        ("restart", "a switch cut before its checks passed was rolled back"),
        ("checked", "a switch cut before its checks passed was rolled back"),
    ],
)
def test_a_switch_cut_at_any_step_is_put_right_by_the_next_run(host, monkeypatch, cut, said):
    """#1121's Codex review, round 5: a switch killed after its marker, after either rename,
    after the new unit's install, after the restart or after its checks, before its marker went,
    leaves the release before running, with its unit, once the next run recovers; the status
    says so, under the plan."""
    _kill_switch_at(cut, host, monkeypatch)
    with pytest.raises(SystemExit):
        host.run()
    monkeypatch.undo()
    assert upd.recover(host.paths, host.system) == said
    state = host.root / "var/lib/zab-files-update"
    assert not (state / "switch-pending").exists() and not (state / "rollback-pending").exists()
    assert (host.running / "src/zab/__init__.py").read_text() == '__version__ = "0.3.0"\n'
    assert unit(host) == OLD_UNIT and host.system.active["zab-files"]
    assert (status(host)["plan"], status(host)["phase"]) == ("P-7", "rolled back: cut")
    assert status(host)["running"]["release"] == "v0.3.0"
    assert upd.recover(host.paths, host.system) == ""


def test_a_switch_whose_checks_passed_leaves_no_marker(host):
    assert host.run()["phase"] == "done"
    state = host.root / "var/lib/zab-files-update"
    assert not (state / "switch-pending").exists() and not (state / "rollback-pending").exists()


def test_a_staged_server_left_by_a_killed_run_is_removed(host):
    """#1120's review, N5: a run killed during its staged checks leaves the staged unit in
    /run; the next run's recovery stops and removes it, with its cache and store."""
    units = host.root / "run/systemd/system"
    units.mkdir(parents=True)
    (units / "zab-files-staged.service").write_text("[Service]\n")
    (host.root / "var/cache/zab-files-staged/x.git").mkdir(parents=True)
    assert upd.recover(host.paths, host.system) == ""  # nothing of the release's to say
    assert not (units / "zab-files-staged.service").exists()
    assert os.listdir(host.root / "var/cache/zab-files-staged") == []  # emptied, kept
    assert ("stop", "zab-files-staged") in host.system.units


def test_a_leftover_old_that_wont_go_refuses_the_switch_before_anything_moves(host, monkeypatch):
    """#1121's review, B1: an `.old` the switch can't remove refuses it before its marker, so
    that the next run never reads `/opt/zab-files` and `.old` as a cut switch's both renames."""
    old = host.root / "opt/zab-files.old"
    old.mkdir(parents=True)
    (old / "zab-files.service.installed").write_text("[Service]\nstale\n")
    real = switch.shutil.rmtree
    monkeypatch.setattr(
        switch.shutil,
        "rmtree",
        lambda path, *a, **kw: None if str(path).endswith(".old") else real(path, *a, **kw),
    )
    refused(host.run(), "zab-files.old is still there: nothing was switched")
    state = host.root / "var/lib/zab-files-update"
    assert not (state / "switch-pending").exists() and status(host)["phase"] == "refused"
    monkeypatch.undo()
    assert upd.recover(host.paths, host.system) == ""  # nothing to put right
    assert names(host.running) == ["src"]  # untouched: refused before the unit was saved
    assert (host.running / "src/zab/__init__.py").read_text() == '__version__ = "0.3.0"\n'
    assert status(host)["phase"] == "refused" and unit(host) == OLD_UNIT


def test_a_first_rename_that_fails_leaves_no_switch_under_way(host, monkeypatch):
    real, calls = switch._rename, []

    def rename(source, target):
        calls.append(target)
        if len(calls) == 1:
            raise OSError(30, "Read-only file system", target)
        real(source, target)

    monkeypatch.setattr(switch, "_rename", rename)
    refused(host.run(), "the switch's first rename failed (Read-only file system)")
    monkeypatch.undo()
    assert not (host.root / "var/lib/zab-files-update/switch-pending").exists()
    assert upd.recover(host.paths, host.system) == "" and status(host)["phase"] == "refused"


def test_a_switch_whose_steps_the_directories_cant_tell_is_broken_and_moves_nothing(host):
    """A marker with /opt/zab-files, .new and .old all there: no guess, `broken`."""
    for name in ("zab-files.old", "zab-files.new"):
        (host.root / "opt" / name).mkdir()
    (host.root / "var/lib/zab-files-update/switch-pending").write_text('{"version": 1}')
    with pytest.raises(switch.Broken, match="don't say which of its steps"):
        upd.recover(host.paths, host.system)
    assert names(host.running) == ["src"] and status(host)["phase"] == "broken"


def test_a_marker_of_another_version_is_broken(host):
    (host.root / "var/lib/zab-files-update/switch-pending").write_text('{"version": 2}')
    with pytest.raises(switch.Broken, match="of version 2, not 1"):
        upd.recover(host.paths, host.system)


def test_an_oserror_in_the_recovery_is_broken_said_once(host, monkeypatch):
    """#1121's review, B2 and N7: an OSError while recovering is `broken`, in the status and the
    record, never an exception the status doesn't say; a run after, still broken, adds none."""
    switch.status(host.paths, {}, "P-9", "switching", "2026-11-22T20:00:00Z")
    host.running.rename(host.root / "opt/zab-files.old")
    (host.root / "opt/zab-files.new").mkdir()
    (host.root / "var/lib/zab-files-update/switch-pending").write_text('{"version": 1}')

    def rename(source, target):
        raise OSError(30, "Read-only file system", target)

    monkeypatch.setattr(switch, "_rename", rename)
    with pytest.raises(switch.Broken, match="Read-only file system"):
        upd.recover(host.paths, host.system)
    assert (status(host)["plan"], status(host)["phase"]) == ("P-9", "broken")
    assert len(records(host)) == 1
    with pytest.raises(switch.Broken):
        upd.recover(host.paths, host.system)
    assert len(records(host)) == 1  # said once


def test_a_rollback_that_never_finishes_stops_restarting_the_service(host):
    """#1121's review, N1: ATTEMPTS tries in all, then `broken` with no restart."""
    host.system.fail |= {"selftest-new", "rollback"}
    assert host.run()["phase"] == "broken"
    for _ in range(switch.ATTEMPTS - 1):
        with pytest.raises(switch.Broken, match="the release put back didn't restart"):
            upd.recover(host.paths, host.system)
    restarts = host.system.restarts
    with pytest.raises(switch.Broken, match=f"failed {switch.ATTEMPTS} times"):
        upd.recover(host.paths, host.system)
    assert host.system.restarts == restarts  # no restart once the tries are spent


def test_a_run_cut_in_the_first_checks_wait_switched_and_checked(host, monkeypatch):
    """#1121's review, N4: the status says the release passed before the wait; a run cut there
    is said `done`, with no first checks, not `interrupted`."""

    def sleep(seconds):
        raise SystemExit("killed in the wait")

    monkeypatch.setattr(host.system, "sleep", sleep)
    with pytest.raises(SystemExit):
        host.run()
    monkeypatch.undo()
    assert status(host)["phase"] == switch.CHECKED
    said = upd.recover(host.paths, host.system)
    assert said == "switched and checked; the run ended before its first checks"
    assert status(host)["phase"] == "done" and status(host)["running"]["release"] == "v0.3.1"


def test_a_journal_that_lags_doesnt_roll_a_good_release_back(host):
    """#1121's review, N6: the serving line is waited for, not read once."""
    host.system.fail.add("lag")
    assert host.run()["phase"] == "done"


def test_a_cut_while_a_marker_is_replaced_leaves_the_one_before(host, monkeypatch):
    """#1121's Codex review, round 6: the rollback's marker is replaced by a rename, so a cut
    while its attempts are counted leaves the marker before, whole, and the next run finishes
    the rollback; an unreadable marker counts no attempt, never all of them."""
    host.system.fail.add("selftest-new")
    real = switch.os.replace
    marker = host.root / "var/lib/zab-files-update/rollback-pending"

    def replace(source, target):
        if str(target) == str(marker) and marker.exists():  # the count, after the marker
            raise SystemExit("cut while replacing the marker")
        real(source, target)

    monkeypatch.setattr(switch.os, "replace", replace)
    with pytest.raises(SystemExit):
        host.run()
    monkeypatch.undo()
    assert json.loads(marker.read_text())["attempts"] == 0
    assert upd.recover(host.paths, host.system) == "a rollback cut before it was done was finished"
    assert names(host.running) == ["src", "zab-files.service.installed"]


def test_an_unreadable_rollback_marker_is_still_finished(host, monkeypatch):
    host.system.fail.add("selftest-new")
    _kill_at("second rename", host, monkeypatch)
    with pytest.raises(SystemExit):
        host.run()
    monkeypatch.undo()
    (host.root / "var/lib/zab-files-update/rollback-pending").write_text("{")
    assert upd.recover(host.paths, host.system) == "a rollback cut before it was done was finished"


def test_an_undone_cut_switch_whose_service_wont_start_is_broken(host):
    """#1121's review, E2: the release before back in place, the service started; one that
    won't start is `broken`, never `rolled back: cut` with the service down."""
    host.running.rename(host.root / "opt/zab-files.old")
    host.staged.mkdir()
    (host.root / "var/lib/zab-files-update/switch-pending").write_text('{"version": 1}')
    host.system.active["zab-files"] = False  # a boot while /opt/zab-files was missing
    host.system.fail.add("start")
    with pytest.raises(switch.Broken, match="doesn't start"):
        upd.recover(host.paths, host.system)
    assert status(host)["phase"] == "broken" and names(host.running) == ["src"]


def test_a_cut_switch_put_back_unsynced_with_its_service_down_is_serving_after_the_next_run(
    host, monkeypatch
):
    """#1336 (#1305's review, N2): a switch cut between its renames, its put-back's rename
    moved, then /opt's sync failed, so that run is `broken`; and `zab-files` down and not
    retrying (an exit 78, or a stop: a boot that found no release alone, the unit's
    `Restart=on-failure` retries every 5 s, #1363's review, N1). The next finds the release in
    place with the marker, as a switch cut before its renames, and starts zab-files, as the
    recovery's other branches do: no run after it would, at `rolled back: cut`."""
    host.running.rename(host.root / "opt/zab-files.old")
    host.staged.mkdir()
    (host.root / "var/lib/zab-files-update/switch-pending").write_text('{"version": 1}')
    host.system.active["zab-files"] = False
    real = switch._sync

    def sync(directory):
        if directory == str(host.root / "opt"):
            raise OSError(5, "Input/output error")
        real(directory)

    monkeypatch.setattr(switch, "_sync", sync)
    with pytest.raises(switch.Broken, match="Input/output error"):
        upd.recover(host.paths, host.system)
    assert status(host)["phase"] == "broken" and not host.system.active["zab-files"]
    monkeypatch.undo()
    said = upd.recover(host.paths, host.system)
    assert said == "a switch cut before its renames changed nothing"
    assert status(host)["phase"] == "rolled back: cut" and host.system.active["zab-files"]
    assert host.system.units == [("start", "zab-files"), ("is-active", "zab-files")]  # answers
    assert upd.recover(host.paths, host.system) == ""


def test_a_cut_switch_whose_service_exits_once_started_keeps_its_marker_until_it_answers(host):
    """Codex rounds 1 and 2 on #1363: `systemctl start` of zab-files, `Type=simple`, succeeds
    before the server can exit (78 for a missing organization, which systemd doesn't retry).
    Taken for started, the run said `rolled back: cut`, which no later run checks; the service
    is asked to answer first, so the run is `broken`. The marker stays until it answers: a run
    cut in that wait, at `switching` (round 2's), would otherwise leave the next one to say
    `interrupted`, checking nothing. Each run starts and asks it again, until it answers."""
    marker = host.root / "var/lib/zab-files-update/switch-pending"
    marker.write_text('{"version": 1}')
    host.staged.mkdir()  # the marker, /opt/zab-files and .new: a switch cut before its renames
    switch.status(host.paths, {}, "P-9", "switching", "2026-11-22T20:00:00Z")
    host.system.active["zab-files"] = False
    real = host.system.systemctl

    def cut(*a):
        if a == ("is-active", "zab-files"):
            raise SystemExit("cut in the wait")
        return real(*a)

    host.system.systemctl = cut
    with pytest.raises(SystemExit):
        upd.recover(host.paths, host.system)
    assert marker.exists() and status(host)["phase"] == "switching"
    host.system.active["zab-files"] = False  # it exited
    host.system.systemctl = lambda *a: True if a == ("start", "zab-files") else real(*a)
    with pytest.raises(switch.Broken, match="the unit: not active"):
        upd.recover(host.paths, host.system)
    assert marker.exists() and status(host)["phase"] == "broken"
    host.system.systemctl = real  # its cause put right
    assert upd.recover(host.paths, host.system) == "a switch cut before its renames changed nothing"
    assert status(host)["phase"] == "rolled back: cut" and host.system.active["zab-files"]
    assert not marker.exists()


def test_a_host_stopped_by_hand_is_started_only_beside_a_cut_switchs_marker(host):
    """#1336: the start is a cut switch's alone, keyed on its marker, never on a phase. With no
    marker, a run leaves a zab-files stopped by hand as it is, on a host whose helper never said
    anything yet (as before a bootstrap's first run) as at `rolled back: cut`, with a `.new`
    left too: that part passes before #1336 as well, and pins what must not change (#1363's
    review, N6). With the marker beside `/opt/zab-files` and that `.new`, the next run starts
    it, by design, the new lines. (At `broken`, #1124's M1 starts it too; with the timer off,
    nothing but a run by hand runs the helper at all.) #1376: the same beside a `.failed` too,
    as its branches with no marker leave one, at each other phase the recovery acts on."""
    host.system.active["zab-files"] = False
    host.staged.mkdir()
    (host.root / "opt/zab-files.failed").mkdir()
    assert upd.recover(host.paths, host.system) == ""
    for phase in ("rolled back: cut", switch.CHECKED, "switching"):  # said: done, interrupted
        switch.status(host.paths, {}, "P-9", phase, "2026-11-22T20:00:00Z")
        upd.recover(host.paths, host.system)
    assert not host.system.active["zab-files"] and host.system.units == []
    (host.root / "var/lib/zab-files-update/switch-pending").write_text('{"version": 1}')
    assert upd.recover(host.paths, host.system) == "a switch cut before its renames changed nothing"
    assert host.system.active["zab-files"] and host.system.units[0] == ("start", "zab-files")


def _start_refused(host, monkeypatch) -> str:
    host.system.active["zab-files"] = False
    host.system.fail.add("start")
    return "doesn't start"


def _no_css(host, monkeypatch) -> str:
    monkeypatch.setattr(host.system, "http", lambda url, **kw: (0, b""))
    return "files.css: no answer"


def _cut_in_the_http_wait(host, monkeypatch) -> str:
    def cut(url, **kw):
        raise SystemExit("cut in the HTTP wait")

    host.system.active["zab-files"] = False
    monkeypatch.setattr(host.system, "http", cut)
    return ""


def _unmark_refused(host, monkeypatch) -> str:
    real = switch.os.unlink

    def unlink(path, *args, **kwargs):
        if str(path).endswith("switch-pending"):
            raise OSError(30, "Read-only file system", str(path))
        real(path, *args, **kwargs)

    host.system.active["zab-files"] = False
    monkeypatch.setattr(switch.os, "unlink", unlink)
    return "Read-only file system"


def _exits_at_once(host, monkeypatch) -> str:
    """`Type=simple`: `start` and `restart` succeed before the server can exit (78 for a
    missing organization, which the unit doesn't restart)."""
    real = host.system.systemctl

    def systemctl(*args):
        done = real(*args)
        if args in (("start", "zab-files"), ("restart", "zab-files")):
            host.system.active["zab-files"] = False
        return done

    monkeypatch.setattr(host.system, "systemctl", systemctl)
    return "the unit: not active"


def _stop_id(value) -> str:
    return value.__name__.strip("_").replace("_", " ") if callable(value) else value


@pytest.mark.parametrize(
    ("layout", "stop"),
    [(layout, stop) for layout in ("before its renames", "between them")
     for stop in (_start_refused, _no_css, _cut_in_the_http_wait, _unmark_refused)]
    + [("between them", _exits_at_once)],  # before them: the test of Codex's rounds above
    ids=_stop_id,
)  # fmt: skip
def test_the_cut_switchs_branches_keep_their_marker_whatever_stops_them(
    host, monkeypatch, layout, stop
):
    """#1363's review, N6: the branch of a switch cut before its renames, stopped at each of its
    other points: a start systemd refuses; a unit active whose `files.css` doesn't answer (never
    a restart nor a stop: `start` alone, a no-op on a running unit); a cut in the HTTP wait; the
    marker's removal refused once the service answered. Each leaves the marker, with the phase
    `broken` (said once) or, cut, as it was; the next run, the cause gone, finishes the branch.
    #1376: so does the branch of a switch cut between its renames, which puts `.old` back first
    and then is that branch's state, its marker kept (#1363's re-review: unmarked before the
    wait, a cut there left the next run to say `interrupted`, checking nothing), a service that
    exits at once included."""
    marker = host.root / "var/lib/zab-files-update/switch-pending"
    marker.write_text('{"version": 1}')
    if layout == "between them":  # .old and .new, no /opt/zab-files
        host.running.rename(host.root / "opt/zab-files.old")
    host.staged.mkdir()  # before them: the marker, /opt/zab-files and .new
    switch.status(host.paths, {}, "P-9", "switching", "2026-11-22T20:00:00Z")
    said = stop(host, monkeypatch)
    for _ in range(2):
        if said:
            with pytest.raises(switch.Broken, match=said):
                upd.recover(host.paths, host.system)
        else:
            with pytest.raises(SystemExit):
                upd.recover(host.paths, host.system)
        assert marker.exists() and host.system.units[0] == ("start", "zab-files")
        assert host.running.is_dir() and host.staged.is_dir()
        assert not os.path.lexists(host.root / "opt/zab-files.old")
        assert status(host)["phase"] == ("broken" if said else "switching")
    assert len(records(host)) == (1 if said else 0)
    assert not any(u[0] in ("restart", "stop") for u in host.system.units)
    monkeypatch.undo()
    host.system.fail.discard("start")
    assert upd.recover(host.paths, host.system) == "a switch cut before its renames changed nothing"
    assert status(host)["phase"] == "rolled back: cut" and host.system.active["zab-files"]
    assert not marker.exists()
    assert (host.running / "src/zab/__init__.py").read_text() == '__version__ = "0.3.0"\n'


#: A cut found with no marker: the marker the recovery writes, as its own would have, and what
#: the run after it says once the service answers.
NO_MARKER = {
    "a rollback's": ("rollback-pending", "a rollback cut before it was done was finished"),
    "a switch's": ("switch-pending", "a switch cut before its renames changed nothing"),
}


@pytest.mark.parametrize("stop", [_exits_at_once, _no_css, _cut_in_the_http_wait], ids=_stop_id)
@pytest.mark.parametrize("layout", list(NO_MARKER))
def test_a_cut_found_with_no_marker_is_marked_and_kept_so_until_its_service_answers(
    host, monkeypatch, layout, stop
):
    """#1376: the two branches that find a cut with no marker (a switch's or a rollback's renames
    cut by hand, or by a helper from before #1121; the helper's own write theirs first) put
    `.old` back and started or restarted its service, then said `rolled back: cut` whether it
    answered or not. A service that exits at once, or whose `files.css` doesn't answer, is
    `broken` now, said once. Codex round 1 on #1436: each writes the marker its own would have
    first, the switch's then taking the marked branch's steps (the start, `answering`, then the
    marker's removal) and the rollback's `finish_rollback`, so that a run cut in that wait,
    whose phase stays as it was, is finished by the next too, which would otherwise find
    `/opt/zab-files` whole and check nothing. The rollback's restart is its own, one a try, as
    any rollback's; the switch's branch never restarts nor stops."""
    old = host.root / "opt/zab-files.old"
    host.running.rename(old)
    if layout == "a rollback's":  # .failed and .old, no /opt/zab-files
        (old / "zab-files.service.installed").write_text(OLD_UNIT)
        (host.root / "opt/zab-files.failed").mkdir()
        (host.root / "etc/systemd/system/zab-files.service").write_text("[Service]\nnew one\n")
    else:  # .old and .new, no /opt/zab-files
        host.staged.mkdir()
    switch.status(host.paths, {}, "P-9", "done", "2026-11-22T20:00:00Z")
    name, finished = NO_MARKER[layout]
    marker = host.root / "var/lib/zab-files-update" / name
    said = stop(host, monkeypatch)
    for _ in range(2):
        with pytest.raises(switch.Broken if said else SystemExit, match=said or None):
            upd.recover(host.paths, host.system)
        assert marker.exists() and host.running.is_dir() and not old.exists()
        assert status(host)["phase"] == ("broken" if said else "done")
        assert unit(host) == OLD_UNIT  # the saved one, installed again; or the unit unchanged
    assert len(records(host)) == (1 if said else 0)
    content = {"version": 1, "check": "cut", "attempts": 2}  # a try a run
    assert json.loads(marker.read_text()) == (
        content if layout == "a rollback's" else {"version": 1, "step": "renames"})  # fmt: skip
    changed = [u for u in host.system.units if u[0] in ("restart", "stop")]
    assert changed == ([("restart", "zab-files")] * 2 if layout == "a rollback's" else [])
    monkeypatch.undo()
    assert upd.recover(host.paths, host.system) == finished
    assert status(host)["phase"] == "rolled back: cut" and host.system.active["zab-files"]
    assert not marker.exists()
    assert upd.recover(host.paths, host.system) == ""


def test_a_rollback_that_cant_mark_itself_is_broken_not_refused(host, monkeypatch):
    """#1121's review, E1: after the renames, a rollback whose marker can't be written is
    `broken`: the new release runs, and the run said nothing changed."""
    host.system.fail.add("selftest-new")
    real = switch._mark

    def mark(path, data):
        if path.endswith("rollback-pending"):
            raise OSError(28, "No space left on device", path)
        real(path, data)

    monkeypatch.setattr(switch, "_mark", mark)
    found = host.run()
    assert (found["ok"], found["phase"]) == (False, "broken"), found
    assert "the rollback couldn't start: OSError" in found["message"]


def test_a_passing_switch_whose_marker_cant_go_is_broken_not_refused(host, monkeypatch):
    """#1121's review, E1: the switch passed; a marker left would make the next run roll a good
    release back, so the run is `broken`, never `refused`."""
    real = switch._unmark

    def unmark(path):
        if path.endswith("switch-pending"):
            raise OSError(5, "Input/output error", path)
        real(path)

    monkeypatch.setattr(switch, "_unmark", unmark)
    found = host.run()
    assert (found["ok"], found["phase"]) == (False, "broken"), found
    assert "the switch passed, but its marker can't go" in found["message"]


def test_a_cut_inside_the_markers_write_leaves_the_one_before_whole(host, monkeypatch):
    """#1121's review, E3: the property, not the mechanism: a cut while the counting marker's
    bytes are written (json.dump) leaves the marker before readable, and the rollback is
    finished by the next run."""
    host.system.fail.add("selftest-new")
    real = switch.json.dump

    def dump(data, f, **kw):
        if data.get("attempts") == 1:
            f.write('{"vers')  # half of it, then the cut
            f.flush()
            raise SystemExit("cut inside the write")
        real(data, f, **kw)

    monkeypatch.setattr(switch.json, "dump", dump)
    with pytest.raises(SystemExit):
        host.run()
    monkeypatch.undo()
    marker = host.root / "var/lib/zab-files-update/rollback-pending"
    assert json.loads(marker.read_text())["attempts"] == 0  # whole: the write was beside it
    assert upd.recover(host.paths, host.system) == "a rollback cut before it was done was finished"


def test_main_says_the_locks_oserror_and_fails(host, monkeypatch, capsys):
    """#1121's review, E4: main, with no state directory, says why, exits 1, no traceback."""
    shutil.rmtree(host.root / "var/lib/zab-files-update")
    monkeypatch.setattr(upd, "Paths", lambda: host.paths)
    assert upd.main([]) == 1
    assert "zab-files-update/lock: No such file or directory" in capsys.readouterr().err


@pytest.mark.parametrize("failing", [(2, 3), (1,)])
def test_a_rename_that_fails_after_moving_or_whose_put_back_fails_is_broken(
    host, monkeypatch, failing
):
    """#1123's review, F1: the second rename and its put-back both failing, or the first rename
    failing after it moved (its fsync): `broken`, never `refused`; the marker stays, and the
    next run's recovery puts /opt/zab-files back."""
    real, calls = switch._rename, []

    def rename(source, target):
        calls.append(target)
        if len(calls) == 1 and failing == (1,):
            real(source, target)
            raise OSError(5, "Input/output error", target)
        if len(calls) in failing:
            raise OSError(5, "Input/output error", target)
        real(source, target)

    monkeypatch.setattr(switch, "_rename", rename)
    host.run()
    assert status(host)["phase"] == "broken"
    assert (host.root / "var/lib/zab-files-update/switch-pending").exists()
    monkeypatch.undo()
    assert upd.recover(host.paths, host.system) == "a switch cut between its renames was undone"
    assert (host.running / "src/zab/__init__.py").read_text() == '__version__ = "0.3.0"\n'


def test_a_broken_host_whose_directories_are_whole_is_ready_again(host):
    """#1124's re-review, M1: a run that ended `broken` with nothing left to put right (the
    put-back worked, its marker went, the directory's fsync failed) is not broken for good:
    the next run finds /opt/zab-files and no marker, starts the service, and says `ready`."""
    switch.status(host.paths, {}, "P-9", "broken", "2026-11-22T20:00:00Z")
    host.system.invoked["zab-files"] = len(host.system.lines)  # its running invocation's
    host.system.log("zab-files", f"serving the repositories of {ORG}")
    said = upd.recover(host.paths, host.system)
    assert said == "the directories are whole, and zab-files passed its checks"
    assert (status(host)["plan"], status(host)["phase"]) == ("P-9", "ready")
    assert host.system.units == [("start", "zab-files"), ("is-active", "zab-files")]  # checked
    assert upd.recover(host.paths, host.system) == ""  # said once


def test_a_broken_host_whose_service_fails_its_checks_stays_broken(host):
    """#1125's re-review, N1: `ready` only once zab-files passes its checks, not on a start
    alone: a journal that doesn't say it serves the organization keeps it broken."""
    switch.status(host.paths, {}, "P-9", "broken", "2026-11-22T20:00:00Z")
    with pytest.raises(switch.Broken, match="doesn't say it serves"):
        upd.recover(host.paths, host.system)
    assert status(host)["phase"] == "broken"


def _counted(host, monkeypatch) -> None:
    """A rollback whose restart failed, its first try counted, and whose next fails the same."""
    host.system.fail |= {"selftest-new", "rollback"}
    assert host.run()["phase"] == "broken"


def _unit_refused(host, monkeypatch) -> None:
    """The same, and then the unit's own disk, `/etc/systemd/system`, full: the count is
    written on /var first (#1295, P2b)."""
    _counted(host, monkeypatch)
    host.system.fail.discard("rollback")
    real = switch._install

    def install(source, target):
        if target.endswith("/etc/systemd/system/zab-files.service"):
            raise OSError(28, "No space left on device", f"{target}.new")
        real(source, target)

    monkeypatch.setattr(switch, "_install", install)


def _count_refused(host, monkeypatch) -> None:
    """The same, and then /var full: the count can't be written, before anything moves."""
    _counted(host, monkeypatch)
    host.system.fail.discard("rollback")
    real = switch._mark

    def mark(path, data):
        if path.endswith("rollback-pending"):
            raise OSError(28, "No space left on device", f"{path}.new")
        real(path, data)

    monkeypatch.setattr(switch, "_mark", mark)


def _put_back_refused(host, monkeypatch) -> None:
    """A switch cut between its renames, and /opt read-only: its rename back is refused, with no
    rollback begun, so no count (#1305's Codex, P2a)."""
    host.running.rename(host.root / "opt/zab-files.old")
    host.staged.mkdir()
    (host.root / "var/lib/zab-files-update/switch-pending").write_text('{"version": 1}')
    real = switch.os.rename

    def rename(source, target):
        if str(target).endswith("/opt/zab-files"):
            raise OSError(30, "Read-only file system", str(source), None, str(target))
        real(source, target)

    monkeypatch.setattr(switch.os, "rename", rename)


def _other_version(host, monkeypatch) -> None:
    _counted(host, monkeypatch)
    marker = host.root / "var/lib/zab-files-update/rollback-pending"
    marker.write_text('{"version": 2, "check": "x", "attempts": 1}')


def _three_there(host, monkeypatch) -> None:
    for name in ("zab-files.old", "zab-files.new"):
        (host.root / "opt" / name).mkdir()
    (host.root / "var/lib/zab-files-update/switch-pending").write_text('{"version": 1}')


def _none_there(host, monkeypatch) -> None:
    shutil.rmtree(host.running)


def _no_saved_unit(host, monkeypatch) -> None:
    (host.root / "opt/zab-files.old").mkdir()  # a switch's two renames made, nothing saved
    (host.root / "var/lib/zab-files-update/switch-pending").write_text('{"version": 1}')


def _cleanup_refused(host, monkeypatch) -> None:
    """A rollback that passed its checks, and then /var read-only as it removes its markers:
    the count, written before, rose (#1305's Codex, round 2)."""
    _counted(host, monkeypatch)
    host.system.fail.discard("rollback")
    real = switch.os.unlink

    def unlink(path, *args, **kwargs):
        if str(path).endswith("-pending"):
            raise OSError(30, "Read-only file system", str(path))
        real(path, *args, **kwargs)

    monkeypatch.setattr(switch.os, "unlink", unlink)


DISK_FULL = r"^the rollback failed: \[Errno 28\] No space left on device"


@pytest.mark.parametrize(
    ("state", "quoted", "said", "counted"),
    [
        (_counted, "`… the release put back didn't restart`",
         r"^the release put back didn't restart$", True),
        (_unit_refused, "(`No space left on device`, `Read-only file system`). Then the helper "
         "could write the count, and a write after it failed: the rollback's rename in `/opt`, "
         "its unit in `/etc/systemd/system`", DISK_FULL, True),
        (_cleanup_refused, "or the removal of its markers in `/var/lib/zab-files-update` "
         "(#1305's Codex), as the line names it where it can",
         r"^OSError: \[Errno 30\] Read-only file system: '[^']*/var/lib/zab-files-update/"
         r"switch-pending'$", True),
        (_count_refused, "That is `/var`'s, where the count itself couldn't be written",
         DISK_FULL, False),
        (_put_back_refused, "as `/opt`'s refuses a switch's rename put back (`OSError: … "
         "'/opt/zab-files.old' -> '/opt/zab-files'`",
         r"^OSError: \[Errno 30\] Read-only file system: '[^']*/opt/zab-files\.old' -> "
         r"'[^']*/opt/zab-files'$", False),
        (_other_version, "`… is of version …, not 1`", r" is of version 2, not 1$", False),
        (_three_there, "`… don't say which of its steps it made`",
         r" don't say which of its steps it made: nothing was moved$", False),
        (_none_there, "`… is missing, and no cut switch or rollback explains it`",
         r"/opt/zab-files is missing, and no cut switch or rollback explains it$", False),
        (_no_saved_unit, "`… has no saved unit: nothing to roll back to`",
         r"/opt/zab-files\.old has no saved unit: nothing to roll back to$", False),
    ],
    ids=["counted", "unit's disk", "markers' disk", "count's disk", "/opt's disk", "version",
         "which", "missing", "no saved unit"],
)  # fmt: skip
def test_the_readmes_retry_goes_on_only_while_the_count_rises(host, monkeypatch, state, quoted,
                                                              said, counted):  # fmt: skip
    """#1295 (#1243's Codex, P2a and P2b; #1305's Codex, rounds 1 and 2): the README's retry of
    a rollback left `broken` starts the next run only while `rollback-pending`'s `attempts`
    rises. Here, from each state whose run is `broken`: a run that counts its try raises the
    count by one, and the README says to go on (a disk's error there is one written after the
    count: `/opt`'s, `/etc`'s or the markers' removal); every other leaves both markers as they
    were, or none, and the next run says the same, as the README says. Each line the README
    quotes is the helper's."""
    readme = " ".join((ROOT / "workshop/files/README.md").read_text().split())
    assert quoted in readme, quoted
    state_dir = host.root / "var/lib/zab-files-update"

    def markers() -> dict[str, str | None]:
        return {name: (state_dir / name).read_text() if (state_dir / name).exists() else None
                for name in ("switch-pending", "rollback-pending")}  # fmt: skip

    state(host, monkeypatch)
    before = markers()
    lines = []
    for _ in range(2):
        with pytest.raises(switch.Broken) as broken:
            upd.recover(host.paths, host.system)
        assert status(host)["phase"] == "broken"
        lines.append(str(broken.value))
        if counted:
            break
    after = markers()
    if counted:
        count = [json.loads(m["rollback-pending"])["attempts"] for m in (before, after)]
        assert count == [1, 2] and after["switch-pending"] == before["switch-pending"]
    else:
        assert after == before and lines[0] == lines[1], (before, after, lines)
    assert re.search(said, lines[0]), (said, lines[0])


def _switch_cut(host, state_dir) -> None:
    """A switch cut between its renames, its service still up, the status `broken`."""
    host.running.rename(host.root / "opt/zab-files.old")
    host.staged.mkdir()
    (state_dir / "switch-pending").write_text('{"version": 1}')
    switch.status(host.paths, {}, "P-9", "broken", "2026-11-22T20:00:00Z")
    host.system.invoked["zab-files"] = len(host.system.lines)
    host.system.log("zab-files", f"serving the repositories of {ORG}")


WHOLE = "the directories are whole, and zab-files passed its checks"


@pytest.mark.parametrize(
    ("case", "after", "said", "phase"),
    [
        ("rollback marker gone", {}, WHOLE, "ready"),
        ("switch marker gone", {}, WHOLE, "ready"),
        ("put back, /opt not synced", {"switch-pending": '{"version": 1}'},
         "a switch cut before its renames changed nothing", "rolled back: cut"),
        ("first count, the next refused", {"rollback-pending": 0}, None, "broken"),
    ],
)  # fmt: skip
def test_a_run_that_counted_none_is_put_right_or_said_again_by_the_next(
    host, monkeypatch, case, after, said, phase
):
    """#1305's Codex, rounds 1 to 3: the README's retry runs the helper once more after a run
    that counted no try, and stops once a run leaves the markers as it found them and says what
    the one before said. A run that made a step and then failed to sync its directory leaves
    the next to put it right: a rollback that passed its checks, or a cut switch put back, and
    then removed its marker (the next run checks the service and says `ready`), or a cut switch
    put back whose rename's sync failed (the next removes its marker). A rollback whose first
    count, 0, was written and whose next was refused (a /var that filled between them) says
    the same again, its marker as it was: that is where the block stops."""
    state_dir = host.root / "var/lib/zab-files-update"
    if case == "rollback marker gone":
        _counted(host, monkeypatch)
        host.system.fail.discard("rollback")
    elif case == "first count, the next refused":  # both renames made, a saved unit in .old
        host.running.rename(host.root / "opt/zab-files.old")
        (host.root / "opt/zab-files.old" / switch.INSTALLED).write_text(OLD_UNIT)
        host.staged.mkdir()
        host.staged.rename(host.running)
        (state_dir / "switch-pending").unlink(missing_ok=True)
    else:
        _switch_cut(host, state_dir)
    gone = "rollback-pending" if case == "rollback marker gone" else "switch-pending"
    real_sync, real_mark = switch._sync, switch._mark

    def sync(directory):
        went = not (state_dir / gone).exists()
        if case.endswith("gone") and directory == str(state_dir) and went:
            raise OSError(5, "Input/output error")  # os.fsync's, which names no file
        if case == "put back, /opt not synced" and directory == str(host.root / "opt"):
            raise OSError(5, "Input/output error")
        real_sync(directory)

    def mark(path, data):
        if path.endswith("rollback-pending") and data.get("attempts") == 1:
            raise OSError(28, "No space left on device", f"{path}.new")
        real_mark(path, data)

    monkeypatch.setattr(switch, "_sync", sync)
    if case == "first count, the next refused":
        (state_dir / "switch-pending").write_text('{"version": 1}')
        monkeypatch.setattr(switch, "_mark", mark)

    def markers() -> dict[str, object]:
        found = {}
        for name in ("switch-pending", "rollback-pending"):
            if (state_dir / name).exists():
                text = (state_dir / name).read_text()
                found[name] = json.loads(text)["attempts"] if "attempts" in text else text
        return found

    with pytest.raises(switch.Broken) as broken:
        upd.recover(host.paths, host.system)
    assert status(host)["phase"] == "broken"
    first = str(broken.value)
    if case != "first count, the next refused":
        assert first == "OSError: [Errno 5] Input/output error"
        assert markers() == after
    else:
        assert first.startswith("the rollback failed: [Errno 28] No space left on device")
        assert markers() == {"switch-pending": '{"version": 1}', **after}
        with pytest.raises(switch.Broken) as again:  # the same again: the block stops
            upd.recover(host.paths, host.system)
        assert str(again.value) == first
        assert markers() == {"switch-pending": '{"version": 1}', **after}
        return
    monkeypatch.undo()
    assert upd.recover(host.paths, host.system) == said
    assert status(host)["phase"] == phase and markers() == {}
    readme = " ".join((ROOT / "workshop/files/README.md").read_text().split())
    assert f"says `ready` (`… {WHOLE}`)" in readme
