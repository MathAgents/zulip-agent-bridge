"""Library updates at the bots' quiet moment (#1186; ADMIN §1.9, `zab.admin.librestart`): the
bots of `botkit` with the real `Planning` and `Runner`, a stand-in for systemctl whose units the
oneshot restarts when the bot rewrites its request, and an apt history. When an update is due,
a round only at a quiet moment, every workshop held meanwhile, the restarts read back by their
InvocationIDs, the record, the bots' own restart last, and `GAP`."""

import asyncio
import gzip
import json
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from zab.admin import librestart
from zab.admin import runner as runner_mod
from zab.admin.librestart import APT_RUNS, APT_UNIT, BOT, OTHERS, REQUEST, SYSTEMCTL, UNITS, Rounds
from zab.admin.planning import ROUND, Planning, round_busy
from zab.admin.plans import PENDING, PLANNING, REFUSED
from zab.admin.runner import Runner

from .botkit import HARVARD, HARVARD_CH, OLGA, audit_text, incoming, make_site

pytestmark = pytest.mark.integration
NOW = 1_800_000_000.0  # botkit's clock
COLLECTOR, CONSOLE, WAKER, STARTER = OTHERS
STOP = 'import sys\nprint("bob: would stop i-2" if "--dry-run" in sys.argv else "bob: stopped")\n'
STATUS = 'print(\'{"schema": 1, "vms": []}\')\n'


def apt(ts: float) -> str:
    """apt's way of writing a time: local, two spaces after the date."""
    return time.strftime("%Y-%m-%d  %H:%M:%S", time.localtime(ts))


def run_entry(start: float, end: float | None, change: str = "Upgrade") -> str:
    lines = [f"Start-Date: {apt(start)}", "Commandline: /usr/bin/unattended-upgrade",
             f"{change}: libssl3t64:amd64 (3.0.13-0ubuntu3.4, 3.0.13-0ubuntu3.5)"]  # fmt: skip
    return "\n".join([*lines, *([f"End-Date: {apt(end)}"] if end is not None else [])]) + "\n\n"


class Systemd:
    """`subprocess.run`'s stand-in for `systemctl show`: each unit's ActiveState, start and
    InvocationID. A rewrite of the bot's request is the oneshot's run: each of `OTHERS` that is
    active restarts (a new invocation, started now), but those in `stuck`; one in `retrying`
    gets its new invocation, but its start fails, and it waits to retry (`activating`)."""

    def __init__(self, request: Path, started: float) -> None:
        self.request, self.stuck, self.retrying, self.runs = request, set(), set(), 0
        self.seen = request.read_bytes() if request.exists() else b""  # an earlier round's
        self.calls: list[list[str]] = []
        self.units = {u: ["active", started, f"{n:032x}"] for n, u in enumerate(UNITS)}
        self.units[APT_UNIT] = ["inactive", 0.0, ""]  # unattended-upgrades', idle
        self.counter = 100

    def __call__(self, argv, **options):
        assert options["check"] is False and options["timeout"] > 0
        assert argv[:3] == [SYSTEMCTL, "show", "--timestamp=unix"]
        self.calls.append(argv)
        written = self.request.read_bytes() if self.request.exists() else b""
        if written != self.seen:  # the path unit's start of the oneshot
            self.seen, self.runs = written, self.runs + 1
            for unit in OTHERS:
                if self.units[unit][0] == "active" and unit not in self.stuck:
                    self.counter += 1
                    self.units[unit][1:] = [NOW, f"{self.counter:032x}"]
                    if unit in self.retrying:
                        self.units[unit][0] = "activating"
        names = argv[9:]
        blocks = [f"InvocationID={i}\nActiveEnterTimestamp=@{int(t)}\nActiveState={s}"
                  for s, t, i in (self.units[n] for n in names)]  # fmt: skip
        return subprocess.CompletedProcess(argv, 0, "\n\n".join(blocks) + "\n", "")


@pytest.fixture
def site(tmp_path, monkeypatch):
    site = make_site(tmp_path)
    layout = replace(site.paths.layout, release=str(tmp_path / "release"), python=sys.executable)
    site.paths = replace(site.paths, layout=layout)
    for name, body in (("aws/power.py", STOP), ("admin/status.py", STATUS)):  # a `!stop`'s
        path = tmp_path / "release" / "workshop" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    (tmp_path / "apt").mkdir()
    (tmp_path / "apt" / "history.log").write_text(run_entry(NOW - 3700, NOW - 3600))
    monkeypatch.setattr(runner_mod, "GRACE", 0.3)
    monkeypatch.setattr(librestart, "RUN_POLL", 0.005)
    monkeypatch.setattr(librestart, "SETTLE", 5.0)
    return site


def make(site, restarts: list[int]):
    srv = site.server()
    srv.planner = Planning(Runner(srv, vms=lambda fleet, names: {}),
                           restart=lambda: restarts.append(1))  # fmt: skip
    systemd = Systemd(Path(site.paths.state, REQUEST), NOW - 7200)
    srv.librestart = Rounds(srv, history=site.tmp / "apt" / "history.log", command=systemd)
    srv.systemd, srv.restarts = systemd, restarts
    return srv


@pytest.fixture
async def server(site):
    srv = make(site, [])
    await srv.start()
    yield srv
    await srv.close()


def records(site) -> list[dict]:
    lines = audit_text(site.audit).splitlines()
    return [r for r in map(json.loads, lines) if r["event"] == librestart.EVENT]


def requested(site) -> bool:
    """Whether the bot has written its request (make_site makes none)."""
    return Path(site.paths.state, REQUEST).exists()


async def settled(server):
    while server.planner.tasks:
        await asyncio.gather(*list(server.planner.tasks), return_exceptions=True)


def test_the_upgrade_is_apts_newest_run_that_replaced_files(tmp_path):
    """The End-Date of the newest run with an upgrade, a reinstall or a downgrade (or a removal,
    below), read from the history and the month before (`.1.gz`, compressed at rotation); not a
    run that only installs. A run with no End-Date is under way (`APT_RUNS`), unless it is an
    hour old: cut, counted at its start. No history at all: no upgrade."""
    history = tmp_path / "history.log"
    assert librestart.upgraded(history, NOW) is None
    older = run_entry(NOW - 90000, NOW - 89000) + run_entry(NOW - 80000, NOW - 79000, "Reinstall")
    Path(f"{history}.1.gz").write_bytes(gzip.compress(older.encode()))
    history.write_text("")  # just rotated
    assert librestart.upgraded(history, NOW) == NOW - 79000
    history.write_text(run_entry(NOW - 5000, NOW - 4000, "Downgrade")
                       + run_entry(NOW - 3000, NOW - 2000, "Install"))  # fmt: skip
    assert librestart.upgraded(history, NOW) == NOW - 4000
    history.write_text(history.read_text() + run_entry(NOW - 60, None))
    assert librestart.upgraded(history, NOW) == APT_RUNS
    assert librestart.upgraded(history, NOW + librestart.STALE_RUN) == NOW - 60


@pytest.mark.parametrize("gone", ["Remove", "Purge"])
def test_a_library_replaced_by_another_package_counts(tmp_path, gone):
    """#1226 (Codex on #1211): a library replaced by another package is that package's
    `Install:` and, when the old package is removed, the old one's `Remove:` or `Purge:`; a unit
    that maps the old one runs on its deleted files. Each counts as an upgrade, a removal alone
    too, which costs one restart at a quiet moment."""
    history = tmp_path / "history.log"
    replaced = run_entry(NOW - 3000, NOW - 2000, "Install").replace(
        "\nEnd-Date", f"\n{gone}: libssl3:amd64 (3.0.2-0ubuntu1.18)\nEnd-Date"
    )
    history.write_text(run_entry(NOW - 5000, NOW - 4000) + replaced)
    assert librestart.upgraded(history, NOW) == NOW - 2000
    history.write_text(run_entry(NOW - 5000, NOW - 4000) + run_entry(NOW - 1000, NOW - 900, gone))
    assert librestart.upgraded(history, NOW) == NOW - 900


def test_the_units_starts_as_systemctl_shows_them(tmp_path):
    systemd = Systemd(tmp_path / "request", NOW - 7200)
    systemd.units[STARTER][0] = "inactive"
    found = librestart.units(systemd)
    assert found[BOT] == ("active", NOW - 7200, f"{0:032x}") and found[STARTER][0] == "inactive"
    assert librestart.outdated(found, NOW - 3600) == [BOT, COLLECTOR, CONSOLE, WAKER]
    assert librestart.outdated(found, NOW - 9000) == []

    def odd(argv, **options):  # a block short, or a failure: it can't say
        done = systemd(argv, **options)
        return subprocess.CompletedProcess(argv, 0, done.stdout.split("\n\n", 1)[1], "")

    assert librestart.units(odd) == {}
    failing = lambda argv, **o: subprocess.CompletedProcess(argv, 1, "", "Access denied")  # noqa: E731
    assert librestart.units(failing) == {}


async def test_a_look_finds_an_update_due_only_for_a_running_unit_started_before(site, server):
    rounds, systemd = server.librestart, server.systemd
    assert await rounds.look() == NOW - 3600
    for unit in UNITS:
        systemd.units[unit][1] = NOW - 1800  # every unit started since
    assert await rounds.look() is None
    systemd.units[STARTER][1:] = [NOW - 7200, "x" * 32]
    systemd.units[STARTER][0] = "inactive"  # the starter's service, idle since: not running
    assert await rounds.look() is None
    (site.tmp / "apt" / "history.log").write_text(run_entry(NOW - 60, None))  # apt runs now
    systemd.units[WAKER][1] = NOW - 7200
    assert await rounds.look() is None


async def test_a_round_restarts_the_others_and_records_it_and_the_hold_ends(site, server):
    """The bot started after the upgrade, the others before: the request is rewritten, each of
    the others that runs restarts, the record says so, and every workshop is free again, the
    bots not restarted. The idle starter's service is neither restarted nor unchanged."""
    server.systemd.units[BOT][1] = NOW - 1800
    server.systemd.units[STARTER][0] = "inactive"
    planner = server.planner
    assert planner.hold_round() and planner.busy("harvard-2026") == ROUND
    await server.librestart.round(NOW - 3600)
    assert server.systemd.runs == 1
    (record,) = records(site)
    assert {k: record[k] for k in ("outcome", "outdated", "restarted", "unchanged", "bots")} == {
        "outcome": "restarted", "outdated": [COLLECTOR, CONSOLE, WAKER],
        "restarted": [COLLECTOR, CONSOLE, WAKER], "unchanged": [], "bots": False,
    }  # fmt: skip
    assert record["upgraded"] == "2027-01-15T07:00:00Z" and "workshop" not in record
    assert planner.busy("harvard-2026") is None and server.restarts == []
    assert server.librestart.last == site.clock.now


async def test_with_the_bot_started_before_the_bots_restart_last_still_holding_every_workshop(
    site, server
):
    planner = server.planner
    assert planner.hold_round()
    await server.librestart.round(NOW - 3600)
    assert records(site)[-1]["bots"] is True and server.restarts == [1]
    assert planner.busy("harvard-2026") == planner.busy("") == planner.busy("zab-test") == ROUND
    assert not planner.hold_growth("harvard-2026", "alice")  # and no disk grows


async def test_a_unit_that_doesnt_restart_is_named_and_the_round_counts(site, server, monkeypatch):
    monkeypatch.setattr(librestart, "RUN_WAIT", 0.2)
    server.systemd.stuck = {WAKER}
    assert server.planner.hold_round()
    await server.librestart.round(NOW - 3600)
    (record,) = records(site)
    assert record["outcome"] == "incomplete" and record["unchanged"] == [WAKER]
    assert record["restarted"] == [COLLECTOR, CONSOLE, STARTER]
    assert not server.librestart.may(site.clock.now + librestart.GAP - 1)


async def test_a_round_systemctl_cant_answer_asks_and_records_nothing(site, server):
    server.librestart.command = lambda argv, **o: subprocess.CompletedProcess(argv, 1, "", "")
    assert server.planner.hold_round()
    await server.librestart.round(NOW - 3600)
    assert records(site) == [] and not requested(site)
    assert server.planner.busy("harvard-2026") is None and server.librestart.last is None


async def test_under_the_hold_apt_is_read_again(site, server):
    """Codex round 1 on #1211: the look's upgrade may be half an hour old. An apt run under way
    by the round defers it, the hold released and the upgrade kept; one ended since, newer, is
    the round's; units all started after it skip the round, with no request and no record."""
    rounds, history = server.librestart, site.tmp / "apt" / "history.log"
    history.write_text(history.read_text() + run_entry(NOW - 60, None))
    assert server.planner.hold_round()
    await rounds.round(NOW - 3600)
    assert rounds.upgrade == NOW - 3600 and records(site) == [] and not requested(site)
    assert server.planner.busy("harvard-2026") is None
    history.write_text(run_entry(NOW - 60, NOW - 30))
    for unit in UNITS:
        server.systemd.units[unit][1] = NOW - 45  # after the look's upgrade, before this one
    assert server.planner.hold_round()
    await rounds.round(NOW - 3600)
    assert records(site)[-1]["upgraded"] == "2027-01-15T07:59:30Z" and server.restarts == [1]
    server.planner.release_round()  # the bots' restart, which keeps the hold, done
    for unit in UNITS:
        server.systemd.units[unit][1] = NOW
    rounds.last = None
    assert server.planner.hold_round()
    await rounds.round(NOW - 3600)
    assert len(records(site)) == 1 and server.planner.busy("harvard-2026") is None


async def test_a_unit_waiting_to_retry_its_start_was_not_restarted(site, server, monkeypatch):
    """Codex round 1 on #1211: `activating` with a new invocation is also a start that failed
    and waits to retry (`auto-restart`): not restarted."""
    monkeypatch.setattr(librestart, "RUN_WAIT", 0.2)
    server.systemd.retrying = {WAKER}
    assert server.planner.hold_round()
    await server.librestart.round(NOW - 3600)
    record = records(site)[-1]
    assert record["outcome"] == "incomplete" and record["unchanged"] == [WAKER]


async def test_a_refused_requests_answer_on_its_way_holds_the_round_off(site, server):
    """The review of #1211, B1: a refusal makes its plan REFUSED, final, before its answer is
    posted; until it is, its task is the planner's, and neither the round nor the bots' restart
    may come (`quiet` reads `Planning.tasks`, which holds `!status` too)."""
    script = site.tmp / "release" / "workshop" / "aws" / "power.py"
    script.write_text("import sys\nsys.exit(1)\n")  # its dry run fails: refused
    planner, posted = server.planner, asyncio.Event()
    say = planner._say

    async def held(plan, text, *args, **kwargs):
        await posted.wait()
        return await say(plan, text, *args, **kwargs)

    planner._say = held
    bot = next(b for b in server.bots if b.user_id == HARVARD)
    await bot.on_message(incoming(OLGA, "!stop bob", stream=HARVARD_CH, mid=6001))
    for _ in range(500):
        rows = server.store.db.execute("SELECT state FROM plans").fetchall()
        if rows and rows[0][0] == REFUSED:
            break
        await asyncio.sleep(0.01)
    assert rows == [(REFUSED,)] and planner.tasks
    assert not planner.hold_round() and not planner.quiet(holding=True)
    posted.set()
    await settled(server)
    assert planner.hold_round()


async def test_a_month_end_cancel_on_its_way_holds_the_round_off(site, server):
    """Codex round 3 on #1211: the bot awaits a `!month-end cancel` itself, not as a task; a
    restart before it reached the schedule would lose it, and its teardown would run. Until it
    ends, neither the round nor the bots' restart may come (`handling`). Checked once the
    command is inside `Planning.cancel`, past the fleet's read, which the count covers too
    (#1226; Codex round 2 on #1245)."""
    planner, entered, reached = server.planner, asyncio.Event(), asyncio.Event()

    async def held(*args, **kwargs):
        entered.set()
        await reached.wait()

    planner.cancel = held
    bot = next(b for b in server.bots if b.user_id == HARVARD)
    task = asyncio.create_task(
        bot.on_message(incoming(OLGA, "!month-end cancel bob", stream=HARVARD_CH, mid=6001))
    )
    await asyncio.wait_for(entered.wait(), 5)
    assert server.handling == 1 and not planner.tasks
    assert not planner.hold_round() and not planner.quiet(holding=True)
    reached.set()
    await task
    assert server.handling == 0 and planner.hold_round()


async def test_a_command_counts_from_its_arrival_before_the_fleet_is_read(site, server):
    """#1226 (Codex on #1211): the bot reads the fleet, in a thread, before `Planning.handle`;
    a round held in that gap, and the bots' restart after it, would lose a `!month-end
    cancel`. The command counts in `handling` from its arrival, the read included."""
    planner, read, reading = server.planner, server.read_fleet, asyncio.Event()
    going = asyncio.Event()

    async def slow(ws):
        reading.set()
        await going.wait()
        return await read(ws)

    server.read_fleet = slow
    planner.cancel = lambda *args, **kwargs: asyncio.sleep(0)
    bot = next(b for b in server.bots if b.user_id == HARVARD)
    task = asyncio.create_task(
        bot.on_message(incoming(OLGA, "!month-end cancel bob", stream=HARVARD_CH, mid=6001))
    )
    await asyncio.wait_for(reading.wait(), 5)
    assert server.handling == 1 and not planner.hold_round()
    assert not planner.quiet(holding=True)
    going.set()
    await task
    assert server.handling == 0 and planner.hold_round()


async def test_a_tick_on_its_way_holds_the_round_off_and_none_starts_during_one(site, server):
    """The review of #1211, B1: a month-end warning DM goes out in `tick`, recorded UNSURE
    first, so a restart that cut it would leave it counted as sent. A tick under way holds the
    round and the bots' restart off; while the round holds every workshop, no tick runs."""
    planner, going, ran = server.planner, asyncio.Event(), []

    async def held():
        ran.append(1)
        await going.wait()

    planner._tick = held
    task = asyncio.create_task(planner.tick())
    await asyncio.sleep(0.05)
    assert planner.ticking and not planner.hold_round() and not planner.quiet(holding=True)
    going.set()
    await task
    assert not planner.ticking and planner.hold_round()
    await planner.tick()  # under the hold: nothing
    assert ran == [1]


async def test_unattended_upgrades_running_defers_the_look_and_the_round(site, server):
    """The review of #1211, N2: unattended-upgrades runs its upgrades as several apt runs; in a
    gap between two, the history shows none under way, but `apt-daily-upgrade.service` is
    active. Neither a look nor a round goes on meanwhile."""
    server.systemd.units[APT_UNIT][0] = "activating"
    assert await server.librestart.look() is None
    assert server.planner.hold_round()
    await server.librestart.round(NOW - 3600)
    assert server.librestart.upgrade == NOW - 3600 and records(site) == []
    assert not requested(site) and server.planner.busy("harvard-2026") is None


@pytest.mark.parametrize("answer", ["fails", "empty"])
async def test_no_answer_on_unattended_upgrades_counts_as_running(site, server, answer, caplog):
    """#1226 (Codex on #1211): a `systemctl` query for `apt-daily-upgrade.service` that fails,
    or answers no ActiveState, read as apt idle. It counts as running: the look finds nothing
    due, and the round is deferred, its upgrade kept; logged once until systemctl answers."""
    systemd, rounds = server.systemd, server.librestart

    def apt_unit_unknown(argv, **options):
        if argv[9:] != [APT_UNIT]:
            return systemd(argv, **options)
        if answer == "fails":
            return subprocess.CompletedProcess(argv, 1, "", "Failed to connect to bus")
        return subprocess.CompletedProcess(argv, 0, "InvocationID=\nActiveEnterTimestamp=\n", "")

    rounds.command = apt_unit_unknown
    caplog.set_level("WARNING", logger=librestart.__name__)
    assert await rounds.look() is None
    assert server.planner.hold_round()
    await rounds.round(NOW - 3600)
    assert rounds.upgrade == NOW - 3600 and records(site) == [] and not requested(site)
    assert server.planner.busy("harvard-2026") is None
    said = [r.getMessage() for r in caplog.records if APT_UNIT in r.getMessage()]
    assert said == [f"library updates: systemctl can't say whether {APT_UNIT} runs: deferred"]
    rounds.command = systemd  # it answers again: idle, and the round goes on
    assert await rounds.look() == NOW - 3600


async def test_past_settle_the_bots_restart_waits_for_the_next_quiet_moment(
    site, server, monkeypatch
):
    """Codex round 2 on #1211, #2: a request or a `!status` made during the round that is
    still under way after `SETTLE` (now past `!status`'s timeout) is never cut: the hold ends,
    and the task restarts the bots at the next quiet moment, with no other round."""
    monkeypatch.setattr(librestart, "SETTLE", 0.1)
    monkeypatch.setattr(librestart, "FIRST", 0.0)
    monkeypatch.setattr(librestart, "POLL", 0.01)
    planner, done = server.planner, asyncio.Event()
    assert planner.hold_round()
    planner.spawn(done.wait())  # a request's task, made during the round
    await server.librestart.round(NOW - 3600)
    assert records(site)[-1]["bots"] is True and server.restarts == []
    assert server.librestart.bots_due and planner.busy("harvard-2026") is None
    task = asyncio.create_task(server.librestart.run())
    await asyncio.sleep(0.1)
    assert server.restarts == []  # not quiet yet
    done.set()
    for _ in range(300):
        if server.restarts:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    assert server.restarts == [1] and len(records(site)) == 1 and server.systemd.runs == 1
    assert planner.busy("harvard-2026") == ROUND  # held until the bots' restart ends them


async def test_a_round_waits_for_a_quiet_moment(site, server):
    """A plan being planned, approved, applying or handed over, a disk growing or a `!status`
    read: no round. Each, gone: the round."""
    planner, store = server.planner, server.store
    plan = store.begin(workshop="harvard-2026", bot=HARVARD, requester=OLGA, command="!stop bob")
    assert plan.state == PLANNING and not planner.hold_round()
    store.db.execute("UPDATE plans SET state = ? WHERE id = ?", (PENDING, plan.id))
    for busy in ("handed", "growths"):
        attribute = getattr(planner, busy)
        attribute["harvard-2026"] = plan.id if busy == "handed" else {"alice"}
        assert not planner.hold_round(), busy
        attribute.clear()
    planner.ticking = True  # a tick, a month-end warning DM under way (the review of #1211, B1)
    assert not planner.hold_round()
    planner.ticking = False
    assert planner.hold_round()  # a pending plan stays pending through the bots' restart
    assert not planner.hold_round()  # held already


async def test_an_approval_during_a_round_is_answered_busy_and_goes_through_after(site, server):
    bot = next(b for b in server.bots if b.user_id == HARVARD)
    await bot.on_message(incoming(OLGA, "!stop bob", stream=HARVARD_CH, mid=6001))
    await settled(server)
    (plan,) = [server.store.get(r[0]) for r in server.store.db.execute("SELECT id FROM plans")]
    assert plan.state == PENDING, plan.note
    assert server.planner.hold_round()
    approve = f"!approve {plan.name} {plan.hash[:6]}"
    await bot.on_message(incoming(OLGA, approve, stream=HARVARD_CH, mid=6002))
    await settled(server)
    assert site.realm.posts(HARVARD)[-1]["content"] == round_busy(plan.name)
    assert server.store.get(plan.id).state == PENDING  # nothing recorded
    server.planner.release_round()
    await bot.on_message(incoming(OLGA, approve, stream=HARVARD_CH, mid=6003))
    await settled(server)
    assert server.store.get(plan.id).state == "done"


async def test_the_bots_restart_waits_for_a_plan_requested_during_the_round(site, server):
    """A plan requested while the round holds every workshop is planned; the bots' restart,
    which would interrupt it, waits until it is pending, or `SETTLE` on."""
    planner, store = server.planner, server.store
    assert planner.hold_round()
    plan = store.begin(workshop="harvard-2026", bot=HARVARD, requester=OLGA, command="!stop bob")
    task = asyncio.create_task(server.librestart.round(NOW - 3600))
    await asyncio.sleep(0.3)
    assert records(site)[-1]["bots"] is True and server.restarts == []
    store.db.execute("UPDATE plans SET state = ? WHERE id = ?", (PENDING, plan.id))
    await task
    assert server.restarts == [1]


async def test_the_task_takes_a_round_at_most_once_a_day_across_restarts(site, monkeypatch):
    """The task: a look, then the round at the first quiet moment; the record, read back at
    the next start, keeps `GAP`."""
    monkeypatch.setattr(librestart, "FIRST", 0.0)
    monkeypatch.setattr(librestart, "POLL", 0.01)
    restarts: list[int] = []
    for day in (0, 1):
        srv = make(site, restarts)
        await srv.start()
        if day == 1:
            assert not srv.librestart.may(site.clock.now)  # a day isn't over
            site.clock.now += librestart.GAP
            (site.tmp / "apt" / "history.log").write_text(run_entry(NOW, NOW + 60))
        task = asyncio.create_task(srv.librestart.run())
        for _ in range(500):
            if restarts[day:]:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await srv.close()
        assert srv.systemd.runs == 1 and restarts == [1] * (day + 1)
    assert len(records(site)) == 2
