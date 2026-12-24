"""`zab.admin.inflight` (docs/ADMIN.md §2.4 step 6; #989): the plans in flight that a deploy's
restart would reach, read from a real `state.db` that a `PlanStore` holds open as the running
bot does, in each state; the wait, the refusal, `--report`, a bot that doesn't run, a state.db
that can't be read, and what may be shown."""

import asyncio
import fcntl
import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from zab.admin import inflight, librestart, plans
from zab.admin.plans import PlanStore

from .conftest import CONFIG, make, posted
from .flights import approve, each_state, month_end_run, server_plan


class Waits:
    """`check`'s clocks and sleep: each sleep moves time on by `step` seconds and runs `then`."""

    def __init__(self, clock, step: float = 2.0, then=None) -> None:
        self.clock, self.step, self.then, self.slept = clock, step, then, 0
        self.mono = 0.0

    def monotonic(self) -> float:
        return self.mono

    def sleep(self, seconds: float) -> None:
        self.slept += 1
        self.mono += self.step
        self.clock.now += self.step
        if self.then is not None:
            self.then(self.slept)


def where(store: PlanStore) -> Path:
    """The state directory of `store`'s state.db."""
    return Path(store.db.execute("PRAGMA database_list").fetchone()[2]).parent


def denied(path: Path) -> str:
    """A `PermissionError` on `path` in the check's words, cut at 300 characters as `_why` cuts
    them: past about 190 characters of base temp, the path alone pushes it past (#1379)."""
    return f"PermissionError: [Errno 13] Permission denied: '{path}'"[:300]


def run(store, *, wait=0.0, report=False, waits=None, state_dir=None):
    err = io.StringIO()
    waits = waits or Waits(store.clock)
    done = inflight.check(
        state_dir or where(store), wait=wait, report=report, err=err, clock=store.clock,
        monotonic=waits.monotonic, sleep=waits.sleep,
    )  # fmt: skip
    return done, err.getvalue()


@pytest.fixture
def held(store):
    """The `store` fixture's PlanStore, open as the running bot holds it."""
    return store


def test_its_states_are_the_stores():
    assert inflight.LIVE == (plans.PLANNING, plans.PENDING, plans.APPROVED, plans.APPLYING)


def test_why_cuts_an_error_at_300_characters_at_any_temp_path():
    """#1391 (the review of #1390, N1): `_why`'s cut, on a path of fixed length. The tests that
    read `denied` reach it only past about 190 characters of base temp, so at CI's paths a cut
    dropped or moved passed them. Here the error is 450 characters at any temp path, and the
    line expected is written out, not cut by a slice of its own."""
    head = "PermissionError: [Errno 13] Permission denied: '/"
    why = inflight._why(PermissionError(13, "Permission denied", "/" + "x" * 400))
    assert why == head + "x" * (300 - len(head))


def test_each_state_as_a_deploy_finds_it(held):
    """Applying or approved: the deploy waits, then refuses; pending: it stays, named; being
    planned: the restart cuts it, named. Every line names the plan, its state and its bot."""
    made = each_state(held)
    held.clock.now += 180
    done, said = run(held)
    assert done.status == 1
    assert [f.name for f in done.found] == ["P-1", "P-2", "P-3", "P-4"]
    assert [f.name for f in done.found if f.cut] == ["P-1", "P-3", "P-4"]  # not the pending one
    lines = said.splitlines()
    assert lines[0] == "The plans in flight on the bots:"
    assert lines[1] == (
        "  P-1, being planned on harvard-2026's bot (!stop) for 3 min: the bots' restart "
        "interrupts it, and its requester requests it again."
    )
    assert lines[2].startswith("  P-2, pending on harvard-2026's bot (!stop) for 3 min: it stays")
    assert "approved after the deploy, it is STALE, and is requested again." in lines[2]
    assert lines[3] == (
        "  P-3, approved on harvard-2026's bot (!stop) for 3 min: the deploy refuses until it "
        "has ended."
    )
    assert lines[4].startswith("  P-4, applying on harvard-2026's bot (!stop) for 3 min")
    assert lines[5] == "Still applying or approved after the wait: P-3, P-4."
    assert held.get(made["applying"].id).state == plans.APPLYING  # read, never written


@pytest.mark.parametrize("state", ["planning", "pending"])
def test_a_plan_pending_or_being_planned_lets_the_deploy_go_on(held, state):
    if state == "planning":
        held.begin(workshop="harvard-2026", bot=901, requester=103, command="!stop alice")
    else:
        posted(held, make("!stop alice"))
    done, said = run(held)
    assert done.status == 0 and [f.state for f in done.found] == [state]
    assert "Still applying" not in said


def test_nothing_in_flight(held):
    each_state(held)
    held.recover()  # a store reopened by a new bot: the restart's own marks
    for plan in held.pending(901):
        held.move(plan.id, (plans.PENDING,), plans.EXPIRED)
    done, said = run(held)
    assert (done.status, done.found, said) == (0, [], "No plan is in flight on the bots.\n")


def test_a_pending_plan_past_its_ttl_is_not_in_flight(held):
    each_state(held)
    held.clock.now += CONFIG.plan_ttl_minutes * 60
    done, _ = run(held)
    assert "P-2" not in [f.name for f in done.found]


def test_it_waits_for_the_apply_to_end_then_lets_the_deploy_go_on(held):
    made = each_state(held)

    def ends(slept: int) -> None:
        if slept == 3:
            held.finish(made["applying"].id, True)
            held.begin_apply(made["approved"].id, made["approved"].hash)
        if slept == 5:
            held.finish(made["approved"].id, True)

    waits = Waits(held.clock, then=ends)
    done, said = run(held, wait=900, waits=waits)
    assert done.status == 0 and waits.slept == 5
    assert [f.name for f in done.found] == ["P-1", "P-2"]
    waiting = [line for line in said.splitlines() if line.startswith("Waiting for ")]
    assert waiting == [
        "Waiting for P-3, approved on harvard-2026's bot (!stop) for 0 min; P-4, applying on "
        "harvard-2026's bot (!stop) for 0 min: at most 15 min more (--plan-wait)."
    ]  # once a minute at most: the next would come after 60 s of waiting


def test_a_plan_ended_whose_task_runs_on_is_waited_for(held):
    """#1298: a plan whose state is final while its bot still posts its result or makes the
    backup after it (the store's `handed` mark, `Planning._hand`) holds the deploy as one
    applying does, until the mark goes; a restarted bot's marks go with the last one's tasks
    (`recover`); and a state.db from a bot before #1298, with no such table, has none."""
    applying = each_state(held)["applying"]
    held.hand("harvard-2026", applying.id)
    held.finish(applying.id, True)
    for plan in held.pending(901):  # the others out of the way
        held.move(plan.id, (plans.PENDING,), plans.EXPIRED)
    held.move(1, (plans.PLANNING,), plans.REFUSED)
    held.move(3, (plans.APPROVED,), plans.EXPIRED)

    def ends(slept: int) -> None:
        if slept == 2:
            held.unhand("harvard-2026", applying.id)

    waits = Waits(held.clock, then=ends)
    done, said = run(held, wait=900, waits=waits)
    assert done.status == 0 and waits.slept == 2 and done.found == []
    assert said.splitlines()[0] == (
        "Waiting for P-4, ended on harvard-2026's bot (!stop), posting its result or backup: at "
        "most 15 min more (--plan-wait)."
    )
    held.hand("harvard-2026", applying.id)
    done, said = run(held)
    assert done.status == 1 and [(f.name, f.state, f.cut) for f in done.found] == [
        ("P-4", inflight.ENDING, True)
    ]
    assert said.splitlines()[1:] == [
        "  P-4, ended on harvard-2026's bot (!stop), posting its result or backup: the deploy "
        "refuses until it has ended.",
        "Still applying or approved after the wait: P-4.",
    ]
    statements: list[str] = []  # one snapshot (#1321's Codex): the states and marks at once
    held.db.set_trace_callback(statements.append)
    assert [f.state for f in inflight.flights(held.db, held.clock())] == [inflight.ENDING]
    held.db.set_trace_callback(None)
    assert len([q for q in statements if "FROM plans" in q]) == 1, statements
    held.recover()
    assert run(held)[0].status == 0
    held.hand("harvard-2026", applying.id)
    with held.db:
        held.db.execute("DROP TABLE handed")
    assert run(held)[0].status == 0


def test_marks_count_only_while_a_store_of_1298_holds_them(held):
    """#1321's Codex, round 2: a bot killed during a backup leaves its mark, and a rollback to
    a release before #1298 runs a bot whose store holds no `state.db.marks` and never clears
    it. Its marks are dead: they count only while a store from #1298 on holds that lock. And a
    month-end run is named so while it ends, its note gone (`finish`): it alone is its own
    bot's request."""
    run_ = month_end_run(held)
    held.hand("harvard-2026", run_.id)
    held.finish(run_.id, True)
    done, said = run(held)
    assert done.status == 1 and [(f.name, f.what) for f in done.found] == [
        (run_.name, "a month-end run")
    ]
    os.close(held._marks)  # as a store before #1298 holds the store's lock alone
    held._marks = os.open(where(held) / "unused", os.O_RDWR | os.O_CREAT)  # for its close
    done, said = run(held)
    assert (done.status, done.found, said) == (0, [], "No plan is in flight on the bots.\n")


def test_a_dead_mark_goes_before_the_next_store_holds_the_marks(held):
    """#1321's Codex, round 4: a bot killed during a backup leaves its mark. The next bot's
    store clears it before it takes `state.db.marks`, so that `--wait 0`, run before that bot's
    `recover()` (its startup awaits `copy_deploys()` in between), lets the deploy go on."""
    applying = each_state(held)["applying"]
    held.hand("harvard-2026", applying.id)
    held.finish(applying.id, True)
    for plan in held.pending(901):  # the others out of the way
        held.move(plan.id, (plans.PENDING,), plans.EXPIRED)
    held.move(1, (plans.PLANNING,), plans.REFUSED)
    held.move(3, (plans.APPROVED,), plans.EXPIRED)
    assert run(held)[0].status == 1  # live while its store holds the marks
    path = where(held) / "state.db"
    held.close()  # killed: no unhand, no recover
    after = PlanStore(path, ttl_minutes=CONFIG.plan_ttl_minutes, floor=0, clock=held.clock)
    try:
        assert inflight.marks_live(path.parent)
        done, said = run(after)
        assert (done.status, done.found, said) == (0, [], "No plan is in flight on the bots.\n")
        after.hand("harvard-2026", applying.id)  # its own marks count
        assert run(after)[0].status == 1
    finally:
        after.close()
    held.db = after.db  # for the fixture's close, which closes its connection again: a no-op


def test_a_store_whose_marks_another_holds_fails_within_half_a_second(tmp_path):
    """#1338 (the review of #1321, N2): a store waits for `state.db.marks` half a second at
    most, a check's probe holding it for an instant, then fails naming it, holding no lock, where
    it waited without end with `state.db.lock` held: a bot that hung at its start."""
    path = tmp_path / "state.db"
    other = os.open(f"{path}.marks", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(other, fcntl.LOCK_EX)
    failed: list[str] = []

    def opening() -> None:
        try:
            PlanStore(path, ttl_minutes=10, floor=0).close()
        except plans.PlanError as exc:
            failed.append(str(exc))

    thread = threading.Thread(target=opening, daemon=True)
    thread.start()
    try:
        thread.join(timeout=5)
        assert not thread.is_alive()
    finally:
        os.close(other)
        thread.join(timeout=5)
    assert failed == [
        f"{path}.marks is held by another process after 0.5 s: is a store of it open there?"
    ]
    PlanStore(path, ttl_minutes=10, floor=0).close()  # not "open elsewhere": no lock kept


def test_a_marks_lock_released_in_the_last_pause_is_taken(tmp_path, monkeypatch):
    """#1356 item 8 (#1346's Codex, round 4): a probe's lock that ends during the last pause is
    taken by one more try after it, where the store failed after its last pause."""
    path = tmp_path / "state.db"
    other = os.open(f"{path}.marks", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(other, fcntl.LOCK_SH)  # a check's probe
    pauses: list[float] = []

    def pause(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) == plans.MARKS_TRIES:
            fcntl.flock(other, fcntl.LOCK_UN)  # the probe ends in the last pause

    monkeypatch.setattr(plans.time, "sleep", pause)
    try:
        PlanStore(path, ttl_minutes=10, floor=0).close()
    finally:
        os.close(other)
    assert pauses == [plans.MARKS_PAUSE] * plans.MARKS_TRIES


def test_a_store_whose_marks_cant_open_keeps_no_lock(tmp_path, monkeypatch):
    """#1321's Codex, round 3: a store that fails to open its marks' lock owns nothing, so that
    the next try opens it once the cause is put right."""
    real = os.open

    def refused(path, *args, **kwargs):
        if str(path).endswith(".marks"):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(plans.os, "open", refused)
    with pytest.raises(PermissionError):
        PlanStore(tmp_path / "state.db", ttl_minutes=10, floor=0)
    monkeypatch.undo()
    PlanStore(tmp_path / "state.db", ttl_minutes=10, floor=0).close()  # not "open elsewhere"


def test_it_says_it_waits_once_a_minute(held):
    each_state(held)
    waits = Waits(held.clock, step=20.0)
    done, said = run(held, wait=300, waits=waits)
    assert done.status == 1 and waits.slept == 15  # 300 s, in steps of 20
    assert [line[:30] for line in said.splitlines() if line.startswith("Waiting")] == [
        "Waiting for P-3, approved on h"
    ] * 5  # at 0, 60, 120, 180 and 240 s


def test_report_names_them_and_never_waits(held):
    each_state(held)
    waits = Waits(held.clock)
    done, said = run(held, wait=900, report=True, waits=waits)
    assert done.status == 0 and waits.slept == 0
    assert [f.name for f in done.found if f.cut] == ["P-1", "P-3", "P-4"]
    assert "P-4, applying on harvard-2026's bot (!stop) for 0 min: the deploy interrupts it." in (
        said
    )


def test_a_month_end_run_and_a_server_plan_are_named_so(held):
    month_end_run(held)
    server_plan(held)
    done, said = run(held)
    assert done.status == 1
    assert "  P-1, applying on harvard-2026's bot (a month-end run) for 0 min" in said
    assert "  P-2, applying on the server's bot (!new-workshop) for 0 min" in said


def test_a_bot_that_doesnt_run_has_nothing_in_flight(store, tmp_path):
    """The rows a stopped bot left are its next start's to mark (`recover`): the deploy goes
    on. The probe takes the lock for an instant only: the bot opens its store afterwards."""
    each_state(store)
    store.close()
    done, said = run(store, state_dir=tmp_path)
    assert (done.status, done.found) == (0, [])
    assert said.startswith("No bot holds state.db (zab-admin-bot.service is stopped, or doesn't")
    PlanStore(tmp_path / "state.db", ttl_minutes=10, floor=0).close()  # not "open elsewhere"


class Bot:
    """A bot from #1298 on, its locks as `librestart.Holds` takes them: `hold.capable` from
    before its store's (`take`), and each answer's while it stands (`say`, at its start `""` and
    not held). `stop` ends both, as the bot's process does (#1325's Codex, round 5)."""

    def __init__(self, state: Path) -> None:
        self.holds = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))

    def take(self) -> "Bot":
        self.holds.capable()
        return self

    def say(self, rid: str = "", held: bool = False) -> None:
        self.holds._answer(rid, held)

    def stop(self) -> None:
        self.holds.close()


@pytest.fixture
def bot(held):
    """A bot from #1298 on, started: it owns `held`, the store."""
    started = Bot(where(held)).take()
    started.say()
    yield started
    started.stop()


def hold(store, *, wait, waits, state_dir=None):
    err = io.StringIO()
    done = inflight.hold(
        state_dir or where(store), wait=wait, err=err, clock=store.clock,
        monotonic=waits.monotonic, sleep=waits.sleep,
    )  # fmt: skip
    return done, err.getvalue()


def test_hold_writes_its_request_and_ends_at_the_bots_held_answer(held, bot):
    """#1298: `--hold` writes its request, `until` the wait and `GRACE` on, and waits for the
    bot's answer to that request: one not held yet, or another request's, keeps it waiting;
    held, it exits 0, the request left for the bot to hold until its restart."""
    assert (inflight.HOLD_REQUEST, inflight.HOLD_ANSWER, inflight.HOLD_LOCK) == (
        librestart.HOLD_REQUEST, librestart.HOLD_ANSWER, librestart.HOLD_LOCK
    )  # fmt: skip
    state = where(held)
    posted(held, make("!stop alice"))  # pending: it stays through the restart
    request = state / inflight.HOLD_REQUEST

    def answers(slept: int) -> None:
        rid = json.loads(request.read_text())["id"]
        said = {1: ("another", True), 2: (rid, False), 4: (rid, True)}.get(slept)
        if said:
            bot.say(*said)

    start = held.clock()
    waits = Waits(held.clock, then=answers)
    done, said = hold(held, wait=900, waits=waits)
    assert done.status == 0 and waits.slept == 4
    assert json.loads(request.read_text())["until"] == start + 900 + inflight.GRACE
    lines = said.splitlines()
    assert lines[0] == "Approvals held; waiting for a request, a !status or a disk to end (--wait)."
    assert lines[1] == (
        "The bots hold every workshop's approvals until their restart, and nothing else is under "
        "way: restart them now (#1298)."
    )
    assert lines[2:4] == ["The plans in flight on the bots:", lines[3]]
    assert lines[3].startswith("  P-1, pending on harvard-2026's bot (!stop)")


@pytest.mark.parametrize("left", ["none", "a later bot's"])
def test_hold_with_a_bot_before_1298_is_the_check_without_a_hold(held, left, tmp_path):
    """#1298: a running bot of a release before it takes no `hold.capable`, and the files a
    later release's bot left before a downgrade, its held answer too, are no one's (#1325's
    Codex, round 5): the check knows at once, asks nothing, and checks without a hold."""
    state = where(held)
    if left != "none":
        later = Bot(state).take()
        later.say("a", True)
        later.stop()
    waits = Waits(held.clock, step=2.0)
    done, said = hold(held, wait=900, waits=waits)
    assert done.status == 0 and waits.slept == 0
    assert not (state / inflight.HOLD_REQUEST).exists()
    assert said.splitlines() == [
        "The running bot holds nothing for a restart (a release before #1298): the check "
        "without a hold.",
        "No plan is in flight on the bots.",
    ]


def test_hold_waits_for_a_slow_bot_and_refuses_one_not_quiet(held, bot):
    """#1298, #1325's Codex: a bot that holds is waited for however slow its first answer, and
    with `--wait 0` too, for `HANDSHAKE` (an idle bot then passes); one that isn't quiet by the
    end of the wait: 1, the request withdrawn, which ends its hold, and the plans named."""
    state = where(held)
    request = state / inflight.HOLD_REQUEST

    def late(slept: int) -> None:  # an idle bot, slow: its first answer, held, at 4 s
        if slept == 2:
            bot.say(json.loads(request.read_text())["id"], True)

    done, said = hold(held, wait=0, waits=Waits(held.clock, then=late))
    assert done.status == 0 and "restart them now (#1298)" in said
    request.unlink()  # the restart: its next start removes the request it served
    bot.say()
    each_state(held)

    def busy(slept: int) -> None:
        if request.exists():
            bot.say(json.loads(request.read_text())["id"])

    done, said = hold(held, wait=60, waits=Waits(held.clock, step=20.0, then=busy))
    assert done.status == 1 and not request.exists()
    assert said.splitlines()[0].startswith("Approvals held; waiting for P-1, being planned on")
    assert "Not quiet after the wait: the hold is withdrawn, and nothing changed." in said
    assert said.splitlines()[-1] == "Still applying or approved after the wait: P-3, P-4."


def test_one_check_holds_at_a_time(held, bot):
    """#1325's Codex: a second check while one holds asks nothing and refuses, so that neither
    withdraws the other's request; one that gives up withdraws only its own."""
    state = where(held)
    lock = os.open(state / inflight.HOLD_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        done, said = hold(held, wait=900, waits=Waits(held.clock))
    finally:
        os.close(lock)
    assert done.status == inflight.REFUSED and not (state / inflight.HOLD_REQUEST).exists()
    assert said == ("Another check holds the bots for a restart now: nothing was asked; run "
                    "this again once it has ended.\n")  # fmt: skip
    request = state / inflight.HOLD_REQUEST

    def replaced(slept: int) -> None:  # by hand, say: not this check's to withdraw
        request.write_text(json.dumps({"version": 1, "id": "another", "until": 0}))

    done, _ = hold(held, wait=0, waits=Waits(held.clock, then=replaced))
    assert done.status == inflight.REFUSED and json.loads(request.read_text())["id"] == "another"


def test_a_hold_granted_to_another_check_refuses_and_a_bot_that_stops_is_waited_for(held, bot):
    """#1325's Codex, rounds 3 and 5: a check while another check's hold is granted and lasts
    asks nothing and refuses, its request kept as it was: neither replaced, which a check that
    then gave up would end, nor joined, which the other's restart would end under this one's.
    And a bot that stops during the wait (a `!set-workshop`'s restart) is no success: the
    request stays for its next start, and with no answer by the end of the wait, the check
    refuses."""
    state = where(held)
    request = state / inflight.HOLD_REQUEST
    given = json.dumps({"version": 1, "id": "a", "until": held.clock() + 30})
    request.write_text(given)
    bot.say("a", True)
    done, said = hold(held, wait=900, waits=Waits(held.clock))
    at = time.strftime("%H:%M:%SZ", time.gmtime(held.clock() + 30))
    assert (done.status, done.found, request.read_text()) == (inflight.REFUSED, [], given)
    assert said == (
        f"The bots hold every workshop's approvals for another check's restart, until {at}: "
        "nothing was asked; run this again after their restart, or after that time.\n"
    )
    bot.say()  # a new start, then its stop during the next check

    def stops(slept: int) -> None:
        if slept == 1:
            held.close()

    done, said = hold(held, wait=60, waits=Waits(held.clock, step=20.0, then=stops))
    assert done.status == inflight.REFUSED and not request.exists()
    assert "Not quiet after the wait: the hold is withdrawn, and nothing changed." in said


def test_a_held_answer_past_its_time_is_no_hold(held, bot):
    """#1325's Codex, round 4: a check suspended past its request's `until` finds the bot's
    `held` answer, though the bot has released the hold since: no success on it."""
    state = where(held)
    request = state / inflight.HOLD_REQUEST

    def late(slept: int) -> None:
        if slept == 1:
            bot.say(json.loads(request.read_text())["id"], True)
            held.clock.now += inflight.GRACE + 1

    done, said = hold(held, wait=0, waits=Waits(held.clock, then=late))
    assert (
        done.status == inflight.REFUSED and "restart them now" not in said and not request.exists()
    )


@pytest.mark.parametrize("when", ["before the next look", "while the plans are read"])
def test_a_bot_that_stops_after_its_held_answer_is_no_hold(held, bot, monkeypatch, when):
    """#1325's Codex, round 5: a bot that answers `held`, then stops, holds nothing, and the
    next start takes the request for served: the check refuses, at once, its request withdrawn,
    whether the bot stops before the check's next look or while it reads the plans."""
    state = where(held)
    request = state / inflight.HOLD_REQUEST

    def stops() -> None:
        bot.stop()
        held.close()

    def answers(slept: int) -> None:
        if slept == 1:
            bot.say(json.loads(request.read_text())["id"], True)
            if when == "before the next look":
                stops()

    real = inflight.check

    def check(*args, **kwargs):
        stops()
        return real(*args, **kwargs)

    if when == "while the plans are read":
        monkeypatch.setattr(inflight, "check", check)
    done, said = hold(held, wait=900, waits=Waits(held.clock, then=answers))
    assert (done.status, done.found, request.exists()) == (inflight.REFUSED, [], False)
    assert said.splitlines()[-1] == (
        "The bot that held stopped before the restart, and holds nothing now: nothing changed; "
        "run this again."
    )
    assert "restart them now" not in said


def test_a_bot_whose_store_is_taken_but_not_its_answer_yet_is_held(held):
    """#1325's Codex, round 5: a bot from #1298 on takes `hold.capable` before its store's lock,
    so a check that finds the store taken, and the last process's answer still there, held and
    no one's, asks it to hold, never takes it for a bot before #1298. The bot then serves the
    request, its start keeping it, since no answer of its own served it."""
    state = where(held)
    request = state / inflight.HOLD_REQUEST
    last = Bot(state).take()
    last.say("served", True)
    last.stop()
    starting = Bot(state).take()  # then the store's lock: `held`

    def starts(slept: int) -> None:
        if slept == 1:
            starting.holds.start()
        if slept == 2:
            starting.say(json.loads(request.read_text())["id"], True)

    try:
        done, said = hold(held, wait=900, waits=Waits(held.clock, then=starts))
    finally:
        starting.stop()
    assert done.status == 0 and "restart them now (#1298)" in said
    assert "a release before #1298" not in said and request.exists()


@pytest.mark.parametrize(
    "unread", [inflight.HOLD_CAPABLE, inflight.HOLD_ANSWER, inflight.HOLD_REQUEST]
)
def test_a_hold_file_that_cant_be_read_is_never_a_bot_before_1298(held, bot, monkeypatch, unread):
    """#1325's Codex, round 5: `hold.capable` that can't be read leaves unknown whether the bot
    holds: 1, nothing asked; never the check without a hold, which would pass. #1337 (its round
    6): a request or an answer that can't be read leaves unknown whether another check's hold is
    granted: 1 too, and the request, another check's granted one here, is left as it is."""
    real, reads = os.open, Path.read_text
    path = where(held) / unread

    def refused(name, *args, **kwargs):
        if Path(name) == path:
            raise PermissionError(13, "Permission denied", str(name))
        return real(name, *args, **kwargs)

    def read(self, *args, **kwargs):
        if self == path:
            raise PermissionError(13, "Permission denied", str(self))
        return reads(self, *args, **kwargs)

    given = json.dumps({"version": 1, "id": "a", "until": held.clock() + 60})
    (where(held) / inflight.HOLD_REQUEST).write_text(given)
    bot.say("a", True)
    monkeypatch.setattr(inflight.os, "open", refused)
    monkeypatch.setattr(Path, "read_text", read)
    done, said = hold(held, wait=0, waits=Waits(held.clock))
    monkeypatch.undo()
    error = denied(path)
    if unread == inflight.HOLD_CAPABLE:
        assert said == (
            f"hold.capable can't be read ({error}): whether the running bot holds is unknown, "
            "and nothing was asked.\n"
        )
    else:
        assert said == (
            f"hold-request or hold-answer can't be read ({error}): whether another check's "
            "hold is granted is unknown, and nothing was asked.\n"
        )
    assert (
        done.status == inflight.REFUSED
        and (where(held) / inflight.HOLD_REQUEST).read_text() == given
    )


def answers_held(bot, request):
    """`Waits`' `then`: the bot answers `held` to the check's request at its first sleep."""

    def then(slept: int) -> None:
        if slept == 1:
            bot.say(json.loads(request.read_text())["id"], True)

    return then


def test_a_hold_whose_time_runs_out_while_the_plans_are_read_is_no_hold(held, bot, monkeypatch):
    """#1337 (#1325's Codex, round 6): the check reads the plans after the bot's `held` answer;
    a check that resumes past the request's `until` then, the bot's answer still standing, as
    it does until the bot's next look, exits 1, its request withdrawn."""
    request = where(held) / inflight.HOLD_REQUEST
    real = inflight.check

    def late(*args, **kwargs):
        held.clock.now += inflight.GRACE + 1
        return real(*args, **kwargs)

    monkeypatch.setattr(inflight, "check", late)
    done, said = hold(held, wait=0, waits=Waits(held.clock, then=answers_held(bot, request)))
    assert (done.status, done.found, request.exists()) == (inflight.REFUSED, [], False)
    assert said.splitlines()[-1] == (
        "The hold's time ran out before the check's end: nothing changed; run this again."
    )
    assert "restart them now" not in said


def test_a_plans_read_that_fails_after_the_grant_withdraws_the_hold(held, bot, monkeypatch):
    """#1337 (#1325's Codex, round 6): the bot has answered `held`, and the plans can't be read:
    1, as before, but with no `restart them now`, and the request withdrawn, so that the hold
    doesn't outlast a deploy that stops there, and the next check asks again."""
    request = where(held) / inflight.HOLD_REQUEST

    def unread(*args, **kwargs):
        raise inflight.sqlite3.DatabaseError("file is not a database")

    monkeypatch.setattr(inflight, "read", unread)
    done, said = hold(held, wait=0, waits=Waits(held.clock, then=answers_held(bot, request)))
    assert (done.status, request.exists()) == (1, False)
    assert said.splitlines()[-2:] == [
        "state.db can't be read (DatabaseError: file is not a database): the plans in flight are "
        "unknown.",
        "The hold is withdrawn, and nothing changed.",
    ]
    assert "restart them now" not in said


def test_an_interrupted_check_withdraws_its_request(held, bot):
    """#1337 (the review of #1325, N2): a check stopped while it waits (Ctrl-C, or SIGHUP and
    SIGTERM, which `main` makes the same) withdraws its request, so the bots hold no longer."""
    request = where(held) / inflight.HOLD_REQUEST

    def stopped(slept: int) -> None:
        assert request.exists()
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        hold(held, wait=900, waits=Waits(held.clock, then=stopped))
    assert not request.exists()


def test_the_lines_say_the_hold_lasts_when_its_withdrawal_fails(held, bot, monkeypatch, capsys):
    """#1356 item 6 (#1344's Codex, round 5): where the request can't be removed, the lines of
    the check that gives up, of a plans read that fails after the grant, and of an interrupted
    check say that the hold lasts until its time, never that it is withdrawn."""
    request = where(held) / inflight.HOLD_REQUEST
    real = Path.unlink

    def refused(self, *args, **kwargs):
        if self == request:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **kwargs)

    def busy(slept: int) -> None:
        if request.exists():
            bot.say(json.loads(request.read_text())["id"])

    monkeypatch.setattr(Path, "unlink", refused)
    done, said = hold(held, wait=60, waits=Waits(held.clock, step=20.0, then=busy))
    assert done.status == inflight.REFUSED and request.exists()  # 3: no plan holds it here
    assert "Not quiet after the wait: the hold lasts until its time, and nothing changed." in said
    assert "withdrawn, and" not in said
    monkeypatch.undo()
    request.unlink()
    bot.say()

    def unread(*args, **kwargs):
        raise inflight.sqlite3.DatabaseError("file is not a database")

    monkeypatch.setattr(Path, "unlink", refused)
    monkeypatch.setattr(inflight, "read", unread)
    done, said = hold(held, wait=0, waits=Waits(held.clock, then=answers_held(bot, request)))
    assert (done.status, request.exists()) == (1, True)
    assert said.splitlines()[-1] == "The hold lasts until its time, and nothing changed."
    monkeypatch.undo()
    request.unlink()
    bot.say()

    def stopped(slept: int) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(Path, "unlink", refused)
    with pytest.raises(KeyboardInterrupt) as caught:
        hold(held, wait=900, waits=Waits(held.clock, then=stopped))
    assert caught.value.withdrawn is False and request.exists()

    def interrupted(*args, **kwargs):
        raise caught.value

    monkeypatch.setattr(inflight, "hold", interrupted)
    monkeypatch.setattr(inflight.signal, "signal", lambda *args: None)  # this process's own
    capsys.readouterr()
    assert inflight.main(["--hold", "--state-dir", str(where(held))]) == inflight.REFUSED
    assert capsys.readouterr().err == (
        "Interrupted: the hold lasts until its time, and nothing changed.\n"
    )


def test_a_second_signal_during_the_withdrawal_says_the_hold_may_last(
    held, bot, monkeypatch, capsys
):  # fmt: skip
    """#1422 (#1380's review, N6): a check interrupted, and interrupted again while it withdraws
    its request: the second `KeyboardInterrupt`, which is the one that leaves, carries
    `withdrawn` None, unknown, since the request may have gone just before it (#1457's Codex,
    round 2), so that `main` says the hold, if it still stands, lasts until its time: never that
    it went, nor that it surely lasts."""
    request = where(held) / inflight.HOLD_REQUEST

    def again(*args, **kwargs):
        raise KeyboardInterrupt

    def stopped(slept: int) -> None:
        monkeypatch.setattr(inflight, "_request", again)  # the withdrawal's read, cut
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt) as caught:
        hold(held, wait=900, waits=Waits(held.clock, then=stopped))
    assert caught.value.withdrawn is None and request.exists()
    monkeypatch.undo()

    def interrupted(*args, **kwargs):
        raise caught.value

    monkeypatch.setattr(inflight, "hold", interrupted)
    monkeypatch.setattr(inflight.signal, "signal", lambda *args: None)  # this process's own
    capsys.readouterr()
    for replacing in ([], ["--replace", "f" * 16]):  # never "the hold to replace" after a
        argv = ["--hold", *replacing, "--state-dir", str(where(held))]  # withdrawal cut: the
        assert inflight.main(argv) == inflight.REFUSED  # request left may be this check's own
        assert capsys.readouterr().err == (  # (#1457's Codex, round 3)
            "Interrupted: nothing changed; the hold, if it still stands, lasts until its time.\n"
        ), replacing


@pytest.mark.parametrize("left", ["a FIFO", "a FIFO with a reader", "a link"])
def test_a_fifo_or_a_link_at_the_requests_new_file_is_one_line(held, bot, tmp_path, left):
    """#1422 (from #1399's review: 7487204706, point 2): the check writes its request to
    `hold-request.new` without waiting on a FIFO there and never through a link, which
    `write_text` did: one line, exit 3, nothing asked, the link's target untouched. A FIFO
    that has a reader opens for writing at once, so only `_write`'s regular-file check
    refuses it: without that check, the request goes into the pipe and the FIFO is renamed
    into `hold-request` (#1457's review, N2)."""
    new = where(held) / f"{inflight.HOLD_REQUEST}.new"
    target = tmp_path / "elsewhere"
    reader = -1
    if left.startswith("a FIFO"):
        os.mkfifo(new)
        if left == "a FIFO with a reader":
            reader = os.open(new, os.O_RDONLY | os.O_NONBLOCK)
    else:
        target.write_text("kept\n")
        new.symlink_to(target)
    found: list = []
    state = where(held)  # the store's thread's to read
    thread = threading.Thread(target=lambda: found.append(hold(held, wait=0, waits=Waits(
        held.clock), state_dir=state)), daemon=True)  # fmt: skip  # one that waits for ever
    try:
        thread.start()
        thread.join(10)
        assert not thread.is_alive(), "the check waits on the FIFO"
        ((done, said),) = found
        assert not (where(held) / inflight.HOLD_REQUEST).exists(), "renamed into hold-request"
        assert done.status == inflight.REFUSED, said
        assert said.startswith("hold-request can't be written (OSError: ") and said.count("\n") == 1
        assert said.endswith("): nothing was asked.\n"), said
        assert left != "a link" or target.read_text() == "kept\n"
        assert reader < 0 or os.read(reader, 4096) == b"", "the request went into the FIFO"
    finally:
        if reader >= 0:
            os.close(reader)


def test_a_check_stopped_as_it_publishes_its_request_withdraws_it(held, bot, monkeypatch):
    """#1341's Codex: a signal right after the request's publication, before the wait, withdraws
    it too."""
    request = where(held) / inflight.HOLD_REQUEST
    real = os.replace

    def published(src, dst):
        real(src, dst)
        raise KeyboardInterrupt

    monkeypatch.setattr(inflight.os, "replace", published)
    with pytest.raises(KeyboardInterrupt):
        hold(held, wait=900, waits=Waits(held.clock))
    assert not request.exists()


def test_a_grant_whose_bot_crashed_is_refused_to_another_check(held, bot):
    """#1341's Codex: another check's hold, granted, whose bot has crashed since, its answer's
    writer gone, and which its next start holds again (`Holds.start`): a second check refuses
    it as granted, never takes it over."""
    request = where(held) / inflight.HOLD_REQUEST
    given = json.dumps({"version": 1, "id": "a", "until": held.clock() + 60})
    request.write_text(given)
    gone = Bot(where(held)).take()
    gone.say("a", True)
    gone.stop()  # the crash
    done, said = hold(held, wait=0, waits=Waits(held.clock))
    assert (done.status, request.read_text()) == (inflight.REFUSED, given)
    assert said.startswith("The bots hold every workshop's approvals for another check's restart")


def test_a_grant_left_while_no_bot_runs_is_refused(held, bot):
    """#1341's Codex, round 2: the bot crashed after granting another check's hold, and systemd
    hasn't started it again, so no lock of a bot is held: a check refuses that grant all the
    same, which the next start holds again, where it said nothing was in flight and exited 0."""
    state = where(held)
    request = state / inflight.HOLD_REQUEST
    given = json.dumps({"version": 1, "id": "a", "until": held.clock() + 60})
    request.write_text(given)
    bot.say("a", True)
    bot.stop()
    held.close()  # every lock of a bot's gone
    done, said = hold(held, wait=0, waits=Waits(held.clock), state_dir=state)
    assert (done.status, request.read_text()) == (inflight.REFUSED, given)
    assert said.startswith("The bots hold every workshop's approvals for another check's restart")


def test_a_grant_left_by_a_bot_that_crashed_between_the_probes_is_refused(held, bot, monkeypatch):
    """#1341's Codex, round 3: the first probe finds the bot, which crashes before the second
    (`capable`) finds its lock: the check refuses a grant left, as with no bot at all, before
    it falls back to the check without a hold."""
    request = where(held) / inflight.HOLD_REQUEST
    given = json.dumps({"version": 1, "id": "a", "until": held.clock() + 60})
    request.write_text(given)
    bot.say("a", True)
    bot.stop()  # the crash, between the probes
    monkeypatch.setattr(inflight, "capable", lambda state_dir: False)
    done, said = hold(held, wait=0, waits=Waits(held.clock))
    assert (done.status, request.read_text()) == (inflight.REFUSED, given)
    assert said.startswith("The bots hold every workshop's approvals for another check's restart")


def test_a_lost_connection_ends_the_check_and_its_hold(held, bot):
    """#1337 (the review of #1325, N2): `python -m zab.admin.inflight --hold`, its SSH
    connection lost (SIGHUP) or stopped (SIGTERM) while it waits for the bot: its request is
    withdrawn, and it says so in one line, exit 1. Its own process, as `deploy.sh` and the
    blocks run it; the bot, which never answers here, is this one's locks."""
    state = where(held)
    request = state / inflight.HOLD_REQUEST
    for signum in (signal.SIGHUP, signal.SIGTERM):
        argv = [sys.executable, "-m", "zab.admin.inflight", "--hold", "--wait", "60",
                "--state-dir", str(state)]  # fmt: skip
        proc = subprocess.Popen(argv, stderr=subprocess.PIPE, text=True)  # noqa: S603
        try:
            for _ in range(200):  # its start: well under a second, 20 s at most
                if request.exists():
                    break
                time.sleep(0.1)
            assert request.exists()
            proc.send_signal(signum)
            _, err = proc.communicate(timeout=30)
        finally:
            proc.kill()
            proc.wait()
        assert (proc.returncode, err) == (
            inflight.REFUSED,
            "Interrupted: the hold is withdrawn, and nothing changed.\n",
        ), signum
        assert not request.exists()


def test_a_hold_file_that_cant_be_written_is_one_line(held, bot, monkeypatch):
    """#1337 (the review of #1325, N7): `hold.lock` that can't be opened (a check run as root
    left it root's), or a request that can't be written: one line, exit 1, nothing asked, never
    a traceback."""
    real_open, real_replace = os.open, os.replace

    def refused(name, *args, **kwargs):
        if Path(name).name == inflight.HOLD_LOCK:
            raise PermissionError(13, "Permission denied", str(name))
        return real_open(name, *args, **kwargs)

    monkeypatch.setattr(inflight.os, "open", refused)
    done, said = hold(held, wait=0, waits=Waits(held.clock))
    lock = where(held) / inflight.HOLD_LOCK
    assert (done.status, said) == (
        inflight.REFUSED,
        f"hold.lock can't be opened ({denied(lock)}): nothing was asked.\n",
    )
    monkeypatch.setattr(inflight.os, "open", real_open)

    def full(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(inflight.os, "replace", full)
    done, said = hold(held, wait=0, waits=Waits(held.clock))
    monkeypatch.setattr(inflight.os, "replace", real_replace)
    assert (done.status, said) == (
        inflight.REFUSED,
        "hold-request can't be written (OSError: [Errno 28] No space left on device): "
        "nothing was asked.\n",
    )
    assert not (where(held) / inflight.HOLD_REQUEST).exists()


def test_a_hold_none_planned_refuses_a_plan_asked_for_since_the_answer(held, bot):
    """#1337 (the review of #1325, N5): BOOTSTRAP §16 step 2's `--none-planned`. A plan being
    planned when the bot has answered `held`, asked for since, may read the secret the step
    installs: 1, with the plan named, and the request withdrawn, so that the step run again is
    asked afresh, never refused as another check's hold. Without it, a plan being planned
    holds nothing up."""
    request = where(held) / inflight.HOLD_REQUEST
    planned = held.begin(workshop="harvard-2026", bot=901, requester=7, command="!stop alice")
    waits = Waits(held.clock, then=answers_held(bot, request))
    err = io.StringIO()
    done = inflight.hold(where(held), wait=0, err=err, clock=held.clock, monotonic=waits.monotonic,
                         sleep=waits.sleep, none_planned=True)  # fmt: skip
    assert (done.status, request.exists()) == (1, False)
    assert err.getvalue().splitlines()[-1] == (
        f"not quiet: {planned.name} still being planned: the hold is withdrawn; run this again "
        "once posted"
    )
    bot.say()
    done, said = hold(held, wait=0, waits=Waits(held.clock, then=answers_held(bot, request)))
    assert done.status == 0 and "restart them now (#1298)" in said


def test_a_hold_with_its_id_is_withdrawn_by_it_alone(held, bot, capsys, monkeypatch):
    """#1337 (the review of #1325, N3): `--hold --id ID` asks with the caller's ID, and
    `--withdraw ID`, `deploy.sh`'s clean-up for a run that stops before its restart, withdraws
    that request alone: not another ID's, and not while another check holds `hold.lock` past
    its tries (2 here, 50 in all); one that holds it for an instant, as one that refuses this
    hold does, is waited out (#1344's Codex). An ID is 16 lowercase hex digits; `--id` goes with
    `--hold`, as `--replace` does, which takes no `--id`: its own is random, never one the bot
    held before, whose answer would pass it unasked (#1452's Codex, rounds 1 and 2)."""
    monkeypatch.setattr(inflight, "WITHDRAW_TRIES", 2)
    state, rid = where(held), "0123456789abcdef"
    request = state / inflight.HOLD_REQUEST
    waits = Waits(held.clock, then=answers_held(bot, request))
    done = inflight.hold(state, wait=0, err=io.StringIO(), clock=held.clock, rid=rid,
                         monotonic=waits.monotonic, sleep=waits.sleep)  # fmt: skip
    assert done.status == 0
    assert json.loads(request.read_text())["id"] == rid
    capsys.readouterr()
    assert inflight.main(["--state-dir", str(state), "--withdraw", "f" * 16]) == 0
    assert request.exists() and capsys.readouterr().err == ""
    lock = os.open(state / inflight.HOLD_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert inflight.main(["--state-dir", str(state), "--withdraw", rid]) == 0
    finally:
        os.close(lock)
    assert request.exists()
    assert capsys.readouterr().err.startswith("The hold is left until its time (BlockingIOError")
    lock = os.open(state / inflight.HOLD_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    threading.Timer(0.05, os.close, (lock,)).start()  # another check's instant
    assert inflight.main(["--state-dir", str(state), "--withdraw", rid]) == 0
    assert not request.exists()
    assert capsys.readouterr().err == "The bots' hold for this restart is withdrawn.\n"
    for wrong in (["--hold", "--id", "XYZ"], ["--withdraw", "0123"], ["--id", rid],
                  ["--none-planned"], ["--replace", rid], ["--hold", "--replace", "A" * 16],
                  ["--withdraw", rid, "--replace", rid], ["--hold", "--id", rid, "--replace",
                  rid], ["--hold", "--id", "f" * 16, "--replace", rid]):  # fmt: skip  # (#1422)
        with pytest.raises(SystemExit) as usage:
            inflight.main(["--state-dir", str(state), *wrong])
        assert usage.value.code == 2, wrong


def test_none_planned_refuses_a_plan_being_planned_without_a_hold_too(held):
    """#1344's Codex: with a running bot that holds nothing, `--none-planned` refuses a plan
    being planned as the hold does, the check without a hold having passed: 1, with the plan
    named, where BOOTSTRAP §16 step 2, which discards the IDs printed, went on."""
    planned = held.begin(workshop="harvard-2026", bot=901, requester=7, command="!stop alice")
    err = io.StringIO()
    done = inflight.hold(where(held), wait=0, err=err, clock=held.clock, none_planned=True)
    assert done.status == 1 and [f.name for f in done.found] == [planned.name]
    assert err.getvalue().splitlines()[-1] == (
        f"not quiet: {planned.name} still being planned: run this again once posted"
    )
    assert inflight.hold(where(held), wait=0, err=io.StringIO(), clock=held.clock).status == 0


def test_none_planned_refuses_a_plan_of_a_bot_that_starts_between_the_probes(held, monkeypatch):
    """#1344's Codex, round 2: the hold's probe finds no bot, and the check's own, a moment
    later, finds one, with a plan being planned: `--none-planned` refuses it there too."""
    planned = held.begin(workshop="harvard-2026", bot=901, requester=7, command="!stop alice")
    runs = iter([False, True])
    monkeypatch.setattr(inflight, "bot_runs", lambda state_dir: next(runs))
    err = io.StringIO()
    done = inflight.hold(where(held), wait=0, err=err, clock=held.clock, none_planned=True)
    assert done.status == 1 and err.getvalue().splitlines()[-1] == (
        f"not quiet: {planned.name} still being planned: run this again once posted"
    )


def test_a_withdrawal_whose_request_cant_be_read_says_so(held, monkeypatch):
    """#1344's Codex, round 2: `--withdraw` with a request that can't be read says it leaves
    the hold to its time, never nothing."""
    state = where(held)
    request = state / inflight.HOLD_REQUEST
    request.write_text(json.dumps({"version": 1, "id": "0" * 16, "until": held.clock() + 60}))
    opens = os.open  # the request read through `os.open` (#1356 item 17)

    def refused(name, *args, **kwargs):
        if Path(name) == request:
            raise PermissionError(13, "Permission denied", str(name))
        return opens(name, *args, **kwargs)

    monkeypatch.setattr(inflight.os, "open", refused)
    err = io.StringIO()
    inflight.withdraw(state, "0" * 16, err)
    monkeypatch.undo()
    assert request.exists() and err.getvalue() == (
        f"The hold is left until its time ({denied(request)}).\n"
    )


def test_a_withdrawal_that_cant_read_its_request_says_so(held, bot, monkeypatch):
    """#1344's Codex, round 3: the check's own withdrawal, here `--none-planned`'s, reads its
    request strictly, and says when it can't, never that the hold is gone."""
    request = where(held) / inflight.HOLD_REQUEST
    planned = held.begin(workshop="harvard-2026", bot=901, requester=7, command="!stop alice")
    real, opens = inflight.check, os.open  # the request read through `os.open` (#1356)

    def unreadable(name, *args, **kwargs):
        if Path(name) == request:
            raise PermissionError(13, "Permission denied", str(name))
        return opens(name, *args, **kwargs)

    def then(*args, **kwargs):  # the plans read: the request unreadable from there on
        done = real(*args, **kwargs)
        monkeypatch.setattr(inflight.os, "open", unreadable)
        return done

    monkeypatch.setattr(inflight, "check", then)
    waits = Waits(held.clock, then=answers_held(bot, request))
    err = io.StringIO()
    done = inflight.hold(where(held), wait=0, err=err, clock=held.clock, none_planned=True,
                         monotonic=waits.monotonic, sleep=waits.sleep)  # fmt: skip
    monkeypatch.undo()
    assert done.status == 1 and request.exists()
    assert (
        f"The request can't be withdrawn ({denied(request)}): the hold lasts until its time."
    ) in err.getvalue().splitlines()
    assert err.getvalue().splitlines()[-1] == (  # never "withdrawn" after it (round 4)
        f"not quiet: {planned.name} still being planned: the hold lasts until its time; run this "
        "again once posted"
    )


def test_hold_with_no_bot_running_asks_nothing(store, tmp_path):
    store.close()
    done, said = hold(store, wait=900, waits=Waits(store.clock), state_dir=tmp_path)
    assert (done.status, done.found) == (0, []) and said.startswith("No bot holds state.db")
    assert not (tmp_path / inflight.HOLD_REQUEST).exists()


class Planner:
    """The bot's planner as a restart's hold uses it (`Planning.hold_restart`, `release_restart`,
    `quiet`), quiet, counting each release: approvals let in again."""

    def __init__(self) -> None:
        self.restarting, self.released = False, 0

    def hold_restart(self) -> bool:
        self.restarting = True
        return True

    def release_restart(self) -> None:
        self.restarting, self.released = False, self.released + 1

    def quiet(self, *, holding: bool = False) -> bool:
        return True


def started(state: Path, clock) -> librestart.Holds:
    """A bot's hold from its start: its locks, `start`, then its first look, before any
    listener, as `AdminServer.start` runs them; `look` (`looks`) then as the bot looks, once a
    second."""
    server = SimpleNamespace(paths=SimpleNamespace(state=str(state)), planner=Planner(),
                             clock=clock)  # fmt: skip
    holds = librestart.Holds(server)
    holds.capable()
    holds.start()
    looks(holds)
    return holds


def looks(holds: librestart.Holds) -> None:
    asyncio.run(holds.look())


KEPT = "0123456789abcdef"  # deploy.sh's hold, kept for the line (`kept_note`)


def kept(state: Path, clock) -> librestart.Holds:
    """A running bot that granted deploy.sh's hold `KEPT`, as its check left it."""
    request = state / inflight.HOLD_REQUEST
    request.write_text(json.dumps({"version": 1, "id": KEPT, "until": clock() + 1500}))
    holds = started(state, clock)
    assert holds.said == (KEPT, True) and holds.server.planner.restarting
    return holds


def replace(store, *, waits, state_dir=None):
    err = io.StringIO()
    done = inflight.hold(
        state_dir or where(store), wait=900, err=err, clock=store.clock,
        monotonic=waits.monotonic, sleep=waits.sleep, replace=KEPT,
    )  # fmt: skip
    return done, err.getvalue()


@pytest.mark.parametrize("stop", ["after its answer", "before its look"])
def test_replace_takes_a_granted_hold_over_with_no_gap(held, monkeypatch, stop):
    """#1422 (#1380's review of Codex's P1 at deaf83c9): deploy.sh's kept line, `--hold
    --replace ID`, pasted while the bot holds that deploy's hold and a restart of it that
    systemd has accepted is still to come. The check writes its request over ID's in one
    rename, and the bot, looking at each of the check's sleeps, moves its hold to it without
    releasing it, so that no approval is taken from the deploy's check to the line's restart
    (the line's `--withdraw` first released it, until the bot's next look). The queued stop
    then removes the request its bot answered (a stop job: `_why_kept` ""), whether it lands
    after the bot's answer to the line's request or before its look; then the next start holds
    the line's request at its first look, before any listener, and answers the check."""
    state = where(held)
    request = state / inflight.HOLD_REQUEST
    monkeypatch.setattr(librestart, "_why_kept", lambda: "")
    monkeypatch.setattr(librestart, "CLOSE_TRIES", 1)  # a stop while the check holds hold.lock
    monkeypatch.setattr(librestart, "CLOSE_PAUSE", 0.0)  # retries it 3 s, then leaves the request
    bot = kept(state, held.clock)
    after: list[librestart.Holds] = []

    def then(slept: int) -> None:
        if stop == "after its answer" or slept > 1:
            looks(after[-1] if after else bot)
            return
        bot.stopping = True  # the queued restart's stop, before the bot's next look
        bot.close()
        assert json.loads(request.read_text())["id"] != KEPT  # the line's, left to the start
        after.append(started(state, held.clock))

    done, said = replace(held, waits=Waits(held.clock, then=then))
    assert done.status == 0 and "restart them now (#1298)" in said, said
    line = json.loads(request.read_text())["id"]
    assert line != KEPT and inflight._ID.fullmatch(line)
    holding = after[-1] if after else bot
    assert holding.said == (line, True)
    for each in (bot, *after):
        assert each.server.planner.released == 0  # never an approval let in
    assert holding.server.planner.restarting
    if not after:  # the queued stop
        bot.stopping = True
    holding.stopping = True  # the line's restart
    holding.close()
    assert not request.exists()


def test_replace_refuses_a_granted_hold_while_no_bot_runs(held, monkeypatch):
    """#1422 (#1380's review of Codex's P1 at e32bbabd): the kept line pasted while the bot is
    down in systemd's 5 s before its next start (`RestartSec`), deploy.sh's grant left in
    `hold-request` by a crash: the check refuses, exit 3, and touches nothing, since the next
    start holds that grant at once (the line's `--withdraw` removed it, and the check then
    passed with no bot, so that a bot started before the restart held nothing). Once the bot
    runs again, carrying the grant, the line takes it over with no gap."""
    state = where(held)
    request = state / inflight.HOLD_REQUEST
    bot = kept(state, held.clock)
    given = request.read_bytes()
    bot.close()  # the crash: no stop of the unit, so the request stays
    held.close()  # and every lock of a bot's goes
    done, said = replace(held, waits=Waits(held.clock), state_dir=state)
    at = time.strftime("%H:%M:%SZ", time.gmtime(held.clock() + 1500))
    assert (done.status, done.found, request.read_bytes()) == (inflight.REFUSED, [], given)
    assert said == (
        f"The hold to replace stands, until {at}, but no bot that holds runs now "
        "(zab-admin-bot.service starting again after a crash, or stopped): nothing was asked. "
        "Its next start holds at once: run this again once the bot runs (systemd starts it 5 s "
        "after a crash; a stopped one: sudo systemctl start zab-admin-bot.service).\n"
    )
    monkeypatch.setattr(inflight, "bot_runs", lambda state_dir: True)  # a crash between the
    monkeypatch.setattr(inflight, "capable", lambda state_dir: False)  # probes: the store's
    done, said = replace(held, waits=Waits(held.clock), state_dir=state)  # lock seen, then no
    assert (done.status, request.read_bytes()) == (inflight.REFUSED, given)  # hold.capable
    assert said == (  # (#1452's review, N1 and N4; #1462 item 4: what the probes saw)
        f"The hold to replace stands, until {at}, but a bot ran when this check first looked, "
        "and none held hold.capable a moment later (it stopped in between, and systemd starts "
        "it again after a crash; or it can't take that file, which bot --check names), so this "
        "check can't take it over: nothing was asked. Run this again once the bot is up, or "
        "after that time.\n"
    )
    monkeypatch.setattr(inflight, "bot_runs", lambda state_dir: True)  # or after both probes,
    monkeypatch.setattr(inflight, "capable", lambda state_dir: True)  # the grant's writer gone
    done, said = replace(held, waits=Waits(held.clock), state_dir=state)  # (#1452's Codex,
    assert (done.status, request.read_bytes()) == (inflight.REFUSED, given)  # round 2)
    assert said.startswith("The hold to replace stands, until ")
    monkeypatch.undo()
    store = PlanStore(state / "state.db", ttl_minutes=10, floor=0, clock=held.clock)
    try:  # systemd's start: its first look carries the grant, then the line runs
        again = started(state, held.clock)
        assert again.said == (KEPT, True) and again.server.planner.restarting
        waits = Waits(held.clock, then=lambda _: looks(again))
        done, said = replace(held, waits=waits, state_dir=state)
        assert again.server.planner.released == 0
        # the grant carried is past once taken over: that ID asked for again, by hand, is
        # answered as any request, here while a `!status` runs (#1452's Codex, round 2)
        again.server.planner.quiet = lambda *, holding=False: False
        request.write_text(json.dumps({"version": 1, "id": KEPT, "until": held.clock() + 60}))
        looks(again)
        assert again.said == (KEPT, False)
        again.close()
    finally:
        store.close()
    assert done.status == 0 and "restart them now (#1298)" in said, said


def test_replace_refuses_another_checks_grant_and_a_time_out_of_range_is_said(
    held, bot, monkeypatch, capsys
):  # fmt: skip
    """#1422: `--replace` takes over its own ID's grant alone; another check's is refused as
    any check refuses it. Item 3: a request's `until` out of range (`1e30`, which only
    `zab-admin` can write) is said in words, exit 3, never a traceback. And a check cut before
    its request took the grant's place says that hold lasts, never that it is withdrawn."""
    request = where(held) / inflight.HOLD_REQUEST
    given = json.dumps({"version": 1, "id": "a" * 16, "until": 1e30})
    request.write_text(given)
    bot.say("a" * 16, True)
    with pytest.raises(ValueError, match="an ID of its own"):  # never with one of the caller's,
        inflight.hold(where(held), wait=0, err=io.StringIO(), rid=KEPT, replace=KEPT)  # (#1452's
    assert request.read_text() == given  # review, N2)
    done, said = replace(held, waits=Waits(held.clock))
    assert (done.status, request.read_text()) == (inflight.REFUSED, given)
    assert said == (
        "The bots hold every workshop's approvals for another check's restart, until its time, "
        "which can't be shown: nothing was asked; run this again after their restart, or after "
        "that time.\n"
    )
    request.write_text(json.dumps({"version": 1, "id": KEPT, "until": held.clock() + 60}))
    bot.say(KEPT, True)

    def cut(src, dst):
        raise KeyboardInterrupt

    monkeypatch.setattr(inflight.os, "replace", cut)
    with pytest.raises(KeyboardInterrupt) as caught:
        replace(held, waits=Waits(held.clock))
    assert caught.value.withdrawn is False and json.loads(request.read_text())["id"] == KEPT
    monkeypatch.undo()

    def unread(*args, **kwargs):  # cut sooner, as the grant is read (#1452's Codex, round 2)
        raise KeyboardInterrupt

    monkeypatch.setattr(inflight, "_request", unread)
    monkeypatch.setattr(inflight.signal, "signal", lambda *args: None)  # this process's own
    capsys.readouterr()
    argv = ["--hold", "--replace", KEPT, "--state-dir", str(where(held))]
    assert inflight.main(argv) == inflight.REFUSED
    assert capsys.readouterr().err == (  # no more than it knows (#1452's review, N3)
        "Interrupted: nothing changed; the hold to replace, if it still stands, lasts until its "
        "time.\n"
    )
    assert json.loads(request.read_text())["id"] == KEPT


def test_no_state_db_at_all(tmp_path):
    done = inflight.check(tmp_path, wait=0, report=False, err=io.StringIO())
    assert (done.status, done.found) == (0, [])


def test_a_state_db_that_cant_be_read_says_so_even_in_a_report(tmp_path):
    """Unknown, never "none": with `--report` too it exits 1, which `deploy.sh
    --interrupt-plans` records as `unknown` (review of #1034, B1)."""
    (tmp_path / "state.db").write_bytes(b"not a database\x1b[31m" * 100)
    fd = os.open(tmp_path / "state.db.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)  # a bot holds it
    try:
        for report in (False, True):
            err = io.StringIO()
            done = inflight.check(tmp_path, wait=60, report=report, err=err, sleep=pytest.fail)
            assert (done.status, done.found) == (1, [])
            said = err.getvalue()
            assert said.startswith("state.db can't be read (DatabaseError: file is not a database")
            assert said.isascii() and "\x1b" not in said
    finally:
        os.close(fd)


def test_a_lock_that_cant_be_opened_says_so_even_in_a_report(tmp_path):
    """`state.db.lock` as a link (never followed) or unreadable: whether a bot runs is unknown,
    with `--report` too."""
    (tmp_path / "elsewhere").write_text("")
    (tmp_path / "state.db.lock").symlink_to(tmp_path / "elsewhere")
    for report in (False, True):
        err = io.StringIO()
        done = inflight.check(tmp_path, wait=60, report=report, err=err, sleep=pytest.fail)
        assert (done.status, done.found) == (1, [])
        assert err.getvalue().startswith("state.db.lock can't be read (OSError: ")


#: A value no plan row holds, where `flights` reads a number.
OUT_OF_SHAPE = {
    "planning": "UPDATE plans SET created = 'x' WHERE id = ?",
    "applying": "UPDATE plans SET approved = 'x' WHERE id = ?",
}


@pytest.mark.parametrize("state", sorted(OUT_OF_SHAPE))
def test_a_row_out_of_shape_is_one_line_not_a_traceback(held, state):
    """Review of #1034, N3: a row out of shape is a check that can't read the plans, said in one
    line, with `--report` too."""
    made = each_state(held)
    with held.db:
        held.db.execute(OUT_OF_SHAPE[state], (made[state].id,))
    for report in (False, True):
        done, said = run(held, report=report)
        assert (done.status, done.found) == (1, [])
        assert said.startswith("state.db can't be read (ValueError: ") and said.count("\n") == 1


def test_it_never_writes_state_db(held, tmp_path):
    each_state(held)
    before = (tmp_path / "state.db").read_bytes()
    run(held)
    run(held, report=True)
    assert (tmp_path / "state.db").read_bytes() == before
    names = ["state.db", "state.db.lock", "state.db.marks"]  # the store's, its marks' (#1298)
    assert sorted(p.name for p in tmp_path.iterdir()) == names


def test_only_checked_words_are_shown(held):
    """A row's workshop and verb are shown only as a workshop name and a verb can be: anything
    else is `?`, so that nothing the store holds reaches the deployer's terminal as is."""
    plan = held.begin(workshop="harvard-2026", bot=901, requester=103, command="!stop alice")
    with held.db:
        held.db.execute(
            "UPDATE plans SET workshop = ?, command = ? WHERE id = ?",
            ("bad\x1b]0;x\x07", "!st\x1bop alice", plan.id),
        )
    done, said = run(held)
    assert (done.found[0].workshop, done.found[0].verb) == ("?", "?")
    assert "P-1, being planned on ?'s bot (!?) for 0 min" in said and said.isascii()


def test_the_in_band_upgrades_notes(held):
    """`!upgrade-server`'s plan: one note per kind, each plan with its bot and verb; none when
    nothing is in flight (`planning.Planning._flying` shows them)."""
    assert inflight.notes([]) == []
    each_state(held)
    server_plan(held)
    applying, pending, planning = inflight.notes(inflight.flights(held.db, held.clock()))
    assert applying == (
        "**Applying now:** P-3 on harvard-2026's bot (`!stop`), P-4 on harvard-2026's bot "
        "(`!stop`), P-5 on the server's bot (`!new-workshop`). This plan's approval is answered "
        "`busy:` until each has ended: the bots' restart, after this plan's result, would "
        "interrupt it."
    )
    assert pending.startswith("**Pending now:** P-2 on harvard-2026's bot (`!stop`). Each stays")
    assert planning.startswith("**Being planned now:** P-1 on harvard-2026's bot (`!stop`). The")
    held.hand("harvard-2026", 4)  # P-4 ended, its result or backup under way: still named (#1338)
    held.finish(4, True)
    held.move(3, (plans.APPROVED,), plans.EXPIRED)
    applying, _, _ = inflight.notes(inflight.flights(held.db, held.clock()))
    assert applying.startswith(
        "**Applying now:** P-4 on harvard-2026's bot (`!stop`), P-5 on the server's bot "
        "(`!new-workshop`). This plan's approval"
    )


def test_main_prints_the_ids_the_restart_cuts(held, tmp_path, capsys):
    made = each_state(held)
    held.finish(made["applying"].id, True)
    held.begin_apply(made["approved"].id, made["approved"].hash)
    held.finish(made["approved"].id, True)
    approve(held, made["pending"])  # approved now: in flight, and cut
    assert inflight.main(["--state-dir", str(tmp_path), "--report"]) == 0
    out, err = capsys.readouterr()
    assert out == "P-1 P-2\n" and "P-2, approved on harvard-2026's bot" in err
    assert inflight.main(["--state-dir", str(tmp_path)]) == 1
    with pytest.raises(SystemExit) as caught:
        inflight.main(["--state-dir", str(tmp_path), "--wait", "-1"])
    assert caught.value.code == 2
