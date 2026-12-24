"""A turn that starts while the bridge is starting is never judged by an older snapshot.

Drew's VM, 2026-10-14 (zab 0.2.2): the backend queued `BackendStatus(up=True)` before the
bridges started, catch-up replayed a mention in a new topic, and the new session's actor
began its turn. The pump then took the backend's snapshot (no turn yet) while `begin()` was
still waiting on git and Zulip, and recovery applied it after the turn had started: the live
turn was completed "interrupted by bridge restart" (Claude) or "… no longer active"
(Codex), and its answer was dropped (SPEC §7.8.1).
"""

import asyncio

import pytest

from zab.backends.claude_stream import BACKGROUND_NOTE
from zab.backends.codex_events import subagent_note
from zab.commands import run
from zab.commands.run import Runtime
from zab.config import BackendConfig, BotConfig, BridgeConfig, Config, RenderConfig
from zab.core import types as t
from zab.core.session import NEEDS_RECOVERY, WAITING, SessionActor
from zab.testing.fake_zulip import FakeZulip
from zab.workspace.local import LocalWorkspace
from zab.zulip.client import ZulipClient

pytestmark = pytest.mark.integration

NOTICE = "interrupted by bridge restart"
WARNING = "no longer active"


class Backend:
    """A backend that answers `open_session` from its own state, as the real ones do: an
    active turn once `start_turn` returned, the last completed turn after it finished."""

    def __init__(self, kind: str, run: str, *, hold_up: bool = False) -> None:
        self.kind, self.run, self.hold_up = kind, run, hold_up
        self.config = BackendConfig(kind=kind)
        self.capabilities = t.Capabilities(steer=False, live_attach=False, rename=False)
        self.queue: asyncio.Queue = asyncio.Queue()
        self.sessions = 0
        self.turns = 0
        self.active: dict[str, str] = {}
        self.last: dict[str, t.TurnSummary] = {}
        self.opened: list[tuple[str, str | None]] = []  # (session, active turn) per snapshot
        self.starting = asyncio.Event()  # a begin() is underway
        self.up_handled = asyncio.Event()  # the pump has handled BackendStatus(up=True)

    async def start(self) -> None:
        self.queue.put_nowait(t.BackendStatus(session_id="", up=True))  # before any bridge

    async def close(self) -> None:
        pass

    def events(self):
        return self._events()

    async def _events(self):
        while True:
            event = await self.queue.get()
            up = isinstance(event, t.BackendStatus) and event.up
            if up and self.hold_up:
                await self.starting.wait()
            yield event
            if up:
                self.up_handled.set()  # the pump asks for the next event only now

    def workspace(self, root: str, cwd: str) -> LocalWorkspace:
        return LocalWorkspace(root, cwd)

    async def create_session(self, spec: t.SessionSpec) -> t.SessionInfo:
        self.sessions += 1
        native = f"{self.run}-session{self.sessions}"
        return t.SessionInfo(
            native_id=native, cwd=spec.cwd, settings=spec.settings, resume_hint=f"resume {native}"
        )

    async def update_settings(self, native_id: str, settings: t.SessionSettings):
        return settings

    async def rename(self, native_id: str, name: str) -> None:
        pass

    async def open_session(self, native_id: str, spec: t.SessionSpec) -> t.SessionInfo:
        self.opened.append((native_id, self.active.get(native_id)))
        return t.SessionInfo(
            native_id=native_id,
            cwd=spec.cwd,
            settings=spec.settings,
            resume_hint=f"resume {native_id}",
            active_turn_id=self.active.get(native_id),
            last_turn=self.last.get(native_id),
        )

    async def start_turn(self, native_id: str, turn_input: t.UserInput) -> str:
        self.turns += 1
        tid = f"{self.run}-turn{self.turns}"
        self.active[native_id] = tid
        self.queue.put_nowait(t.TurnStarted(session_id=native_id, turn_id=tid))
        return tid

    def finish(self, native_id: str, text: str) -> None:
        tid = self.active.pop(native_id)
        self.last[native_id] = t.TurnSummary(
            turn_id=tid, status=t.TurnStatus.COMPLETED, final_text=text
        )
        self.queue.put_nowait(
            t.TurnCompleted(
                session_id=native_id, turn_id=tid, status=t.TurnStatus.COMPLETED, final_text=text
            )
        )


async def until(predicate) -> None:
    async with asyncio.timeout(10):
        while not predicate():  # noqa: ASYNC110 - the state of several tasks
            await asyncio.sleep(0.01)


def texts(fake: FakeZulip, topic: str) -> list[str]:
    """Everything the bridge ever posted or edited in `topic`, edits included."""
    ids = {mid for mid, m in fake.messages.items() if m["subject"] == topic}
    found = []
    for method, path, params in fake.requests:
        if "content" not in params:
            continue
        if (method == "POST" and path == "messages" and params.get("topic") == topic) or (
            method == "PATCH" and path.startswith("messages/") and int(path.split("/")[1]) in ids
        ):
            found.append(params["content"])
    return found


async def start(config: Config, backend: Backend, monkeypatch) -> Runtime:
    monkeypatch.setattr(run, "make_backend", lambda name, config: backend)
    runtime = Runtime(config)
    await runtime.start()
    for bridge in runtime.bridges:  # tests drive Zulip events themselves
        bridge.listener.cancel()
        with pytest.raises(asyncio.CancelledError):
            await bridge.listener
    return runtime


async def setup(tmp_path, monkeypatch, kind: str) -> tuple[Config, FakeZulip]:
    ws = LocalWorkspace(str(tmp_path))
    await ws.run(["git", "init", "-q"])
    fake = FakeZulip()
    monkeypatch.setattr(
        ZulipClient,
        "from_zuliprc",
        lambda _: ZulipClient("https://zulip.example", "bot", "decoy", transport=fake.transport),
    )
    config = Config(
        tmp_path / "config.toml",
        BridgeConfig(state_dir=str(tmp_path / "state"), default_project=str(tmp_path)),
        [BotConfig("bot", "decoy", kind, [20])],
        {kind: BackendConfig(kind=kind)},
        [],
        RenderConfig(),
    )
    return config, fake


async def mention(bridge, fake: FakeZulip, topic: str, text: str) -> None:
    mid = await bridge.client.send(1, topic, f"@**Test Bot** {text}")
    message = fake.messages[mid] | {"sender_id": 20}
    await bridge.handle({"type": "message", "message": message, "flags": ["mentioned"]})


@pytest.mark.parametrize("kind", ["claude", "codex"])
async def test_turn_started_during_startup_survives_recovery(tmp_path, monkeypatch, kind):
    config, fake = await setup(tmp_path, monkeypatch, kind)

    # First run: a turn is running when the bridge goes down.
    first = Backend(kind, "r1")
    runtime = await start(config, first, monkeypatch)
    try:
        bridge = runtime.bridges[0]
        await asyncio.wait_for(first.up_handled.wait(), 5)
        await mention(bridge, fake, "old topic", "long job")
        actor = bridge.actors["r1-session1"]
        for _ in range(2):  # the delivery, then the "begin" its slot waiter queued
            await actor.inbox.join()
            await asyncio.sleep(0)
        stale = dict(actor.turn)
        assert stale["status_message_id"]
    finally:
        await runtime.close()

    # While it is down, a mention opens a new topic: the catch-up backlog of the next start.
    fake.post_as(20, "@**Test Bot** what is 1+1", topic="new topic")

    # Second run. The pump takes the queued up event only once begin() is underway, and
    # begin() reaches the backend only once the pump handled it: the order on Drew's VM.
    second = Backend(kind, "r2", hold_up=True)
    prepare_input = SessionActor.prepare_input

    async def underway(actor, *args, **kwargs):
        second.starting.set()
        await second.up_handled.wait()
        return await prepare_input(actor, *args, **kwargs)

    monkeypatch.setattr(SessionActor, "prepare_input", underway)
    runtime = await start(config, second, monkeypatch)
    try:
        bridge = runtime.bridges[0]
        await asyncio.wait_for(second.up_handled.wait(), 5)
        await asyncio.wait_for(runtime.recoveries[id(bridge)], 10)
        new = bridge.actors["r2-session1"]
        old = bridge.actors["r1-session1"]

        # The new topic's turn is live, and recovery adopted it instead of ending it.
        assert not [text for text in texts(fake, "new topic") if NOTICE in text or WARNING in text]
        assert new.turn and new.turn["native_turn_id"] == "r2-turn1"
        assert new.row["state"] == "running" and new.slot_owned
        assert ("r2-session1", "r2-turn1") in second.opened  # the snapshot followed the start
        second.finish("r2-session1", "1+1 = 2")
        await until(lambda: new.turn is None)
        new_texts = texts(fake, "new topic")
        assert any("1+1 = 2" in text for text in new_texts)
        assert not [text for text in new_texts if NOTICE in text or WARNING in text]

        # The turn that really died with the first run still gets the restart treatment.
        assert old.turn is None
        row = runtime.store.rows("turns", id=stale["id"])[0]
        assert row["state"] == "interrupted"
        old_texts = texts(fake, "old topic")
        if kind == "claude":
            assert fake.messages[stale["status_message_id"]]["content"] == (
                "⏹ interrupted by bridge restart; send a message to continue"
            )
        else:
            ended = "⚠️ **Bridge** (not Codex): The stored turn is no longer active."
            assert any(ended in text for text in old_texts)
    finally:
        await runtime.close()


class Refusing(Backend):
    """The Codex daemon kept the thread loaded across the restart, and the bot's commit
    identity changed: it refuses that one session (§5.5)."""

    async def open_session(self, native_id: str, spec: t.SessionSpec) -> t.SessionInfo:
        raise t.SessionRefused("Codex thread is already loaded with an unverified git identity")


async def test_a_message_caught_up_for_a_refused_session_says_how_to_recover(tmp_path, monkeypatch):
    """Review of #504: catch-up holds a restored session's message under "⏳ Waiting…" before
    the startup round, which then refuses the session. The notice must not wait forever: it
    says that `!status` retries, and the message stays held for that retry (§7.3, #306)."""
    config, fake = await setup(tmp_path, monkeypatch, "codex")
    first = Backend("codex", "r1")
    runtime = await start(config, first, monkeypatch)
    try:
        bridge = runtime.bridges[0]
        await asyncio.wait_for(first.up_handled.wait(), 5)
        await mention(bridge, fake, "topic", "first job")
        actor = bridge.actors["r1-session1"]
        await until(lambda: actor.turn is not None)
        first.finish("r1-session1", "done")
        await until(lambda: actor.turn is None)
    finally:
        await runtime.close()

    fake.post_as(20, "@**Test Bot** follow-up", topic="topic")  # while zab is down
    second = Refusing("codex", "r2")
    runtime = await start(config, second, monkeypatch)
    try:
        bridge = runtime.bridges[0]
        await asyncio.wait_for(second.up_handled.wait(), 5)
        await asyncio.wait_for(runtime.recoveries[id(bridge)], 10)
        actor = bridge.actors["r1-session1"]
        assert actor.row["state"] == "error" and not actor.ready
        assert [m["content"] for m in runtime.store.held(actor.row["id"])] == ["follow-up"]
        assert texts(fake, "topic")[-2:] == [WAITING, actor.note(NEEDS_RECOVERY)]
        assert fake.messages[actor.waiting_message_id]["content"] == actor.note(NEEDS_RECOVERY)
    finally:
        await runtime.close()


class Quick(Backend):
    """A turn that ends before the actor takes the backend's snapshot (#1079): a model that
    needs usage credits fails it in about a second. Its events wait in the backend's queue
    behind the queued `BackendStatus(up)`, so the pump puts them in the actor's inbox behind
    the `Reopen`, and the snapshot reports the turn as the last completed one."""

    async def start_turn(self, native_id: str, turn_input: t.UserInput) -> str:
        self.turns += 1
        tid = f"{self.run}-turn{self.turns}"
        error = t.ErrorInfo(kind=t.ErrorKind.USAGE_LIMIT, message="model needs usage credits")
        command = t.ItemInfo(
            item_id="c1", kind=t.ItemKind.COMMAND, status=t.ItemStatus.COMPLETED, title="ls"
        )
        for event in (
            t.TurnStarted(session_id=native_id, turn_id=tid, effort="high"),
            t.TurnStarted(session_id=native_id, turn_id=tid, model="claude-x-1", effort="high"),
            t.ItemStarted(session_id=native_id, turn_id=tid, item=command),
            t.ItemCompleted(session_id=native_id, turn_id=tid, item=command),
            t.TurnCompleted(
                session_id=native_id, turn_id=tid, status=t.TurnStatus.FAILED, error=error
            ),
        ):
            self.queue.put_nowait(event)
        self.last[native_id] = t.TurnSummary(turn_id=tid, status=t.TurnStatus.FAILED, error=error)
        self.starting.set()  # the pump takes the up event only now
        return tid


async def test_a_turn_that_ended_during_startup_shows_its_settings_and_actions(
    tmp_path, monkeypatch
):
    """#1079: a session created by catch-up whose first turn failed at once read "❌ Failed ·
    0 actions · model default · effort default". The startup round's snapshot reported that
    turn as the last completed one while its own events still waited behind the `Reopen`, and
    recovery completed it from the summary, which has no settings and no actions; the queued
    events were then dropped as late events of a settled turn (§7.8.1). The turn's own
    completion, queued for the actor, settles it instead."""
    config, fake = await setup(tmp_path, monkeypatch, "claude")
    first = Backend("claude", "r1")
    runtime = await start(config, first, monkeypatch)
    try:
        await asyncio.wait_for(first.up_handled.wait(), 5)
        bridge = runtime.bridges[0]
        await mention(bridge, fake, "old topic", "hello")
        actor = bridge.actors["r1-session1"]
        await until(lambda: actor.turn is not None)
        first.finish("r1-session1", "hi")
        await until(lambda: actor.turn is None)
    finally:
        await runtime.close()

    fake.post_as(20, "@**Test Bot** what is 1+1", topic="new topic")  # while zab is down
    second = Quick("claude", "r2", hold_up=True)
    runtime = await start(config, second, monkeypatch)
    try:
        bridge = runtime.bridges[0]
        await asyncio.wait_for(second.up_handled.wait(), 5)
        await asyncio.wait_for(runtime.recoveries[id(bridge)], 10)
        new = bridge.actors["r2-session1"]
        assert ("r2-session1", None) in second.opened  # the snapshot followed the turn's end
        assert new.turn is None and new.row["state"] == "idle"
        mid = runtime.store.rows("turns", session_id=new.row["id"])[0]["status_message_id"]
        summary = fake.messages[mid]["content"].splitlines()[0]
        assert summary.startswith("❌ **Failed** · ")
        assert summary.endswith(" · 1 actions · ` claude-x-1 ` · effort ` high `"), summary
        assert any("model needs usage credits" in text for text in texts(fake, "new topic"))
        assert not new.slot_owned and not new.slot_reservation
    finally:
        await runtime.close()


class Reconnected(Backend):
    """Codex on #1208: a turn whose final message came while the bridge was disconnected and its
    `turn/completed` after the reconnect: the completion carries the last text the mapper saw,
    an interim message, while the snapshot's `thread/turns/list` holds the real answer."""

    event_text = "INTERIM: still working"  # what the completion carries
    summary_text = "FINAL: 1+1 = 2"  # what the snapshot reads

    async def start_turn(self, native_id: str, turn_input: t.UserInput) -> str:
        self.turns += 1
        tid = f"{self.run}-turn{self.turns}"
        self.queue.put_nowait(t.TurnStarted(session_id=native_id, turn_id=tid, model="gpt-x"))
        self.queue.put_nowait(
            t.TurnCompleted(
                session_id=native_id,
                turn_id=tid,
                status=t.TurnStatus.COMPLETED,
                final_text=self.event_text,
            )
        )
        self.last[native_id] = t.TurnSummary(
            turn_id=tid, status=t.TurnStatus.COMPLETED, final_text=self.summary_text
        )
        self.starting.set()
        return tid


FINAL = "FINAL: 1+1 = 2"
NOTE = subagent_note(2)  # what Codex's mapper appends to a turn's final text
STILL = "still running when this turn ended"
QUOTED = "⚠️ **Bridge** (not Codex): Connection lost."  # an agent's quote of the marker


@pytest.mark.parametrize(
    ("kind", "event_text", "summary_text", "shown", "hidden"),
    [
        ("codex", "INTERIM: still working", FINAL, None, "INTERIM"),
        # #1227: an interim text that holds the snapshot's answer is no answer either
        ("codex", f"I'll check whether {FINAL} is right", FINAL, None, "check whether"),
        # the review of #1208, and #1227: only Codex's own note stays, as a suffix
        ("codex", f"{FINAL}\n\n{NOTE}", FINAL, NOTE, None),
        ("codex", f"INTERIM: still working\n\n{NOTE}", FINAL, NOTE, "INTERIM"),
        # the review of #1229: both texts end with the note, as Claude's summary, the
        # completion's own, does, and Codex's when its listing lags: once
        ("codex", f"{FINAL}\n\n{NOTE}", f"{FINAL}\n\n{NOTE}", NOTE, None),
        ("claude", f"{FINAL}\n\n{BACKGROUND_NOTE}", f"{FINAL}\n\n{BACKGROUND_NOTE}",
         BACKGROUND_NOTE, None),
        # Codex on #1229: a stale paragraph that only starts as a bridge note is no note
        ("codex", f"INTERIM: still working\n\n{QUOTED}", FINAL, None, "Connection lost"),
    ],
)  # fmt: skip
async def test_a_turn_left_to_its_completion_keeps_the_snapshots_final_text(
    tmp_path, monkeypatch, kind, event_text, summary_text, shown, hidden
):
    """Codex on #1208: the turn is settled by its own queued completion (#1079), with the
    snapshot's final text, not the stale one the completion carries; only the notes a backend
    appends to a turn's text stay after it, each once (#1227)."""
    config, fake = await setup(tmp_path, monkeypatch, kind)
    first = Backend(kind, "r1")
    runtime = await start(config, first, monkeypatch)
    try:
        await asyncio.wait_for(first.up_handled.wait(), 5)
        bridge = runtime.bridges[0]
        await mention(bridge, fake, "old topic", "hello")
        actor = bridge.actors["r1-session1"]
        await until(lambda: actor.turn is not None)
        first.finish("r1-session1", "hi")
        await until(lambda: actor.turn is None)
    finally:
        await runtime.close()

    fake.post_as(20, "@**Test Bot** what is 1+1", topic="new topic")
    second = Reconnected(kind, "r2", hold_up=True)
    second.event_text, second.summary_text = event_text, summary_text
    runtime = await start(config, second, monkeypatch)
    try:
        bridge = runtime.bridges[0]
        await asyncio.wait_for(second.up_handled.wait(), 5)
        await asyncio.wait_for(runtime.recoveries[id(bridge)], 10)
        new = bridge.actors["r2-session1"]
        assert new.turn is None and not new.summary_texts
        posted = texts(fake, "new topic")
        assert any(FINAL in text for text in posted)
        assert shown is None or sum(text.count(shown) for text in posted) == 1  # once
        assert hidden is None or not any(hidden in text for text in posted)
        mid = runtime.store.rows("turns", session_id=new.row["id"])[0]["status_message_id"]
        assert "` gpt-x `" in fake.messages[mid]["content"]  # its own events settled it
    finally:
        await runtime.close()
