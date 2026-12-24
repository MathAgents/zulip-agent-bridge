"""A topic whose configuration clears the approval mode never gets one back (#1704, SPEC §7.2
step 2): not at a restart, an upgrade, a `!fork`, an `!attach` or a change of the configuration.
The rows are those of the case table on the issue. Without a mode Claude Code gets no
`--permission-mode` and runs in its own default one. The real `Runtime`, each backend on its
fake."""

from __future__ import annotations

import asyncio

import pytest
from test_default_models import flag, settings, turns
from test_fork import OWNER
from test_fork import restarts as restarts  # the fixture

from zab.config import ProjectConfig

pytestmark = pytest.mark.integration
WIDE = "bypassPermissions"


def configure(rig, kind: str, defaults: dict[str, str], project: dict[str, str]) -> None:
    """The backend's `defaults`, and the project's `backend_defaults` for it."""
    rig.config.backends[kind].defaults = defaults
    path, given = rig.config.bridge.default_project, {kind: project} if project else {}
    rig.config.projects = [ProjectConfig("zab-dev", path, backend_defaults=given)]


def bound(rig, topic: str) -> list[dict]:
    """The topic's sessions, a detached one left out."""
    rows = rig.store().rows("sessions", topic=topic)
    return [row for row in rows if row["state"] != "detached"]


async def reply(rig, topic: str, command: str, words: str) -> str:
    """The first post after `command` that holds `words`."""
    before = len(rig.posts(topic))
    rig.fake.post_as(OWNER, command, topic)
    async with asyncio.timeout(30):
        while not (found := [p for p in rig.posts(topic)[before:] if words in p]):  # noqa: ASYNC110
            await asyncio.sleep(0.02)
    return found[0]


async def mode(rig, topic: str, n: int, text: str = "@**Test Bot** go on", to: str = "") -> str:
    """Send `text` in `topic`, which runs turn `n` there, or in `to`: the mode Claude Code was
    started in, "" for none, which the store has and `!session` names too."""
    rig.fake.post_as(OWNER, text, topic)
    await rig.turns(n, to or topic)
    given = flag(turns(rig.tmp)[-1], "--permission-mode") or ""
    (row,) = bound(rig, to or topic)
    assert (settings(row)["approval"] or "") == given
    details = await reply(rig, to or topic, "!session", "**Session details**")
    assert f" · approval: ` {given or 'default'} `" in details
    return given


async def test_a_mode_the_project_clears_stays_cleared(restarts):
    """Before #1704 the Claude backend put its configured mode in at a restart and at an
    `!attach`. A cleared `!new --approval` is merged as the project's is. Four turns, each a run
    of the fake CLI: the topic's before and after the restart, its fork's and its reattached
    session's."""
    rig = await restarts("claude")
    configure(rig, "claude", {"approval": WIDE, "effort": "high"}, {"approval": ""})
    await rig.start()
    assert await mode(rig, "topic", 1) == ""
    await rig.stop()
    await rig.start()
    assert await mode(rig, "topic", 2) == ""
    assert await mode(rig, "topic", 1, "!fork go on", "topic ⑂ 1") == ""
    (row,) = bound(rig, "topic")
    await reply(rig, "topic", "!detach", "etached")
    attach = f"@**Test Bot** !attach {row['native_id']}"
    await reply(rig, "again", attach, "**Attached session**")
    assert await mode(rig, "again", 1) == ""


async def test_a_project_clears_the_mode_with_no_model_or_effort_configured(restarts):
    """There the core sends no settings after `create_session`, which had put the configured mode
    in: the topic ran in it from its first turn."""
    rig = await restarts("claude")
    configure(rig, "claude", {"approval": WIDE}, {"approval": ""})
    await rig.start()
    assert await mode(rig, "topic", 1) == ""


async def test_a_topic_keeps_its_mode_when_the_configuration_changes(restarts):
    """And at an upgrade, whose store has these two rows. 0.2.26 stored no mode only where the
    project, the option or the backend's own default cleared it, and ran the topic without one:
    it goes on so, also where the project doesn't clear it (now). It stored the configured mode
    in a cleared project's topic that it had restarted, as for `!new --approval`: that isn't
    taken away. Two topics, each with a turn before and after a restart."""
    rig = await restarts("claude")
    configure(rig, "claude", {"approval": WIDE, "effort": "high"}, {"approval": ""})
    await rig.start()
    assert await mode(rig, "none", 1) == ""
    assert await mode(rig, "wide", 1, f"@**Test Bot** !new --approval {WIDE} go on") == WIDE
    await rig.stop()
    await rig.start()
    assert await mode(rig, "wide", 2) == WIDE  # the project still clears it
    await rig.stop()
    configure(rig, "claude", {"approval": WIDE, "effort": "high"}, {})
    await rig.start()
    assert await mode(rig, "none", 2) == ""


async def test_codex_gets_no_sandbox_where_the_project_clears_it(restarts):
    """Its backend never put a configured value in: neither the thread's start, nor its resume or
    turns after a restart of the bridge and the app-server, name one, so Codex's own applies."""
    rig = await restarts("codex")
    configure(rig, "codex", {"approval": "never", "sandbox": "danger-full-access"}, {"sandbox": ""})
    await rig.start()
    for n in (1, 2):
        rig.fake.post_as(OWNER, "@**Test Bot** go on", "topic")
        await rig.turns(n)
        details = await reply(rig, "topic", "!session", "**Session details**")
        assert " · sandbox: ` default `" in details
        await rig.stop()
        rig.server.restart()
        await rig.start()
    requests = [
        request
        for method in ("thread/start", "thread/resume", "turn/start")
        for request in rig.server.requests(method)
    ]
    assert len(requests) == 4
    assert not any({"sandbox", "sandboxPolicy"} & request.keys() for request in requests)
