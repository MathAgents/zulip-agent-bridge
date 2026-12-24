"""A30, `!rollout … if-idle` rolls out only idle VMs, under the admission gate (#996; SPEC §7.4.1;
docs/ADMIN.md §7), through `Workshop admin · e2e`, on A4's VMs, which A6 rolled out to the rig's
release candidate, built from the head under test, so they have `zab gate`. After A25, which
leaves `zab-test-a` stopped and `zab-test-b` running; it leaves them as it finds them.

- **Idle: `zab-test-b`.** Once its SSH answers, a gate a cut run left is opened (`GATE_OPEN`),
  its bridge's `MainPID` read, the VM waited for until the first check would pass
  (`not_quiet`: load under 0.4, no zab activity for 11 minutes, no turn, no job, no hold), and
  its gate checked open, then `!rollout <rc> zab-test-b if-idle`: its `push_config.py` step carries
  `--if-idle 10`, its notes `**Only idle VMs**`, no phrase. The apply ends `✅`, `install` `ok`.
  Then the VM: a new `MainPID` (the bridge was stopped and started on the release), the bridge
  active, the Codex daemon's `MainPID` and its unit file's SHA-256 unchanged (#1342: the daemon
  isn't restarted on the updated path either), no gate file, no hold and no restart timer left
  by the run. Its log has one more
  line of a bridge that started with the gate closed and not stale (`KEPT_MARK`), which only
  this run's gate, kept closed from its close to the new bridge's start, gives: a rollout that
  skipped the gate would restart the bridge too.
- **Busy: `zab-test-a`,** started for it if it is stopped, and stopped again after. Once its
  SSH answers, a background job holds it busy, `zab job start --no-report --name e2e-a30-hold
  -- sleep 900` as `agent`: outside any session the job runs unattached, with no report turn
  (SPEC §7.14), and needs no agent signed in. Then `!rollout <rc> zab-test-a if-idle`: `✅`,
  `install` `skipped`, the row's cell `skipped: not idle (…1 background job(s) running…)` (or
  its gate's `not idle once the gate closed (…)`), and `1 VM(s) skipped: …` under the table.
  Then the VM: the same `MainPID`, the bridge active, no gate file, no hold left set, and the
  job's own unit, `zab-job-<its id>.service`, still running. The job is stopped in a
  `finally`, and its unit checked gone.
- **A change to the daemon's inputs: `zab-test-b`** (part 3, #996), quiet again as for the idle
  part, then `!rollout <rc> zab-test-b if-idle raw-log=meta`: `✅`, `install` `skipped`, the
  row's cell `skipped: its Codex daemon's unit would change (…ZAB_CLAUDE_RAW_LOG…)`, the bridge's
  and the Codex daemon's `MainPID`s and the daemon's unit unchanged, and nothing left by the
  run. The plan records `meta` for the row all the same, so a `finally` sends `!rollout <rc>
  zab-test-b raw-log=off`.
- **The report** (#1342): each part's rollout a timing; the notes say how long the idle and
  daemon parts waited for a quiet VM, and what kept its first read from being quiet, and the
  busy row's cell. Each part's clean-up steps are tried whatever the others did; one that fails
  is a `Leftover`, a run problem, and the part's own failure stays its row's (`cleanup.left`,
  #1171; Codex round 6 on #1316).
- **Left to the offline tests:** a message that arrives while the gate is closed, held, then
  answered after the restart (#1060's `test_admission.py`, through the real bridge). The rig's
  agents are never signed in, so a participant's message gets no turn worth waiting for here,
  and the window between the gate's close and the bridge's stop is a second or two.

Reads on the VMs go over the fleet's own pinned SSH from the server (`on_vm`), as `ubuntu`, one
fixed script (`VM_READ`) run as root with the VM's system Python: argument lists only. At most
three instances run (§7): the server and these two.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from typing import Any

import pytest

from e2e.admin.conftest import masked, requires
from e2e.admin.harness import settle
from e2e.admin.harness.chat import table
from e2e.admin.harness.rig import E2E
from e2e.admin.harness.settle import until
from e2e.admin.test_scenarios_2_bot import ip_of, on_vm, talk, vm_state, wait_state
from e2e.admin.test_scenarios_3_late_joiner import room_for, values
from e2e.admin.test_scenarios_4_trust_fix import ssh_answers
from e2e.harness.cleanup import failed_with, left
from zab.jobs import ID_RE, unit

A, B = "zab-test-a", "zab-test-b"
#: The bot's `--if-idle` minutes (`actions.IF_IDLE_MINUTES`), and what A30 waits for before the
#: idle part, with a margin: no zab activity for 11 minutes, and a load under 0.4, not 0.5.
IF_IDLE, QUIET_S, QUIET_LOAD = "10", 660.0, 0.4
#: How long the idle part waits for `zab-test-b` to be quiet: a rollout just before (A25's)
#: raises the 5-minute load for a while.
QUIET_WAIT_S = 1200.0
JOB = "e2e-a30-hold"
_AS_AGENT = "cd / && sudo -u agent -H /home/agent/.local/bin/zab job"
JOB_START = ["sh", "-c", f"{_AS_AGENT} start --no-report --name {JOB} -- sleep 900"]
JOB_STOP = ["sh", "-c", f"{_AS_AGENT} stop {JOB}"]
#: A gate left closed, opened as agent (`zab gate open`), before the idle part's baseline
GATE_OPEN = ["sh", "-c", "cd / && sudo -u agent -H /home/agent/.local/bin/zab gate open"]
#: What a bridge logs when it starts with the gate closed and not stale, and keeps it
#: (`admission.GATE_KEPT`): `VM_READ` counts these lines in its log (Codex rounds 1 and 3). A
#: running bridge never logs it, whereas the old one could log a stale gate's removal.
KEPT_MARK = "Admission gate closed at start: kept"
#: The VM read as one JSON line, as root (`on_vm`'s `ubuntu` with `sudo`): the bridge's
#: `MainPID` and state, the Codex daemon's `MainPID` and its unit's SHA-256 (#1342), the gate
#: file, the hold, the load, `zab status --json` as agent, the background jobs (null when their
#: listing fails), the lines of `KEPT_MARK` in the bridge's log, and whether the rollout's
#: restart timer is set (#1059; null when unread). A fixed literal. The unit is read as
#: push_config.py reads it (`UNIT_READ`, Codex round 8 on #1312), as agent, by the VM's Python
#: in agent's login shell, started as push_config.py starts it (`_SERVICE_ENV`: its profile
#: sees `XDG_RUNTIME_DIR` and the bus too; Codex round 3 on #1342), where `zab service install`
#: writes it (`$XDG_CONFIG_HOME`, set or not; round 1): opened with `O_NOFOLLOW` and
#: `O_NONBLOCK`, then a regular file
#: with one link, at most 64 KiB, beginning with zab's marker, or null; only its digest leaves
#: the VM, and nothing under agent's `~/.codex` is read.
VM_READ = r"""
import glob, json, math, os, pwd, subprocess, time
def run(*argv):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60, cwd="/")
    except (OSError, subprocess.SubprocessError):
        return None, ""
    return done.returncode, done.stdout.strip()
user = ("systemctl", "--user", "--machine=agent@")
code, status = run("sudo", "-u", "agent", "-H", "/home/agent/.local/bin/zab", "status", "--json")
listed, units = run(*user, "list-units", "--all", "--plain", "--no-legend", "zab-job-*")
heal = run(*user, "list-units", "--all", "--plain", "--no-legend", "zab-rollout-heal.timer")
def hold_expiry(path="/run/zab-idle-stop.hold"):
    try:
        text = open(path).read()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        text = ""
    try:
        mtime = os.stat(path).st_mtime
    except FileNotFoundError:
        return None
    except OSError:
        return "unknown"
    try:
        until = float(text.split()[0])
    except (ValueError, IndexError):
        until = math.nan
    if not math.isfinite(until):
        return mtime + 3600
    return min(until, mtime + 24 * 3600)
def found(*marks):
    count = 0
    for name in glob.glob("/home/agent/.local/state/zab/logs/zab.log*"):
        try:
            with open(name, errors="replace") as log:
                count += sum(1 for line in log if any(mark in line for mark in marks))
        except OSError:
            return None
    return count
DIGEST = r'''
import hashlib, os, stat, sys
home = os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config"))
path = os.path.join(home, "systemd/user/codex-app-server.service")
try:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY)
    info, data = os.fstat(fd), b""
    regular = stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if regular and info.st_size <= 65536:
        while len(data) <= 65536 and (chunk := os.read(fd, 65536)):
            data += chunk
except OSError:
    sys.exit()
if len(data) <= 65536 and data.startswith(b"# Managed by zab service install\n"):
    print(hashlib.sha256(data).hexdigest())
'''
def unit_digest():
    try:
        uid = pwd.getpwnam("agent").pw_uid
    except KeyError:
        return None
    bus = [f"XDG_RUNTIME_DIR=/run/user/{uid}",
           f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus"]
    code, out = run("sudo", "-u", "agent", "-H", *bus, "bash", "-lc",
                    'cd / && exec /usr/bin/python3 -I -c "$0"', DIGEST)
    last = out.splitlines()[-1] if out else ""
    hexed = len(last) == 64 and all(c in "0123456789abcdef" for c in last)
    return last if code == 0 and hexed else None
print(json.dumps({
    "now": time.time(),
    "load5": float(open("/proc/loadavg").read().split()[1]),
    "pid": run(*user, "show", "--property=MainPID", "--value", "zab.service")[1],
    "codex_pid": run(*user, "show", "--property=MainPID", "--value",
                     "codex-app-server.service")[1],
    "unit": unit_digest(),
    "active": run(*user, "is-active", "zab.service")[1],
    "gate": os.path.lexists("/home/agent/.local/state/zab/admission.gate"),
    "hold": hold_expiry(),
    "status": json.loads(status.splitlines()[-1]) if code == 0 and status else None,
    "jobs": None if listed != 0 else [w[0] for w in map(str.split, units.splitlines())
                                       if len(w) > 2 and w[2] in ("active", "activating",
                                                                  "deactivating")],
    "kept": found("Admission gate closed at start: kept"),
    "heal": None if heal[0] != 0 else bool(heal[1]),
}))
"""


def read(server: Any, ip: str) -> dict[str, Any]:
    """`VM_READ` on the VM at `ip`."""
    done = on_vm(server, ip, "sudo", "/usr/bin/python3", "-I", "-c", VM_READ)
    assert done.ok, f"the read on {ip}: exit {done.returncode}: {done.stderr.strip()[-300:]}"
    return json.loads(done.stdout.strip().splitlines()[-1])


def held(facts: dict[str, Any]) -> bool:
    """Whether the read finds an idle-stop hold still set. `VM_READ` gives its expiry as
    `idle_stop.read_hold` reads it (Codex round 4; #1387): null for none, a hold that isn't a
    finite number an hour from its mtime, none more than a day from it, and `unknown` when
    its mtime doesn't read, which counts as set. `VM_READ` can't import that on the VM, so its
    `hold_expiry` is a third copy of the rule, which `test_harness_if_idle.py` holds to it."""
    hold = facts.get("hold")
    if hold is None:
        return False
    if type(hold) in (int, float):
        return hold > facts["now"]
    return True


def pid_of(facts: dict[str, Any], slug: str, key: str = "pid") -> int:
    """The bridge's `MainPID`, or with `codex_pid` the Codex daemon's, which must read as a
    positive number (Codex round 4): a failed read is "" both times, which would compare equal."""
    pid, what = facts.get(key, ""), "Codex daemon" if key == "codex_pid" else "bridge"
    assert isinstance(pid, str) and pid.isdigit() and int(pid) > 0, (
        f"{slug}'s {what} MainPID: {pid!r}"
    )
    return int(pid)


def daemon_of(facts: dict[str, Any], slug: str) -> tuple[int, str]:
    """The Codex daemon as the read finds it: its `MainPID` (`pid_of`) and its unit's SHA-256,
    which must have read (#1342: a unit not read is null both times, which would compare
    equal)."""
    unit = facts.get("unit")
    assert isinstance(unit, str) and re.fullmatch(r"[0-9a-f]{64}", unit), (
        f"{slug}'s Codex daemon unit unread: {unit!r}"
    )
    return pid_of(facts, slug, "codex_pid"), unit


def not_quiet(facts: dict[str, Any]) -> list[str]:
    """What would keep `--if-idle 10`'s first check from passing, as far as `VM_READ` sees, with
    a margin (`QUIET_S`, `QUIET_LOAD`). Logins aren't read: the read's own session is one."""
    reasons = []
    if not isinstance(facts.get("load5"), float) or facts["load5"] >= QUIET_LOAD:
        reasons.append(f"load {facts.get('load5')}")
    status = facts.get("status")
    if not isinstance(status, dict):
        reasons.append("zab status unreadable")
    else:
        if status.get("running_turns"):
            reasons.append(f"{len(status['running_turns'])} turn(s) running")
        last = status.get("last_activity")
        if isinstance(last, int | float) and facts["now"] - last < QUIET_S:
            reasons.append(f"zab active {int(facts['now'] - last)} s ago")
    if facts.get("jobs") is None:  # their listing failed (Codex round 3)
        reasons.append("jobs unread")
    elif facts["jobs"]:
        reasons.append(f"{len(facts['jobs'])} job(s) running")
    if held(facts):
        reasons.append("an idle-stop hold")
    return reasons


async def quiet(server: Any, ip: str, notes: list[str], part: str) -> dict[str, Any]:
    """`B`'s read once quiet enough for `--if-idle` (`not_quiet`) and its bridge active, waited
    for up to `QUIET_WAIT_S`. A note says, whatever happened, how long the wait took and what
    kept the first read from being quiet (#1342: a run whose A30 took 930 s couldn't say)."""
    first: list[str] = []

    def look() -> dict[str, Any]:
        facts = read(server, ip)
        if not first:
            first.append(", ".join(not_quiet(facts) + [f"its bridge {facts['active']!r}"]
                                   * (facts["active"] != "active")) or "quiet")  # fmt: skip
        return facts

    ready = lambda f: not not_quiet(f) and f["active"] == "active"  # noqa: E731
    started = settle.clock()  # the time `until` spends
    try:
        return await until(look, ready, what=f"{B} quiet enough for --if-idle",
                           within=QUIET_WAIT_S, every=30)  # fmt: skip
    finally:
        waited = settle.clock() - started
        notes.append(f"{part}: {B} waited for quiet {waited:.0f} s, its first read: "
                     f"{first[0] if first else 'none'}")  # fmt: skip


#: What a clean-up of A30's that failed left (`cleanup.left`).
A30_LEFT = "a VM of A30's running that it found stopped, its job, or zab-test-b's raw-log record"


async def job_gone(server: Any, ip: str, slug: str, job: str, stop: list[str],
                   problems: list[str]) -> None:  # fmt: skip
    """A clean-up step: the job this run started, stopped (`stop`), and its unit checked gone;
    what failed goes to `problems`, for `cleanup.left` (Codex round 6 on #1316, #1171)."""
    try:
        on_vm(server, ip, *stop)
        gone = lambda f: f["jobs"] is not None and job not in f["jobs"]  # noqa: E731
        await until(lambda: read(server, ip), gone,
                    what=f"{job} on {slug} stopped", within=120, every=5)  # fmt: skip
    except (Exception, pytest.fail.Exception) as exc:
        problems.append(f"{job} on {slug}: {failed_with(exc)}")


def interrupted() -> bool:
    """In a clean-up's `finally`: whether an interrupt's cancel is on its way out. A `Leftover`
    raised there replaces it, and has to end the run in its stead (Codex round 1 on #1745)."""
    return isinstance(sys.exc_info()[1], asyncio.CancelledError)


async def as_found(
    t: Any, aws: Any, slug: str, was: str | None, problems: list[str], what: str = A30_LEFT
) -> None:
    """A part's last clean-up step: `slug` stopped again if the part found it stopped (or
    stopping); then what failed, the earlier steps' `problems` with it, is a `Leftover` of `what`
    (`cleanup.left`), the part's own failure its row's (#1171). Called in a `finally` of the
    step before: an interrupt cancels one wait, and the rest is still done (#1430)."""
    try:
        if was in ("stopped", "stopping") and vm_state(aws, slug) in ("pending", "running"):
            await t.run(f"!stop {slug}", phrase=False)
            await wait_state(aws, slug, "stopped")
    except (Exception, pytest.fail.Exception) as exc:
        problems.append(f"{slug}: {failed_with(exc)}")
    finally:
        left(what, problems, stops=interrupted())


def skipped_busy(cell: str) -> bool:
    """A row skipped for the job, by the first check or under the gate (`push_config.py`)."""
    first = cell.startswith("skipped: not idle (")
    gated = cell.startswith("skipped: not idle once the gate closed (")
    return (first or gated) and "background job(s) running" in cell


def job_unit(started: str) -> str:
    """The unit of the job `JOB_START` started, from the id it prints (`zab job start`)."""
    found = re.search(rf"\(id ({ID_RE.pattern})\)", started)
    assert found, f"no job id in `zab job start`'s answer: {started.strip()[-300:]}"
    return unit(found.group(1))


def after_run(facts: dict[str, Any], slug: str) -> None:
    """Whatever the run did: the bridge running, the gate open, no hold left set, and no
    restart timer left (#1059: removed once the run started the bridge, or never set)."""
    assert facts["active"] == "active", f"{slug}'s bridge is {facts['active']!r} after the run"
    assert not facts["gate"], f"{slug}'s admission gate is still closed after the run"
    assert not held(facts), f"{slug}'s idle-stop hold is still set: {facts['hold']!r}"
    heal = facts.get("heal")
    assert heal is False, f"{slug}'s restart timer is left set, or unread: {heal!r}"


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A30")
@requires("launched", "provisioned", "rolled_out")
async def test_a30_an_idle_vm_is_rolled_out_under_its_gate(
    scenario, tester, rigged, server, aws, nonce
):
    """The idle part: the bridge started again on the release, under its gate, and the Codex
    daemon left running, its `MainPID` and its unit's SHA-256 unchanged (#1342: the other half
    of part 3's property, on the updated path)."""
    t = talk(tester, rigged, E2E.name, f"e2e-A30-idle-{nonce}")
    was = vm_state(aws, B)  # A7 can leave it stopped (or stopping): so again after (rounds 3, 5)
    try:
        await room_for(t, aws, running=(B,), beside=(A,))
        ip = ip_of(server, B)
        await ssh_answers(server, ip)  # EC2's `running` comes before sshd (Codex round 2)
        # a gate a cut run left is opened first, so that only this run's close gives the log
        # line the part reads (Codex round 2)
        assert on_vm(server, ip, *GATE_OPEN).ok, f"`zab gate open` on {B} failed"
        # its bridge active too: one still starting is skipped by the run (Codex round 6)
        before = await quiet(server, ip, scenario.notes, "idle")
        assert not before["gate"], f"{B}'s admission gate is closed before the run"
        daemon = daemon_of(before, B)
        started = time.monotonic()
        plan, text = await t.run(f"!rollout {rigged.release} {B} if-idle", phrase=False)
        scenario.timing("idle: rollout with if-idle", time.monotonic() - started)
        (push,) = [c.split() for c in plan.commands if "push_config" in c]
        assert values(push, "--if-idle") == [IF_IDLE], push
        assert "**Only idle VMs**" in plan.text, "the plan's note (#996)"
        rows = {r["participant"]: r for r in table(text, "participant")}
        assert rows[B]["install"] == "ok", rows[B]
        after = read(server, ip)
        assert pid_of(after, B) != pid_of(before, B), "the bridge wasn't started again"
        assert daemon_of(after, B) == daemon, "the Codex daemon was restarted, or its unit changed"
        after_run(after, B)
        gated(before, after)
    finally:
        await as_found(t, aws, B, was, [])


def gated(before: dict[str, Any], after: dict[str, Any]) -> None:
    """Codex rounds 1 and 3: the gate was closed through the run. A new `MainPID` and no gate
    file after it would hold without `gate_check` too, since every release rollout restarts the
    bridge. But the bridge the service step starts logs `KEPT_MARK` only when it finds the gate
    closed and not stale. The baseline had no gate, and only a close makes one, so that is this
    run's gate, still in place at the new start. Not stale then, it was never stale before, so
    the old bridge never removed it, and no turn was admitted before the stop. A run whose stop
    and install took over 5 minutes finds it stale, and fails here: run the part again."""
    was, now = before.get("kept"), after.get("kept")
    assert isinstance(was, int) and isinstance(now, int), f"the bridge's log unread: {was}, {now}"
    assert now > was, "the new bridge never found the gate closed: it wasn't closed for the stop"


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A30")
@requires("launched", "provisioned", "rolled_out")
async def test_a30_a_busy_vm_is_skipped_and_left_alone(
    scenario, tester, rigged, server, aws, nonce
):
    t = talk(tester, rigged, E2E.name, f"e2e-A30-busy-{nonce}")
    was = vm_state(aws, A)
    job, ip = "", ""  # its unit, once started: this part's alone is checked (Codex round 1)
    try:  # its start too, under the clean-up (Codex round 4)
        await room_for(t, aws, running=(A,), beside=(B,))
        ip = ip_of(server, A)
        await ssh_answers(server, ip)  # EC2's `running` comes before sshd (Codex round 1)
        started = on_vm(server, ip, *JOB_START)
        assert started.ok, f"the job: exit {started.returncode}: {started.stderr.strip()[-300:]}"
        job = job_unit(started.stdout)
        before = read(server, ip)
        assert job in (before["jobs"] or ()), f"{job} doesn't run on {A}: {before['jobs']}"
        started = time.monotonic()
        _, text = await t.run(f"!rollout {rigged.release} {A} if-idle", phrase=False)
        scenario.timing("busy: rollout with if-idle", time.monotonic() - started)
        rows = {r["participant"]: r for r in table(text, "participant")}
        scenario.notes.append(f"busy: {A}'s cell: {masked(rows.get(A, {}).get('failures', '?'))}")
        assert rows[A]["install"] == "skipped", rows[A]
        assert skipped_busy(rows[A]["failures"]), rows[A]["failures"]
        assert re.search(r"^1 VM\(s\) skipped: nothing was installed there;", text, re.M), text
        after = read(server, ip)
        assert pid_of(after, A) == pid_of(before, A), "the bridge of a busy VM was restarted"
        assert job in (after["jobs"] or ()), f"{job} ended during the rollout: {after['jobs']}"
        after_run(after, A)
    finally:  # each step tried whatever the other did (`as_found`; Codex round 6 on #1316)
        problems: list[str] = []
        try:
            if job:  # this run's alone: a job of an earlier one is left (Codex round 2)
                await job_gone(server, ip, A, job, JOB_STOP, problems)
        finally:
            await as_found(t, aws, A, was, problems)  # the fleet as it was found


def skipped_daemon(cell: str) -> bool:
    """A row skipped for a change to its Codex daemon's `raw-log` (`push_config.codex_stays`)."""
    return cell.startswith("skipped: its Codex daemon's unit would change (") and (
        "ZAB_CLAUDE_RAW_LOG" in cell.partition(")")[0]
    )


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A30")
@requires("launched", "provisioned", "rolled_out")
async def test_a30_a_change_to_the_daemons_inputs_is_skipped(
    scenario, tester, rigged, server, aws, nonce
):
    """Part 3 (#996): `raw-log=meta` puts `ZAB_CLAUDE_RAW_LOG` in the Codex daemon's
    environment, which the service install would restart it for, so an idle VM is skipped
    before its gate. A6 left both rows `off`; the plan records `meta` for the row all the same,
    so a forced `!rollout … raw-log=off` in a `finally` puts the record back (its daemon's unit
    unchanged, it restarts the bridge alone)."""
    t = talk(tester, rigged, E2E.name, f"e2e-A30-daemon-{nonce}")
    was, sent = vm_state(aws, B), False
    try:
        await room_for(t, aws, running=(B,), beside=(A,))
        ip = ip_of(server, B)
        await ssh_answers(server, ip)
        before = await quiet(server, ip, scenario.notes, "daemon")
        daemon = daemon_of(before, B)
        sent, started = True, time.monotonic()
        plan, text = await t.run(f"!rollout {rigged.release} {B} if-idle raw-log=meta",
                                 phrase=False)  # fmt: skip
        scenario.timing("daemon: rollout with if-idle raw-log=meta", time.monotonic() - started)
        (push,) = [c.split() for c in plan.commands if "push_config" in c]
        assert values(push, "--if-idle") == [IF_IDLE], push
        meta = values(push, "--claude-raw-log") == ["meta"]
        assert meta or f"{B}:raw-log=meta" in values(push, "--row-setting"), push
        rows = {r["participant"]: r for r in table(text, "participant")}
        assert rows[B]["install"] == "skipped", rows[B]
        assert skipped_daemon(rows[B]["failures"]), rows[B]["failures"]
        # where it answers now, read again: a VM named by its instance has another address
        # after any restart since the first read (#917), which its pin would refuse, never
        # reach another VM (the step 2b notes of #1327's review), as A6's `df` reads it
        after = read(server, ip_of(server, B))
        assert pid_of(after, B) == pid_of(before, B), "the bridge was restarted"
        assert daemon_of(after, B) == daemon, "the Codex daemon was restarted, or its unit changed"
        after_run(after, B)
    finally:  # each step tried whatever the other did (`as_found`)
        problems: list[str] = []
        try:
            if sent:  # the row's record back to A6's `off`
                await t.run(f"!rollout {rigged.release} {B} raw-log=off", phrase=False)
        except (Exception, pytest.fail.Exception) as exc:
            problems.append(f"{B}'s raw-log=off: {failed_with(exc)}")
        finally:
            await as_found(t, aws, B, was, problems)
