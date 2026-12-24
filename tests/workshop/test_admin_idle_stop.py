"""`workshop/admin/idle_stop.py` (issue #207): a kept VM powers off only when nobody uses it."""

from __future__ import annotations

import json
import math
import os
import shutil
import sqlite3
import subprocess
import tempfile
from types import SimpleNamespace

import aws_common
import idle_stop as idle
import pytest

from zab.core.store import Store
from zab.tools import sentinel

NOW = 1_800_000_000.0
MONO = 500_000.0  # the monotonic clock's now, in seconds (`ActiveEnterTimestampMonotonic`)
ME = os.getuid()  # stands for ubuntu where its keys are read


class FakeRun:
    """`subprocess.run` for the fixed commands: `who`, systemctl and the agent child."""

    def __init__(
        self,
        *,
        who: str = "",
        zab: str = "active",
        codex: str | None = "",
        poweroff: int = 0,
        warm: str = "inactive\nactive\n",
        jobs: str | None = "",
        job_since: dict[str, float] | None = None,
        show_fails: bool = False,
        job_caps: dict[str, str] | None = None,
        job_states: dict[str, str] | None = None,
    ):
        self.calls: list[tuple[list[str], dict]] = []
        self.who = who
        self.zab = zab
        self.codex = codex  # active units' list-units lines; None: systemctl fails
        self.poweroff = poweroff
        self.warm = warm  # `systemctl is-active` of the warm-up's unit and cloud-final (#715)
        self.jobs = jobs  # active `zab-job-*` units' list-units lines (#655); None: it fails
        #: when each unit became active, monotonic seconds (default: 10 minutes ago)
        self.job_since = job_since or {}
        self.show_fails = show_fails
        self.job_caps = job_caps or {}  # `RuntimeMaxUSec` as systemctl shows it (default 12h)
        self.job_states = job_states or {}  # `ActiveState` (default active)

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        if argv == ["who"]:
            return subprocess.CompletedProcess(argv, 0, self.who, "")
        if argv == idle.WARM_ACTIVE:
            return subprocess.CompletedProcess(argv, 0, self.warm, "")
        if argv == idle.ZAB_ACTIVE:
            return subprocess.CompletedProcess(argv, 0 if self.zab == "active" else 3, self.zab, "")
        if argv == idle.CODEX_ACTIVE:
            if self.codex is None:
                return subprocess.CompletedProcess(argv, 1, "", "Failed to connect to bus")
            return subprocess.CompletedProcess(argv, 0, self.codex, "")
        if argv == idle.JOBS_ACTIVE:
            if self.jobs is None:
                return subprocess.CompletedProcess(argv, 1, "", "Failed to connect to bus")
            return subprocess.CompletedProcess(argv, 0, self.jobs, "")
        if argv[: len(idle.JOBS_SHOW)] == idle.JOBS_SHOW:
            if self.show_fails:
                return subprocess.CompletedProcess(argv, 1, "", "Failed to connect to bus")
            out = "\n".join(  # systemd's order, the cap before `Id` (Codex on #924)
                f"RuntimeMaxUSec={self.job_caps.get(unit, '12h')}\nId={unit}\n"
                f"ActiveState={self.job_states.get(unit, 'active')}\n"
                f"ActiveEnterTimestampMonotonic="
                f"{int(self.job_since.get(unit, MONO - 600) * 1e6)}\n"
                for unit in argv[len(idle.JOBS_SHOW) :]
            )
            return subprocess.CompletedProcess(argv, 0, out, "")
        if argv == idle.POWEROFF:
            return subprocess.CompletedProcess(argv, self.poweroff, "", "")
        raise AssertionError(f"unexpected command {argv}")

    @property
    def powered_off(self) -> bool:
        return any(argv == idle.POWEROFF for argv, _ in self.calls)


@pytest.fixture
def proc(tmp_path):
    """A fake /proc: up 2 hours, load 0.05 over 5 minutes, no processes."""
    root = tmp_path / "proc"
    root.mkdir()
    (root / "uptime").write_text("7200.00 50000.00\n")
    (root / "loadavg").write_text("0.10 0.05 0.01 1/300 4242\n")
    return root


@pytest.fixture
def db(tmp_path):
    """zab's real schema, with no rows yet."""
    store = Store(tmp_path / "state")
    store.db.close()
    return tmp_path / "state" / "zab.db"


def add_rows(
    db,
    *,
    handled=None,
    disposition="turn",
    turn_started=None,
    turn_ended=None,
    running=False,
    held=None,
    backend="claude",
    pgid=None,
):
    con = sqlite3.connect(db)
    if handled is not None:
        con.execute(
            "INSERT INTO inbound(message_id, bot, disposition, handled_at) VALUES (1, 'b', ?, ?)",
            (disposition, handled),
        )
    if turn_started is not None:
        con.execute(
            "INSERT INTO sessions (id, bot, backend, native_id, card_message_id, stream_id,"
            " topic, workspace, workspace_mode, repo_root, settings_json, state, created_at,"
            " updated_at) VALUES ('s',?,?,'n',1,1,'t','w','worktree','/r','{}','idle',0,0)",
            ("b", backend),
        )
        con.execute(
            "INSERT INTO turns(session_id, trigger_msg_ids, state, started_at, ended_at, pgid) "
            "VALUES ('s', '[]', ?, ?, ?, ?)",
            ("running" if running else "completed", turn_started, turn_ended, pgid),
        )
    if held is not None:
        con.execute("INSERT INTO held VALUES (2, 's', 'Alice', 'hi', ?)", (held,))
    con.commit()
    con.close()


def facts(**changes) -> idle.Facts:
    base = idle.Facts(now=NOW, uptime=7200.0, load5=0.05, last_activity=NOW - 3600)
    for name, value in changes.items():
        setattr(base, name, value)
    return base


def test_an_idle_vm_has_no_reason_to_stay_up():
    assert idle.hold_reasons(facts(), 15, 0.5) == []


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"uptime": 600.0}, "up only 10 min"),
        ({"running_turns": 1}, "1 turn(s) running"),
        ({"last_activity": NOW - 120}, "zab active 2 min ago"),
        ({"load5": 0.5}, "load 0.50"),
        ({"logins": ["ubuntu@pts/0"]}, "logged in: ubuntu@pts/0"),
        ({"uptime": None}, "uptime unknown"),
        ({"load5": None}, "load unknown"),
        ({"running_turns": None}, "running turns unknown"),
        ({"running_jobs": 1}, "1 background job running"),
        ({"running_jobs": 3}, "3 background jobs running"),
        ({"running_jobs": None}, "background jobs unknown"),
        ({"errors": ["logins (who exited 1)"]}, "cannot read logins (who exited 1)"),
    ],
)
def test_each_check_alone_keeps_the_vm_up(changes, reason):
    assert idle.hold_reasons(facts(**changes), 15, 0.5) == [reason]


def row(backend="claude", started=NOW - 600, pgid=None, state="idle", approval=False) -> dict:
    return {
        "backend": backend,
        "session_state": state,
        "started_at": started,
        "pgid": pgid,
        "approval": approval,
    }


@pytest.mark.parametrize(
    ("rows", "zab", "codex", "counted", "ignored"),
    [
        ([row()], "active", "", 1, []),
        # Claude turns die with the bridge: rows left over from a crash don't hold it up
        ([row()], "failed", "", 0, ["a claude row with the bridge down"]),
        # Codex turns run in the daemon (PM on #218): they count while it is up
        ([row("codex")], "failed", "codex-app-server.service loaded active running x\n", 1, []),
        ([row("codex")], "inactive", "", 0, ["a codex row with the bridge and the daemon down"]),
        ([row("codex")], "failed", None, 1, []),  # the daemon's state unknown: it counts
        ([row()], "unknown", "", 1, []),  # zab's state unknown: it counts
        # age never decides (PM on #236): detached, old, no approval, and still counted
        ([row(state="detached")], "active", "", 1, []),
        ([row("codex", started=NOW - 90_000)], "active", "", 1, []),
        ([row("codex", started=NOW - 90_000, state="detached")], "active", "", 1, []),
        ([row(started=NOW - 90_000, state="detached")], "active", "", 1, []),
    ],
)
def test_which_running_rows_hold_the_vm_up(rows, zab, codex, counted, ignored):
    run = FakeRun(zab=zab, codex=codex)
    got, notes, _suspects = idle.count_running(rows, NOW, run)
    assert (got, notes) == (counted, ignored)


def test_an_old_detached_row_without_a_process_is_named_as_possibly_stale():
    """PM on #236: it keeps the VM up, and the verdict says that it might be stale."""
    old = row("codex", started=NOW - 31 * 3600, state="detached")
    counted, _, suspects = idle.count_running([old], NOW, FakeRun())
    assert (counted, suspects) == (1, ["a detached codex turn running 31 h"])
    f = facts(running_turns=1, suspect_rows=suspects)
    assert idle.hold_reasons(f, 15, 0.5) == [
        "staying up only for a detached codex turn running 31 h "
        "(possibly stale: check with `zab status`)"
    ]
    # with another running turn, the usual reason (the suspect isn't the only thing)
    f = facts(running_turns=2, suspect_rows=suspects)
    assert idle.hold_reasons(f, 15, 0.5) == ["2 turn(s) running"]
    # a pending approval, or a recorded process, makes it no suspect at all
    for live in (
        row("codex", started=NOW - 31 * 3600, state="detached", approval=True),
        row(started=NOW - 31 * 3600, state="detached", pgid=42),
    ):
        assert idle.count_running([live], NOW, FakeRun(), alive=lambda pgid: True)[2] == []


def test_a_live_process_counts_at_any_age_even_detached():
    """Codex on #236: the age cutoff skipped the process check and stopped a live turn, and
    `!detach` keeps a running turn."""
    old_live = row(started=NOW - 90_000, pgid=4242, state="detached")
    counted, ignored, suspects = idle.count_running(
        [old_live], NOW, FakeRun(), alive=lambda pgid: True
    )
    assert (counted, ignored, suspects) == (1, [], [])


def test_a_claude_row_whose_process_group_is_gone_does_not_count():
    rows = [row(pgid=4242), row(pgid=5151)]
    alive = {4242: False, 5151: True}
    counted, ignored, _ = idle.count_running(rows, NOW, FakeRun(), alive=alive.__getitem__)
    assert (counted, ignored) == (1, ["a claude row whose process is gone"])


def test_ignored_rows_are_named_in_the_verdict():
    f = facts(running_turns=0, ignored_rows=["a claude row whose process is gone"])
    assert idle.verdict(f, [], 15).endswith("(ignoring a claude row whose process is gone)")


def test_a_vm_that_was_never_used_stops_after_the_idle_time():
    assert idle.hold_reasons(facts(last_activity=None), 15, 0.5) == []
    assert idle.hold_reasons(facts(last_activity=None, uptime=60.0), 15, 0.5) == ["up only 1 min"]


def test_read_db_counts_running_turns_and_finds_the_newest_activity(db):
    assert idle.read_db(str(db)) == {"running": [], "last": None}
    add_rows(db, handled=NOW - 900, turn_started=NOW - 800, turn_ended=NOW - 100)
    assert idle.read_db(str(db)) == {"running": [], "last": NOW - 100}


def test_messages_the_bridge_ignored_are_not_activity(db):
    """Codex on #218: `Store.claim` records every message a bot sees as `ignored` first, other
    people's posts in a shared channel included; only what reached an agent keeps the VM up."""
    add_rows(db, handled=NOW - 60, disposition="ignored")
    assert idle.read_db(str(db)) == {"running": [], "last": None}


@pytest.mark.parametrize("disposition", ["turn", "delivered", "attach"])
def test_messages_for_an_agent_are_activity(db, disposition):
    add_rows(db, handled=NOW - 60, disposition=disposition)
    assert idle.read_db(str(db)) == {"running": [], "last": NOW - 60}


def test_a_message_held_for_a_busy_session_is_activity(db):
    add_rows(db, turn_started=NOW - 7000, turn_ended=NOW - 6000, held=NOW - 30)
    assert idle.read_db(str(db)) == {"running": [], "last": NOW - 30}


#: Each time the timer path reads (`read_db`'s newest activity), edited in after a message
#: taken a minute ago, as the review of #1354 found it (N4): the value, beside the column's.
EDITS = {
    "handled_at": "INSERT INTO inbound(message_id, bot, disposition, handled_at)"
    " VALUES (2, 'b', 'turn', ?)",
    "received_at": "INSERT INTO held VALUES (3, 's', 'Alice', 'hi', ?)",
    "started_at": "INSERT INTO turns(session_id, trigger_msg_ids, state, started_at)"
    " VALUES ('s', '[]', 'completed', ?)",
    "ended_at": "INSERT INTO turns(session_id, trigger_msg_ids, state, started_at, ended_at)"
    " VALUES ('s', '[]', 'completed', 0, ?)",
}
UNKNOWN = "cannot read zab's newest activity (not a finite time)"
FUTURE = "zab's newest activity is dated more than a day in the future"


@pytest.mark.parametrize(
    ("value", "said", "as_root"),
    [
        ("nan", UNKNOWN, UNKNOWN),  # text: SQLite's max puts it above every number
        ("-inf", UNKNOWN, UNKNOWN),  # `float` of these two read a VM in use as idle
        ("inf", UNKNOWN, UNKNOWN),
        ("", UNKNOWN, UNKNOWN),
        ("1_700_000_000", UNKNOWN, UNKNOWN),  # a past time to `float`, text to SQLite
        (b"\x00", UNKNOWN, "cannot read zab's database ("),  # the child's JSON can't hold it
        (math.inf, UNKNOWN, UNKNOWN),
        ("1e400", UNKNOWN, UNKNOWN),  # a REAL column's affinity makes it inf
        (-math.inf, "zab active 1 min ago", "zab active 1 min ago"),  # below the message's
        (1e308, FUTURE, FUTURE),  # finite, and in the future (#1387)
        (NOW + 86400 * 3650, FUTURE, FUTURE),
    ],
)
def test_a_time_edited_into_the_store_never_hides_activity(tmp_path, proc, value, said, as_root):
    """#1371: the timer path read the store's newest time with `float`, so a `handled_at` edited
    to `'nan'` or `'-inf'` (text, which SQLite's `max` puts above every number) hid a message
    taken a minute ago, and the VM read as idle. It reads it as `zab status` does (#1354): a
    time that isn't a finite number is unknown, which holds the VM, with the reason named. In
    each column the path reads, as this user and as root (through the agent's child, whose
    answer is JSON)."""

    def child(argv, **kwargs):  # read_db_as_agent's child, run here
        if argv[-2:-1] != ["--read-db"]:
            return FakeRun()(argv, **kwargs)
        try:
            return subprocess.CompletedProcess(argv, 0, json.dumps(idle.read_db(argv[-1])), "")
        except TypeError as exc:
            return subprocess.CompletedProcess(argv, 1, "", f"TypeError: {exc}")

    for column, sql in EDITS.items():
        store = Store(tmp_path / column)
        store.db.close()
        db = tmp_path / column / "zab.db"
        add_rows(db, handled=NOW - 60, turn_started=NOW - 7200, turn_ended=NOW - 7100)
        con = sqlite3.connect(db)
        con.execute(sql, (value,))
        con.commit()
        con.close()
        for euid, want in ((1000, said), (0, as_root)):
            got = idle.gather(
                str(db), child, proc=str(proc), now=NOW, euid=euid,
                login=str(tmp_path / "login"), hold=str(tmp_path / "hold"),
                jobs_unknown=str(tmp_path / "jobs-unknown"), monotonic=MONO,
                config=str(tmp_path / "config.toml"), job_seen=str(tmp_path / "job-seen"),
            )  # fmt: skip
            reasons = idle.hold_reasons(got, 15, 0.5)
            assert any(r.startswith(want) for r in reasons), (column, euid, reasons)


def test_an_activity_in_the_future_holds_and_is_said_to_be(tmp_path, proc, db):
    """#1387: it held as "zab active 0 min ago", which hid the clock set back, or the edited
    store, behind it. It still holds until the timeout after it: it may hide a message taken a
    minute ago. One less than a minute ahead was taken in while this tick read its facts."""
    dated = "zab's newest activity is dated {} in the future"
    for ahead, said in ((5, "zab active 0 min ago"), (59, "zab active 0 min ago"),
                        (60, dated.format("1 min")), (86400, dated.format("1440 min")),
                        (86460, FUTURE), (0, "zab active 0 min ago"),
                        (-840, "zab active 14 min ago")):  # fmt: skip
        assert idle.hold_reasons(facts(last_activity=NOW + ahead), 15, 0.5) == [said], ahead
    assert idle.hold_reasons(facts(last_activity=NOW - 900), 15, 0.5) == []
    add_rows(db, handled=NOW + 2520)
    run = FakeRun()
    run_main(tmp_path, proc, db, run)
    assert not run.powered_off
    assert f"stay up: {dated.format('42 min')}\n" in (tmp_path / "idle.log").read_text()


@pytest.mark.parametrize("pgid", [2**31, 2**63 - 1, 1, 0, -1, -(2**31), "nan", 4242.5])
def test_a_process_group_that_cant_be_one_holds_and_is_named(tmp_path, proc, db, pgid):
    """#1387: `os.killpg` raises `OverflowError` from 2^31 on, which ended every tick before its
    verdict: the VM never stopped, and nothing said why. Such a turn can't be shown to be gone,
    so it counts, is never checked (`killpg(1, 0)` asks about every process), and is named."""
    add_rows(db, turn_started=NOW - 7000, running=True, pgid=pgid)
    run, checked = FakeRun(), []
    assert run_main(tmp_path, proc, db, run, alive=lambda p: checked.append(p) or False) == 0
    assert not run.powered_off and not checked
    assert (
        "stay up: staying up only for a claude turn whose process group can't be checked "
        "(possibly stale: check with `zab status`)\n"
    ) in (tmp_path / "idle.log").read_text()
    # with the bridge down it holds nothing, as any Claude row
    down = idle.count_running([row(pgid=pgid)], NOW, FakeRun(zab="failed"))
    assert down == (0, ["a claude row with the bridge down"], [])


def test_the_process_groups_that_can_be_one_are_checked():
    """The bounds of `_group`, the largest with the real `killpg`: no such group exists."""
    assert idle.count_running([row(pgid=2**31 - 1)], NOW, FakeRun())[0] == 0
    checked: list[int] = []
    rows = [row(pgid=2), row(pgid=2**31 - 1), row(pgid=None)]
    got = idle.count_running(rows, NOW, FakeRun(), alive=lambda p: checked.append(p) or True)
    assert got == (3, [], []) and checked == [2, 2**31 - 1]


def test_group_alive_sends_signal_0_and_nothing_else(monkeypatch):
    """The one call a value of the store reaches as root: it only asks (review of #1653, N2)."""
    sent: list[tuple[int, int]] = []
    for error, alive in ((None, True), (PermissionError, True), (ProcessLookupError, False)):

        def killpg(pgid, sig, error=error):
            sent.append((pgid, sig))
            if error:
                raise error

        monkeypatch.setattr(idle.os, "killpg", killpg)
        assert idle.group_alive(4242) is alive
    assert sent == [(4242, 0)] * 3


def test_a_running_turns_start_that_isnt_a_time_has_no_age():
    """#1371: a `started_at` that isn't a finite number makes no row a suspect (age decides
    nothing but that); an `-inf` one, before, gave it an infinite age, whose hours failed."""
    for started in (-math.inf, "nan", "-inf"):
        old = row("codex", started=started, state="detached")
        assert idle.count_running([old], NOW, FakeRun()) == (1, [], [])


def test_read_db_sees_a_running_turn(db):
    add_rows(db, handled=NOW - 900, turn_started=NOW - 800, running=True, backend="codex", pgid=7)
    con = sqlite3.connect(db)
    con.execute("INSERT INTO approvals VALUES ('r1', 's', NULL, 'command', 'pending', ?)", (NOW,))
    con.commit()
    con.close()
    assert idle.read_db(str(db)) == {
        "running": [
            {
                "backend": "codex",
                "session_state": "idle",
                "started_at": NOW - 800,
                "pgid": 7,
                "approval": True,
            }
        ],
        "last": NOW - 800,
    }


def test_a_missing_database_keeps_the_vm_up(tmp_path, proc):
    """PM on #218: "anything it cannot read keeps the VM up" includes a missing database."""
    assert idle.read_db(str(tmp_path / "none.db")) == {"missing": True}
    got = gather(tmp_path, proc, tmp_path / "none.db", FakeRun())
    assert "cannot read zab's database: missing" in idle.hold_reasons(got, 15, 0.5)


def test_an_unreadable_database_keeps_the_vm_up(tmp_path, proc):
    bad = tmp_path / "zab.db"
    bad.write_text("not a database")
    got = gather(tmp_path, proc, bad, FakeRun())
    assert got.running_turns is None
    assert any("zab's database" in r for r in idle.hold_reasons(got, 15, 0.5))


def test_a_child_that_times_out_keeps_the_vm_up(tmp_path, proc, db):
    """P3 from the PM's review: `TimeoutExpired` escaped and failed the unit."""

    def run(argv, **kwargs):
        if argv[-2:-1] == ["--read-db"]:
            raise subprocess.TimeoutExpired(argv, 60)
        return FakeRun()(argv, **kwargs)

    got = idle.gather(str(db), run, proc=str(proc), now=NOW, euid=0, login="/x", hold="/x")
    assert got.running_turns is None and "zab's database" in got.errors[0]


def gather(tmp_path, proc, db, run, **kw):
    """`idle.gather` as a non-root user, with the login, hold and jobs files under tmp_path."""
    kw.setdefault("login", str(tmp_path / "login"))
    kw.setdefault("hold", str(tmp_path / "hold"))
    kw.setdefault("jobs_unknown", str(tmp_path / "jobs-unknown"))
    kw.setdefault("monotonic", MONO)
    kw.setdefault("config", str(tmp_path / "config.toml"))
    kw.setdefault("job_seen", str(tmp_path / "job-seen"))
    return idle.gather(str(db), run, proc=str(proc), now=NOW, euid=1000, **kw)


def test_as_root_the_database_is_read_by_agent():
    run = FakeRun()

    def child(argv, **kwargs):
        run.calls.append((list(argv), kwargs))
        return subprocess.CompletedProcess(argv, 0, '{"running": [], "last": 5.0}\n', "")

    assert idle.read_db_as_agent("/x/zab.db", child) == {"running": [], "last": 5.0}
    argv, kwargs = run.calls[0]
    assert argv[-2:] == ["--read-db", "/x/zab.db"]
    assert (kwargs["user"], kwargs["group"], kwargs["extra_groups"]) == ("agent", "agent", [])


def test_ssh_sessions_come_from_sshd_process_titles(proc):
    titles = {
        "101": b"sshd: ubuntu@notty\0",
        "102": b"sshd-session: drew@pts/0\0",
        "103": b"sshd: ubuntu [priv]\0",
        "104": b"sshd: /usr/sbin/sshd -D [listener] 0 of 10-100 startups\0",
        "105": b"/usr/bin/python3\0-c\0sshd: fake@x\0",
    }
    for pid, title in titles.items():
        (proc / pid).mkdir()
        (proc / pid / "cmdline").write_bytes(title)
    assert sorted(idle.ssh_sessions(str(proc))) == ["drew@pts/0", "ubuntu@notty"]


def test_who_lines_are_logins():
    run = FakeRun(who="ubuntu   pts/0        2026-10-11 12:00 (198.51.100.1)\n")
    assert idle.who_logins(run) == ["ubuntu@pts/0"]


def run_main(tmp_path, proc, db, run, *extra, minutes="15", **kwargs):
    kwargs.setdefault("read_home", str(tmp_path / "no-read-user"))
    kwargs.setdefault("jobs_unknown", str(tmp_path / "jobs-unknown"))
    kwargs.setdefault("monotonic", MONO)
    kwargs.setdefault("config", str(tmp_path / "config.toml"))
    kwargs.setdefault("job_seen", str(tmp_path / "job-seen"))
    return idle.main(
        ["--minutes", minutes, "--db", str(db), *extra],
        run=run,
        proc=str(proc),
        now=NOW,
        log=str(tmp_path / "idle.log"),
        last=str(tmp_path / "last"),
        login=str(tmp_path / "login"),
        hold=str(tmp_path / "hold"),
        euid=1000,  # not root, whoever runs the tests (PM on #218: 8 of 21 failed as root)
        **kwargs,
    )


def test_main_powers_off_an_idle_vm_and_logs_why(tmp_path, proc, db, capsys):
    add_rows(db, handled=NOW - 3600)
    con = sqlite3.connect(db)  # someone else chatting in a shared channel a minute ago
    con.execute("INSERT INTO inbound VALUES (9, 'b', NULL, 'ignored', ?)", (NOW - 60,))
    con.commit()
    con.close()
    run = FakeRun()
    assert run_main(tmp_path, proc, db, run) == 0
    assert run.powered_off
    line = (tmp_path / "idle.log").read_text()
    assert "power off: idle for 15 min" in line and "zab idle 60 min" in line
    assert "power off" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("setup", "why"),
    [
        ({"handled": NOW - 60}, "zab active 1 min ago"),
        ({"turn_started": NOW - 7000, "running": True}, "1 turn(s) running"),
    ],
)
def test_main_keeps_a_busy_vm_up(tmp_path, proc, db, setup, why):
    add_rows(db, **setup)
    run = FakeRun()
    assert run_main(tmp_path, proc, db, run) == 0
    assert not run.powered_off
    assert why in (tmp_path / "idle.log").read_text()


def test_main_keeps_a_loaded_or_logged_in_vm_up(tmp_path, proc, db):
    (proc / "loadavg").write_text("3.00 2.10 1.00 4/300 4242\n")
    run = FakeRun(who="ubuntu pts/0 2026-10-11 12:00\n")
    run_main(tmp_path, proc, db, run)
    assert not run.powered_off
    log = (tmp_path / "idle.log").read_text()
    assert "load 2.10" in log and "logged in: ubuntu@pts/0" in log


def test_the_log_gets_a_line_only_when_the_verdict_changes(tmp_path, proc, db):
    add_rows(db, handled=NOW - 60)
    for _ in range(3):
        run_main(tmp_path, proc, db, FakeRun())
    assert len((tmp_path / "idle.log").read_text().splitlines()) == 1
    (proc / "loadavg").write_text("3.00 2.10 1.00 4/300 4242\n")
    run_main(tmp_path, proc, db, FakeRun())
    assert len((tmp_path / "idle.log").read_text().splitlines()) == 2


def test_dry_run_never_powers_off(tmp_path, proc, db):
    run = FakeRun()
    run_main(tmp_path, proc, db, run, "--dry-run")
    assert not run.powered_off
    assert "dry run: not powering off" in (tmp_path / "idle.log").read_text()


def test_a_dry_run_changes_no_record(tmp_path, proc, db):
    """Review of #1653, N5: a dry run with someone logged in, as over SSH, touched the login
    record, and so restarted the grace after a logout. It writes its verdict alone: the log and
    the last one."""
    before = {p.name for p in tmp_path.iterdir()}
    run = FakeRun(who="ubuntu pts/0 2026-10-11 12:00\n", jobs=JOB_LINES)
    run_main(tmp_path, proc, db, run, "--dry-run")
    assert {p.name for p in tmp_path.iterdir()} - before == {"idle.log", "last"}
    login = tmp_path / "login"
    login.touch()
    os.utime(login, (NOW - 180, NOW - 180))
    run_main(tmp_path, proc, db, run, "--dry-run")
    assert login.stat().st_mtime == NOW - 180


def test_a_failed_poweroff_is_an_error(tmp_path, proc, db):
    assert run_main(tmp_path, proc, db, FakeRun(poweroff=1)) == 1


def test_minutes_are_required_and_at_least_ten(tmp_path, proc, db):
    with pytest.raises(SystemExit):
        idle.main(["--db", str(db)], run=FakeRun(), proc=str(proc))
    with pytest.raises(SystemExit):
        run_main(tmp_path, proc, db, FakeRun(), minutes="5")


def test_a_logout_keeps_the_vm_up_for_the_idle_time(tmp_path, proc, db):
    """PM on #218: closing the last SSH session must not stop the VM within a minute."""
    add_rows(db, handled=NOW - 3600)
    run_main(tmp_path, proc, db, FakeRun(who="drew pts/0 2026-10-11 12:00\n"))
    login = tmp_path / "login"
    assert login.exists()  # the last time a login was seen
    os.utime(login, (NOW - 180, NOW - 180))
    run = FakeRun()  # logged out three minutes ago
    run_main(tmp_path, proc, db, run)
    assert not run.powered_off
    assert "logged in 3 min ago" in (tmp_path / "idle.log").read_text()
    os.utime(login, (NOW - 1000, NOW - 1000))  # more than 15 minutes ago
    run_main(tmp_path, proc, db, run)
    assert run.powered_off


def test_a_rollout_hold_keeps_the_vm_up_until_it_expires(tmp_path, proc, db):
    add_rows(db, handled=NOW - 3600)
    hold = tmp_path / "hold"
    hold.write_text(f"{int(NOW + 600)}\n")
    os.utime(hold, (NOW, NOW))
    run = FakeRun()
    run_main(tmp_path, proc, db, run)
    assert not run.powered_off and "held by a rollout until" in (tmp_path / "idle.log").read_text()
    hold.write_text(f"{int(NOW - 1)}\n")  # expired: a rollout that died without lifting it
    run_main(tmp_path, proc, db, run)
    assert run.powered_off


def test_an_unreadable_hold_counts_for_an_hour_from_its_mtime(tmp_path):
    hold = tmp_path / "hold"
    hold.write_text("garbage")
    os.utime(hold, (NOW - 600, NOW - 600))
    assert idle.read_hold(str(hold)) == NOW - 600 + 3600
    assert idle.read_hold(str(tmp_path / "none")) is None


HOUR, DAY = NOW + 3600, NOW + 86400  # an unreadable hold's expiry, and the longest


@pytest.mark.parametrize(
    ("text", "expiry"),
    [
        (b"", HOUR),  # cut between `tee`'s open and its write
        (b"\n", HOUR),
        (b"garbage", HOUR),
        (b"\xff\xfe", HOUR),  # not text: the sentinel's read of it raised
        (b"nan", HOUR),  # `now < nan`: no hold, for both
        (b"-inf", HOUR),
        (b"inf", HOUR),  # a hold for good; idle stop then failed on printing it
        (b"9" * 400, HOUR),  # inf to `float`
        (b"1e308", DAY),
        (f"{NOW + 1e9:.0f}\n".encode(), DAY),
        (f"{NOW + 86401:.0f}\n".encode(), DAY),
        (f"{NOW + 86399:.0f}\n".encode(), NOW + 86399),
        (f"{NOW + 3600:.0f}\n".encode(), HOUR),  # as every script writes it
        (f"{NOW:.0f}\n".encode(), NOW),
        (f"{NOW - 1:.0f}\n".encode(), NOW - 1),
        (f"{NOW + 60:.0f} more\n{NOW + 600:.0f}\n".encode(), NOW + 60),  # the first word alone
        (b"18000", 18000.0),  # digits cut off: long past
        (b"0", 0.0),
        (b"-5", -5.0),
    ],
)
def test_the_hold_is_read_alike_by_idle_stop_and_the_sentinel(tmp_path, text, expiry):
    """#1387: two readers of one file, which share no code (idle stop runs without zab's
    package). A hold that one honours and the other doesn't lets `!restart` start a bridge that a
    rollout stopped, or powers the VM off under the rollout."""
    hold = tmp_path / "hold"
    hold.write_bytes(text)
    os.utime(hold, (NOW, NOW))
    assert idle.read_hold(str(hold)) == expiry
    assert sentinel.hold_until(str(hold)) == expiry
    for now in (NOW - 1, NOW, HOUR - 1, HOUR, DAY - 1, DAY):
        held = idle.hold_reasons(facts(now=now, last_activity=None, hold_until=expiry), 15, 0.5)
        assert bool(held) is sentinel.held(now, str(hold)) is (now < expiry)


def test_the_two_readers_agree_on_a_hold_that_is_no_plain_file(tmp_path, monkeypatch):
    """None, a directory, a link to one, a dangling link, and one whose mtime doesn't read."""
    plain, folder, link, gone = (tmp_path / n for n in ("plain", "folder", "link", "gone"))
    plain.write_text(f"{NOW + 60:.0f}\n")
    folder.mkdir()
    for path in (plain, folder):
        os.utime(path, (NOW, NOW))
    link.symlink_to(plain)
    gone.symlink_to(tmp_path / "none")
    blocked = plain / "hold"  # every read and stat of it fails, not as missing
    for path, expiry in ((tmp_path / "none", None), (folder, HOUR), (link, NOW + 60),
                         (gone, None), (blocked, None)):  # fmt: skip
        assert idle.read_hold(str(path)) == sentinel.hold_until(str(path)) == expiry, path

    def no_stat(*args, **kwargs):
        raise PermissionError

    # Codex on #1653: an expiry read just before the file was removed, with no mtime to bound
    # it, counted without the cap, and `1e308` then ended the tick
    texts = iter([plain.read_text(), plain.read_text(), "1e308", "1e308"])
    with monkeypatch.context() as m:
        m.setattr(sentinel.Path, "read_text", lambda self: next(texts))
        m.setattr(sentinel.Path, "stat", no_stat)
        m.setattr(idle, "read_mtime", lambda path: None)
        for _ in range(2):
            assert idle.read_hold("x") is sentinel.hold_until("x") is None
    assert (idle.HOLD, idle.HOLD_UNREAD_S, idle.HOLD_MAX_S) == (
        sentinel.HOLD, sentinel.HOLD_UNREAD_S, sentinel.HOLD_MAX_S)  # fmt: skip


# ------------------------------------------------------------------- the read user (#507)

ED = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIhyFisRM1M4HCLLLSCljthiH4FEA8rHJ3GHqLbs1u7R"
EC = (
    "ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBL2Zdq0n2INYTvom7gLh"
    "lppINTazry8pmO96lvaD+xzFG2zXH5JjliIUPt+QnxY3h0rHgGMsJdBgf+fnQJHrteM="
)


def sessions(proc, start, *titles):
    for pid, title in enumerate(titles, start):
        (proc / str(pid)).mkdir()
        (proc / str(pid) / "cmdline").write_bytes(title.encode() + b"\0")


def test_status_reads_are_not_logins(tmp_path, proc, db, capsys):
    """zab-monitor's sessions without a terminal, the admin server's reads, neither keep the VM
    up nor restart the grace; anyone else's do, and so would a terminal of that user."""
    add_rows(db, handled=NOW - 3600)
    reads = (
        "sshd: zab-monitor@notty",
        "sshd-session: zab-monitor@notty",
        "sshd: zab-monitor [priv]",
    )
    sessions(proc, 200, *reads)
    run = FakeRun()
    run_main(tmp_path, proc, db, run)
    assert run.powered_off and not (tmp_path / "login").exists()
    assert "not logins: zab-monitor@notty, zab-monitor@notty" in capsys.readouterr().out
    sessions(proc, 300, "sshd: ubuntu@notty", "sshd-session: zab-monitor@pts/1")
    run = FakeRun()
    run_main(tmp_path, proc, db, run)
    assert not run.powered_off and (tmp_path / "login").exists()
    assert "logged in: ubuntu@notty, zab-monitor@pts/1" in (tmp_path / "idle.log").read_text()


def test_read_keys_restrict_each_plain_key_of_ubuntus(tmp_path):
    text = (
        f"{ED} zab-admin\n  {EC}\r\n{ED} the same key again\n"
        f'from="10.0.0.1" {EC} options: never loosened\ncert-authority {ED}\n'
        "# a comment\n\nssh-dss AAAAB3NzaC1kc3M old\nssh-ed25519\n"
    )
    want = f"{idle.READ_OPTIONS} {ED}\n{idle.READ_OPTIONS} {EC}\n"
    assert idle.read_keys(text) == want
    assert idle.READ_OPTIONS == (
        'restrict,command="/usr/bin/sudo -n -H -u agent /usr/local/lib/zab/status_read.sh"'
    )
    assert idle.KEY_TYPES == aws_common.PUBKEY_TYPES
    keygen = shutil.which("ssh-keygen")
    if keygen:  # OpenSSH's own parser reads each line as a key with its options
        (tmp_path / "keys").write_text(want)
        res = subprocess.run([keygen, "-lf", str(tmp_path / "keys")], capture_output=True)  # noqa: S603
        assert res.returncode == 0 and len(res.stdout.splitlines()) == 2


def test_sync_read_keys_follows_ubuntus_file(tmp_path):
    src, home = tmp_path / "ubuntu-keys", tmp_path / "home"
    dst = home / ".ssh" / "authorized_keys"
    src.write_text(f"{ED} a\n{EC} b\n")

    def sync():
        return idle.sync_read_keys(str(src), str(dst), ME)  # ME stands for ubuntu

    assert sync() is None  # not set up: nothing written
    (home / ".ssh").mkdir(parents=True)
    assert sync() is True
    assert dst.read_text() == idle.read_keys(src.read_text())
    assert dst.stat().st_mode & 0o777 == 0o644
    assert sync() is False  # unchanged: not rewritten
    src.write_text(f"{EC} b\n")  # a key removed for ubuntu stops reading at the next tick
    assert sync() is True and ED not in dst.read_text()
    src.unlink()
    assert sync() is True and dst.read_text() == ""


def test_each_tick_copies_the_keys_and_a_failure_changes_no_verdict(
    tmp_path, proc, db, capsys, monkeypatch
):
    add_rows(db, handled=NOW - 60)
    home, src = tmp_path / "home", tmp_path / "ubuntu-keys"
    (home / ".ssh").mkdir(parents=True)
    src.write_text(f"{ED}\n")
    paths = {"read_home": str(home), "ubuntu_keys": str(src), "keys_owner": ME}
    run_main(tmp_path, proc, db, FakeRun(), "--dry-run", **paths)
    assert not (home / ".ssh" / "authorized_keys").exists()  # a dry run changes nothing
    run_main(tmp_path, proc, db, FakeRun(), **paths)
    assert ED in (home / ".ssh" / "authorized_keys").read_text()
    src.unlink()
    src.mkdir()  # unreadable
    capsys.readouterr()
    run_main(tmp_path, proc, db, FakeRun(), **paths)
    out = capsys.readouterr()
    assert "cannot copy ubuntu's keys for zab-monitor" in out.err
    assert "stay up: zab active 1 min ago" in out.out
    src.rmdir()
    src.write_text(f"{ED}\n")

    def boom(*args):
        raise MemoryError

    monkeypatch.setattr(idle, "sync_read_keys", boom)  # anything at all: still a verdict
    run_main(tmp_path, proc, db, FakeRun(), **paths)
    out = capsys.readouterr()
    assert "MemoryError" in out.err and "stay up: zab active 1 min ago" in out.out


def test_setup_read_user_creates_or_resets_it_with_roots_home(tmp_path, monkeypatch):
    calls, owned = [], []

    def missing(name):
        raise KeyError(name)

    def run(argv, **kwargs):
        calls.append(argv)

    monkeypatch.setattr(idle.pwd, "getpwnam", missing)
    src, home = tmp_path / "ubuntu-keys", tmp_path / "home"
    src.write_text(f"{ED}\n")
    paths = {"home": str(home), "src": str(src), "owner": ME}
    idle.setup_read_user(run, **paths, chown=lambda *a: owned.append(a))
    argv = ["useradd", "--system", "--no-create-home", "--home-dir", str(home)]
    assert calls == [[*argv, "--shell", "/usr/local/lib/zab/status_read_login", "zab-monitor"]]
    assert owned == [(str(home), 0, 0), (f"{home}/.ssh", 0, 0)]
    assert (home / ".ssh").stat().st_mode & 0o777 == 0o755
    assert ED in (home / ".ssh" / "authorized_keys").read_text()
    # one that exists (an earlier install, or a VM someone changed) is reset, not trusted; its
    # home apart, since usermod refuses that alone while a read runs (the review of #514)
    reset = ["usermod", "--shell", idle.READ_LOGIN, "--groups", "", "--lock", "zab-monitor"]
    rehome = ["usermod", "--home", str(home), "zab-monitor"]
    for pw_dir, want in ((str(home), [reset]), ("/home/elsewhere", [reset, rehome])):
        monkeypatch.setattr(idle.pwd, "getpwnam", lambda name, d=pw_dir: SimpleNamespace(pw_dir=d))
        calls.clear()
        idle.setup_read_user(run, **paths, chown=lambda *a: None)
        assert calls == want


def test_the_login_shell_is_the_read_whatever_it_is_asked():
    """Every way in as zab-monitor, keys from outside the file included (EC2 Instance Connect),
    runs the read: sshd hands the shell `-c <command>`, which it never looks at."""
    assert idle.READ_LOGIN_TEXT.startswith("#!/bin/sh\n")
    assert idle.READ_LOGIN_TEXT.endswith(f"\nexec {idle.READ_COMMAND}\n")
    assert "$" not in idle.READ_LOGIN_TEXT  # neither its arguments nor anything else


def test_ubuntus_keys_are_read_with_care(tmp_path):
    """As root: neither `.ssh` nor the file through a symlink, both ubuntu's (here: ME), never
    stuck on a FIFO or a device, never more than MAX_KEYS_BYTES; and then no key reads (the copy
    is emptied) until the file is sane again."""
    home, ssh = tmp_path / "home", tmp_path / "ssh"
    dst = home / ".ssh" / "authorized_keys"
    (home / ".ssh").mkdir(parents=True)
    ssh.mkdir()
    (ssh / "authorized_keys").write_text(f"{ED}\n")
    assert idle.ubuntu_keys_text(str(ssh / "authorized_keys"), ME) == f"{ED}\n"
    assert idle.ubuntu_keys_text(str(ssh / "none"), ME) == ""
    assert idle.ubuntu_keys_text(str(tmp_path / "none" / "authorized_keys"), ME) == ""
    (tmp_path / "linked").symlink_to(ssh)  # a symlinked .ssh, pointing anywhere
    (ssh / "link").symlink_to(ssh / "authorized_keys")
    os.mkfifo(ssh / "fifo")
    (ssh / "big").write_text("#" * idle.MAX_KEYS_BYTES + "\n")
    cases = [
        (tmp_path / "linked" / "authorized_keys", ME, "Not a directory"),  # O_NOFOLLOW
        (ssh / "link", ME, "Too many levels"),
        (ssh / "authorized_keys", ME + 1, "is not ubuntu's"),  # a .ssh someone else owns
        (ssh / "fifo", ME, "not a regular"),
        ("/dev/zero", os.stat("/dev").st_uid, "not a regular"),
        (ssh / "big", ME, "larger than"),
    ]
    tmp = os.stat("/tmp").st_uid  # noqa: S108 - a directory someone else owns, if not ME
    with tempfile.NamedTemporaryFile(dir="/tmp") as theirs:
        if tmp != ME:  # a file in it that isn't its owner's: a hard link would be such a file
            cases.append((theirs.name, tmp, "is not ubuntu's"))
        for bad, owner, why in cases:
            dst.write_text("a key from before\n")
            with pytest.raises(OSError, match=why):
                idle.sync_read_keys(str(bad), str(dst), owner)
            assert dst.read_text() == "", bad


# ------------------------------------------------------- the first boot's warm-up (#715)


@pytest.mark.parametrize(
    ("states", "running"),
    [
        ("active\nactive\n", True),  # the warm-up's unit runs
        ("inactive\nactivating\n", True),  # cloud-init's last stage, which starts it, runs
        ("activating\nactive\n", True),
        ("inactive\nactive\n", False),  # cut off by a stop, or an image without it
        ("failed\nactive\n", False),
        ("inactive\nfailed\n", False),
        ("", None),  # systemctl said nothing it can read: unknown, so it holds
        ("active\n", None),
        ("bogus\nactive\n", None),
    ],
)
def test_the_warm_up_holds_while_it_can_still_end(tmp_path, states, running):
    """#715: the marker missing, and the unit or cloud-final still up; never once it's there."""
    marker = tmp_path / "zab-warm.done"
    assert idle.warm_up_running(FakeRun(warm=states), str(marker)) is running
    marker.touch()
    run = FakeRun(warm=states)
    assert idle.warm_up_running(run, str(marker)) is False
    assert not run.calls  # the marker alone answers: systemctl isn't asked


def test_the_warm_up_hold_is_named_in_the_verdict(tmp_path, proc, db):
    """#715: the verdict names it, with the uptime past; unknown holds too."""
    hold = ["the first boot's volume warm-up is running"]
    assert idle.hold_reasons(facts(warming=True), 10, 0.5) == hold
    unknown = ["the first boot's volume warm-up unknown"]
    assert idle.hold_reasons(facts(warming=None), 10, 0.5) == unknown
    run, warm = FakeRun(warm="active\nactive\n"), str(tmp_path / "zab-warm.done")
    assert run_main(tmp_path, proc, db, run, minutes="10", warm=warm) == 0
    assert not run.powered_off
    assert f"stay up: {hold[0]}" in (tmp_path / "idle.log").read_text()
    (tmp_path / "zab-warm.done").touch()  # ended: the same VM powers off at the next tick
    run = FakeRun(warm="active\nactive\n")
    assert run_main(tmp_path, proc, db, run, minutes="10", warm=warm) == 0
    assert run.powered_off


@pytest.mark.parametrize("states", ["inactive\nactivating\n", "bogus\nactive\n"])
def test_the_warm_up_holds_no_longer_than_three_hours_up(tmp_path, proc, db, states):
    """Review of #728: a cloud-final hung in `activating`, or an answer it can't read, holds the
    VM up to `WARM_MAX_S` of uptime, then no more; the verdict says what it ignores."""
    warm = str(tmp_path / "zab-warm.done")
    (proc / "uptime").write_text(f"{idle.WARM_MAX_S - 60}.00 1.00\n")
    run = FakeRun(warm=states)
    run_main(tmp_path, proc, db, run, minutes="10", warm=warm)
    assert not run.powered_off
    (proc / "uptime").write_text(f"{idle.WARM_MAX_S}.00 1.00\n")
    run = FakeRun(warm=states)
    assert run_main(tmp_path, proc, db, run, minutes="10", warm=warm) == 0
    assert run.powered_off
    last = (tmp_path / "idle.log").read_text().splitlines()[-1]
    assert (
        last.endswith("(ignoring the first boot's volume warm-up, unfinished after 3 h up)")
        and " power off: idle for 10 min " in last
    ), last


def test_a_systemctl_that_cant_run_holds_while_the_marker_is_missing(tmp_path, proc, db):
    def run(argv, **kwargs):
        if argv == idle.WARM_ACTIVE:
            raise subprocess.TimeoutExpired(argv, 30)
        return FakeRun()(argv, **kwargs)

    got = gather(tmp_path, proc, db, run, warm=str(tmp_path / "none"))
    assert got.warming is None
    assert "the first boot's volume warm-up unknown" in idle.hold_reasons(got, 10, 0.5)


# ------------------------------------------------------------- background jobs (#655)

#: `systemctl --user list-units --plain --no-legend` lines of two running jobs (`zab job
#: start`'s transient units, SPEC §7.14), one of them stopping
JOB_LINES = (
    "zab-job-3f9c0a1b2c3d.service loaded active running /home/agent/.local/bin/zab job _exec\n"
    "zab-job-00aa11bb22cc.service loaded deactivating stop-post zab job _exec 00aa11bb22cc\n"
)


def test_the_jobs_query_lists_agents_active_job_units():
    """As the Codex units are listed: agent's user manager, every state of a unit that runs,
    starts or stops (its `ExecStopPost` writes how it ended), plain lines."""
    assert idle.JOBS_ACTIVE[:4] == ["systemctl", "--user", "--machine=agent@", "list-units"]
    assert idle.JOBS_ACTIVE[-1] == "zab-job-*.service"
    assert idle.JOBS_ACTIVE[:-1] == idle.CODEX_ACTIVE[:-1]
    assert "--state=active,activating,deactivating,reloading" in idle.JOBS_ACTIVE


@pytest.mark.parametrize(
    ("lines", "count"),
    [
        ("", 0),
        ("\n", 0),
        (JOB_LINES, 2),
        (JOB_LINES + JOB_LINES.splitlines()[0] + "\n", 2),  # a unit listed twice counts once
        (None, None),  # systemctl failed: unknown, so it holds
        ("zab-job-x.service loaded active running x\n", 1),  # the id's form is zab job's
        ("codex-app-server.service loaded active running x\n", None),  # not a job's: unknown
        ("Failed to list units\n", None),
    ],
)
def test_running_jobs_are_counted_from_their_units(lines, count):
    got = idle.jobs_running(FakeRun(jobs=lines), MONO)
    assert got == (None if count is None else (count, []))


OLD_UNIT, YOUNG_UNIT = "zab-job-3f9c0a1b2c3d.service", "zab-job-00aa11bb22cc.service"


HOURS = 3600
GRACE = idle.JOB_GRACE_S


def test_a_unit_holds_only_within_its_own_cap():
    """Review rounds 2 and 3 of #924: a job holds the VM while it has been active for less
    than its own cap (`RuntimeMaxUSec`) and 15 minutes, whatever `[jobs] max_hours` made that
    cap (up to 168 h); a unit without a cap (made by hand, or a job that lost its
    `RuntimeMaxSec`) never holds. One not active yet (timestamp 0) holds."""
    run = FakeRun(jobs=JOB_LINES, job_since={OLD_UNIT: MONO - 13 * HOURS})
    assert idle.jobs_running(run, MONO) == (
        1, ["a background job active 13 h, past its cap of 12 h"]
    )  # fmt: skip
    show = next(argv for argv, _ in run.calls if argv[: len(idle.JOBS_SHOW)] == idle.JOBS_SHOW)
    assert show[len(idle.JOBS_SHOW) :] == sorted([OLD_UNIT, YOUNG_UNIT])  # names, no pattern
    assert "--property=RuntimeMaxUSec" in show
    short = FakeRun(jobs=JOB_LINES, job_since={OLD_UNIT: MONO - 12 * HOURS - GRACE + 60})
    assert idle.jobs_running(short, MONO) == (2, [])  # a minute short of cap and grace
    at = FakeRun(jobs=JOB_LINES, job_since={OLD_UNIT: MONO - 12 * HOURS - GRACE})
    assert idle.jobs_running(at, MONO)[0] == 1
    # a 24-hour job (B7 of #923's re-review): 13 h in, it holds
    day = FakeRun(
        jobs=JOB_LINES, job_since={OLD_UNIT: MONO - 13 * HOURS}, job_caps={OLD_UNIT: "1d"}
    )
    assert idle.jobs_running(day, MONO) == (2, [])
    loose = FakeRun(jobs=JOB_LINES, job_caps={OLD_UNIT: "infinity"})
    assert idle.jobs_running(loose, MONO) == (1, ["a background job without a time limit"])
    # review round 4: only the literal `infinity` is no cap; a cap unread is unknown
    for cap in ("", "12h garbage", "12 h"):
        assert idle.jobs_running(FakeRun(jobs=JOB_LINES, job_caps={OLD_UNIT: cap}), MONO) is None
    # a unit that ended between `list-units` and `show`, which still answers for it (systemd
    # 255: `ActiveState=inactive`, `RuntimeMaxUSec=infinity`, timestamp 0): ended, no note
    for state in ("inactive", "failed"):
        ended = FakeRun(
            jobs=JOB_LINES, job_states={OLD_UNIT: state}, job_caps={OLD_UNIT: "infinity"}
        )
        assert idle.jobs_running(ended, MONO) == (1, [])
    stopping = FakeRun(jobs=JOB_LINES, job_states={OLD_UNIT: "deactivating"})
    assert idle.jobs_running(stopping, MONO) == (2, [])  # its ExecStopPost runs: still holds
    assert idle.jobs_running(FakeRun(jobs=JOB_LINES, job_since={OLD_UNIT: 0}), MONO) == (2, [])
    assert idle.jobs_running(FakeRun(jobs=JOB_LINES, show_fails=True), MONO) is None


#: `systemctl --user show A B --property=Id --property=RuntimeMaxUSec
#: --property=ActiveEnterTimestampMonotonic` for two `systemd-run --user` sleeps, the first with
#: `RuntimeMaxSec=600`, as systemd 255 (Ubuntu 24.04, the VMs') printed it, the units renamed:
#: the cap comes before `Id`, whatever order the properties were asked in (Codex on #924)
SHOWN = """RuntimeMaxUSec=10min
Id=zab-job-00aa11bb22cc.service
ActiveEnterTimestampMonotonic=8783908548919

RuntimeMaxUSec=infinity
Id=zab-job-3f9c0a1b2c3d.service
ActiveEnterTimestampMonotonic=8783908810312
"""


def shown_by(text):
    def run(argv, **kwargs):
        if argv == idle.JOBS_ACTIVE:
            return subprocess.CompletedProcess(argv, 0, JOB_LINES, "")
        return subprocess.CompletedProcess(argv, 0, text, "")

    return run


def test_systemds_own_order_gives_each_unit_its_own_cap():
    """Codex round 1 on #924: reading `Id` first gave the first unit no cap and each later
    unit the cap of the one before, so a job with a cap could be dropped and an idle VM
    stopped under it. Each blank-line block is one unit's."""
    a_minute_in = 8783908548919 / 1e6 + 60
    expected = (1, ["a background job without a time limit"])
    assert idle.jobs_running(shown_by(SHOWN), a_minute_in) == expected
    assert idle.show_blocks(SHOWN)[0] == {
        "RuntimeMaxUSec": "10min",
        "Id": "zab-job-00aa11bb22cc.service",
        "ActiveEnterTimestampMonotonic": "8783908548919",
    }
    # 10 min and 15 min of grace later, the capped one holds no more either
    assert idle.jobs_running(shown_by(SHOWN), a_minute_in - 60 + 25 * 60)[0] == 0


@pytest.mark.parametrize(
    "shown",
    [
        SHOWN.replace("RuntimeMaxUSec=infinity\n", ""),  # a block without its cap
        SHOWN.replace("ActiveEnterTimestampMonotonic=8783908810312\n", ""),
        SHOWN.replace("Id=zab-job-3f9c0a1b2c3d.service\n", ""),
        SHOWN.replace("=8783908810312", "=n/a"),
        SHOWN.split("\n\n")[0],  # a unit missing
    ],
)
def test_a_unit_shown_without_a_field_is_unknown(shown):
    """Codex round 1 on #924: unknown, which holds the VM within the unknown's own limit."""
    assert idle.jobs_running(shown_by(shown), 8783909000.0) is None


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("12h", 12 * 3600), ("1d 12h", 36 * 3600), ("3min", 180), ("3min 30s", 210),
        ("1w", 604800), ("500ms", 0.5), ("43200000000", 43200), ("infinity", math.inf),
        ("", None), ("12 hours", None), ("12h x", None), ("12 h", None), ("12h garbage", None),
    ],
)  # fmt: skip
def test_systemd_time_spans_are_read(text, seconds):
    assert idle.span_seconds(text) == seconds


@pytest.mark.parametrize(
    ("config", "hours"),
    [
        (None, 12.0),
        ("[jobs]\nmax_hours = 24\n", 24.0),
        ("[jobs]\nmax_hours = 0.05\n", 0.05),
        ("[jobs]\nmax_hours = 168\n", 168.0),
        ("[jobs]\nmax_hours = 169\n", 12.0),  # past the config's bound
        ("[jobs]\nmax_hours = 0\n", 12.0),
        ("[jobs]\nmax_hours = true\n", 12.0),
        ('[jobs]\nmax_hours = "24"\n', 12.0),
        ("jobs = 3\n", 12.0),
        ("[jobs\n", 12.0),  # not TOML
        ("[bridge]\nsteer = true\n", 12.0),
    ],
)
def test_the_jobs_cap_is_read_from_the_bridges_config(tmp_path, config, hours):
    path = tmp_path / "config.toml"
    if config is not None:
        path.write_text(config)
    assert idle.max_hours(str(path)) == hours


def test_an_old_unit_alone_lets_the_vm_power_off_and_says_so(tmp_path, proc, db):
    add_rows(db, handled=NOW - 3600)
    old = {OLD_UNIT: MONO - 13 * HOURS, YOUNG_UNIT: MONO - 14 * HOURS}
    run = FakeRun(jobs=JOB_LINES, job_since=old)
    assert run_main(tmp_path, proc, db, run) == 0
    assert run.powered_off
    last = (tmp_path / "idle.log").read_text().splitlines()[-1]
    assert " power off: idle for 15 min " in last
    assert last.endswith(
        "(ignoring a background job active 14 h, past its cap of 12 h; a background job active "
        "13 h, past its cap of 12 h)"
    ), last
    assert not (tmp_path / "job-seen").exists()  # no record: no hold after it (#970, N6)


def test_a_unit_without_a_cap_holds_nothing_after_it_either(tmp_path, proc, db):
    """Review of #970, N6: a unit made by hand (no `RuntimeMaxUSec`) never holds the VM, so it
    never writes the record that the timeout after a job counts from."""
    add_rows(db, handled=NOW - 3600)
    run = FakeRun(jobs=JOB_LINES.splitlines()[0] + "\n", job_caps={OLD_UNIT: "infinity"})
    assert run_main(tmp_path, proc, db, run) == 0
    assert run.powered_off and not (tmp_path / "job-seen").exists()


def test_a_record_in_the_future_counts_as_now(tmp_path, proc, db):
    """Review of #970, N5: with the clock set back since a tick saw a job (or a login), the
    record's mtime lies ahead; it counts as now, and is rewritten so (not in a dry run), so it
    holds the VM for one timeout, not for the skew."""
    add_rows(db, handled=NOW - 3600)
    seen, login = tmp_path / "job-seen", tmp_path / "login"
    for path in (seen, login):
        path.touch()
        os.utime(path, (NOW + 86400, NOW + 86400))
    run_main(tmp_path, proc, db, FakeRun(), "--dry-run")
    assert seen.stat().st_mtime == NOW + 86400  # a dry run writes nothing
    run = FakeRun()
    run_main(tmp_path, proc, db, run)
    assert not run.powered_off and seen.stat().st_mtime == login.stat().st_mtime == NOW
    log = (tmp_path / "idle.log").read_text()
    assert "a background job ran 0 min ago" in log and "logged in 0 min ago" in log


def test_jobs_unknown_hold_for_the_jobs_cap_in_a_row_then_no_longer(tmp_path, proc, db):
    """Review rounds 2 and 3 of #924: no job can start while agent's manager doesn't answer,
    and any job running then has ended at its cap, the bridge's `[jobs] max_hours` (12 by
    default): the unknown holds that long and 15 minutes, and the verdict says why it no
    longer does."""
    add_rows(db, handled=NOW - 3600)
    record, limit = tmp_path / "jobs-unknown", 12 * HOURS + GRACE
    run = FakeRun(jobs=None)
    run_main(tmp_path, proc, db, run)
    assert not run.powered_off and record.read_text() == f"{NOW:.0f}\n"
    assert "stay up: background jobs unknown" in (tmp_path / "idle.log").read_text()
    record.write_text(f"{NOW - limit + 60:.0f}\n")  # a minute short
    run = FakeRun(jobs=None)
    run_main(tmp_path, proc, db, run)
    assert not run.powered_off
    record.write_text(f"{NOW - limit:.0f}\n")
    (tmp_path / "config.toml").write_text("[jobs]\nmax_hours = 24\n")  # a longer cap holds
    run = FakeRun(jobs=None)
    run_main(tmp_path, proc, db, run)
    assert not run.powered_off
    (tmp_path / "config.toml").unlink()
    run = FakeRun(jobs=None)
    assert run_main(tmp_path, proc, db, run) == 0
    assert run.powered_off
    last = (tmp_path / "idle.log").read_text().splitlines()[-1]
    assert last.endswith("(ignoring background jobs unknown for 12 h 15 min)"), last
    # listed again: the record goes, and the next unknown counts from then
    run_main(tmp_path, proc, db, FakeRun())
    assert not record.exists()


def test_a_dry_run_writes_no_unknown_record(tmp_path, proc, db):
    """Review round 4 of #924: `--dry-run` writes nothing, the unknown's start included; it
    reads one an earlier tick wrote, and leaves it."""
    add_rows(db, handled=NOW - 3600)
    record = tmp_path / "jobs-unknown"
    run_main(tmp_path, proc, db, FakeRun(jobs=None), "--dry-run")
    assert not record.exists()
    record.write_text(f"{NOW - 13 * HOURS:.0f}\n")
    run = FakeRun(jobs=None)
    run_main(tmp_path, proc, db, run, "--dry-run")
    assert record.read_text() == f"{NOW - 13 * HOURS:.0f}\n" and not run.powered_off
    assert "(ignoring background jobs unknown for 13 h)" in (tmp_path / "idle.log").read_text()
    run_main(tmp_path, proc, db, FakeRun(), "--dry-run")
    assert record.exists()  # listed again, but a dry run removes nothing either
    assert idle.unknown_since(str(record), NOW, False, write=False) is None
    assert idle.unknown_since(str(tmp_path / "none"), NOW, True, write=False) == NOW


def test_since_when_the_jobs_are_unknown_is_recorded_once(tmp_path):
    path = str(tmp_path / "jobs-unknown")
    assert idle.unknown_since(path, NOW, True) == NOW
    assert idle.unknown_since(path, NOW + 600, True) == NOW  # the first time is kept
    assert idle.unknown_since(path, NOW - 600, True) == NOW - 600  # clock set back: now
    assert idle.unknown_since(path, NOW, False) is None and not (tmp_path / "jobs-unknown").exists()
    assert idle.unknown_since(path, NOW, False) is None  # nothing to remove: no error
    (tmp_path / "jobs-unknown").write_text("garbage\n")
    assert idle.unknown_since(path, NOW + 5, True) == NOW + 5  # unreadable: from now
    for text in ("-inf", "nan"):  # no time: `-inf` ended the jobs' hold at once (#1371)
        (tmp_path / "jobs-unknown").write_text(f"{text}\n")
        assert idle.unknown_since(path, NOW + 9, True, write=False) == NOW + 9, text
        assert idle.unknown_since(path, NOW + 9, True) == NOW + 9, text
        assert (tmp_path / "jobs-unknown").read_text() == f"{NOW + 9:.0f}\n"
    blocked = str(tmp_path / "missing-dir" / "jobs-unknown")
    assert idle.unknown_since(blocked, NOW, True) == NOW  # a write that fails holds from now


def test_a_running_job_holds_the_vm_up_whatever_its_load(tmp_path, proc, db):
    """#655: a job that sleeps or waits holds the VM, with no turn, no login and load 0.05;
    once it has ended, the timeout counts from the last tick that saw it (Codex round 1 on
    #970), then the VM powers off. No age: the job's own cap (`RuntimeMaxSec`) ends it."""
    add_rows(db, handled=NOW - 3600)
    run = FakeRun(jobs=JOB_LINES.splitlines()[0] + "\n")
    assert run_main(tmp_path, proc, db, run) == 0
    assert not run.powered_off
    log = (tmp_path / "idle.log").read_text()
    assert "stay up: 1 background job running" in log and "turn" not in log
    seen = tmp_path / "job-seen"
    os.utime(seen, (NOW - 1000, NOW - 1000))  # last seen more than 15 minutes ago
    run = FakeRun()
    assert run_main(tmp_path, proc, db, run) == 0
    assert run.powered_off
    last = (tmp_path / "idle.log").read_text().splitlines()[-1]
    assert "power off: idle for 15 min (no turn, no job, no login, load 0.05" in last


def test_a_job_that_ends_between_two_ticks_keeps_the_vm_up_for_the_timeout(tmp_path, proc, db):
    """Codex round 1 on #970: zab's database shows a job's end only once the bridge's watcher
    has posted it and its report turn has started, at its next pass. A tick in between, its
    last message an hour old, must not power the VM off before that: the timeout counts from
    the last tick that saw the job, a report turn's start then extends it, and with
    `--no-report` the timeout still runs after the end. `--dry-run` writes nothing."""
    add_rows(db, handled=NOW - 7200)  # a 2-hour job, nothing else since
    seen = tmp_path / "job-seen"
    run_main(tmp_path, proc, db, FakeRun(jobs=JOB_LINES.splitlines()[0] + "\n"), "--dry-run")
    assert not seen.exists()
    run_main(tmp_path, proc, db, FakeRun(jobs=JOB_LINES.splitlines()[0] + "\n"))
    assert seen.stat().st_mtime == NOW  # the tick's clock, not the file system's
    os.utime(seen, (NOW - 60, NOW - 60))  # the job ended within the last minute
    run = FakeRun()  # no unit, and no end post or report turn yet
    assert run_main(tmp_path, proc, db, run) == 0
    assert not run.powered_off
    assert "stay up: a background job ran 1 min ago" in (tmp_path / "idle.log").read_text()
    os.utime(seen, (NOW - 15 * 60, NOW - 15 * 60))  # the timeout since, and no turn
    assert run_main(tmp_path, proc, db, run) == 0
    assert run.powered_off


def test_jobs_that_cant_be_listed_hold_the_vm_up(tmp_path, proc, db):
    """A `systemctl` that fails never powers a VM off (module doc), nor one that times out."""
    add_rows(db, handled=NOW - 3600)
    run = FakeRun(jobs=None)
    run_main(tmp_path, proc, db, run)
    assert not run.powered_off
    assert "stay up: background jobs unknown" in (tmp_path / "idle.log").read_text()

    def timeout(argv, **kwargs):
        if argv == idle.JOBS_ACTIVE:
            raise subprocess.TimeoutExpired(argv, 30)
        return FakeRun()(argv, **kwargs)

    assert gather(tmp_path, proc, db, timeout).running_jobs is None


def test_a_spare_counts_running_jobs_too(tmp_path, proc):
    """Every rule but the database holds on a spare (#715), this one too."""
    run, spare_log = FakeRun(jobs=JOB_LINES), tmp_path / "spare.log"
    none = tmp_path / "none.db"
    run_main(tmp_path, proc, none, run, "--spare", minutes="10", spare_log=str(spare_log))
    assert not run.powered_off
    assert "stay up: 2 background jobs running" in spare_log.read_text()


# ------------------------------------------------------------------ a spare's (#715)


def test_admin_tomls_spare_idle_stop_has_idle_stops_bounds():
    """`spare_idle_stop`'s bounds and default (zab.admin.config) are idle stop's own."""
    from zab.admin.config import IDLE_STOP_MINUTES, SPARE_IDLE_STOP

    assert IDLE_STOP_MINUTES[0] == idle.MIN_MINUTES <= SPARE_IDLE_STOP


def test_a_spare_without_zabs_database_powers_off_when_idle(tmp_path, proc):
    """#715: a spare has no bridge, so no database; with `--spare` that holds nothing, and its
    verdicts go to the spare's log, never to the participant's idle stop's."""
    none = tmp_path / "none.db"
    got = gather(tmp_path, proc, none, FakeRun(), spare=True)
    assert got.running_turns == 0 and not got.errors and got.last_activity is None
    assert idle.hold_reasons(got, 10, 0.5) == []
    run, spare_log = FakeRun(), tmp_path / "spare.log"
    done = run_main(tmp_path, proc, none, run, "--spare", minutes="10", spare_log=str(spare_log))
    assert done == 0 and run.powered_off
    assert "power off: idle for 10 min" in spare_log.read_text()
    assert not (tmp_path / "idle.log").exists()
    # without --spare, the same VM stays up: its database is missing (PM on #218)
    run = FakeRun()
    run_main(tmp_path, proc, none, run, minutes="10")
    assert not run.powered_off
    assert "cannot read zab's database: missing" in (tmp_path / "idle.log").read_text()


@pytest.mark.parametrize(
    ("changes", "who", "why"),
    [
        ({"uptime": "300.00 100.00\n"}, "", "up only 5 min"),
        ({"loadavg": "3.00 2.10 1.00 4/300 4242\n"}, "", "load 2.10"),
        ({}, "ubuntu pts/0 2026-10-11 12:00\n", "logged in: ubuntu@pts/0"),
    ],
)
def test_a_spare_keeps_idle_stops_other_rules(tmp_path, proc, changes, who, why):
    """#715's rules are idle stop's own: its first N minutes, the load, a login."""
    for name, text in changes.items():
        (proc / name).write_text(text)
    run, spare_log = FakeRun(who=who), tmp_path / "spare.log"
    none = tmp_path / "none.db"
    run_main(tmp_path, proc, none, run, "--spare", minutes="10", spare_log=str(spare_log))
    assert not run.powered_off
    assert why in spare_log.read_text()


def test_a_spare_keeps_the_hold(tmp_path, proc):
    """The hold push_config.py writes covers a spare being adopted (#715)."""
    (tmp_path / "hold").write_text(f"{NOW + 600:.0f}\n")
    os.utime(tmp_path / "hold", (NOW, NOW))
    run, spare_log = FakeRun(), tmp_path / "spare.log"
    none = tmp_path / "none.db"
    run_main(tmp_path, proc, none, run, "--spare", minutes="10", spare_log=str(spare_log))
    assert not run.powered_off
    assert "held by a rollout until" in spare_log.read_text()


# --------------------------------------------------- idle for a rollout of idle VMs (#996)


def idle_facts(**changes) -> dict:
    """`use_facts`'s answer from an idle VM, zab last active 11 minutes ago, but for `changes`."""
    out = {"now": NOW, "uptime": 300.0, "turns": 0, "activity": NOW - 660, "jobs": 0,
           "logins": [], "load": 0.05, "hold": None}  # fmt: skip
    return {**out, **changes}


@pytest.mark.parametrize(
    ("changes", "reasons"),
    [
        ({}, []),
        ({"activity": None, "hold": NOW - 1}, []),  # no activity ever; a hold that expired
        ({"turns": 1}, ["1 turn(s) running"]),
        ({"jobs": 2}, ["2 background job(s) running"]),
        ({"logins": ["ubuntu@pts/0"]}, ["logged in: ubuntu@pts/0"]),
        ({"activity": NOW - 540}, ["zab active 9 min ago"]),  # within the 10 minutes, not boot's
        ({"activity": NOW + 59}, ["zab active 0 min ago"]),
        ({"activity": NOW + 2520}, ["zab's newest activity is dated 42 min in the future"]),
        ({"activity": 10**300}, [FUTURE]),
        ({"load": 0.5}, ["load 0.50"]),
        ({"hold": NOW + 600}, [idle.HELD]),
        ({"load": None, "hold": "x"}, ["load unknown", "its hold unknown"]),
        ({"turns": None, "now": None}, ["its time unknown", "turns unknown"]),
        # Codex round 1 on #1058: a hold that can't be read, a negative load, and numbers too
        # large for a float, from the VM's own answer, are unknown, never idle or an error
        ({"hold": "unknown"}, ["its hold unknown"]),
        ({"load": -1}, ["load unknown"]),
        ({"load": 10**309, "hold": 10**309}, ["load unknown", "its hold unknown"]),
        ({"now": 10**309}, ["its time unknown"]),
        ({"load": 1200.0}, ["load >= 999.00"]),  # past the cap: said as at least it (round 2)
    ],
)
def test_not_idle_names_each_reason(changes, reasons):
    """Idle stop's rules over the last N minutes (design §4 of #996), each one a reason; the
    uptime isn't one: a VM up 5 minutes, its zab last active before its boot, is idle."""
    assert idle.not_idle(idle_facts(**changes), 10) == reasons
    assert idle.not_idle(None, 10) == [idle.USE_UNREAD]


def test_use_facts_reads_the_load_and_the_hold(proc, tmp_path):
    """The 5-minute load, and the hold's expiry: null without one, as idle stop reads it."""
    hold, config = tmp_path / "hold", str(tmp_path / "none.toml")
    got = idle.use_facts(FakeRun(), str(proc), now=NOW, pid=1, monotonic=MONO, config=config,
                         hold=str(hold))  # fmt: skip
    assert got["load"] == 0.05 and got["hold"] is None and idle.not_idle(got, 10) == []
    hold.write_text(f"{NOW + 600:.0f}\n")
    os.utime(hold, (NOW, NOW))
    (proc / "loadavg").write_text("2.00 1.25 1.00 4/300 4242\n")
    got = idle.use_facts(FakeRun(), str(proc), now=NOW, pid=1, monotonic=MONO, config=config,
                         hold=str(hold))  # fmt: skip
    assert got["load"] == 1.25 and got["hold"] == NOW + 600
    assert idle.not_idle(got, 10) == ["load 1.25", idle.HELD]
    hold.write_bytes(b"\xff\xfe")  # not text: unreadable, an hour from its mtime (review N2)
    got = idle.use_facts(FakeRun(), str(proc), now=NOW, pid=1, monotonic=MONO, config=config,
                         hold=str(hold))  # fmt: skip
    assert got["hold"] == hold.stat().st_mtime + 3600


def test_a_hold_whose_expiry_and_mtime_dont_read_is_unknown(tmp_path, monkeypatch):
    """Codex round 1 on #1058: `read_hold` gives None when neither the hold's text nor its mtime
    reads; `use_facts` keeps that None for a hold that isn't there alone."""
    assert idle.hold_fact(str(tmp_path / "none")) is None
    blocked = tmp_path / "a-file" / "hold"  # every read and stat of it fails, not as missing
    (tmp_path / "a-file").write_text("")
    assert idle.read_hold(str(blocked)) is None
    assert idle.hold_fact(str(blocked)) == idle.HOLD_UNKNOWN == "unknown"
    there = tmp_path / "hold"
    there.write_bytes(b"\xff")  # there, not text, and its mtime unread
    monkeypatch.setattr(idle, "read_mtime", lambda path: None)
    assert idle.hold_fact(str(there)) == idle.HOLD_UNKNOWN
    assert idle.not_idle(idle_facts(hold=idle.hold_fact(str(there))), 10) == ["its hold unknown"]
