"""No completed turn loses its answer to a restart of the bridge, whenever it ends and whatever
fails then (#1799, SPEC §7.8.1).

In each case the bridge stops while a turn of its own runs, and that turn ends before or after one
of the first requests of the next run, whose open one failure interrupts. The answer comes while
the bridge is away, or with the end. Then the person sends a message, and `!status` while the topic
says so. What counts is what the topic shows: the answer once, no "(no final message)", and the
next answer. A stopped turn's end carries no answer, and "(no final message)" once stands for it
where the bridge had read the thread before the end. The design review of #1794 found the first
of these with the bridge as it was then."""

from __future__ import annotations

import asyncio
import shutil

import pytest
from test_answer_kept import ANSWER, NONE, ends, says, told
from test_fork import OWNER
from test_fork import restarts as restarts
from test_lazy_reopen import thread
from test_loaded_thread import before_the_upgrade

from zab.backends import codex
from zab.testing.fake_codex import RpcFailure

pytestmark = pytest.mark.integration
#: The requests about a thread that an open sends: a turn's end is placed at each of them in turn.
HANDLERS = (
    "_config_read",
    "_mcpServerStatus_list",
    "_thread_loaded_list",
    "_thread_read",
    "_thread_resume",
    "_thread_turns_list",
    "_thread_unsubscribe",
)


class Case:
    """`early`: the answer comes while the bridge is away, else with the turn's end, which `status`
    names and which comes before or `after` the request `at` of the bridge's next run, or once its
    open is over, if it has no such request. `fails`: the request that Codex answers with an error
    (`cut`: whose answer the end of the connection follows; 0: none). `terminal`: one has the
    thread too, until the person writes. `older`: the topic is a release's before #1794, whose
    load each open refuses while the turn runs in it."""

    def __init__(
        self, rig, monkeypatch, *, status, early, at, after=False, fails=0, cut=False,
        terminal=False, older=False,
    ) -> None:  # fmt: skip
        self.rig, self.fake = rig, rig.server
        self.status, self.early, self.at, self.after = status, early, at, after
        self.fails, self.cut, self.terminal, self.older = fails, cut, terminal, older
        self.asked, self.where = 0, []
        self.listed = False  # the bridge read that the turn had ended before it settled the turn
        monkeypatch.setattr(codex.random, "uniform", lambda low, high: 0.001)  # to reconnect
        self.monkeypatch = monkeypatch

    async def run(self) -> Case:
        rig, fake = self.rig, self.fake
        if self.older:
            self.sid = await before_the_upgrade(rig)
        else:
            await rig.start()
            await self.message("remember orchid", 1)
            self.sid = thread(rig, "topic")
        fake.hold = True
        rig.fake.post_as(OWNER, "@**Test Bot** a long proof", "topic")
        await self.until(lambda: self.state() == "running")
        fake.hold = False
        await rig.stop()
        if self.early:
            says(rig, self.sid, ANSWER)
        if self.terminal:
            fake.attached.add(self.sid)
        for name in HANDLERS:
            self.watch(name)
        await rig.start()
        await self.until(self.over)
        await self.end("later")
        fake.attached.clear()  # the person quits the terminal
        self.shown = await self.message("and then?", 3)
        return self

    async def message(self, text: str, turns: int) -> bool:
        """Whether that many turns have ended once the topic was used as it says."""
        self.rig.fake.post_as(OWNER, f"@**Test Bot** {text}", "topic")

        def done() -> bool:
            return len(self.settled()) >= turns and self.state() == "idle"

        for _ in range(4):
            await self.until(lambda: done() or (self.state() == "error" and self.over()))
            if done():
                return True
            told = len(self.lines())
            self.rig.fake.post_as(OWNER, "!status", "topic")
            await self.until(lambda told=told: len(self.lines()) > told)
        return False

    def settled(self) -> list[dict]:
        return self.rig.ended("topic")

    def lines(self) -> list[str]:
        return [p for p in self.rig.posts("topic") if p.startswith(("⚠️ Error", "💤", "⏳ Running"))]

    def state(self) -> str:
        rows = self.rig.store().rows("sessions", topic="topic")
        return rows[0]["state"] if rows else ""

    def over(self) -> bool:
        """The open has come to its end, or waits for a `!status`."""
        runtime = self.rig.runtime
        actor = runtime.bridges[0].actors.get(self.sid)
        rounds = list(runtime.recoveries.values())
        return bool(
            rounds
            and all(task.done() for task in rounds)
            and actor
            and actor.inbox.empty()
            and (actor.ready or self.state() == "error")
        )

    async def until(self, check) -> None:
        async with asyncio.timeout(10):
            while not check():  # noqa: ASYNC110 - the runtime's tasks, on the fakes
                await asyncio.sleep(0.001)

    def watch(self, name: str) -> None:
        real = getattr(self.fake, name)

        async def handle(params):
            self.asked += 1
            now = self.asked
            if (now, False) == (self.at, self.after):
                await self.end(f"before {name}#{now}")
            if now == self.fails:
                self.where.append(f"{'cut' if self.cut else 'error'} at {name}#{now}")
                if not self.cut:
                    raise RpcFailure(-32603, "an error")
            answer = await real(params)
            if name == "_thread_turns_list" and now != self.fails and len(self.settled()) == 1:
                self.listed = answer[0]["data"][0]["status"] != "inProgress"
            if (now, True) == (self.at, self.after):
                await self.end(f"after {name}#{now}")
            if now == self.fails:
                await self.fake.socket.close()
            return answer

        self.monkeypatch.setattr(self.fake, name, handle)

    async def end(self, when: str) -> None:
        if self.fake.threads[self.sid]["turns"][-1]["status"] != "inProgress":
            return
        self.where.append(f"ends {when}")
        notes = ends(self.rig, self.sid, self.status, None if self.early else ANSWER)
        if self.sid in self.fake.held:  # Codex tells the thread's clients alone
            await told(self.rig, notes)

    def good(self) -> bool:
        ended = [post for post in self.rig.posts("topic") if post in (ANSWER, NONE)]
        either = [ANSWER] if self.status == "completed" or self.listed else [NONE]
        return self.shown and ended == either


async def lost(restarts, monkeypatch, tmp_path, cases) -> list[str]:
    """The cases that end otherwise. `cases` is given each one's `where`, to know where to stop."""
    found, where = [], None
    while True:
        try:
            given = cases.send(where)
        except StopIteration:
            return found
        rig = await restarts("codex")
        with monkeypatch.context() as patch:
            case = Case(rig, patch, **given)
            try:
                good = (await case.run()).good()
            except TimeoutError:
                good = False
            if not good:
                found.append(f"{given}: {'; '.join(case.where)}: {rig.posts('topic')[4:]}")
        await rig.stop()
        await rig.serving.__aexit__(None, None, None)  # its listener, or hundreds stay open
        for path in tmp_path.iterdir():
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        where = case.where


def places(afters=(False, True), **given):
    """A case for each place of the turn's end, up to the first that its run doesn't have. Returns
    whether the failure asked for came in one of them."""
    failed = False
    for at in range(1, 100):
        for after in afters:
            where = yield dict(given, at=at, after=after)
            failed = failed or any(" at _" in event for event in where)
            if "ends later" in where:
                return failed


def failures(cuts=(False, True), **given):
    """`places` with none and with each request in turn failing, up to the first no run has."""
    yield from places(**given)
    for cut in cuts:
        for fails in range(1, 100):
            if not (yield from places(**given, fails=fails, cut=cut)):
                break


@pytest.mark.parametrize("status", ["completed", "interrupted"])
async def test_no_answer_is_lost_to_a_restart(restarts, monkeypatch, tmp_path, status):
    """The cut of the sweep below for every pull request: 11 cases each, the answer while the bridge
    is away and nothing failing. Each case is a restart of its own, about a quarter of a second."""
    cases = places(status=status, early=True)
    assert await lost(restarts, monkeypatch, tmp_path, cases) == []


@pytest.mark.slow
@pytest.mark.parametrize(
    "status, early", [("completed", True), ("completed", False), ("interrupted", True)]
)
async def test_no_answer_is_lost_to_a_restart_that_fails(
    restarts, monkeypatch, tmp_path, status, early
):
    """Every place of the end with every request failing: 444 cases, 35 s of CPU on the development
    machine. Fewer would leave out the pairs that nobody thought of, which are its point; the cut
    above has the property on a pull request."""
    cases = failures(status=status, early=early)
    assert await lost(restarts, monkeypatch, tmp_path, cases) == []


@pytest.mark.slow
@pytest.mark.parametrize("cut", [False, True])
@pytest.mark.parametrize("after", [False, True])
async def test_no_answer_is_lost_to_the_upgrade(restarts, monkeypatch, tmp_path, after, cut):
    """The same over the upgrade of a release before #1794 (SPEC §5.5), whose turn each open leaves
    until it has ended, a terminal in the thread or not: 707 cases, 57 s of CPU. On a pull request,
    `test_loaded_thread` has the ends at the requests that differ."""
    given = dict(status="completed", early=True, older=True, afters=(after,))
    cases = failures(cuts=(cut,), **given)
    assert await lost(restarts, monkeypatch, tmp_path, cases) == []
    cases = places(**given, terminal=True)
    assert await lost(restarts, monkeypatch, tmp_path, cases) == []
