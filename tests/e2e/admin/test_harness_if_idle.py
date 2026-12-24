"""A30's readers, offline (#996): its VM read run against stand-ins for `sudo` and `systemctl`,
its wait for a quiet VM, its reading of a hold, and of the skipped row that `push_config.py`
itself renders."""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
import time

import pytest

from e2e.admin import test_scenarios_4_without_interrupting as a30
from e2e.admin.harness.chat import table
from e2e.harness.config import CHECKOUT
from zab.core import admission

sys.path.insert(0, str(CHECKOUT / "workshop" / "admin"))
import idle_stop
import push_config as pc  # the workshop scripts' own directory, as their tests have it

NOW = 1_800_000_000.0
#: The Codex daemon's unit on a VM, where `zab service install` writes it (`pc.UNIT_READ`)
UNIT = "/home/agent/.config/systemd/user/codex-app-server.service"


def facts(**changes) -> dict:
    """A read of a quiet VM, but for `changes`."""
    status = {"sessions": [], "running_turns": [], "last_activity": NOW - 3600}
    out = {"now": NOW, "load5": 0.05, "pid": "4242", "active": "active", "gate": False,
           "hold": None, "status": status, "jobs": [], "heal": False}  # fmt: skip
    return {**out, **changes}


def test_the_vm_read_runs_with_the_systems_python(tmp_path):
    """`VM_READ` as the VM runs it (`python3 -I -c`), `sudo` and `systemctl` stood in for, and
    the load, the hold and the bridge's log read from this test's files, never this machine's
    (Codex round 1): one JSON line with each fact."""
    (tmp_path / "loadavg").write_text("0.10 0.20 0.30 1/100 4242\n")
    logs = tmp_path / "logs"
    logs.mkdir()
    stale = "Admission gate stale (closed 400 s ago): opened"  # the old bridge's: never counted
    lines = [json.dumps({"msg": m}) for m in (admission.GATE_KEPT, "a turn", stale)]
    (logs / "zab.log").write_text("\n".join(lines[:2]) + "\n")
    (logs / "zab.log.1").write_text(lines[2] + "\n" + lines[0] + "\n")  # a rotated one too
    # the unit's read in a plain shell, by this Python, its path in the environment, whatever
    # it holds (Codex round 2): no login profile of this machine's, and agent's uid 4242
    login = ('"bash", "-lc"', '"sh", "-c"')
    python = ("exec /usr/bin/python3 -I", 'exec "$TEST_PYTHON" -I')
    uid = ('pwd.getpwnam("agent").pw_uid', "4242")
    assert all(a30.VM_READ.count(old) == 1 for old, _ in (login, python, uid))
    script = (
        a30.VM_READ.replace("/proc/loadavg", str(tmp_path / "loadavg"))
        .replace("/run/zab-idle-stop.hold", str(tmp_path / "no-hold"))
        .replace("/home/agent/.local/state/zab/logs", str(logs))
        .replace(*login)
        .replace(*python)
        .replace(*uid)
    )
    assert script.count(str(tmp_path)) == 3  # each of the VM's paths replaced
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    # `-u agent -H <assignments> sh -c …`: the unit's read, run as it is, with the environment
    # it is given, which is logged (Codex round 3: `push_config._SERVICE_ENV`'s)
    (bin_ / "sudo").write_text(
        '#!/bin/sh\ncase "$4" in *=*) shift 3; echo "$1 $2" >> "$SUDO_LOG"; exec env "$@";; esac\n'
        "echo 'noise from the login shell'\n"
        'echo \'{"running_turns": [{"session_id": 1}], "last_activity": 123.5}\'\n'
    )
    (bin_ / "systemctl").write_text(
        '#!/bin/sh\ncase "$*" in\n'
        '  *list-units*zab-job-*) [ -z "$JOBS_FAIL" ] || exit 1\n'
        '                echo "zab-job-0a1b.service loaded active running x"\n'
        '                echo "zab-job-0c2d.service loaded failed failed x" ;;\n'
        '  *list-units*zab-rollout-heal*) [ -z "$HEAL_SET" ] || echo "zab-rollout-heal.timer" ;;\n'
        "  *MainPID*) echo 4242 ;;\n"
        "  *is-active*) echo active ;;\n"
        "esac\n"
    )
    for tool in bin_.iterdir():
        tool.chmod(0o755)

    home, sudo_log = tmp_path / "home", tmp_path / "sudo.log"  # agent's, never this machine's

    def vm_read(**env) -> dict:
        done = subprocess.run(  # noqa: S603 - this module's own fixed script
            [sys.executable, "-I", "-c", script], capture_output=True, text=True, timeout=60,
            env={"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(home),
                 "TEST_PYTHON": sys.executable, "SUDO_LOG": str(sudo_log), **env},
        )  # fmt: skip
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout.strip().splitlines()[-1])

    read = vm_read()
    assert read["status"] == {"running_turns": [{"session_id": 1}], "last_activity": 123.5}
    assert (read["pid"], read["codex_pid"], read["active"]) == ("4242", "4242", "active")
    assert read["unit"] is None  # no unit
    bus = "XDG_RUNTIME_DIR=/run/user/4242 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/4242/bus"
    assert sudo_log.read_text() == bus + "\n"  # agent's login shell as push_config.py starts it
    assert bus.replace("4242", "$uid") in pc._SERVICE_ENV
    assert read["jobs"] == ["zab-job-0a1b.service"]  # the failed one doesn't run
    assert (read["load5"], read["hold"], read["kept"], read["heal"]) == (0.2, None, 2, False)
    assert isinstance(read["gate"], bool)
    assert a30.not_quiet(read) == ["1 turn(s) running", "1 job(s) running"]
    # Codex round 3: a listing that fails is unread, never "no job"; a timer left is seen
    read = vm_read(JOBS_FAIL="1", HEAL_SET="1")
    assert read["jobs"] is None and read["heal"] is True
    assert a30.not_quiet(read) == ["1 turn(s) running", "jobs unread"]
    # a hold that isn't a number counts for an hour from its mtime, as idle stop's read_hold
    # has it: two hours old, it has expired (Codex round 4)
    garbled = tmp_path / "no-hold"
    garbled.write_text("garbled\n")
    old = time.time() - 7200
    os.utime(garbled, (old, old))
    read = vm_read()
    assert read["hold"] == pytest.approx(old + 3600) and not a30.held(read)
    # #1342: the Codex daemon's unit, by its SHA-256, read as push_config.py reads it (Codex
    # round 8 on #1312), where agent's `XDG_CONFIG_HOME` puts it, set or not (Codex round 1):
    # zab's own unit alone; a link, a second link to the file, a file without zab's marker or
    # over 64 KiB, a FIFO, read as none, and nothing of them sent
    unit, decoy = home / ".config" / UNIT.partition("/.config/")[2], tmp_path / "decoy"
    unit.parent.mkdir(parents=True)
    marked = pc.UNIT_MARKER.encode() + b"[Service]\nExecStart=/home/agent/.local/bin/codex\n"
    unit.write_bytes(marked)
    assert vm_read()["unit"] == hashlib.sha256(marked).hexdigest()
    xdg = tmp_path / "xdg"
    assert vm_read(XDG_CONFIG_HOME=str(xdg))["unit"] is None  # not ~/.config's, then
    (xdg / "systemd" / "user").mkdir(parents=True)
    (xdg / "systemd" / "user" / unit.name).write_bytes(marked + b"# its own\n")
    there = hashlib.sha256(marked + b"# its own\n").hexdigest()
    assert vm_read(XDG_CONFIG_HOME=str(xdg))["unit"] == there
    decoy.write_bytes(marked)
    cases = {
        "a link": lambda: unit.symlink_to(decoy),
        "a second link": lambda: os.link(decoy, unit),
        "no marker": lambda: unit.write_bytes(b"[Service]\nExecStart=/bin/true\n"),
        "over 64 KiB": lambda: unit.write_bytes(marked + b"#" * 65536),
        "a FIFO": lambda: os.mkfifo(unit),
    }
    for case, make in cases.items():
        unit.unlink()
        make()
        done = vm_read()
        assert done["unit"] is None, case
        assert "ExecStart" not in json.dumps(done), case


def test_the_unit_is_read_where_and_as_push_config_reads_it():
    """#1342: `VM_READ`'s unit is the one push_config.py reads on the VM: the same lines find
    it, from agent's environment in its login shell (Codex round 1), and it takes the same
    marker and bound (`UNIT_READ`)."""
    where = [line for line in pc.UNIT_READ.splitlines() if line.startswith(("home =", "path ="))]
    assert len(where) == 2 and all(line in a30.VM_READ for line in where), where
    assert '"sudo", "-u", "agent", "-H", *bus, "bash", "-lc"' in a30.VM_READ
    assert pc.UNIT_MARKER.replace("\n", "\\n") in a30.VM_READ
    assert f"info.st_size <= {pc.UNIT_READ_MAX}" in a30.VM_READ and "O_NOFOLLOW" in a30.VM_READ
    assert ".codex" not in a30.VM_READ  # nothing under agent's ~/.codex is read


def test_the_daemon_is_its_pid_and_its_units_digest():
    """#1342: part 1 compares both, each of which must have read: a unit not read is null
    both times, which would compare equal."""
    digest = "0" * 63 + "1"
    assert a30.daemon_of(facts(codex_pid="77", unit=digest), a30.B) == (77, digest)
    for unit in (None, "", "f" * 63):
        with pytest.raises(AssertionError, match="Codex daemon unit unread"):
            a30.daemon_of(facts(codex_pid="77", unit=unit), a30.B)
    with pytest.raises(AssertionError, match="Codex daemon MainPID"):
        a30.daemon_of(facts(codex_pid="", unit=digest), a30.B)


async def test_the_wait_for_quiet_is_noted_whatever_happens(monkeypatch):
    """#1342: how long a part waited for a quiet VM, and what kept its first read from being
    quiet, in the notes, also when the wait ends in a failure."""
    from e2e.admin.harness import settle

    reads = iter([facts(load5=0.62, active="activating"), facts(), facts()])
    monkeypatch.setattr(a30, "read", lambda server, ip: next(reads))
    clock = [0.0]
    monkeypatch.setattr(settle, "clock", lambda: clock[0])

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(settle, "sleep", sleep)
    notes: list[str] = []
    found = await a30.quiet("server", "ip", notes, "idle")
    assert found == facts()
    assert notes == ["idle: zab-test-b waited for quiet 30 s, its first read: load 0.62, its "
                     "bridge 'activating'"]  # fmt: skip
    monkeypatch.setattr(a30, "read", lambda server, ip: facts(jobs=None))
    with pytest.raises(AssertionError, match="quiet enough"):
        await a30.quiet("server", "ip", notes, "daemon")
    assert notes[-1] == "daemon: zab-test-b waited for quiet 1200 s, its first read: jobs unread"


def test_the_marks_are_what_the_bridge_logs():
    """`KEPT_MARK`, which `VM_READ` counts, is the start's line (`admission.GATE_KEPT`), which
    only a starting bridge logs; never the stale gate's, which the old one could log too (Codex
    round 3)."""
    assert admission.GATE_KEPT.startswith(a30.KEPT_MARK) and a30.KEPT_MARK in a30.VM_READ
    assert "stale" not in a30.VM_READ.split('"kept"')[1].splitlines()[0]


def test_the_gate_was_closed_through_the_run():
    """Codex round 1: a line more of a bridge that started with the gate closed, or nothing."""
    a30.gated(facts(kept=0), facts(kept=1))
    for was, now in ((1, 1), (None, 1), (0, None)):
        with pytest.raises(AssertionError):
            a30.gated(facts(kept=was), facts(kept=now))


def test_the_job_is_known_by_its_own_unit():
    """Codex round 1: the part checks the unit of the job it started, from the id `zab job
    start` prints, never any job of the VM."""
    started = "Started background job `e2e-a30-hold` (id 0a1b2c3d4e5f).\nIts log: …\n"
    assert a30.job_unit(started) == "zab-job-0a1b2c3d4e5f.service"
    with pytest.raises(AssertionError, match="no job id"):
        a30.job_unit("Background job `e2e-a30-hold` failed within 5 s.")


@pytest.mark.parametrize(
    ("changes", "reasons"),
    [
        ({}, []),
        ({"load5": 0.4}, ["load 0.4"]),
        ({"status": None}, ["zab status unreadable"]),
        ({"status": {"running_turns": [{}], "last_activity": None}}, ["1 turn(s) running"]),
        ({"status": {"running_turns": [], "last_activity": NOW - 600}}, ["zab active 600 s ago"]),
        ({"jobs": ["zab-job-1.service"]}, ["1 job(s) running"]),
        ({"jobs": None}, ["jobs unread"]),  # their listing failed (Codex round 3)
        ({"hold": NOW + 60}, ["an idle-stop hold"]),
    ],
)
def test_quiet_means_the_first_check_would_pass_with_a_margin(changes, reasons):
    assert a30.not_quiet(facts(**changes)) == reasons


def test_the_vm_read_reads_a_hold_as_idle_stop_does(tmp_path):
    """#1387: `VM_READ`'s own copy of `idle_stop.read_hold`, over damaged and over-long holds."""
    source = a30.VM_READ[a30.VM_READ.index("def hold_expiry") : a30.VM_READ.index("def found")]
    names = {"os": os, "math": math}
    exec(source, names)  # noqa: S102 - this repository's own fixed text
    hold = tmp_path / "hold"
    assert names["hold_expiry"](str(hold)) is idle_stop.read_hold(str(hold)) is None
    for text in (b"", b"?", b"\xff", b"nan", b"inf", b"-inf", b"1e308", b"18000", b"-5",
                 f"{NOW + 86401:.0f}".encode(), f"\n{NOW + 60:.0f} x\n1\n".encode()):  # fmt: skip
        hold.write_bytes(text)
        os.utime(hold, (NOW, NOW))
        assert names["hold_expiry"](str(hold)) == idle_stop.read_hold(str(hold)), text
    assert names["hold_expiry"](str(hold / "x")) == "unknown"  # there, or not: it can't say


def test_a_hold_left_set_is_one_not_yet_expired_or_unreadable():
    """The expiry `VM_READ` gives as `read_hold` reads it (Codex round 4): none, a time, or
    `unknown` when neither the hold nor its mtime reads, which counts as set."""
    assert not a30.held(facts()) and not a30.held(facts(hold=NOW - 1))
    assert a30.held(facts(hold=NOW + 3600)) and a30.held(facts(hold="unknown"))


def test_a_pid_must_read_as_a_positive_number():
    """Codex round 4: a failed `MainPID` read is "" both times, which would compare equal."""
    assert a30.pid_of(facts(), a30.A) == 4242
    for pid in ("", "0", "n/a"):
        with pytest.raises(AssertionError, match="bridge MainPID"):
            a30.pid_of(facts(pid=pid), a30.A)
        with pytest.raises(AssertionError, match="Codex daemon MainPID"):  # part 3's (#996)
            a30.pid_of(facts(codex_pid=pid), a30.A, "codex_pid")
    assert a30.pid_of(facts(codex_pid="77"), a30.A, "codex_pid") == 77


@pytest.mark.parametrize(
    ("skipped", "busy"),
    [
        ("not idle (1 background job(s) running; load 0.62)", True),
        ("not idle once the gate closed (1 background job(s) running)", True),
        ("not idle (1 turn(s) running)", False),
        (pc.NO_GATE, False),  # an rc without the gate: never this scenario's pass
    ],
)
def test_the_busy_row_as_push_config_renders_it(skipped, busy):
    result = pc.VmResult(slug=a30.A, host="203.0.113.5", skipped=skipped)
    (row,) = table(pc.render([result]), "participant")
    assert row["install"] == "skipped"
    assert a30.skipped_busy(row["failures"]) is busy


def test_the_daemon_row_as_push_config_renders_it():
    """Part 3 (#996): the row skipped for `raw-log`, read from the table push_config renders,
    and no other skip."""
    skipped = f"its Codex daemon's unit would change (ZAB_CLAUDE_RAW_LOG): {pc.DAEMON_RESTARTS}"
    for text, daemon in ((skipped, True), (skipped.replace("ZAB_CLAUDE_RAW_LOG", "PATH"), False),
                         ("not idle (1 turn(s) running)", False)):  # fmt: skip
        result = pc.VmResult(slug=a30.B, host="203.0.113.7", skipped=text)
        (row,) = table(pc.render([result]), "participant")
        assert row["install"] == "skipped" and a30.skipped_daemon(row["failures"]) is daemon


def test_after_the_run_names_what_was_left():
    a30.after_run(facts(), a30.B)
    for changes, said in (({"active": "inactive"}, "bridge"), ({"gate": True}, "gate"),
                          ({"hold": NOW + 60}, "hold"), ({"heal": True}, "timer"),
                          ({"heal": None}, "timer")):  # fmt: skip
        with pytest.raises(AssertionError, match=said):
            a30.after_run(facts(**changes), a30.B)


def test_the_job_commands_are_fixed_argument_lists():
    """The job's start and stop, as `agent`, from `/`: no Zulip text, the name the bot's rules
    take (`zab.jobs.NAME_RE`), no report turn; and the bot's minutes."""
    from zab.admin.actions import IF_IDLE_MINUTES
    from zab.jobs import NAME_RE

    assert NAME_RE.fullmatch(a30.JOB) and a30.IF_IDLE == str(IF_IDLE_MINUTES)
    assert a30.JOB_START[:2] == ["sh", "-c"] and "--no-report" in a30.JOB_START[2]
    assert a30.JOB_STOP[2].endswith(f"zab job stop {a30.JOB}")
    assert a30.GATE_OPEN[:2] == ["sh", "-c"] and a30.GATE_OPEN[2].endswith("zab gate open")
