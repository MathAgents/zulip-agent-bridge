"""No turn of the bridge's runs in a load that isn't its session's (#1794, SPEC §5.5, §8.4),
whatever happens to the thread while its session is opened again.

Each case opens a thread that is still loaded after a restart of the bridge alone, with one or two
events, each before or after one of the first requests, and goes on, as the core would, until a
turn has run. What counts is the environment that the thread was loaded with as the turn starts.
The pairs come from the design review of #1794, where they broke every inference of who loaded a
thread that the bridge had drawn from Codex's reports and the thread's newest turn."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from backends.test_codex_fork import spec, turn
from backends.test_codex_lazy_open import daemon as daemon  # the fixture
from zab.backends import codex
from zab.backends.codex import MARK, identity_config, load_mark
from zab.core import types as t

pytestmark = pytest.mark.contract
WHO = replace(spec("/w/x", "topic"), session="session-1")
ENVIRONMENT = identity_config(WHO)["shell_environment_policy.set"]
#: How many requests of an open, with its turn, an event may come at: more than one has.
REQUESTS = 9
HANDLERS = (
    "_config_read",
    "_mcpServerStatus_list",
    "_thread_loaded_list",
    "_thread_read",
    "_thread_resume",
    "_thread_turns_list",
    "_thread_unsubscribe",
    "_turn_start",
)


def busy(fake, sid: str) -> bool:
    return any(x["status"] == "inProgress" for x in fake.threads[sid]["turns"])


async def unload(case) -> None:
    """Codex unloads the idle thread, a minute after its last client left."""
    fake, sid = case.fake, case.sid
    if sid in fake.loaded - fake.held - fake.attached and not busy(fake, sid):
        await fake.closed(sid)


async def visit(case) -> None:
    """A terminal opens the thread, in its own environment unless a client holds it, and leaves
    without a turn."""
    fake, sid = case.fake, case.sid
    if sid in fake.held | fake.attached or busy(fake, sid):
        return
    if sid in fake.loaded:
        fake.unload(sid)
        await fake._status(sid)
    fake.threads[sid] |= {"config": None, "developer_instructions": None}
    fake.loaded.add(sid)
    await fake._status(sid)


async def taken(case) -> None:
    """The same, but the terminal stays, until the bridge has refused the thread."""
    await visit(case)
    if case.sid in case.fake.loaded:
        case.fake.attached.add(case.sid)


async def leave(case) -> None:
    case.fake.attached.discard(case.sid)


async def archived(case) -> None:
    """A terminal archives the thread, whoever holds it, brings it back and leaves. Not while a
    `turn/start` is on its way, which nothing can call back."""
    on_its_way = case.where[-1].split("#")[0].endswith("before _turn_start")
    if case.sid in case.fake.loaded and not busy(case.fake, case.sid) and not on_its_way:
        case.fake.unload(case.sid)
        await case.fake._status(case.sid)
        await visit(case)


async def cut(case) -> None:
    """The bridge's connection ends."""
    case.cut = True


async def kill(case) -> None:
    """The bridge restarts."""
    case.cut = case.killed = True


async def cancel(case) -> None:
    """The open is given up, and the next one to use the thread starts a turn at once."""
    case.opening.cancel()
    case.given_up = True


EVENTS = (unload, visit, taken, leave, archived, cut, kill, cancel)


class Case:
    """`older`: the thread and the session's record are a release's before #1794, without a mark.
    `stays`: a terminal that has the thread keeps it at the first refusal, and the bridge restarts.
    """

    def __init__(
        self, fake, connect, monkeypatch, *, older: bool = False, stays: bool = False
    ) -> None:
        self.older, self.stays = older, stays
        self.fake, self.connect, self.monkeypatch = fake, connect, monkeypatch
        self.cut = self.killed = self.given_up = False
        self.asked = 0
        self.ran: list[bool] = []  # of each turn, whether the load was the session's own
        self.where: list[str] = []

    async def run(self, *events) -> Case:
        """`events`: each an `EVENTS` entry, the number of the request, and whether after it."""
        self.monkeypatch.undo()
        self.monkeypatch.setattr(codex.random, "uniform", lambda low, high: 0.002)
        fake = self.fake
        backend = await self.connect()
        info = await backend.create_session(WHO)
        self.sid = sid = info.native_id
        await turn(backend, sid, "hi")
        if self.older:
            del (
                fake.threads[sid]["config"][f"mcp_servers.{load_mark(WHO)}"],
                info.settings.extra[MARK],
            )
        self.who = replace(WHO, settings=info.settings)
        self.stored(info.settings)
        backend = await self.connect()
        for name in HANDLERS:
            self.watch(name, events)
        # each event may cost a try, and a refusal after it
        for _ in range(2 + 2 * len(events) + self.stays):
            if self.ran:
                break
            self.opening = asyncio.create_task(self.use(backend))
            try:
                await self.opening
            except asyncio.CancelledError:
                pass
            except (t.SessionRefused, t.BackendUnavailable) as exc:
                if type(exc) is t.SessionRefused and self.stays:
                    self.stays, self.killed = False, True
                elif type(exc) is t.SessionRefused:
                    fake.attached.clear()  # the person quits the terminal, and waits a minute
                    await unload(self)
            while not backend.queue.empty():
                event = backend.queue.get_nowait()
                if isinstance(event, t.SessionChanged) and event.session_id == sid:
                    self.stored(event.settings)
            if self.killed:
                self.killed, self.given_up = False, False
                backend = await self.connect()
        fake.attached.clear()
        return self

    async def use(self, backend) -> None:
        async with asyncio.timeout(5):
            while not (backend.ready.is_set() and backend.rpc and backend.rpc.up):  # noqa: ASYNC110
                await asyncio.sleep(0.001)
        if not self.given_up or self.sid not in backend.specs:
            self.given_up = False
            self.stored((await backend.open_session(self.sid, self.who)).settings)
        self.given_up = False
        await turn(backend, self.sid, "again")

    def stored(self, settings: t.SessionSettings) -> None:
        """What the core keeps, with what #1795's way of it reads there too."""
        extra = settings.extra | {"client_ids": ["client-hi", "client-again"]}
        self.who = replace(self.who, settings=replace(settings, extra=extra))

    def watch(self, name: str, events) -> None:
        fake, real = self.fake, getattr(self.fake, name)

        async def handle(params):
            self.asked += 1
            now = self.asked
            await self.happen(events, now, False, name)
            if name == "_turn_start" and self.sid in fake.loaded:
                given = (fake.threads[self.sid]["config"] or {}).get("shell_environment_policy.set")
                self.ran.append(given == ENVIRONMENT)
            answer = await real(params)
            await self.happen(events, now, True, name)
            if self.cut:
                self.cut = False
                await fake.socket.close()
            return answer

        self.monkeypatch.setattr(fake, name, handle)

    async def happen(self, events, now: int, after: bool, name: str) -> None:
        for event, at, then in events:
            if (at, then) == (now, after):
                self.where.append(f"{event.__name__} {'after' if after else 'before'} {name}#{now}")
                await event(self)


PLACES = [(at, after) for at in range(1, REQUESTS + 1) for after in (False, True)]


async def foreign(daemon, monkeypatch, cases, **given) -> list[str]:
    """The cases with a turn in a load that isn't the session's."""
    fake, connect = daemon
    found = []
    for events in cases:
        case = await Case(fake, connect, monkeypatch, **given).run(*events)
        if not (case.ran and all(case.ran)):
            found.append(("" if case.ran else "never ran: ") + "; ".join(case.where))
    return found


async def test_no_turn_runs_in_a_load_of_another(daemon, monkeypatch):
    """The cut of the sweep below for every pull request, 76 of its cases: a thread that is a
    terminal's by the time it is read, alone or since Codex unloaded it as its first resume came,
    which then loads it with no session's environment, and that resume followed by the bridge's
    end or by a use without another open."""
    first = (unload, 3, False)
    case = await Case(*daemon, monkeypatch).run(first)
    assert case.where == ["unload before _thread_resume#3"] and case.ran == [True]
    cases = [((event, *place),) for event in (taken, archived) for place in PLACES]
    later = [place for place in PLACES if place > first[1:]]
    cases += [(first, (event, *place)) for event in (taken, kill, cancel) for place in later]
    assert await foreign(daemon, monkeypatch, cases) == []


async def test_no_turn_runs_in_a_load_of_another_at_the_upgrade(daemon, monkeypatch):
    """The thread's load has no mark, nor has a terminal's that is there by then, and the session's
    record vouches for neither (SPEC §5.5), after another restart either (Codex rounds 2 and 3 of
    #1798)."""
    cases = [((event, *place),) for event in (taken, archived) for place in PLACES]
    cases += [((unload, *at), (taken, *at)) for at in PLACES]  # Codex tells of the unload first
    assert await foreign(daemon, monkeypatch, cases, older=True, stays=True) == []


@pytest.mark.slow
@pytest.mark.parametrize("first", EVENTS)
async def test_no_turn_runs_in_a_load_of_another_after_two_events(daemon, monkeypatch, first):
    """Every pair, each event at every place: 10,944 cases, 53 s of CPU on the development machine.
    Fewer places or events would leave out the pairs that nobody thought of, which are its point;
    `test_no_turn_runs_in_a_load_of_another` has the property on a pull request."""
    cases = [
        ((first, *place), (second, *later))
        for second in EVENTS
        for n, place in enumerate(PLACES)
        for later in PLACES[n:]
    ]
    assert await foreign(daemon, monkeypatch, cases) == []
