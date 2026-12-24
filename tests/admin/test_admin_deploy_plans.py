"""A deploy's restart and the plans in flight (docs/ADMIN.md §2.4 step 6; #989), on the bots of
`botkit` with the real `Runner` and fake scripts (`test_admin_runner`'s rig). A restart is the
server's close and a new start, as systemd's restart of the bots is; a deploy, a new line of
`deploys.jsonl`, which the new start copies, so that the server runs another release.

What a restart does to each state, as #989 recorded it: a plan being planned is interrupted; a
pending one stays pending, and its approval then finds it STALE, since its hash names the old
release (applying and approved: `test_admin_runner`'s restart tests). Then the in-band upgrade:
its approval is answered `busy:` while a plan of any workshop applies, naming that plan's bot,
and a workshop's approval while the upgrade applies names the server's; its plan names the
plans in flight when it is made."""

import asyncio
import contextlib
import fcntl
import io
import json
import os
import sqlite3
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import zab.admin.bot as bot_module
from zab.admin import inflight, librestart, plans
from zab.admin.planning import ROUND, Planning, restart_busy
from zab.admin.plans import APPLYING, DONE, EXPIRED, INTERRUPTED, PENDING, STALE

from .botkit import (
    ADMINS_CH,
    DEE,
    GLOBAL,
    HARVARD,
    OLGA,
    OSCAR,
    TESS,
    TEST,
    TEST_CH,
    incoming,
    until,
)
from .test_admin_runner import LATE, approve, bot_of, fake, posts, request, settle, start
from .test_admin_runner import site as site  # the runner's rig: its fixture

WHY_KEPT = librestart._why_kept


@pytest.fixture(autouse=True)
def _the_deployers_restart(monkeypatch):
    """A held bot's stop by a signal is the deployer's restart here (`_why_kept`), never a
    question to this machine's systemd; the kill's own test asks its `systemctl` (#1356 item 9)."""
    monkeypatch.setattr(librestart, "_why_kept", lambda: "")


DEPLOY = {"ts": "2026-10-20T10:00:00Z", "event": "bootstrap", "version": "v0.3.0",
          "commit": "a" * 40, "tree": "b" * 64, "deployer": "drew"}  # fmt: skip
UPGRADE = DEPLOY | {"ts": "2026-10-21T10:00:00Z", "event": "upgrade", "version": "v0.3.1",
                    "commit": "c" * 40}  # fmt: skip
REPO = 'release_repo = "git@github.com:Example/zab.git"\n'
SHA = "ab" * 32


def deployed(site, *records) -> None:
    """`deploys.jsonl` as deploy.sh leaves it: root's, 0644, one line per deploy."""
    path = Path(site.paths.deploys)
    path.parent.mkdir(mode=0o755, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    path.chmod(0o644)


def held(site, name: str, *, dry: bool) -> Path:
    """A fake `workshop/<name>` whose dry run (`dry`) or apply waits, once it has begun, until
    the file it returns exists."""
    hold, began = site.tmp / f"hold-{name.replace('/', '-')}", site.tmp / "began"
    test = "DRY" if dry else "not DRY"
    fake(site, name, f"""\
        if {test}:
            pathlib.Path({str(began)!r}).write_text("x")
            while not pathlib.Path({str(hold)!r}).exists():
                time.sleep(0.02)
    """)  # fmt: skip
    return hold


async def sent(srv, text, *, sender=OLGA, bot=HARVARD, stream=None, mid=5000):
    """`text` to `bot`, without waiting for the plans' tasks: one of them is held."""
    where = {"stream": stream} if stream is not None else {}
    await bot_of(srv, bot).on_message(incoming(sender, text, mid=mid, **where))


# ------------------------------------------------------------------ a restart, by state


async def test_a_restart_interrupts_a_plan_being_planned(site):
    held(site, "aws/power.py", dry=True)
    srv = await start(site)
    try:
        await sent(srv, "!stop alice")
        await until(lambda: (site.tmp / "began").exists())
        assert srv.store.get(1).state == "planning"
    finally:
        await srv.close()  # the restart
    srv = await start(site)
    try:
        assert (srv.store.get(1).state, srv.store.get(1).note) == (INTERRUPTED, "the bot restarted")
    finally:
        await srv.close()
    assert posts(site)[-1].startswith(
        "⏹ P-1 was interrupted by a restart of the bots: nothing resumes on its own. Check "
        "`!status`, then request again."
    )


async def test_a_plan_approved_after_the_check_of_a_hand_restart_ends_visibly(site):
    """#1055: a restart of the bots by hand over SSH (BOOTSTRAP §6.5, §13.4, §16) runs
    `zab.admin.inflight --wait` first, against the running bot's state.db, which covers every
    workshop. It holds no lock, so a plan approved after it finds nothing in flight still
    applies, and the restart interrupts it: its next start marks it and says so in its
    channel, as for any restart (ADMIN §2.4 step 6)."""
    hold = held(site, "aws/power.py", dry=False)
    srv = await start(site)
    try:
        err = io.StringIO()
        done = inflight.check(Path(site.paths.state), wait=900, report=False, err=err)
        assert (done.status, done.found, err.getvalue()) == (
            0, [], "No plan is in flight on the bots.\n"
        )  # fmt: skip
        plan = await request(srv, "!stop alice")
        await approve(srv, plan)
        await until(lambda: (site.tmp / "began").exists())
        assert srv.store.get(plan.id).state == APPLYING
    finally:
        await srv.close()  # the restart, as `systemctl restart zab-admin-bot.service`
    hold.write_text("go")
    srv = await start(site)
    try:
        assert srv.store.get(plan.id).state == INTERRUPTED
    finally:
        await srv.close()
    assert posts(site)[-1].startswith(
        f"⏹ {plan.name} was interrupted by a restart of the bots: nothing resumes on its own."
    )


async def test_the_check_waits_for_a_plans_result_and_its_backup(site, monkeypatch):
    """#1298: a plan's state is final in state.db before its bot has posted its result and
    made the backup after it (ADMIN §1.7). The check, a hand restart's or deploy.sh's, waits
    for both: here the backup is held, the plan DONE and its result posted, and the check
    refuses, naming it as ending; once the backup has run, it finds nothing in flight."""
    srv = await start(site)
    state = Path(site.paths.state)
    try:
        entered, go = asyncio.Event(), asyncio.Event()
        real = srv.backups.after

        async def after(job, before):
            entered.set()
            await go.wait()
            await real(job, before)

        monkeypatch.setattr(srv.backups, "after", after)
        plan = await request(srv, "!stop alice")
        await approve(srv, plan)
        await until(entered.is_set)
        assert srv.store.get(plan.id).state == DONE
        assert posts(site)[-1].startswith(f"✅ **{plan.name}**")  # its result, posted
        err = io.StringIO()
        done = inflight.check(state, wait=0, report=False, err=err)
        assert done.status == 1 and [(f.name, f.state) for f in done.found] == [
            (plan.name, inflight.ENDING)
        ]
        assert err.getvalue().splitlines()[1] == (
            f"  {plan.name}, ended on harvard-2026's bot (!stop), posting its result or backup: "
            "the deploy refuses until it has ended."
        )
        go.set()
        await settle(srv)
        err = io.StringIO()
        done = inflight.check(state, wait=0, report=False, err=err)
        assert (done.status, err.getvalue()) == (0, "No plan is in flight on the bots.\n")
    finally:
        go.set()
        await srv.close()


async def holding(srv) -> None:
    """The bot's looks at a restart's hold, as `Holds.run` makes them, every 10 ms."""
    while True:
        await srv.holds.look()
        await asyncio.sleep(0.01)


def answered(site) -> dict | None:
    path = Path(site.paths.state) / librestart.HOLD_ANSWER
    return json.loads(path.read_text()) if path.exists() else None


async def test_a_hold_answers_approvals_busy_and_waits_for_the_apply_until_the_restart(
    site, monkeypatch
):
    """#1298: `inflight --hold`, which deploy.sh and BOOTSTRAP's hand restarts run: the bot
    holds every workshop's approvals at once, each answered `busy: the bot restarts shortly …`
    and recorded nowhere, and answers that it holds once quiet, here once the apply under way
    has ended, its result and backup included. The check then exits 0. The restart ends the
    hold: its next start removes the request a held answer served, and takes approvals again."""
    hold = held(site, "aws/power.py", dry=False)
    monkeypatch.setattr(inflight, "EVERY", 0.01)
    state = Path(site.paths.state)
    real = bot_module.PlanStore

    def store(*args, **kwargs):  # `hold.capable` first (#1325's Codex, round 5)
        assert inflight.capable(state)
        return real(*args, **kwargs)

    monkeypatch.setattr(bot_module, "PlanStore", store)
    srv = await start(site)
    looks = asyncio.create_task(holding(srv))
    try:
        plan = await request(srv, "!stop alice")
        other = await request(srv, "!stop alice", mid=5001)
        await approve(srv, plan)
        await until(lambda: (site.tmp / "began").exists())
        err = io.StringIO()
        check = asyncio.create_task(
            asyncio.to_thread(inflight.hold, state, wait=60, err=err, clock=site.clock)
        )  # the bot's clock, as on the server
        await until(lambda: srv.planner.restarting and answered(site) is not None)
        assert answered(site)["held"] is False  # the apply first
        assert srv.planner.busy("harvard-2026") == plan.id  # its ID kept (#1325's Codex)
        await approve(srv, other, mid=LATE + 1)
        assert posts(site)[-1] == restart_busy(other.name)
        assert srv.store.get(other.id).state == PENDING and not check.done()
        hold.write_text("go")
        done = await check
        assert done.status == 0 and answered(site)["held"] is True
        assert "restart them now (#1298)" in err.getvalue()
        assert srv.store.get(plan.id).state == DONE  # ended, its result and backup too
        assert inflight._answer(state / librestart.HOLD_ANSWER) == (answered(site), True)
    finally:
        looks.cancel()
        hold.write_text("go")
        srv.holds.stopping = True  # systemd's stop, its SIGTERM (`bot.serve`)
        await srv.close()  # the restart
    assert inflight._answer(state / librestart.HOLD_ANSWER) == (answered(site), False)
    assert not inflight.capable(state)  # their locks went with it (round 5)
    srv = await start(site)
    try:
        assert not (state / librestart.HOLD_REQUEST).exists()
        assert answered(site) == {"version": 1, "id": "", "held": False}
        assert not srv.planner.restarting
        await approve(srv, other, mid=LATE + 2)
        await settle(srv)
        assert srv.store.get(other.id).state == DONE
    finally:
        await srv.close()


async def test_a_hold_with_no_restart_ends_at_its_time_or_once_withdrawn(site):
    """#1298: the hold lasts until the request's `until` (the check's wait and `GRACE`), or
    until the request goes, as the check withdraws it when it gives up: approvals are taken
    again. A request no answer served yet is served by the next start. Under the hold, every
    workshop is busy (`ROUND`), so no disk growth starts, no library-update round, and no tick
    (#1325's review, B2)."""
    state = Path(site.paths.state)
    request_path = state / librestart.HOLD_REQUEST
    srv = await start(site)
    ttl = srv.config.plan_ttl_minutes * 60
    try:
        pending = await request(srv, "!stop alice")
        for ends in ("time", "withdrawn"):
            until_ = srv.clock() + 60
            request_path.write_text(json.dumps({"version": 1, "id": ends, "until": until_}))
            await srv.holds.look()
            assert srv.planner.restarting and answered(site) == {
                "version": 1, "id": ends, "held": True
            }  # fmt: skip
            assert srv.planner.busy("harvard-2026") == ROUND
            assert not srv.planner.hold_growth("harvard-2026", "alice")
            assert not srv.planner.hold_round()
            site.clock.now += ttl  # the plan past its TTL: no tick expires it under the hold
            await srv.planner.tick()
            assert srv.store.get(pending.id).state == PENDING
            site.clock.now -= ttl
            srv.planner.ticking = True  # not quiet any more: held all the same (#1325's Codex)
            await srv.holds.look()
            assert answered(site)["held"] is True
            srv.planner.ticking = False
            before = (request_path.read_text(), answered(site))
            second = site.server()
            with pytest.raises(Exception):  # noqa: B017 - a second bot, which owns nothing
                await second.start()
            second.holds.close()
            assert (request_path.read_text(), answered(site)) == before  # (its round 4)
            kept = request_path.read_text()  # a read that fails keeps the hold (its round 3)
            request_path.unlink()
            request_path.mkdir()
            with pytest.raises(OSError):
                await srv.holds.look()
            assert srv.planner.restarting
            request_path.rmdir()
            request_path.write_text(kept)
            if ends == "time":
                site.clock.now += 60
            else:
                request_path.unlink()
            await srv.holds.look()
            assert not srv.planner.restarting
            site.clock.now += 1
        site.clock.now += ttl
        await srv.planner.tick()  # the hold over: the tick runs
        assert srv.store.get(pending.id).state == EXPIRED
    finally:
        await srv.close()
    request_path.write_text(json.dumps({"version": 1, "id": "b", "until": site.clock() + 60}))
    srv = await start(site)
    try:  # unserved: this start's to serve, before any listener (#1341's Codex)
        assert srv.planner.restarting and answered(site) == {"version": 1, "id": "b", "held": True}
        request_path.write_text(json.dumps({"version": 1, "id": "d", "until": site.clock() + 60}))
        srv.planner.release_restart()
        srv.holds.held, srv.holds.said = None, None
        srv.planner.round = True  # a library-update round holds them: its end first (§1.9)
        await srv.holds.look()
        assert not srv.planner.restarting and answered(site) == {
            "version": 1, "id": "d", "held": False
        }  # fmt: skip
        srv.planner.release_round()
        await srv.holds.look()
        assert srv.planner.restarting and answered(site)["held"] is True
    finally:
        await srv.close()


async def test_a_hold_ended_is_never_taken_again(site):
    """#1337 (the review of #1325, N4): a hold that ended at its `until` is not taken again when
    the clock steps back before it, and its answer says `held: false` once it ends, so that a
    check that reads it then takes no hold from it."""
    request_path = Path(site.paths.state) / librestart.HOLD_REQUEST
    srv = await start(site)
    try:
        until_ = srv.clock() + 60
        request_path.write_text(json.dumps({"version": 1, "id": "r", "until": until_}))
        await srv.holds.look()
        assert srv.planner.restarting and answered(site)["held"] is True
        site.clock.now += 60
        await srv.holds.look()
        assert not srv.planner.restarting
        assert answered(site) == {"version": 1, "id": "r", "held": False}
        assert not request_path.exists()  # gone, so no start takes it again (round 2)
        site.clock.now -= 30  # stepped back before its `until`
        await srv.holds.look()
        assert not srv.planner.restarting
    finally:
        await srv.close()
    srv = await start(site)  # a start after the step back holds nothing either
    try:
        assert not srv.planner.restarting
    finally:
        await srv.close()


async def test_a_bot_that_crashes_after_its_grant_holds_again(site, monkeypatch):
    """#1337: the bot has answered `held`, and the check has exited 0. A bot that stops by its
    restart removes the request it held for (`Holds.close`); one that crashes instead leaves it,
    and its next start serves it again, held until the deployer's restart, not taken for
    served."""
    state = Path(site.paths.state)
    request_path = state / librestart.HOLD_REQUEST
    request_path.write_text(json.dumps({"version": 1, "id": "c", "until": site.clock() + 600}))
    srv = await start(site)
    try:
        await srv.holds.look()
        assert answered(site) == {"version": 1, "id": "c", "held": True}
    finally:
        await srv.close()  # a crash, or an error's end: no signal (#1341's Codex)
    assert request_path.exists()
    assert inflight._answer(state / librestart.HOLD_ANSWER)[1] is False  # its writer gone
    alone = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
    alone.start()  # the next start's first step keeps that answer, which a check refuses
    assert alone.carried == "c" and answered(site) == {"version": 1, "id": "c", "held": True}
    alone.close()
    monkeypatch.setattr(Planning, "quiet", lambda self, holding=False: False)  # busy at its start
    srv = await start(site)
    try:  # held at once, its answer `held` kept and then given again, before any listener
        assert srv.holds.carried == "c" and srv.planner.restarting
        assert answered(site) == {"version": 1, "id": "c", "held": True}
        assert inflight._answer(state / librestart.HOLD_ANSWER)[1] is True
    finally:
        srv.holds.stopping = True
        await srv.close()  # the restart, at last
    assert not request_path.exists()


@pytest.mark.parametrize("unread", ["at the start", "at the first look"])
async def test_a_start_that_cant_read_its_hold_holds_a_while(site, monkeypatch, unread):
    """#1341's Codex, round 2: the last process answered `held` and crashed, and the request
    can't be read, at the start, or at the first look: the answer is kept, which a second check
    refuses, and the start holds before any listener, `HOLD_DOUBT` at most, until a read says
    otherwise, where it answered nothing and took approvals."""
    state = Path(site.paths.state)
    request_path = state / librestart.HOLD_REQUEST
    request_path.write_text(json.dumps({"version": 1, "id": "u", "until": site.clock() + 1500}))
    last = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
    last._answer("u", True)
    last.close()  # the crash
    real = librestart._read_json
    reads = {"n": 0}

    def unreadable(path, *, strict=False):
        if Path(path) == request_path:
            reads["n"] += 1
            if unread == "at the start" or reads["n"] == 2:  # the start's, or the look's
                if not strict:  # as `_read_json` reads it loosely: none
                    return None
                raise PermissionError(13, "Permission denied", str(path))
        return real(path, strict=strict)

    monkeypatch.setattr(librestart, "_read_json", unreadable)
    srv = await start(site)
    try:
        assert srv.planner.restarting  # until the carried request's own time (round 3)
        assert (srv.holds.held, srv.holds.until) == (
            ("", site.clock() + librestart.HOLD_DOUBT) if unread == "at the start"
            else ("u", site.clock() + 1500)
        )  # fmt: skip
        assert answered(site) == {"version": 1, "id": "u", "held": True}  # kept
        if unread == "at the start":  # its fallback ends at its time, and never again (round 3)
            site.clock.now += librestart.HOLD_DOUBT
            for _ in range(2):
                with pytest.raises(OSError):
                    await srv.holds.look()
                assert not srv.planner.restarting
        monkeypatch.setattr(librestart, "_read_json", real)
        request_path.unlink()
        await srv.holds.look()  # read at last: no request, so no hold
        assert not srv.planner.restarting
    finally:
        await srv.close()


def test_a_stop_before_the_first_look_retires_a_carried_grant_under_the_lock(site, monkeypatch):
    """#1341's Codex, round 4: the deployer's restart stops a bot that carries the last
    process's grant before its first look: its stop removes that request too, as one it held,
    but only under `hold.lock`, never while a check holds it. And a request it can't read or
    remove is retired again later, never taken for gone. The longest a request lasts bounds a
    hold whose time can't be read."""
    assert librestart.HOLD_DOUBT == 7200 + inflight.GRACE
    monkeypatch.setattr(librestart, "CLOSE_PAUSE", 0)  # a lock held past every try (#1356)
    state = Path(site.paths.state)
    request_path = state / librestart.HOLD_REQUEST
    request_path.write_text(json.dumps({"version": 1, "id": "k", "until": site.clock() + 600}))
    holds = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
    holds._answer("k", True)
    holds.close()  # the crash
    lock = os.open(state / librestart.HOLD_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        for locked in (True, False):
            if locked:
                fcntl.flock(lock, fcntl.LOCK_EX)  # a check's, publishing
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)
            again = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
            again.start()
            assert again.carried == "k" and again.held is None
            again.stopping = True
            again.close()
            assert request_path.exists() is locked
    finally:
        os.close(lock)
    request_path.write_text(json.dumps({"version": 1, "id": "k", "until": site.clock() + 600}))
    real = Path.unlink

    def refused(self, *args, **kwargs):
        if self == request_path:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **kwargs)

    retirer = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
    with pytest.MonkeyPatch.context() as m:
        m.setattr(Path, "unlink", refused)
        assert retirer._retire("k") is False and request_path.exists()
    assert retirer._retire("k") is True and not request_path.exists()


async def test_a_held_answer_is_kept_when_an_unreadable_start_reads_again(site):
    """#1356 item 1 (#1341's Codex, round 5): the last process answered `held` and crashed, and
    the next start can't read the request, so it holds under no ID (`doubt`). The read that
    succeeds later finds the answer it kept for that request: a grant still, answered `held`
    again at once though the bot is busy (a tick, here), never `held: false`, which would let a
    second check take the request over."""
    if os.geteuid() == 0:
        pytest.skip("root reads a file of mode 000 too")
    state = Path(site.paths.state)
    request_path = state / librestart.HOLD_REQUEST
    request_path.write_text(json.dumps({"version": 1, "id": "k", "until": site.clock() + 600}))
    last = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
    last._answer("k", True)
    last.close()  # the crash
    request_path.chmod(0)
    try:
        srv = await start(site)
    finally:
        request_path.chmod(0o600)
    try:
        assert srv.holds.doubt and srv.holds.held == "" and srv.planner.restarting
        srv.planner.ticking = True  # not quiet
        await srv.holds.look()
        assert srv.holds.carried == "k" and srv.holds.held == "k" and not srv.holds.doubt
        assert answered(site) == {"version": 1, "id": "k", "held": True}
        assert srv.planner.restarting
    finally:
        srv.planner.ticking = False
        await srv.close()


async def test_an_unreadable_answer_holds_no_longer_than_a_live_request(site, monkeypatch):
    """#1377's Codex: a start that can't read the answer the last process left holds nothing
    once it reads no request, and for a live request until that request's time at most, never
    the 2 hours and 10 minutes of a request it can't read (`HOLD_DOUBT`). Round 2: nor does it
    take that answer for a grant: busy, it says nothing, and `held` once quiet. Round 3: nor
    does it write `held: false` over it, which could take back a grant, while it can't read it."""
    if os.geteuid() == 0:
        pytest.skip("root reads a file of mode 000 too")
    state = Path(site.paths.state)
    request_path, answer_path = state / librestart.HOLD_REQUEST, state / librestart.HOLD_ANSWER
    last = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
    last._answer("k", False)
    last.close()  # the crash
    answer_path.chmod(0)
    srv = await start(site)  # no request
    try:
        assert not srv.planner.restarting and srv.holds.held is None and not srv.holds.doubt
    finally:
        await srv.close()
    until_ = site.clock() + 60
    request_path.write_text(json.dumps({"version": 1, "id": "k", "until": until_}))
    quiet = Planning.quiet
    monkeypatch.setattr(Planning, "quiet", lambda self, holding=False: False)  # a `!status`
    srv = await start(site)
    try:
        assert srv.planner.restarting and srv.holds.held == "k" and srv.holds.until == until_
        assert srv.holds.carried is None and srv.holds.said is None  # nothing said over it
        await srv.holds.look()
        assert srv.holds.said is None and srv.holds.doubt  # still unread: still nothing
        monkeypatch.setattr(Planning, "quiet", quiet)  # the `!status` answered
        await srv.holds.look()
        assert answered(site) == {"version": 1, "id": "k", "held": True}  # its own grant
        site.clock.now += 60
        await srv.holds.look()
        assert not srv.planner.restarting
    finally:
        await srv.close()


async def test_an_expired_request_with_an_unread_answer_keeps_no_doubt(site):
    """#1377's Codex, round 4: a start whose answer can't be read, and whose request is past its
    time, keeps no doubt: a request that then can't be read holds nothing, never the 2 hours
    and 10 minutes of a doubt (`HOLD_DOUBT`)."""
    if os.geteuid() == 0:
        pytest.skip("root reads a file of mode 000 too")
    state = Path(site.paths.state)
    request_path, answer_path = state / librestart.HOLD_REQUEST, state / librestart.HOLD_ANSWER
    request_path.write_text(json.dumps({"version": 1, "id": "x", "until": site.clock() - 1}))
    last = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
    last._answer("x", True)
    last.close()  # the crash
    answer_path.chmod(0)
    srv = await start(site)
    try:
        assert not srv.holds.doubt and not srv.planner.restarting
        request_path.chmod(0)  # the next read fails
        with pytest.raises(OSError):
            await srv.holds.look()
        assert not srv.planner.restarting and srv.holds.held is None
    finally:
        request_path.chmod(0o600)
        await srv.close()


async def test_a_grant_whose_answer_cant_be_read_yet_is_never_taken_back(site, monkeypatch):
    """#1377's Codex, round 3: the last process granted the hold, and the next start can't read
    its answer. Busy, it says nothing over it, so that no second check takes the first's request
    over; once the answer reads, the grant is carried and answered `held`, busy or not."""
    if os.geteuid() == 0:
        pytest.skip("root reads a file of mode 000 too")
    state = Path(site.paths.state)
    request_path, answer_path = state / librestart.HOLD_REQUEST, state / librestart.HOLD_ANSWER
    request_path.write_text(json.dumps({"version": 1, "id": "g", "until": site.clock() + 600}))
    last = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
    last._answer("g", True)
    last.close()  # the crash
    answer_path.chmod(0)
    monkeypatch.setattr(Planning, "quiet", lambda self, holding=False: False)  # a `!status`
    srv = await start(site)
    try:
        assert srv.planner.restarting and srv.holds.said is None and srv.holds.doubt
        await srv.holds.look()
        assert srv.holds.said is None
        answer_path.chmod(0o600)
        assert answered(site) == {"version": 1, "id": "g", "held": True}  # the last one's still
        await srv.holds.look()
        assert srv.holds.carried == "g" and srv.holds.said == ("g", True)
        assert answered(site) == {"version": 1, "id": "g", "held": True} and not srv.holds.doubt
    finally:
        await srv.close()


def _held_for(state: Path, rid: str, until: float) -> librestart.Holds:
    """A bot that answered `held` for the request `rid`, stopped by a signal."""
    (state / librestart.HOLD_REQUEST).write_text(
        json.dumps({"version": 1, "id": rid, "until": until})
    )
    holds = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
    holds._answer(rid, True)
    holds.held, holds.said, holds.stopping, holds.until = rid, (rid, True), True, until
    return holds


def test_a_stop_retries_its_requests_removal_while_a_check_holds_the_lock(site, monkeypatch):
    """#1356 item 2: the stop the hold waits for meets a check's `hold.lock` (one that refuses
    another's hold holds it for an instant), or a removal that fails: it tries again,
    `CLOSE_PAUSE` apart, so that the next start holds nothing. A lock that outlasts every try
    leaves the request, which the next start serves until its time."""
    state = Path(site.paths.state)
    request_path = state / librestart.HOLD_REQUEST
    lock = os.open(state / librestart.HOLD_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    pauses: list[float] = []

    def pause(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) == 3:
            fcntl.flock(lock, fcntl.LOCK_UN)  # the check is done

    monkeypatch.setattr(librestart.time, "sleep", pause)
    try:
        holds = _held_for(state, "k", site.clock() + 600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        holds.close()
        assert not request_path.exists() and pauses == [librestart.CLOSE_PAUSE] * 3
        pauses.clear()
        holds = _held_for(state, "k2", site.clock() + 600)
        monkeypatch.setattr(librestart.time, "sleep", pauses.append)
        fcntl.flock(lock, fcntl.LOCK_EX)  # held past every try
        holds.close()
        assert request_path.exists() and len(pauses) == librestart.CLOSE_TRIES
        request_path.unlink()
        pauses.clear()
        holds = _held_for(state, "k3", site.clock() + 600)
        monkeypatch.setattr(librestart.time, "sleep", pause)  # the check done in the last pause
        monkeypatch.setattr(librestart, "CLOSE_TRIES", 3)  # (#1377's Codex, round 2)
        holds.close()
        assert not request_path.exists() and len(pauses) == 3
    finally:
        os.close(lock)


#: `list-jobs` timing out, or exiting 1, in the kill test below (#1399's Codex, round 2)
TIMED_OUT, FAILED = "<timed out>", "<exit 1>"
OWN_STOP = "systemd's own stop, after an OOM kill say"
NO_BOT = "the unit runs no bot, so no stop of it (a bot run outside systemd, say)"
JOURNAL = "at most; before any restart of the bots, see ADMIN §2.4 step 6"


@pytest.mark.parametrize(
    ("unit", "job", "kind", "why"),
    [
        ("active", "", "", "active: a kill, not a stop of the unit"),  # a `systemctl kill`
        ("deactivating", "42", "restart", ""),  # a `systemctl restart`: a restart job
        ("deactivating", "42", "stop", ""),  # a `systemctl stop`
        ("deactivating", "42", "start", f"deactivating with a start job, no stop: {OWN_STOP}"),
        ("deactivating", "42", "", "deactivating with job 42, gone before its type was read"),
        ("deactivating", "42", TIMED_OUT, "deactivating with job 42, whose type systemd can't"),
        ("deactivating", "42", FAILED, "deactivating with job 42, whose type systemd can't say"),
        ("deactivating", "", "", f"deactivating with no job: {OWN_STOP}"),  # item 14
        (None, "", "", "systemd can't say (TimeoutExpired)"),
        ("inactive", "", "", f"inactive: {NO_BOT}"),  # outside systemd (#1422)
        ("failed", "", "", f"failed: {NO_BOT}"),
        ("activating", "", "", "activating: no stop of the unit"),  # (#1457's Codex)
    ],
)
def test_a_kill_keeps_the_hold_and_a_stop_of_the_unit_ends_it(
    site, monkeypatch, caplog, unit, job, kind, why
):
    """#1356 item 9: SIGTERM by a `kill` or a `systemctl kill` leaves the unit `active`, and
    systemd starts the bot again (`Restart=always`): the request stays, and the next start holds
    on until the deployer's restart. A stop of the unit for a stop or restart job (`deactivating`,
    its job a `restart` or `stop`, as `list-jobs` names them on systemd 255) removes it. Item
    14: systemd's own stop after a child killed for memory is `deactivating` with no job, and
    keeps it; so does a `start` queued meanwhile, or a job gone (#1399's Codex); so does a state
    systemd can't give (#1377's Codex, round 3), as does any other: an `inactive` or `failed`
    unit, a bot run outside systemd, is said so, never a kill (#1422). Item 15: the journal says
    why it was kept, and until when, the time a check's refusal names; a job whose type systemd
    can't give is said so, never systemd's own stop (#1399's Codex, round 2)."""
    calls: list[dict] = []

    def run(argv, **kw):
        calls.append({"argv": argv, **kw})
        if unit is None or (kind == TIMED_OUT and "list-jobs" in argv):
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        if "list-jobs" in argv:
            if kind == FAILED:
                return subprocess.CompletedProcess(argv, 1, "", "Failed to connect to bus\n")
            line = f"{job} zab-admin-bot.service {kind} running\n" if kind else ""
            return subprocess.CompletedProcess(argv, 0, line, "")
        return subprocess.CompletedProcess(argv, 0, f"ActiveState={unit}\nJob={job}\n", "")

    monkeypatch.setattr(librestart, "_why_kept", WHY_KEPT)  # the real one, here alone
    monkeypatch.setattr(librestart.subprocess, "run", run)
    state = Path(site.paths.state)
    until, kept = site.clock() + 600, bool(why)
    holds = _held_for(state, "k", until)
    holds.close()
    assert (state / librestart.HOLD_REQUEST).exists() is kept
    assert calls and all(c["timeout"] == librestart.STOP_SHOW_SECONDS for c in calls)
    assert calls[0]["argv"][-1] == librestart.BOT == "zab-admin-bot.service"
    assert ("a restart's hold: kept for the next start (" in caplog.text) is kept
    if kept:
        at = time.strftime("%H:%M:%SZ", time.gmtime(until))  # as `inflight._granted` gives it
        assert f"a restart's hold: kept for the next start ({why}" in caplog.text, caplog.text
        assert f"): it lasts until {at} {JOURNAL}" in caplog.text  # (#1422; #1458's Codex)
    if kind in (TIMED_OUT, FAILED):  # its type unknown: never systemd's own stop (round 2)
        assert "systemd's own stop" not in caplog.text


def test_admin_quotes_the_kept_holds_journal_line():
    """#1422 (from #1399's review: 7487204706, point 4): ADMIN §2.4 step 6 gives the journal
    line of a hold kept at a stop as the bot logs it, which names no restart alone as a way out."""
    admin = (Path(__file__).resolve().parents[2] / "docs" / "ADMIN.md").read_text()
    assert f"kept for the next start (…): it lasts until <HH:MM:SS>Z {JOURNAL}`" in admin
    assert "until a restart of the bot" not in admin


def test_a_kept_holds_time_out_of_range_never_cuts_the_stop(site, monkeypatch, caplog):
    """#1399's Codex, round 3: a request whose `until` is out of `gmtime`'s range (zab-admin's
    to write) kept at a stop: the line says its time can't be shown, and the stop goes on, its
    locks closed, never an `OverflowError` out of `close`."""
    monkeypatch.setattr(librestart, "_why_kept", lambda: "active: a kill, not a stop of the unit")
    holds = _held_for(Path(site.paths.state), "k", 1e30)
    holds.close()
    assert "it lasts until its time (which can't be shown) at most" in caplog.text
    assert all(fd == -1 for fd in holds.fds.values())


async def test_an_ended_hold_whose_removal_waits_is_never_taken_again(site):
    """#1341's review, N1: item 8's guard on its own. The hold ends at its `until` while a check
    holds `hold.lock`, so the request can't be removed yet (`retire`); the clock then steps
    back before the next look retires it. That look finds the request in time again, and takes
    no hold from it, since its hold ended (`ended`)."""
    state = Path(site.paths.state)
    request_path = state / librestart.HOLD_REQUEST
    srv = await start(site)
    lock = os.open(state / librestart.HOLD_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        request_path.write_text(json.dumps({"version": 1, "id": "g", "until": srv.clock() + 60}))
        await srv.holds.look()
        assert srv.planner.restarting
        fcntl.flock(lock, fcntl.LOCK_EX)  # a check's, across the hold's end
        site.clock.now += 60
        await srv.holds.look()
        assert not srv.planner.restarting and srv.holds.retire == "g" and request_path.exists()
        site.clock.now -= 30  # stepped back before its `until`, the request still there
        await srv.holds.look()
        assert not srv.planner.restarting and srv.holds.held is None
        assert answered(site) == {"version": 1, "id": "g", "held": False}
    finally:
        os.close(lock)
        await srv.close()


async def test_a_carried_grant_expired_at_the_start_is_retired(site):
    """#1341's Codex, round 3: the last process answered `held` and crashed, and the request's
    time has passed by the next start: its first look retires it, the request removed and its
    answer `held: false`, so that a clock stepped back makes nothing hold again."""
    state = Path(site.paths.state)
    request_path = state / librestart.HOLD_REQUEST
    request_path.write_text(json.dumps({"version": 1, "id": "x", "until": site.clock() + 100}))
    last = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
    last._answer("x", True)
    last.close()  # the crash
    site.clock.now += 200
    srv = await start(site)
    try:
        assert not srv.planner.restarting and not request_path.exists()
        assert answered(site) == {"version": 1, "id": "x", "held": False}
        site.clock.now -= 150
        await srv.holds.look()
        assert not srv.planner.restarting
    finally:
        await srv.close()


async def test_an_ended_request_is_removed_only_under_the_checks_lock(site):
    """#1341's Codex, round 3: the bot removes a request whose hold ended under `hold.lock`,
    which a check holds while it publishes its own, so that it never removes that check's; a
    check holding it, it tries again at the next look, and leaves a request another has put in
    its place."""
    state = Path(site.paths.state)
    request_path = state / librestart.HOLD_REQUEST
    srv = await start(site)
    lock = os.open(state / librestart.HOLD_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        request_path.write_text(json.dumps({"version": 1, "id": "r", "until": srv.clock() + 60}))
        await srv.holds.look()
        fcntl.flock(lock, fcntl.LOCK_EX)  # a check's, publishing
        site.clock.now += 60
        await srv.holds.look()
        assert not srv.planner.restarting and srv.holds.retire == "r" and request_path.exists()
        fcntl.flock(lock, fcntl.LOCK_UN)
        await srv.holds.look()
        assert srv.holds.retire is None and not request_path.exists()  # removed now
        request_path.write_text(json.dumps({"version": 1, "id": "r2", "until": srv.clock() + 60}))
        await srv.holds.look()
        fcntl.flock(lock, fcntl.LOCK_EX)
        site.clock.now += 60
        await srv.holds.look()
        assert srv.holds.retire == "r2"
        request_path.write_text(json.dumps({"version": 1, "id": "b", "until": srv.clock() + 60}))
        fcntl.flock(lock, fcntl.LOCK_UN)  # the check that put "b" there is done
        await srv.holds.look()
        assert srv.holds.retire is None and request_path.exists()  # "b" left, and served
        assert srv.planner.restarting and answered(site)["id"] == "b"
    finally:
        os.close(lock)
        await srv.close()


async def test_a_stop_just_after_the_held_answer_removes_the_request(site, monkeypatch):
    """#1337: a stop that cuts `_say` once its thread has written `held`, before it notes it in
    `said` (as CI's runner did, cancelling the bot's looks), still removes the request it held
    for: the answer as written decides."""
    request_path = Path(site.paths.state) / librestart.HOLD_REQUEST
    request_path.write_text(json.dumps({"version": 1, "id": "s", "until": site.clock() + 600}))
    srv = await start(site)
    try:
        assert srv.holds.held == "s"
        srv.holds._answer("s", True)  # the thread's write, its `said` never set
        srv.holds.said = ("s", False)  # as it was before the cut `_say` could note it
    finally:
        srv.holds.stopping = True
        await srv.close()
    assert not request_path.exists()


async def test_a_hold_ended_whose_answer_cant_be_written_is_no_hold(site, monkeypatch):
    """#1341's Codex: a hold that ends while its `held: false` can't be written (a full disk)
    gives up its answer's lock, so that no check takes the old answer for a live hold."""
    state = Path(site.paths.state)
    request_path = state / librestart.HOLD_REQUEST
    srv = await start(site)
    try:
        request_path.write_text(json.dumps({"version": 1, "id": "e", "until": srv.clock() + 60}))
        await srv.holds.look()
        assert inflight._answer(state / librestart.HOLD_ANSWER) == (
            {"version": 1, "id": "e", "held": True}, True
        )  # fmt: skip

        def full(*args, **kwargs):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(srv.holds, "_answer", full)
        site.clock.now += 60
        await srv.holds.look()
        assert not srv.planner.restarting
        assert inflight._answer(state / librestart.HOLD_ANSWER)[1] is False
    finally:
        await srv.close()


async def test_a_bot_takes_a_capability_file_it_can_only_read(site):
    """#1337 (#1325's Codex, round 6): `hold.capable` is a lock alone, opened read-only, so a
    file left read-only (by a hand change, say) is taken all the same."""
    if os.geteuid() == 0:
        pytest.skip("root opens a read-only file for writing too")
    capable = Path(site.paths.state) / librestart.HOLD_CAPABLE
    capable.write_text("")
    capable.chmod(0o400)
    srv = await start(site)
    try:
        assert inflight.capable(Path(site.paths.state))
    finally:
        await srv.close()


async def test_a_request_that_stays_unreadable_holds_until_its_time_at_most(site):
    """#1325's Codex, round 5: a look that can't read the request keeps the hold, but never
    past the `until` it last read, so a request that stays unreadable holds no longer than one
    read would have."""
    request_path = Path(site.paths.state) / librestart.HOLD_REQUEST
    srv = await start(site)
    try:
        until_ = srv.clock() + 60
        request_path.write_text(json.dumps({"version": 1, "id": "r", "until": until_}))
        await srv.holds.look()
        assert srv.planner.restarting
        request_path.unlink()
        request_path.mkdir()  # read as a file: IsADirectoryError, at every look
        site.clock.now += 59
        with pytest.raises(OSError):
            await srv.holds.look()
        assert srv.planner.restarting  # in time: kept
        site.clock.now += 1
        with pytest.raises(OSError):
            await srv.holds.look()
        assert not srv.planner.restarting and srv.holds.held is None
    finally:
        await srv.close()


async def test_a_mark_whose_removal_failed_goes_at_the_next_tick(site):
    """#1338 (#1321's Codex, round 5): a plan's mark whose removal fails, `state.db` read-locked
    past the store's busy timeout (10 ms here), is removed at the next tick, where it stayed
    until the bot's restart and every deploy refused; by its plan's ID, so a newer mark of the
    same workshop would stay. A retry doesn't wait out the busy timeout (#1346's Codex): three
    marks the lock still keeps hold a tick up for no time, and stay for the next."""
    state = Path(site.paths.state) / "state.db"

    def marks() -> list[tuple[str, int]]:
        uri = f"{state.as_uri()}?mode=ro"  # the path whole, a `#` in it too (#1346's Codex)
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as db:
            return sorted(db.execute("SELECT workshop, plan FROM handed").fetchall())

    srv = await start(site)
    try:
        srv.store.db.execute("PRAGMA busy_timeout = 10")
        made = [("harvard-2026", 7), ("other", 8), ("third", 9)]
        for workshop, plan_id in made:
            srv.planner._hand(workshop, plan_id)
        reader = sqlite3.connect(state)
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM handed").fetchall()  # a read lock, held
        for workshop, plan_id in made:
            srv.planner._release(workshop, plan_id)
        assert marks() == made and srv.planner.handed == {}
        srv.store.db.execute(f"PRAGMA busy_timeout = {int(plans.BUSY * 1000)}")  # its own
        began = time.monotonic()
        await srv.planner.tick()  # the lock still held: no wait, all three kept for the next
        assert time.monotonic() - began < 2 and srv.planner.unhanded == set(made)
        reader.rollback()
        reader.close()
        await srv.planner.tick()
        assert marks() == [] and srv.planner.unhanded == set()
    finally:
        await srv.close()


async def test_a_pending_plan_outlives_a_deploy_but_its_approval_finds_it_stale(site):
    deployed(site, DEPLOY)
    srv = await start(site)
    try:
        plan = await request(srv, "!stop alice")
        assert (srv.release, plan.state) == ("v0.3.0+aaaaaaaaaaaa", PENDING)
    finally:
        await srv.close()
    deployed(site, DEPLOY, UPGRADE)
    srv = await start(site)
    try:
        assert (srv.release, srv.store.get(plan.id).state) == ("v0.3.1+cccccccccccc", PENDING)
        await approve(srv, plan)
        await settle(srv)
        stale = srv.store.get(plan.id)
    finally:
        await srv.close()
    assert stale.state == STALE and stale.note.startswith("hash now ")
    assert posts(site)[-1].startswith(
        f"❌ {plan.name} is stale ({stale.note}; since the plan: the server's release, "
        "v0.3.0+aaaaaaaaaaaa → v0.3.1+cccccccccccc): nothing was done. Request again."
    )


# ---------------------------------------------------------------------------- in-band


@pytest.fixture
def upgradable(site):
    """The runner's rig with `release_repo`, and a fake upgrade script whose dry run is the
    plan and whose apply returns at once."""
    text = site.config_path.read_text()
    site.config_path.write_text(text.replace("[global]\n", f"{REPO}\n[global]\n", 1))
    fake(site, "admin/upgrade_server.py", 'print("the plan" if DRY else "installed")')
    return site


async def planned(srv, text, *, sender, bot, stream, mid):
    """`text` requested; its plan once it is posted (or refused), without waiting for the
    other plans' tasks."""
    before = srv.store.db.execute("SELECT COALESCE(MAX(id), 0) FROM plans").fetchone()[0]
    await sent(srv, text, sender=sender, bot=bot, stream=stream, mid=mid)
    await until(lambda: (p := srv.store.get(before + 1)) is not None and p.state != "planning")
    return srv.store.get(before + 1)


async def test_the_upgrades_approval_is_busy_naming_the_bot_of_the_plan_applying(upgradable):
    site = upgradable
    hold = held(site, "aws/power.py", dry=False)
    srv = await start(site)
    try:
        plan = await request(srv, "!stop alice")
        await approve(srv, plan)
        await until(lambda: (site.tmp / "began").exists())
        assert srv.store.get(plan.id).state == APPLYING
        up = await planned(srv, f"!upgrade-server v0.3.1 sha256={SHA}", sender=DEE, bot=GLOBAL,
                           stream=ADMINS_CH, mid=5001)  # fmt: skip
        assert up.state == PENDING, up.note
        notes = posts(site, GLOBAL)[-2]
        assert (
            f"**Applying now:** {plan.name} on harvard-2026's bot (`!stop`). This plan's approval "
            "is answered `busy:` until each has ended"
        ) in notes
        await approve(srv, up, sender=DEE, bot=GLOBAL, stream=ADMINS_CH, mid=LATE + 1)
        assert posts(site, GLOBAL)[-1] == (
            f"busy: {plan.name} is applying on harvard-2026's bot. Nothing was recorded: send "
            f"the approval again once it is done, before {up.name} expires."
        )
        assert srv.store.get(up.id).state == PENDING
        hold.write_text("go")
        await settle(srv)
    finally:
        await srv.close()


async def test_a_workshops_approval_names_the_servers_bot_while_the_upgrade_applies(upgradable):
    site = upgradable
    hold = held(site, "admin/upgrade_server.py", dry=False)
    srv = await start(site)
    try:
        plan = await request(srv, "!stop alice")
        up = await planned(srv, f"!upgrade-server v0.3.1 sha256={SHA}", sender=DEE, bot=GLOBAL,
                           stream=ADMINS_CH, mid=5001)  # fmt: skip
        await approve(srv, up, sender=DEE, bot=GLOBAL, stream=ADMINS_CH, mid=LATE)
        await until(lambda: (site.tmp / "began").exists())
        await approve(srv, plan, mid=LATE + 1)
        assert posts(site)[-1] == (
            f"busy: {up.name} is applying on the server's bot. Nothing was recorded: send the "
            f"approval again once it is done, before {plan.name} expires."
        )
        hold.write_text("go")
        await settle(srv)
    finally:
        await srv.close()


async def test_a_plan_of_the_same_bot_keeps_its_busy_answer(site):
    hold = held(site, "aws/power.py", dry=False)
    srv = await start(site)
    try:
        one, two = await request(srv, "!stop alice"), await request(srv, "!stop bob", mid=5001)
        await approve(srv, one)
        await until(lambda: (site.tmp / "began").exists())
        await approve(srv, two, sender=OSCAR, mid=LATE + 1)
        assert posts(site)[-1].startswith(f"busy: {one.name} is applying. Nothing was recorded")
        hold.write_text("go")
        await settle(srv)
    finally:
        await srv.close()


async def test_the_upgrade_plan_names_the_plans_in_flight(upgradable):
    """Pending on one workshop's bot, being planned on another's: named, with what the bots'
    restart does to each; the upgrade's own plan is never among them."""
    site = upgradable
    hold = held(site, "aws/power.py", dry=True)
    srv = await start(site)
    try:
        fake(site, "aws/power.py", 'print("would stop")')  # harvard's plan, at once
        pending = await request(srv, "!stop alice")
        hold = held(site, "aws/power.py", dry=True)  # zab-test's, held in its dry run
        await sent(srv, "!stop erin", sender=TESS, bot=TEST, stream=TEST_CH, mid=5001)
        await until(lambda: (site.tmp / "began").exists())
        up = await planned(srv, f"!upgrade-server v0.3.1 sha256={SHA}", sender=DEE, bot=GLOBAL,
                           stream=ADMINS_CH, mid=5002)  # fmt: skip
        text = posts(site, GLOBAL)[-2]
        assert (
            f"**Pending now:** {pending.name} on harvard-2026's bot (`!stop`). Each stays pending "
            "through the bots' restart, but its hash names the release that runs now: approved "
            "after the upgrade, it is STALE, and is requested again."
        ) in text
        assert (
            "**Being planned now:** P-2 on zab-test's bot (`!stop`). The bots' restart, after "
            "this plan's result, interrupts each one still being planned then"
        ) in text
        assert "Applying now" not in text and f"{up.name} on the server's bot" not in text
        hold.write_text("go")
        await settle(srv)
    finally:
        await srv.close()


async def test_with_nothing_in_flight_the_upgrade_plan_has_no_such_note(upgradable):
    srv = await start(upgradable)
    try:
        up = await planned(srv, f"!upgrade-server v0.3.1 sha256={SHA}", sender=DEE, bot=GLOBAL,
                           stream=ADMINS_CH, mid=5000)  # fmt: skip
        assert up.state == PENDING
        text = posts(upgradable, GLOBAL)[-2]
        assert not any(w in text for w in ("Applying now", "Pending now", "Being planned now"))
    finally:
        await srv.close()
