"""`!model ""` and `!effort ""` until a turn has run on them, and what `!model` answers
(#1588, SPEC §7.9). The rows are those of the case table on the issue: both agents resume a
conversation on the model it last ran on, so a reset is marked in the stored settings
(`zab.core.settings.RESET`) until a turn has run with it, across restarts.

Each real backend on its fake: Codex's lists `gpt-fake`, its default, and `gpt-other`, each at
`medium` by default; Claude's resumes on the model of its transcript, as the CLI does."""

from __future__ import annotations

import asyncio
import json

import pytest
from test_default_models import FABLE, flag, settings, turns
from test_fork import OWNER
from test_fork import restarts as restarts  # the fixture

from zab.backends import codex_settings
from zab.core import types as t
from zab.core.settings import RESET, reset_fields, with_resets
from zab.core.store import Store

pytestmark = pytest.mark.integration
OPUS = "claude-opus-5-5"  # the fake Claude's own default
OWN = {"codex": ("gpt-fake", "medium"), "claude": (OPUS, None)}
CHOSEN = {"codex": ("gpt-other", "low"), "claude": (FABLE, "low")}


class Topic:
    """One topic of a `restarts` rig, begun on the configured model and effort, which aren't the
    agent's own."""

    def __init__(self, rig, kind):
        self.rig, self.kind, self.n = rig, kind, 0
        model, effort = CHOSEN[kind]
        rig.config.backends[kind].defaults = {"model": model, "effort": effort}

    async def turn(self) -> tuple[str | None, str | None]:
        """Run a turn; the model and the effort its status names, checked with what it ran on."""
        self.n += 1
        self.rig.fake.post_as(OWNER, f"@**Test Bot** turn {self.n}", "topic")
        await self.rig.turns(self.n)
        last = max(self.rig.ended("topic"), key=lambda row: row["started_at"])
        said = self.rig.store().get(f"turn_settings:{last['id']}")
        if self.kind == "codex":
            (thread,) = self.rig.server.threads.values()
            assert (said["model"], said["effort"]) == (thread["model"], thread["effort"])
        else:
            assert said["effort"] == flag(turns(self.rig.tmp)[-1], "--effort")
        return said["model"], said["effort"]

    async def restart(self) -> None:
        await self.rig.stop()
        if self.kind == "codex" and self.n % 2:  # the app-server too, as at a VM's reboot
            self.rig.server.restart()
        await self.rig.start()

    async def ask(self, command: str) -> str:
        """The value the reply names, without its note."""
        before = len(self.rig.posts("topic"))
        self.rig.fake.post_as(OWNER, command, "topic")
        prefix = f"{command[1:].split()[0]}: ` "

        def replies():
            return [p for p in self.rig.posts("topic")[before:] if p.startswith(prefix)]

        async with asyncio.timeout(30):
            while not replies():  # noqa: ASYNC110
                await asyncio.sleep(0.02)
        return replies()[-1].removeprefix(prefix).split(" `")[0].removesuffix(" (default)")

    def marked(self) -> dict[str, str | None]:
        (row,) = self.rig.store().rows("sessions", topic="topic")
        return settings(row)["extra"].get(RESET, {})


ROWS = {  # the table's row: the steps after the first turn, which ran on the chosen model
    "codex 1 and 2, claude 5 and 10: a restart before the next turn": ["reset", "restart"],
    "codex 3, claude 7 and 11: a turn, then a restart": ["reset", "turn", "restart"],
    "codex 4, claude 9: another model set, not run, then reset": ["other", "reset", "restart"],
    "claude 8: no restart": ["reset"],
    "two restarts, the app-server's among them": ["reset", "restart", "restart"],
}


@pytest.mark.parametrize("kind", ["codex", "claude"])
@pytest.mark.parametrize("steps", ROWS.values(), ids=ROWS)
async def test_a_reset_takes_effect_at_the_next_turn_and_stays(restarts, kind, steps):
    """In every row the next turn runs on the agent's own default, and `!model` and `!effort`
    name that before it, or `default` where a new Claude process doesn't know it, and after it.
    About a second locally on Claude, whose every turn and model check is a run of the fake CLI."""
    rig = await restarts(kind)
    await rig.start()
    topic = Topic(rig, kind)
    assert await topic.turn() == CHOSEN[kind]
    # Codex's with what each was resolved to; Claude's effort needs none
    marks = {"model": "gpt-fake", "effort": "medium"} if kind == "codex" else {"model": None}
    for step in steps:
        if step == "turn":
            assert await topic.turn() == OWN[kind]
            assert topic.marked() == {}
        elif step == "restart":
            await topic.restart()
        elif step == "other":
            await topic.ask(f"!model {'gpt-fake' if kind == 'codex' else 'sonnet'}")
        else:
            assert await topic.ask('!model ""') == OWN[kind][0]
            assert await topic.ask('!effort ""') == (OWN[kind][1] or "default")
            assert topic.marked() == marks
    said = await topic.ask("!model"), await topic.ask("!effort")
    if kind == "codex":
        assert said == OWN[kind]
    else:
        assert said[0] in (OPUS, "default") and said[1] == "default"
    for _ in range(2):  # and the turn after that one, which has no mark left to go by
        assert await topic.turn() == OWN[kind]
        assert topic.marked() == {}
        assert await topic.ask("!model") == OWN[kind][0]
        assert await topic.ask("!effort") == (OWN[kind][1] or "default")


@pytest.mark.parametrize("kind", ["codex", "claude"])
async def test_a_reset_a_release_before_the_mark_lost(restarts, kind):
    """An upgrade from 0.2.26: a topic reset there stores no value and no mark. It behaves as
    before, on the model its conversation has, until `!model ""` is sent again, which now
    takes effect (on main it changed nothing)."""
    rig = await restarts(kind)
    await rig.start()
    topic = Topic(rig, kind)
    await topic.turn()
    (row,) = rig.store().rows("sessions", topic="topic")
    old = settings(row) | {"model": None}
    await rig.stop()
    store = rig_store(rig)
    store.update("sessions", {"id": row["id"]}, settings_json=json.dumps(old))
    store.close()
    await rig.start()
    assert (await topic.turn())[0] == CHOSEN[kind][0]
    assert await topic.ask('!model ""') == OWN[kind][0]
    await topic.restart()
    assert (await topic.turn())[0] == OWN[kind][0] == await topic.ask("!model")


async def test_a_second_reset_is_resolved_again(restarts, monkeypatch):
    """`!model ""` sent again before any turn names the default Codex has by then, and the next
    turn runs on it: the first one's value, which the mark holds, isn't kept (N4 of the review of
    PR #1699). Here the account's default model changes between the two."""
    monkeypatch.setattr(codex_settings, "CATALOG_TTL_S", 0)  # each use reads the list again
    monkeypatch.setattr(codex_settings, "RETRY_S", 0)
    rig = await restarts("codex")
    await rig.start()
    topic = Topic(rig, "codex")
    await topic.turn()
    assert await topic.ask('!model ""') == "gpt-fake"
    rig.server.models.append("gpt-fake")
    rig.server.defaults["model"] = "gpt-new"
    assert await topic.ask("!model") == "gpt-fake"  # until it is asked for again
    assert await topic.ask('!model ""') == "gpt-new" == topic.marked()["model"]
    assert await topic.turn() == ("gpt-new", "low")
    assert topic.marked() == {}


def rig_store(rig):
    """The stopped bridge's own store."""
    return Store(rig.config.bridge.state_dir)


async def test_codex_answers_the_model_it_was_given_not_the_threads_last(restarts):
    """Item 8: after `!model X` and a turn, with no `thread/settings/updated` (the fake sends
    none), `!model` names X, not the model of the thread's start. Item 7: after a VM's reboot
    `!model X` with no turn since names X too, not what the unloaded thread reads as."""
    rig = await restarts("codex")
    await rig.start()
    topic = Topic(rig, "codex")
    await topic.turn()
    assert await topic.ask("!model gpt-fake") == "gpt-fake"
    assert await topic.turn() == ("gpt-fake", "low")
    assert await topic.ask("!model") == "gpt-fake"
    await topic.ask("!model gpt-other")
    await topic.ask("!effort high")
    await rig.stop()
    rig.server.restart()
    await rig.start()
    assert (await topic.ask("!model"), await topic.ask("!effort")) == ("gpt-other", "high")
    assert await topic.turn() == ("gpt-other", "high")
    await topic.ask("!effort low")
    await rig.stop()
    rig.server.restart()
    await rig.start()
    assert await topic.ask("!effort") == "low"


def test_the_mark():
    """A value set beside a mark wins, as after a rollback to a release that keeps `extra` and
    knows no mark; anything but an object is none; the caller's `extra` isn't touched."""
    cleared = t.SessionSettings(extra={"k": 1})
    marked = with_resets(cleared, {"model": "y", "effort": None})
    assert marked.extra == {"k": 1, RESET: {"model": "y", "effort": None}} and cleared.extra == {
        "k": 1
    }
    assert reset_fields(marked) == {"model": "y", "effort": None}
    assert with_resets(marked, {}) == cleared
    marked.model = "x"
    assert reset_fields(marked) == {"effort": None}
    assert reset_fields(t.SessionSettings(extra={RESET: "model"})) == {}
