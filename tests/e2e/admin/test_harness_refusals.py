"""#1560's two scenario parts, offline: A1's glued mention, run against the real bot of `botkit`,
and what A16 reads of a plan with `channel=`, against `new_workshop.py`'s own dry run."""

from __future__ import annotations

import inspect
import re
import sys
import urllib.parse
from types import SimpleNamespace

import pytest

from admin.botkit import HARVARD, OLGA, incoming
from admin.test_admin_bot import bot_of, records, server, site
from e2e.admin import test_scenarios_2_bot as a1
from e2e.admin import test_scenarios_8_later as a16
from e2e.admin.harness.chat import Refused
from e2e.admin.harness.rig import THROWAWAY
from e2e.harness.config import CHECKOUT
from zab.admin.config import RELEASE_PATTERNS
from zab.admin.grammar import Command, Context, parse

sys.path.insert(0, str(CHECKOUT / "workshop" / "admin"))
import new_workshop as nw  # the workshop scripts' own directory, as their tests have it

from workshop.test_new_workshop import argv
from workshop.test_new_workshop import server as made_server

__all__ = ["made_server", "server", "site"]  # fixtures, used by name


class OneTalk:
    """`chat.Talk` as A1's part uses it, on `botkit`'s realm: Olga's messages handed to the bot of
    harvard-2026, whose posts and reactions are read back."""

    def __init__(self, site, bot) -> None:
        self.site, self.bot, self.sent = site, bot, []
        self.user = SimpleNamespace(clock=lambda: 0.0, retrying=self.retrying)

    async def retrying(self, call, *, until, what):
        return await call()

    async def say(self, text: str) -> int:
        self.sent.append(text)
        await self.bot.on_message(incoming(OLGA, text, flags=("mentioned",)))
        return len(self.sent)

    def said(self) -> list[dict]:
        posts = self.site.realm.posts(HARVARD)
        return [{"id": n, "content": post["content"]} for n, post in enumerate(posts, 1000)]

    async def reply(self, after: int, pattern: str) -> dict:
        return self.said()[0]

    async def silent(self, after: int, seconds: float) -> list[dict]:
        return self.said()

    async def reacted(self, message_id: int) -> list:
        return list(self.site.realm.reactions)


async def test_a1s_glued_mention_is_answered_as_the_part_reads_it(site, server, monkeypatch):
    """The part passes against the bot; a command it takes instead, with the space, fails it."""
    named = SimpleNamespace(name="harvard-2026", bot="Workshop admin · harvard-2026")
    monkeypatch.setattr(a1, "E2E", named)
    monkeypatch.setattr(a1, "last_seq", lambda server: 0)
    monkeypatch.setattr(a1, "records", lambda server, since: records(site))
    rigged = SimpleNamespace(ids=lambda: SimpleNamespace(tester=OLGA))
    t = OneTalk(site, bot_of(server, HARVARD))
    monkeypatch.setattr(a1, "talk", lambda *where: t)
    scenario = SimpleNamespace(notes=[])
    await a1.test_a1_a_glued_mention_is_told_the_space(scenario, None, rigged, server, "1-a")
    assert t.sent == ["@**Workshop admin · harvard-2026**!status all"]
    assert len(t.said()) == 1 and scenario.notes
    spaced = await t.say("@**Workshop admin · harvard-2026** !version")
    with pytest.raises(AssertionError, match="more than its answer"):
        await a1.nothing_ran(t, server, rigged, 0, [spaced], t.said()[0])


def test_a16_reads_the_made_channel_in_the_scripts_own_dry_run(made_server, capsys):
    """`channel=` with a name nobody has, as A16 writes it: the grammar takes it, and the dry run
    says *made*. One the provisioner is in says *adopted*, which `channel_made` refuses."""
    channel = f"{THROWAWAY} 1a2b3c People"
    line = (
        f'!new-workshop {THROWAWAY}-1a2b3c region=us-east-2 like=x organizers=7 channel="{channel}"'
    )
    ctx = Context(900, "Workshop admin", re.compile(RELEASE_PATTERNS["final"], re.ASCII), None)
    parsed = parse(line, ctx)
    assert isinstance(parsed, Command) and parsed.channel == channel, parsed
    encoded = urllib.parse.quote(channel, safe="")
    dry = argv(made_server, "--dry-run", "--channel", encoded)
    assert nw.main(dry) == 0
    a16.channel_made(capsys.readouterr().out, channel, "zab-provisioner (150)")
    made_server["admin"].subscribed = [{"stream_id": 555, "name": channel, "invite_only": True}]
    assert nw.main(dry) == 0
    with pytest.raises(AssertionError, match="the plan lacks"):
        a16.channel_made(capsys.readouterr().out, channel, "zab-provisioner (150)")


async def test_a16_shows_the_whole_of_a_refusal_of_either_plan():
    """#1559, item 9: a refused `channel=` plan failed with the refusal's first line alone, then
    with its first 600 characters: `new_workshop.py` prints the entry before what is missing."""
    refusal = "❌ P-9 refused\n" + "x" * 600 + "\nMISSING: the group zab-fleet"

    async def refuse(command: str):
        raise Refused({"id": 1, "content": refusal})

    with pytest.raises(AssertionError) as failed:
        await a16.planned(SimpleNamespace(user=None, request=refuse), "!new-workshop x")
    assert str(failed.value) == f"the plan was refused: {refusal}"
    source = inspect.getsource(a16.test_a16_new_workshop)
    assert source.count("await planned(admins, ") == 2  # with `channel=`, and without
