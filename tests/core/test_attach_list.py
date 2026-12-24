"""`!attach` without an ID lists the project's detached sessions, wherever they ran (#1777, SPEC
§8.7, §9.8)."""

from __future__ import annotations

from dataclasses import replace

import pytest
from test_bridge import bridge as bridge
from test_bridge import user_message
from test_fork import KINDS, git, parent
from test_fork import make_rig as make_rig

from zab.core.attach import NO_SESSIONS, ONLY_HERE

pytestmark = pytest.mark.integration
HEAD = "Recent sessions (use !attach ID):"


@pytest.mark.parametrize("kind", KINDS)
async def test_a_topics_session_is_listed_once_detached(make_rig, kind):
    """On each real backend, in a worktree topic, as on a workshop's VM. While a topic has the
    session it isn't listed, there or after an attach elsewhere, whose binding is the newest; nor
    is it once its worktree is gone."""
    rig = await make_rig(kind)

    async def listed(topic: str = "list") -> list[str]:
        await rig.say("@**Test Bot** !attach", topic)
        head, *lines = rig.posts(topic)[-1].splitlines()
        assert head == (HEAD if lines else NO_SESSIONS)
        return lines

    row = await parent(rig)
    assert row["workspace_mode"] == "worktree"
    assert await listed() == []
    await rig.say("!detach")
    (line,) = await listed()
    assert f"` {row['native_id']} `" in line and "remember orchid" in line
    assert "unknown time" not in line

    await rig.say(f"@**Test Bot** !attach {row['native_id']}", "two")
    assert rig.row("two")["workspace"] == row["workspace"]
    assert await listed() == []
    await rig.say("!detach", "two")
    assert await listed() == [line]

    git(rig.tmp / "project", "worktree", "remove", "--force", row["repo_root"])
    assert await listed() == []
    (rig.tmp / row["repo_root"]).write_text("not a directory")
    assert await listed() == []


class Listing:
    """The agent's sessions and the store's, and what `!attach` lists of them in channel 1."""

    def __init__(self, bridge, tmp_path):
        self.b, self.fake, self.backend = bridge
        self.checkout = tmp_path
        self.everything, self.in_checkout = [], []
        self.backend.list_sessions.side_effect = self.list_sessions

    async def list_sessions(self, cwd, limit):
        found = self.everything if cwd is None else self.in_checkout
        return sorted(found, key=lambda i: -i.updated_at)[:limit]

    async def begin(self) -> None:
        """A session begun and detached here, whose row is the pattern for the others."""
        await user_message(self.b, self.fake, "@**Test Bot** begin")
        self.row = self.b.actors["native"].row
        await user_message(self.b, self.fake, "!detach")

    def known(self, sid: str, at: float, cwd=None) -> None:
        """A session that the agent lists."""
        cwd = cwd or self.checkout
        cwd.mkdir(parents=True, exist_ok=True)
        info = self.backend.create_session.return_value
        self.everything.append(replace(info, native_id=sid, cwd=str(cwd), updated_at=at))
        if cwd == self.checkout:
            self.in_checkout.append(self.everything[-1])

    def bound(self, sid: str, root, subdir: str = "", **row) -> None:
        """A binding of a session, detached unless `row` says otherwise."""
        n = len(self.b.store.rows("sessions"))
        place = {"repo_root": str(root), "workspace": str(root / subdir), "state": "detached"}
        ids = {"id": f"row {n}", "native_id": sid, "card_message_id": 1000 + n}
        self.b.store.insert("sessions", **{**self.row, **place, **ids, **row})

    def ran(self, sid: str, at: float, root, subdir: str = "", **row) -> None:
        self.known(sid, at, root / subdir)
        self.bound(sid, root, subdir, **row)

    async def listed(self) -> list[str]:
        await user_message(self.b, self.fake, "@**Test Bot** !attach", topic="list")
        head, *lines = list(self.fake.messages.values())[-1]["content"].splitlines()
        self.only_here = ONLY_HERE in lines
        assert head == (NO_SESSIONS if lines in ([], [ONLY_HERE]) else HEAD)
        return [line.split("`")[1].strip() for line in lines if line != ONLY_HERE]


async def test_only_this_bots_sessions_of_this_project_newest_first(bridge, tmp_path):
    """The ten that the agent updated last, of the checkout's and of the worktrees', in a channel
    where the owner is the only person. The project's `.zab/worktrees` is a link here, to a place
    that another project's worktrees share."""
    s, shared, trees = Listing(bridge, tmp_path), tmp_path / "shared", tmp_path / ".zab/worktrees"
    for made in (shared, trees.parent):
        made.mkdir()
    trees.symlink_to(shared)
    await s.begin()
    for n in range(9):
        s.ran(f"tree-{n}", 100.0 + n, trees / f"t{n}")
    s.known("tree-0", 1.0, trees / "t0")  # its transcript in a second account
    s.known("terminal", 104.5)
    s.ran("notes", 200.0, tmp_path, "notes", stream_id=2)
    s.ran("other-project", 300.0, tmp_path / "elsewhere")
    s.ran("other-projects-tree", 300.5, shared / "other")
    s.ran("other-bot", 302.0, trees / "b", bot="second")
    s.ran("bound", 303.0, trees / "c", state="idle", topic="bound")
    s.ran("other-bot-here", 304.0, tmp_path, bot="second")
    s.ran("bound-here", 305.0, tmp_path, state="idle", topic="bound here")
    s.known("unknown", 306.0, trees / "x")  # a terminal's, in a worktree
    # other bindings: two older ones, of another bot than the newest, and a newer one by
    # `!attach ID`, which stores the worktree's path resolved
    s.bound("tree-8", trees / "t8", bot="second", updated_at=1.0)
    s.bound("other-bot", trees / "b", updated_at=1.0)
    s.bound("tree-6", shared / "t6", updated_at=9e9)
    newest = [f"tree-{n}" for n in range(8, 0, -1)]
    assert await s.listed() == ["notes", *newest[:4], "terminal", *newest[4:]]
    assert not s.only_here
    # those left out don't take the place of the checkout's others
    assert s.backend.list_sessions.await_args_list[0].kwargs["limit"] == 10 + 4


async def test_where_others_read_only_the_channels_own_sessions(bridge, tmp_path, monkeypatch):
    """The list shows first messages to whoever can read the channel: none of a session that had a
    topic in another one, nor a terminal's. Anyone in the organization reads a public one, though
    the owner is its only subscriber. Its privacy and its people are what the routing has just asked
    Zulip, also with `multi_party` off; people unknown count as others."""
    s = Listing(bridge, tmp_path)
    b, trees, asked = s.b, tmp_path / ".zab/worktrees", []
    await s.begin()
    s.ran("here", 100.0, trees / "a")
    s.ran("here-shared", 101.0, tmp_path)
    s.ran("here-another-bots", 102.0, trees / "b", bot="second")
    s.ran("private", 103.0, trees / "c", stream_id=2)
    s.ran("private-then-here", 104.0, trees / "d", stream_id=2, updated_at=1.0)
    s.bound("private-then-here", trees / "d")
    s.known("terminal", 105.0)
    every = ["terminal", "private-then-here", "private", "here-shared", "here"]
    request = b.client.request

    async def counted(method, path, **params):
        asked.append(path)
        return await request(method, path, **params)

    monkeypatch.setattr(b.client, "request", counted)
    b.forget_channels()
    b.subscribers.clear()
    assert await s.listed() == every and not s.only_here
    assert (asked.count("streams/1"), asked.count("streams/1/members")) == (1, 1)

    b.config.bridge.allow_public_channels = b.router.allow_public = True  # as on a workshop's VM
    private = s.fake.streams[1]
    public = private | {"invite_only": False}
    unknown = {k: v for k, v in private.items() if k != "invite_only"}
    for channel in (public, public | {"is_web_public": True}, unknown):
        s.fake.streams[1] = channel
        b.forget_channels()
        assert await s.listed() == ["here-shared", "here"] and s.only_here
    s.fake.streams[1] = private
    b.forget_channels()
    assert await s.listed() == every and not s.only_here

    s.fake.members += [{"user_id": u, "full_name": f"P{u}", "is_bot": False} for u in (20, 21)]
    s.fake.subscribers[1].append(21)
    await b.refresh_users()
    b.subscribers.clear()
    asked.clear()
    s.backend.list_sessions.reset_mock()
    for switch in (True, False):
        b.config.bridge.multi_party = switch
        assert await s.listed() == ["here-shared", "here"] and s.only_here
    assert asked.count("streams/1/members") == 1
    assert {call.args[0] for call in s.backend.list_sessions.await_args_list} == {None}
    b.subscribers[1] = (float("inf"), None)
    assert await s.listed() == ["here-shared", "here"] and s.only_here
    for row in b.store.rows("sessions", stream_id=1):
        b.store.update("sessions", {"id": row["id"]}, stream_id=2)
    assert await s.listed() == [] and s.only_here
