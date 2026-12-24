"""`harness/hold.py`, offline: BOOTSTRAP's blocks as the scenario takes them, the check's lines
held equal to the sources', and the script that reads the hold's files run here against a state
directory a real bot's locks hold (A10's hold parts; #1337)."""

from __future__ import annotations

import ast
import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from e2e.admin import test_scenarios_2_hold as holds
from e2e.admin.harness import hold
from zab.admin import inflight, librestart, planning
from zab.admin.plans import PlanStore

ROOT = Path(__file__).resolve().parents[3]
TEXT = hold.BOOTSTRAP.read_text(encoding="utf-8")


def strings(path: Path) -> set[str]:
    """Every string constant of the module at `path`, adjacent literals joined as Python joins
    them."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }


def test_the_lines_are_the_checks_and_deploy_shs():
    said = strings(ROOT / "src/zab/admin/inflight.py")
    for line in (hold.HELD, hold.LEGACY, hold.NOT_QUIET):
        assert f"{line}\n" in said, line
    assert hold.INTERRUPTED in said
    other = [
        s for s in said if s.startswith("The bots hold every workshop's approvals for another")
    ]
    assert other == ["The bots hold every workshop's approvals for another check's restart, until "]
    assert hold.REFUSED == inflight.REFUSED and hold.busy("P-7") == planning.restart_busy("P-7")
    deploy = (ROOT / "workshop/adminserver/deploy.sh").read_text(encoding="utf-8")
    assert hold.REFUSED_HOLD.removeprefix("deploy.sh: ") in deploy
    assert hold.REFUSED_PLAN.removeprefix("deploy.sh: ") in deploy
    assert hold.OTHER.search(
        "The bots hold every workshop's approvals for another check's restart, until 06:10:48Z: "
        "nothing was asked; run this again after their restart, or after that time."
    )
    assert hold.waiting("P-4", "zab-admin-e2e").search(
        "Approvals held; waiting for P-4, applying on zab-admin-e2e's bot (!protect) for 3 min to "
        "end (--wait)."
    )


def test_the_blocks_are_bootstraps_own():
    """§13.4's restart after an in-band upgrade, and §16 step 2: one each, as typed, then as the
    deployer's shell hands them to `ssh`, with §16's `T` and `F` expanded."""
    restart = hold.remote(hold.in_band_restart(TEXT))
    assert restart == (
        "sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -m zab.admin.inflight "
        "--hold --wait 900 >/dev/null &&\n    sudo systemctl restart zab-admin-bot.service"
    )
    typed = hold.secret_install(TEXT)
    install = hold.remote(typed, T="/tmp/tmp.AbC123", F="e2e-decoy-n1")  # noqa: S108
    assert install.startswith(
        "sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -m zab.admin.inflight "
        "--hold --none-planned --wait 900 >/dev/null &&"
    )
    staged = "/tmp/tmp.AbC123/new /etc/zab-admin/secrets/e2e-decoy-n1.tmp.AbC123 &&"  # noqa: S108
    assert staged in install
    assert install.rstrip().endswith("sudo systemctl restart zab-admin-bot.service")
    assert "$" not in install.replace("$F", "").replace("${T", "")  # nothing left to expand


def test_the_state_script_reads_the_hold_files_and_their_locks(tmp_path):
    """`STATE`, run here as the server runs it (`python3 -I -c`), against a state directory
    whose store and bot's locks this process holds."""
    store = PlanStore(tmp_path / "state.db", ttl_minutes=10, floor=0)
    holds = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(tmp_path))))
    try:
        holds.capable()
        (tmp_path / "hold-request").write_text(json.dumps({"version": 1, "id": "r", "until": 9}))
        holds._answer("r", True)
        store.hand("zab-admin-e2e", 4)

        def run() -> hold.State:
            done = subprocess.run(  # noqa: S603 - this module's script
                [sys.executable, "-I", "-c", hold.STATE, str(tmp_path)],
                capture_output=True, text=True, check=True,
            )  # fmt: skip
            return hold.State(**json.loads(done.stdout))

        found = run()
        assert found.request == {"version": 1, "id": "r", "until": 9} and found.answered
        assert found.answer == {"version": 1, "id": "r", "held": True}
        assert (found.answer_live, found.capable, found.marks) == (True, True, True)
        assert found.handed == [["zab-admin-e2e", 4]]
    finally:
        holds.close()
        store.close()
    found = run()
    assert (found.answer_live, found.capable, found.marks) == (False, False, False)
    (tmp_path / "hold-request").unlink()
    assert run().request is None and not run().answered


def test_since_reads_systemds_time():
    assert hold.since("Mon 2026-12-07 06:10:48 UTC\n") == 1796623848.0


def test_the_interrupt_names_zab_admins_check_alone():
    """`INTERRUPT` signals only a process `zab-admin` runs whose command line has the check's
    `--hold`: never this command's own `sudo` or shell, which are root's."""
    assert hold.INTERRUPT[:6] == ["sudo", "pkill", "-INT", "-u", "zab-admin", "-f"]
    pattern = hold.INTERRUPT[-1]
    line = " ".join([*hold.INFLIGHT, "--hold", "--wait", "600"])
    assert re.search(pattern, line) and not re.search(pattern, "zab.admin.inflight --wait 0")


@pytest.mark.parametrize("name", ["hold-request", "hold-answer", "hold.capable"])
def test_the_names_are_the_bots(name):
    assert name in (librestart.HOLD_REQUEST, librestart.HOLD_ANSWER, librestart.HOLD_CAPABLE)
    assert f'"{name}"' in hold.STATE


def test_a_bot_never_running_reads_as_none(tmp_path):
    done = subprocess.run(  # noqa: S603 - this module's script
        [sys.executable, "-I", "-c", hold.STATE, str(tmp_path)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    found = hold.State(**json.loads(done.stdout))
    assert (found.request, found.answer, found.capable, found.marks, found.handed) == (
        None, None, None, None, []
    )  # fmt: skip
    assert not os.listdir(tmp_path)  # nothing made there


def test_a_state_db_before_the_marks_reads_none_and_a_locked_one_fails(tmp_path):
    """#1359's Codex: a `state.db` with no `handed` table, a release's before #1321, reads as
    no marks; a read that fails otherwise, here a database locked past the script's wait, is an
    error, never "no marks"."""
    import sqlite3

    db = sqlite3.connect(tmp_path / "state.db")
    db.execute("CREATE TABLE plans (id INTEGER)")
    db.commit()
    script = [sys.executable, "-I", "-c", hold.STATE.replace("timeout=10", "timeout=0.1"),
              str(tmp_path)]  # fmt: skip
    done = subprocess.run(script, capture_output=True, text=True, check=True)  # noqa: S603
    assert hold.State(**json.loads(done.stdout)).handed == []
    db.execute("BEGIN EXCLUSIVE")
    try:
        locked = subprocess.run(script, capture_output=True, text=True, check=False)  # noqa: S603
    finally:
        db.rollback()
        db.close()
    assert locked.returncode != 0 and "database is locked" in locked.stderr, locked.stderr[-300:]


def test_the_state_is_read_as_zab_admin_never_root(tmp_path):
    """#1359's Codex, round 4: `STATE` runs as `zab-admin`, the files' owner, never as root, who
    would follow a link a `zab-admin` process left there; a read that fails is an error."""
    calls = []

    def as_admin(*argv, timeout):
        calls.append(argv)
        done = subprocess.run(  # noqa: S603 - this module's script, here against tmp_path
            [sys.executable, *argv[1:-1], str(tmp_path)], capture_output=True, text=True
        )
        return SimpleNamespace(returncode=done.returncode, stdout=done.stdout, stderr=done.stderr)

    def run(*_a, **_k):
        raise AssertionError("read through Server.run, as its login user or root")

    server = SimpleNamespace(as_admin=as_admin, run=run)
    assert hold.state(server).request is None
    assert calls == [("python3", "-I", "-c", hold.STATE, hold.VAR)]
    server.as_admin = lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="denied")
    with pytest.raises(RuntimeError, match="denied"):
        hold.state(server)


def test_expires_reads_the_stores_own_expiry_as_zab_admin(tmp_path, monkeypatch):
    """#1457's Codex: A10's `taken_again` holds an `expired` answer to the expiry the store
    keeps, to the second: `EXPIRES`, run here as the server runs it, against a real store, as
    `zab-admin` (`as_admin`)."""
    from zab.admin.plans import PlanStore

    store = PlanStore(tmp_path / "state.db", ttl_minutes=2, floor=0, clock=lambda: 1000.0)
    try:
        plan = store.begin(workshop="harvard-2026", bot=901, requester=7, command="!stop alice")
        with store.db:  # its expiry as the store keeps it, in the store's own schema
            store.db.execute("UPDATE plans SET expires = ? WHERE id = ?", (1120.5, plan.id))
        want = 1120.5
    finally:
        store.close()
    calls = []

    def as_admin(*argv, timeout):
        calls.append(argv)
        return subprocess.run(  # noqa: S603 - this repository's script, its own arguments
            [sys.executable, *argv[1:]], capture_output=True, text=True, check=False
        )

    server = SimpleNamespace(as_admin=as_admin)
    assert hold.expires(server, f"P-{plan.id}", str(tmp_path)) == want
    assert hold.expires(server, "P-999", str(tmp_path)) is None
    assert calls[0][:3] == ("python3", "-I", "-c")


def test_kept_waits_for_the_expiry_the_bot_writes_after_its_send(monkeypatch):
    """#1457's review, B1 (#1457's Codex, round 4): `Talk.request` returns once Zulip shows the
    approval message, and the bot writes the plan's expiry only when that message's send
    returns, so a first read can find it NULL. `kept` reads it every second until it is there,
    and A10's `kept_expiry` waits through it; one never written is a `TimeoutError` after
    `within`. A fake clock and sleep: milliseconds."""
    clock = [0.0]

    async def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(hold.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(hold.asyncio, "sleep", sleep)

    def server(*said: str) -> SimpleNamespace:
        reads = iter(said)

        def as_admin(*argv, timeout):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout=next(reads, ""), stderr="")

        return SimpleNamespace(as_admin=as_admin)

    calls: list = []
    assert asyncio.run(hold.kept(server("", "1120.5\n"), "P-7")) == 1120.5
    assert len(calls) == 2 and calls[0][-1] == "7" and clock[0] == 1
    calls.clear()
    with pytest.raises(TimeoutError, match="P-7's expiry is still unset in the store after 30 s"):
        asyncio.run(hold.kept(server(), "P-7"))
    assert len(calls) == 30 and clock[0] == 1 + 30  # none once its 30 s are up (#1503's Codex)
    calls.clear()
    plan = SimpleNamespace(id="P-7", text="**P-7** · `!stop alice` · expires 1970-01-01 00:18 UTC")
    assert asyncio.run(holds.kept_expiry(server("", "", "1120.5\n"), plan)) == 1120.5
    assert len(calls) == 3


@pytest.mark.parametrize("which", ["kept", "answered", "said", "restarted"])
def test_a_slow_read_never_carries_a_poll_past_its_time(monkeypatch, which):
    """#1462 item 13 (#1457's Codex): each read of a poll is given only what is left of its
    `within`, never its own 60 s or more, so a slow SSH read can't return a result after it; one
    cut by that timeout is the poll's `TimeoutError`, not a read's error. Here every read takes
    7 s of a fake clock, and fails, as `ssh_runner` does (exit 124), when given less. A fake
    clock and sleep: milliseconds."""
    clock, given, boot = [0.0], [], "Mon 2026-12-07 06:10:48 UTC"

    async def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(hold.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(hold.asyncio, "sleep", sleep)

    def read(timeout, out=""):
        given.append(timeout)
        if timeout < 7:
            clock[0] += timeout
            return SimpleNamespace(returncode=124, stdout="", stderr=f"timed out after {timeout} s")
        clock[0] += 7
        return SimpleNamespace(returncode=0, stdout=out, stderr="")

    def checked(done, check):  # `Server.run`: a `RemoteError`, a RuntimeError, unless check=False
        if check and done.returncode:
            raise RuntimeError(done.stderr)
        return done

    idle = json.dumps(vars(hold.State(None, None, None, None, None, [])))
    server = SimpleNamespace(
        as_admin=lambda *argv, timeout: read(timeout, idle if which == "answered" else ""),
        run=lambda argv, timeout, check=True: checked(read(timeout, boot), check),
    )
    polls = {
        "kept": lambda: hold.kept(server, "P-7"),
        "answered": lambda: hold.answered(server, within=30),
        "said": lambda: hold.said(server, "/tmp/log", re.compile("never"), within=30),  # noqa: S108
        "restarted": lambda: hold.restarted(server, hold.since(boot), within=30, every=1),
    }
    with pytest.raises(TimeoutError):
        asyncio.run(polls[which]())
    assert clock[0] == 30, (clock[0], given)  # on main: 31, each read given 60 s
    assert given == [30, 22, 14, 6], given  # what was left at each read: 7 s and a pause apart


def test_a_wait_for_a_worker_thread_comes_out_of_the_reads_time(monkeypatch):
    """#1503's Codex: the time left is taken in the worker thread, as the read starts, so a wait
    for a thread (4 s here, every time) comes out of the read's own timeout, never on top of it;
    and no read starts once the time is up. Before, it was taken before the wait: reads given
    30, 18 and 6 s, and the poll ended at 34 s. A fake clock and sleep, as above."""
    clock, given = [0.0], []

    async def sleep(seconds):
        clock[0] += seconds

    async def to_thread(function, *args):
        clock[0] += 4  # every thread busy for 4 s
        return function(*args)

    monkeypatch.setattr(hold.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(hold.asyncio, "sleep", sleep)
    monkeypatch.setattr(hold.asyncio, "to_thread", to_thread)

    def as_admin(*argv, timeout):
        given.append(timeout)
        clock[0] += min(timeout, 7)  # 7 s a read, cut (exit 124) when given less
        return SimpleNamespace(returncode=124 if timeout < 7 else 0, stdout="", stderr="")

    with pytest.raises(TimeoutError):
        asyncio.run(hold.kept(SimpleNamespace(as_admin=as_admin), "P-7"))
    assert (clock[0], given) == (30, [26, 14, 2])
    given.clear()
    clock[0] = 0.0
    with pytest.raises(TimeoutError):  # the time up while the worker waited: no read at all
        asyncio.run(hold.kept(SimpleNamespace(as_admin=as_admin), "P-7", within=3))
    assert (clock[0], given) == (4, [])

    def slow_start(*argv, timeout):  # a process that took 0.15 s to start, not in its timeout
        given.append(timeout)  # (#1503's Codex, round 2), then found the expiry
        clock[0] += timeout + 0.15
        return SimpleNamespace(returncode=0, stdout="1120.5\n", stderr="")

    clock[0] = 0.0
    with pytest.raises(TimeoutError):  # found after the time: it counts for nothing
        asyncio.run(hold.kept(SimpleNamespace(as_admin=slow_start), "P-7", within=10))
    assert (clock[0], given) == (10.15, [6])


#: ssh's lines for a connection reset at the banner, before the command ran: `Vm.call` retries it
#: (test_harness_vm's RETRIED["banner reset"])
BANNER_RESET = (
    "kex_exchange_identification: read: Connection reset by peer\n"
    "Connection reset by 198.51.100.4 port 22\n"
)


def test_a_connect_failure_inside_the_bound_is_read_again(monkeypatch):
    """#1503's review, B1: a read given only what is left of `within` may be too short for
    `Vm.call`'s own connect retry (it needs 21 s, and `withdrawn`'s reads get 15 s at most), so a
    read that fails at the connect, before `within`, is read again at the poll's next turn, as
    main's reads, given their own 60 s, had it retried. Through a real `Server` and `Vm`, a fake
    runner and a fake clock: `withdrawn`, given 15 s, returns after one banner reset, where
    5ab2e2ac raised it after one read. A failure after the command ran is still the read's own
    error, at once; connect failures until the time is up are the poll's `TimeoutError`, from
    the last one. And `withdrawn`'s own 30 s (#1503's re-review, B2) leave room for a connect that
    runs into ssh's 15 s ConnectTimeout, the pause and a read: it returns at 16.3 s, where
    37896195's 15 s ended at the failed connect, a `TimeoutError`."""
    from e2e.admin.harness.server import Server
    from e2e.harness.vm import Result

    clock, calls, answers = [0.0], [], []
    idle = json.dumps(vars(hold.State(None, None, None, None, None, [])))

    def runner(argv, timeout, input=None):
        calls.append(round(timeout, 2))
        answer = answers.pop(0) if answers else Result(0, idle, "")
        if callable(answer):
            return answer(timeout)
        clock[0] += 0.3
        return answer

    def timed_out(timeout):  # a connect that runs into ssh's ConnectTimeout (vm.py's 15 s)
        clock[0] += 15
        return Result(255, "", "ssh: connect to host 198.51.100.4 port 22: Connection timed out\n")

    async def sleep(seconds):
        clock[0] += seconds

    async def inline(function, *args):
        return function(*args)

    def pause(seconds):  # `Vm.call`'s own pause before its retry
        clock[0] += seconds

    rig = SimpleNamespace(ssh_key=Path("/nonexistent/key"), known_hosts=Path("/nonexistent/kh"))
    server = Server("198.51.100.4", rig, runner=runner, log=lambda line: None)
    server.vm.clock, server.vm.sleep = (lambda: clock[0]), pause
    monkeypatch.setattr(hold.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(hold.asyncio, "sleep", sleep)
    monkeypatch.setattr(hold.asyncio, "to_thread", inline)

    answers[:] = [Result(255, "", BANNER_RESET)]
    assert asyncio.run(hold.withdrawn(server, within=15)).request is None
    assert calls == [15.0, 13.7]  # read again after the pause, inside its 15 s
    clock[0], calls[:] = 0.0, []
    answers[:] = [Result(1, "", "sudo: a password is required\n")]  # after the command ran
    with pytest.raises(RuntimeError, match="a password is required"):
        asyncio.run(hold.withdrawn(server, within=15))
    assert calls == [15.0]
    clock[0], calls[:] = 0.0, []
    answers[:] = [Result(255, "", BANNER_RESET)] * 100
    with pytest.raises(TimeoutError, match="the hold's request is still there") as cut:
        asyncio.run(hold.withdrawn(server, within=15))
    assert isinstance(cut.value.__cause__, hold.ReadFailed) and clock[0] <= 15
    clock[0], calls[:] = 0.0, []
    answers[:] = [timed_out]  # B2: then a read that answers
    assert asyncio.run(hold.withdrawn(server)).request is None
    assert (calls, round(clock[0], 2)) == ([30.0, 14.0], 16.3)  # one more read, in its 30 s


def test_a_pause_never_carries_a_poll_past_its_time(monkeypatch):
    """#1503's review, N1: the pause between two reads is capped at what is left of `within`,
    so a poll whose time ends during a pause ends then, not up to `every` later. Here `every`
    is 2 s and `within` 3 s, reads take no time on a fake clock: reads at 0 and 2 s, a pause of
    1 s, then the time is up, at 3 s; with a pause of `every`, it ended at 4 s."""
    clock, reads = [0.0], []

    async def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(hold.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(hold.asyncio, "sleep", sleep)

    def read(left):
        reads.append(clock[0])

    with pytest.raises(TimeoutError, match="never"):
        asyncio.run(hold.poll(read, lambda _: False, lambda _: "never", within=3, every=2))
    assert (reads, clock[0]) == ([0.0, 2.0], 3.0)


def test_logged_keeps_the_blocks_lines_and_its_status(tmp_path):
    """`LOGGED`: the block's standard error is in the file while it runs, and on the script's own
    after it, with the block's exit status and its standard output untouched."""
    log = tmp_path / "log"
    block = f'echo said >&2; test -s "{log}" && echo seen; exit 7'
    done = subprocess.run(  # noqa: S603 - this module's script
        ["bash", "-c", hold.LOGGED, "bash", str(log), block],  # noqa: S607
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert (done.returncode, done.stdout, done.stderr) == (7, "seen\n", "said\n")
    assert log.read_text() == "said\n"


def test_said_waits_for_the_line_and_says_what_it_read():
    reads = iter(["", "Approvals held; waiting for a request\n", "x"])
    seen = []

    def run(argv, check, timeout):
        seen.append((argv, check))
        return SimpleNamespace(stdout=next(reads))

    server = SimpleNamespace(run=run)
    line = re.compile(r"^Approvals held; waiting for ", re.MULTILINE)
    found = asyncio.run(hold.said(server, "/tmp/log", line, every=0))  # noqa: S108
    assert found.startswith("Approvals held") and len(seen) == 2
    assert seen[0] == (["cat", "--", "/tmp/log"], False)  # noqa: S108
    server = SimpleNamespace(run=lambda argv, check, timeout: SimpleNamespace(stdout="other\n"))
    with pytest.raises(TimeoutError, match="other"):  # what it read last
        asyncio.run(hold.said(server, "/tmp/log", line, within=0.2, every=0.05))  # noqa: S108


def test_deploy_shs_refusal_follows_its_prompt_on_the_same_line():
    """#1359's live run (20261207T081522Z-a4df343b, `a10-hold-deploy.log`, line 11). Answered from
    the harness's pipe, `deploy.sh`'s confirmation isn't echoed, so the other check's line follows
    the prompt on the same line. `DEPLOY_OTHER` matches it there and at a line's start. `OTHER`
    stays strict, for a block's own output."""
    said = (
        "Type v0.2.27rc41 to deploy it to zab-test-admin, which runs v0.2.27rc40: The bots hold "
        "every workshop's approvals for another check's restart, until 09:06:21Z: nothing was "
        "asked; run this again after their restart, or after that time.\n"
        "deploy.sh: the bots' hold for the restart was refused, or ended before it (above): "
        "nothing was deployed. Deploy again as that line says\n"
    )
    assert hold.DEPLOY_OTHER.search(said) and hold.REFUSED_HOLD in said
    assert not hold.OTHER.search(said)
    alone = said.split("v0.2.27rc40: ", 1)[1]
    assert hold.OTHER.search(alone) and hold.DEPLOY_OTHER.search(alone)
    assert not hold.DEPLOY_OTHER.search(f"deploy.sh: {alone}")  # after the prompt alone
    assert not hold.DEPLOY_OTHER.search(said.replace("that time.\n", "that time. More\n"))
    deploy = (ROOT / "workshop/adminserver/deploy.sh").read_text(encoding="utf-8")
    assert 'printf \'Type %s to %s: \' "$V" "$1" >&2' in deploy  # `PROMPT`, as confirm() says
    assert 'confirm "$what"' in deploy


def test_the_busy_answers_are_the_documents_and_the_bots():
    """#1356 item 12 (the review's N1): the restart's busy answer is ADMIN §2.4 step 6's, written
    here, so that a change of the bot's wording fails offline as well as live. The answer with no
    hold, while a plan applies, is planning.py's, piece by piece (the review's N3)."""
    admin = (ROOT / "docs/ADMIN.md").read_text(encoding="utf-8")
    assert f"``{hold.BUSY.format(plan='P-<n>')}``" in admin
    assert hold.busy("P-7") == planning.restart_busy("P-7")
    said = strings(ROOT / "src/zab/admin/planning.py")
    for piece in ("busy: P-", " is applying", " expires."):
        assert piece in said, piece
    assert ". Nothing was recorded: send the approval again once it is done, before " in said
    assert hold.applying_busy("P-4", "P-5") == (
        "busy: P-4 is applying. Nothing was recorded: send the approval again once it is done, "
        "before P-5 expires."
    )


def test_the_waiting_and_other_check_patterns_match_inflights_own_lines():
    """The review's N8: the patterns, against lines built of `inflight.py`'s own pieces (its
    `line()` for the plan), so that a change of either tail fails here, not first on the rig."""
    from zab.admin.plans import APPLYING

    said = strings(ROOT / "src/zab/admin/inflight.py")
    head, tail = "Approvals held; waiting for ", " to end (--wait).\n"
    assert head in said and tail in said
    now = 1_000.0
    plan = inflight.line(inflight.Flight(4, "zab-admin-e2e", "protect", APPLYING, now - 180), now)
    assert hold.waiting("P-4", "zab-admin-e2e").search(f"{head}{plan}{tail}")
    assert not hold.waiting("P-5", "zab-admin-e2e").search(f"{head}{plan}{tail}")
    rest = ": nothing was asked; run this again after their restart, or after that time.\n"
    assert rest in said
    other = (
        "The bots hold every workshop's approvals for another check's restart, until 09:06:21Z"
        f"{rest}"
    )
    assert hold.OTHER.search(other) and hold.DEPLOY_OTHER.search(other)


def test_remote_fails_on_a_name_the_block_doesnt_get():
    """The review's N5: `remote` runs `bash -u`, so a variable a block names that the part
    doesn't set fails here, never expands to nothing in a root command."""
    staging = "/tmp/tmp.abcdefghij"  # noqa: S108 - a name, never made
    assert hold.remote("install $T/new /x", T=staging) == f"install {staging}/new /x"
    with pytest.raises(subprocess.CalledProcessError):
        hold.remote("install $T/new /x")


def test_restarted_and_granted_wait_for_the_bots_next_start():
    """#1356 item 9's waits: `restarted` once systemd's start time passes the one before;
    `granted` once a running bot answers the request `held` (its answer's lock held), never on
    the old answer a killed bot left."""
    times = iter(["Mon 2026-12-07 06:10:48 UTC\n"] * 2 + ["Mon 2026-12-07 06:11:00 UTC\n"])
    server = SimpleNamespace(run=lambda argv, timeout: SimpleNamespace(stdout=next(times)))
    before = hold.since("Mon 2026-12-07 06:10:48 UTC")
    assert asyncio.run(hold.restarted(server, before, every=0)) == before + 12
    same = SimpleNamespace(stdout="Mon 2026-12-07 06:10:48 UTC")
    server = SimpleNamespace(run=lambda argv, timeout: same)
    with pytest.raises(TimeoutError):
        asyncio.run(hold.restarted(server, before, within=0, every=0))

    request = {"version": 1, "id": "ab", "until": 9.0}
    answer = {"version": 1, "id": "ab", "held": True}
    killed = hold.State(request, answer, False, True, False, [])  # the killed bot's answer
    seen = iter([killed, hold.State(request, answer, True, True, False, [])])  # then the start's
    calls = []

    def as_admin(*argv, timeout):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=json.dumps(vars(next(seen))), stderr="")

    found = asyncio.run(hold.granted(SimpleNamespace(as_admin=as_admin), "ab", every=0))
    assert found.answer_live is True and len(calls) == 2
    stale = SimpleNamespace(returncode=0, stdout=json.dumps(vars(killed)), stderr="")
    with pytest.raises(TimeoutError):
        asyncio.run(hold.granted(SimpleNamespace(as_admin=lambda *a, **k: stale), "ab", within=0))
