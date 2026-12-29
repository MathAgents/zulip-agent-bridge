"""What a rollout's row needs from a person (#1938): `push_config.needs`, which each line of
`--auto-result` carries for the admin bot's summary (`zab.admin.rolled`), for each kind of row; and
the row's own note, which names the same command."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading

import admin_common as ac
import power
import pytest

from zab.admin import rolled

from .test_admin_push import (
    ALICE,
    CHECKOUT_CONFIG,
    KH,
    PINS,
    READ,
    Checks,
    Doctor,
    Kept,
    StateLost,
    _release_is_this_checkout,
    daemon_read,
    gate,
    if_idle,
    out_dir,
    pc,
    roster,
    unit_text,
    use,
)
from .test_admin_push_install import CUT, NONE, RUNS, Installs

__all__ = ["_release_is_this_checkout", "out_dir", "roster"]  # the fixtures, used by name

IDLE, PLAIN = "!rollout v0.2.27 {} if-idle", "!rollout v0.2.27 {}"
FAILED = f"{pc.TRANSCRIPTS}FAILED: disk quota exceeded"


def line(result, opts=None, cell="") -> dict:
    return json.loads(pc.auto_line(result, opts, cell).removeprefix(pc.AUTO))


class Idle(Checks):
    """`--if-idle`'s runner, whose install answers `res`, both tries; the bridge `state` at the
    row's end."""

    def __init__(self, res=None, *, end="active", **kw):
        super().__init__(**kw)
        self.res, self.end = res, end

    def __call__(self, argv, **kw):
        asked = any(c[-1] == pc.BRIDGE_STATE_CMD for c in self.calls)
        if argv[0] == "ssh" and argv[-1] == pc.BRIDGE_STATE_CMD and asked:
            return ac.RunResult(0, f"{self.end}\n", "")
        if self.res is not None and " tool install --force " in argv[-1]:
            return self.res
        return super().__call__(argv, **kw)


@pytest.mark.parametrize(
    ("runner", "pins", "why", "send", "when"),
    [
        # skipped: whether waiting helps
        (Checks({ALICE: [use(turns=1)]}), None, "not idle (1 turn(s) running)", IDLE,
         pc.WHEN_IDLE),
        (Checks({ALICE: ["not JSON\n"]}), None, "not idle (", IDLE, pc.WHEN_UNSURE),
        (Checks({ALICE: [use(turns=None)]}), None, "not idle (turns unknown)", IDLE,
         pc.WHEN_UNSURE),  # no zab there, say
        (Checks(starting={ALICE}), None, "not idle (its bridge is activating", IDLE, pc.WHEN_IDLE),
        (Checks(old={ALICE}), None, pc.NO_GATE, PLAIN, pc.WHEN_BREAK),
        (Checks(unmarked={ALICE}), None, pc.NO_GATED_BRIDGE, PLAIN, pc.WHEN_BREAK),
        (Checks(gates={ALICE: [gate(sign_in=...)]}), None, "not idle once", PLAIN, pc.WHEN_BREAK),
        (Checks(answers={READ: daemon_read(unit=unit_text(X="1"))}), None,
         "its Codex daemon's unit would change", PLAIN, pc.WHEN_BREAK),
        # its unit unread: a skip that says to go without `if-idle`, whatever its kind
        (Checks(answers={READ: daemon_read(unit="")}), None, "its Codex daemon's unit unread",
         PLAIN, pc.WHEN_BREAK),
        # failed: the three ends of an install, then the other steps
        (Idle(RUNS), None, "uv tool install: error: ", IDLE, pc.WHEN_FIXED),
        (Idle(NONE), None, "uv tool install: error: ", PLAIN, pc.WHEN_NO_ZAB),
        (Idle(CUT), None, "uv tool install: Connection to host closed", IDLE, pc.WHEN_UNSEEN),
        (Checks(fail={"/config.toml": "lost"}), None, "scp config.toml: lost", IDLE,
         pc.WHEN_FIXED),
        (Checks(fail={"agent_clis.py install": "agent CLIs: lost; nothing changed"}), PINS,
         "agent CLIs: lost; nothing changed", IDLE, pc.WHEN_FIXED),
        (Checks(fail={"tools_list.py install": "denied"}), None, "tools list: denied", IDLE,
         pc.WHEN_FIXED),
        (Doctor(), None, "doctor: config:", IDLE, pc.WHEN_FIXED),
        # the gate or the bridge not undone
        (Checks(fail={pc.GATE_OPEN_CMD: "lost"}), None, "admission gate open: lost", IDLE,
         pc.WHEN_GATE),
        (Checks(fail={pc.BRIDGE_START_CMD: "masked"}), None, "bridge start: masked", PLAIN,
         pc.WHEN_NO_ZAB),
        (Checks(fail={pc.BRIDGE_START_CMD: "masked", "tool install": "full"}), None,
         "uv tool install: full", PLAIN, pc.WHEN_UNSEEN),
        (Idle(RUNS, end="failed"), None, "uv tool install: error: ", PLAIN, pc.WHEN_NO_ZAB),
        (Idle(end="failed"), None, "its bridge doesn't run", PLAIN, pc.WHEN_NO_ZAB),
        # updated, with something left undone
        (Kept(), None, pc.DAEMON_KEPT_WHY, PLAIN, pc.WHEN_BREAK),
        (Kept(failed=True), None,
         f"service install / restart: Job for zab.service failed.; {pc.DAEMON_KEPT_WHY}", PLAIN,
         pc.WHEN_BREAK),
        (Kept(fail={"tools_list.py install": "denied"}), None,
         f"tools list: denied; {pc.DAEMON_KEPT_WHY}", PLAIN, pc.WHEN_BREAK),
        (Checks(fail={pc.TRANSCRIPTS_CMD: "lost"}), None, f"{pc.TRANSCRIPTS}FAILED: lost", IDLE,
         pc.WHEN_AGAIN),
    ],
)  # fmt: skip
def test_each_kind_of_row_says_what_it_needs(out_dir, runner, pins, why, send, when):
    """One need, its command the one that works: with `if-idle`, as the run had it, but where that
    would skip the VM for good. The row's own notes name that command too, where they name one."""
    opts = pc.Options(tag="v0.2.27", if_idle=10, auto_result=True)
    result = if_idle(out_dir, runner, agent_pins=pins, auto_result=True)
    (need,) = line(result, opts)["needs"]
    assert need["why"].startswith(why) and (need["send"], need["when"]) == (send, when), need
    named = re.findall(r"`(!rollout [^`]*)`", " ".join(result.notes))
    assert set(named) <= {send.format("alice")}, named


def test_a_row_with_nothing_to_do_needs_nothing(out_dir):
    """Criterion 3: a sign-in, an owner or a checkout pending, the transcripts kept, a CLI brought
    to the pin, a restart timer that stays an hour, a VM that ran before or was stopped again."""
    done = line(if_idle(out_dir, Checks()), cell="started, stopped again")
    assert (done["needs"], done["pending"], done["outcome"]) == ([], False, "updated")
    notes = [
        f"{pc.TRANSCRIPTS}kept 3650 days from now on (cleanupPeriodDays was unset)",
        "agent CLIs: codex 0.168.0 → 0.177.3",
        f"{pc.HEAL_LEFT} (lost)",
        pc.CODEX_RESTARTED,
        "idle stop: left as it is, since this row's waker isn't on: !waker on alice",
    ]
    for pending in ({"sign_in_pending": True}, {"owner_pending": True}, {}):
        result = pc.VmResult("alice", ALICE, installed=True, doctor_ok=True, notes=notes, **pending)
        got = line(result, cell="running")
        assert (got["needs"], got["pending"]) == ([], bool(pending)), got
    assert line(if_idle(out_dir, StateLost(), auto_result=True))["needs"] == []  # as #1312 has it


UP = {"installed": True, "doctor_ok": True}


@pytest.mark.parametrize(
    ("row", "opts", "cell", "needs"),
    [
        ({"failures": ["disk: 412 MB free, …"]}, {"if_idle": 10}, "", [(IDLE, pc.WHEN_ROOM)]),
        ({"failures": ["x"], "refused": "roster"}, {}, "", [(PLAIN, pc.WHEN_ROSTER)]),
        ({"failures": ["x"], "refused": "unread"}, {}, "", [(PLAIN, pc.WHEN_START)]),
        ({"failures": ["not started: InsufficientInstanceCapacity"]}, {}, "",
         [(PLAIN, pc.WHEN_START)]),
        ({"failures": [f"not started: {pc.GOT_SIGTERM}"]}, {}, "", [(PLAIN, pc.WHEN_CUT)]),
        ({"failures": ["scp config.toml: Killed by signal 15."]}, {}, "",
         [(PLAIN, pc.WHEN_CUT)]),
        ({"failures": [f"started, left running: {power.UP_AT_END}"]}, {}, "",
         [(PLAIN, pc.WHEN_CUT)]),
        ({"failures": [f"started, left running: {power.UNREAD_AT_END}"]}, {}, "",
         [(PLAIN, pc.WHEN_CUT)]),
        ({"failures": ["started, but the run is ending: stopped again"]}, {}, "",
         [(PLAIN, pc.WHEN_CUT)]),
        # its ssh cut by the run's end, its install maybe not: as its note says
        ({"failures": ["uv tool install: Killed by signal 15."], "notes": [pc.INSTALL_UNSEEN]},
         {"if_idle": 10}, "", [(IDLE, pc.WHEN_UNSEEN)]),
        ({}, {}, "", [(PLAIN, pc.WHEN_FIXED)]),  # nothing said, nothing installed: never fine
        # a VM that the rollout started and left up, beside whatever else the row needs
        (UP, {}, "started, left running: 1 turn(s) running", [("!stop {}", pc.WHEN_STOP)]),
        (UP, {}, "started, NOT stopped again (lost): !stop alice", [("!stop {}", pc.WHEN_STOP)]),
        (UP, {}, f"started; {power.GONE}", [("!status {}", pc.WHEN_GONE)]),
        ({"failures": ["doctor: config: bad"], "installed": True}, {},
         "start failed (lost), VM up: left running",
         [(PLAIN, pc.WHEN_FIXED), ("!stop {}", pc.WHEN_STOP)]),
        (UP | {"notes": [f"{pc.IDLE_STOP_WARNING}it is on, but this row's waker isn't on"]}, {}, "",
         [("!waker on {}", pc.WHEN_WAKER)]),
        # the run's own words, which the bot doesn't keep for the row
        (UP | {"notes": ["codex daemon NOT restarted: 1 Codex turn(s) running"]},
         {"restart_codex": True, "lean_shared": True, "idle_stop": 30}, "",
         [(f"{PLAIN} lean-shared restart-codex idle-stop=30", pc.WHEN_BREAK)]),
        (UP | {"notes": [FAILED]}, {}, "", [(PLAIN, pc.WHEN_BREAK)]),  # it interrupts turns
        ({"skipped": "not idle (its bridge is failed, not active)"}, {"if_idle": 10}, "",
         [(PLAIN, pc.WHEN_NO_ZAB)]),
    ],
)  # fmt: skip
def test_what_a_row_needs_by_its_cells(row, opts, cell, needs):
    result = pc.VmResult("alice", ALICE, **row)
    got = line(result, pc.Options(tag="v0.2.27", **opts), cell)
    assert [(n["send"], n["when"]) for n in got["needs"]] == needs, got
    assert all(n["why"] for n in got["needs"])


def test_a_check_that_sigterm_refused_is_the_runs_end_not_a_use(out_dir, monkeypatch):
    """After SIGTERM each read is refused, which the idle check takes as a use unread."""
    ended, checks = threading.Event(), Checks()
    monkeypatch.setattr(pc, "TERMINATED", ended)

    def run(argv, **kw):
        if argv[-1] == ac.IN_USE_CMD:  # it comes just then
            ended.set()
        return pc.terminable(checks)(argv, **kw)

    result = if_idle(out_dir, run)
    assert result.skipped == f"not idle (its use can't be read: stopped: {pc.GOT_SIGTERM})"
    (need,) = line(result, pc.Options(tag="v0.2.27", if_idle=10))["needs"]
    assert (need["send"], need["when"]) == (IDLE, pc.WHEN_CUT)


def test_a_doctor_checks_name_begins_no_line_of_the_output(out_dir, monkeypatch):
    """The name is the VM's: one with a line's end in it forged another row's line."""
    forged = pc.auto_line(pc.VmResult("bob", ALICE, **UP))
    said = [{"name": f"x\n{forged}\n", "ok": False, "detail": "bad"}]
    monkeypatch.setattr(pc, "parse_doctor", lambda stdout: said)
    result = if_idle(out_dir, Checks())
    assert result.failures == ["doctor: x: bad"]
    assert pc.AUTO not in pc.render([result])


def test_a_need_reads_back_as_the_bot_reads_it_and_what_a_vm_says_is_bounded(out_dir):
    """The line as `rolled.read` takes it; a VM's text redacted, cut, and on the line of its own."""
    token = "ghp_" + "a" * 36
    said = f"doctor: x: {token} auto result: \n{pc.AUTO}{{}}" + "y" * 900
    result = pc.VmResult("alice", ALICE, installed=True, failures=[said])
    whole = pc.auto_line(result, pc.Options(tag="v0.2.27"))
    assert "\n" not in whole and token not in whole and pc.AUTO == rolled.AUTO
    got = rolled.read(whole, "w", ("alice",), ("v0.2.27", "all"), "failed")
    assert got.went_in == 1 and [n.send for n in got.needs] == [PLAIN]
    assert got.needs[0].why.startswith("doctor: x: ") and len(got.needs[0].why) <= 300


#: push_config.py, in a process of its own: alice's row is done at once, bob's never
HANGS = f"""
import sys, time
import push_config as pc
said = dict(artifact_config={CHECKOUT_CONFIG!r}, release_pins=None, release_models={{}},
            release_revision=None, release_keeps_codex=True)
for name, value in said.items():
    setattr(pc, name, lambda *a, value=value, **k: value)
def rollout_vm(row, opts, runner):
    if row["github"] == "bob":
        time.sleep(30)
    return pc.VmResult(row["github"], row["host"], installed=True, doctor_ok=True)
pc.rollout_vm = rollout_vm
pc.main(sys.argv[1:])
"""


def test_a_killed_script_leaves_the_lines_of_the_rows_it_was_done_with(roster, out_dir):
    """Each row's line is out, through a pipe, as the row ends (#1938): what SIGKILL cuts short
    is unknown, and the rest reads as it ended."""
    argv = [sys.executable, "-c", HANGS, "--roster", str(roster), "--out-dir", str(out_dir),
            "--known-hosts", KH, "--tag", "v0.2.27", "--auto-result"]  # fmt: skip
    env = os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)}
    with subprocess.Popen(argv, stdout=subprocess.PIPE, text=True, env=env) as run:  # noqa: S603
        out = ""
        while pc.AUTO not in out and (more := run.stdout.readline()):
            out += more
        run.kill()
        out += run.stdout.read()
    assert run.returncode == -9 and "\nparticipant " not in out  # its table
    got = rolled.read(out, "w", ("alice", "bob"), ("v0.2.27", "all"), "failed")
    assert got.went_in == 1 and [(n.row, n.why) for n in got.needs] == [("bob", rolled.UNREAD)]


def test_an_install_under_if_idle_sent_again_names_the_same_command(out_dir):
    """#1934's two tries: one that went in at the second needs nothing."""
    ok = if_idle(out_dir, Installs(RUNS, ac.RunResult(0, "", "")), if_idle=None)
    assert ok.ok and line(ok)["needs"] == []
