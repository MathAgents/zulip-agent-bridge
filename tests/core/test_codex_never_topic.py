"""SPEC §7.6 (#1520): what a topic shows of a Codex session that is set to ask before it runs
commands, which zab no longer offers. The real `Runtime` on the fake Zulip and app-server."""

import asyncio
import json

import pytest
from test_fork import OWNER
from test_fork import restarts as restarts

from zab import jobs
from zab.config import ProjectConfig

pytestmark = pytest.mark.integration
ASKS = "This session's approval policy is ` {} `, but zab no longer lets Codex ask you before it"


@pytest.fixture(autouse=True)
def no_systemd(monkeypatch):
    monkeypatch.setattr(jobs, "present_units", lambda: set())  # no user manager in tests


async def until(check):
    async with asyncio.timeout(30):
        while not check():  # noqa: ASYNC110 - sockets
            await asyncio.sleep(0.05)


async def shown(rig, text, *, times=1):
    await until(lambda: sum(text in post for post in rig.posts("topic")) >= times)


def session(rig):
    return rig.store().rows("sessions")[0]


@pytest.mark.parametrize("where", ["defaults", "project"])
async def test_a_config_that_asks_starts_the_bridge_and_no_session(restarts, where, caplog):
    """The bridge starts, says so in its journal, and starts no session that would ask.
    `!new --approval never` is a way on from Zulip, with the config as it is."""
    rig = await restarts("codex")
    if where == "defaults":
        rig.config.backends["codex"].defaults = {"approval": "untrusted"}
        key = "backends.codex.defaults"
    else:
        path = str(rig.tmp / "project")
        rig.config.projects.append(
            ProjectConfig("zab-dev", path, backend_defaults={"codex": {"approval": "untrusted"}})
        )
        key = "projects.backend_defaults.codex"
    rig.config.backends["codex"].answer_external_approvals = True
    await rig.start()
    warnings = [r.getMessage() for r in caplog.records if r.name == "zab.runtime"]
    assert warnings == [
        "zab no longer lets Codex ask before it runs commands, so new Codex sessions that take "
        f'one of these are refused: {key}.approval = "untrusted"; write approval = "never", or '
        "take the setting out",
        "backends.codex.answer_external_approvals does nothing now: a terminal's Codex asks in "
        "that terminal alone",
    ]
    rig.fake.post_as(OWNER, "@**Test Bot** touch it", "topic")
    await shown(rig, ASKS.format("untrusted"))
    assert not rig.store().rows("sessions") and not rig.server.threads
    rig.fake.post_as(OWNER, "@**Test Bot** !new --approval never\ntouch it", "topic")
    await rig.turns(1)
    assert [r["approvalPolicy"] for r in rig.server.requests("turn/start")] == ["never"]


async def test_new_cannot_ask_for_a_session_that_asks(restarts, caplog):
    rig = await restarts("codex")
    await rig.start()
    assert not [r for r in caplog.records if r.name == "zab.runtime"]
    rig.fake.post_as(OWNER, "@**Test Bot** !new --approval on-request\ntouch it", "topic")
    await shown(rig, ASKS.format("on-request"))
    assert not rig.store().rows("sessions") and not rig.server.threads


async def test_a_session_set_to_ask_before_the_upgrade(restarts):
    """Its running turn, waiting for an answer when the bridge stopped, goes on, and what it asks
    is declined. Its next message isn't steered into that turn; after it, the message runs
    nothing and a line says why, and `!status` doesn't change that. The topic goes on with a
    session that doesn't ask."""
    rig = await restarts("codex")
    await rig.start()
    rig.server.hold = True
    rig.fake.post_as(OWNER, "@**Test Bot** a long job", "topic")
    await until(lambda: rig.server.requests("turn/start") and rig.store().rows("turns"))
    row, (tid,) = session(rig), [x["native_turn_id"] for x in rig.store().rows("turns")]
    settings = json.loads(row["settings_json"]) | {"approval": "on-request"}
    rig.store().update(
        "sessions",
        {"id": row["id"]},
        settings_json=json.dumps(settings),
        state="awaiting_approval",
    )
    await rig.stop()

    await rig.start()
    await until(lambda: session(rig)["state"] == "running")
    params = {"threadId": row["native_id"], "turnId": tid, "itemId": "i", "startedAtMs": 0}
    method = "item/commandExecution/requestApproval"
    await rig.server._send({"id": "asks", "method": method, "params": params})
    await until(lambda: "asks" in rig.server.responses)
    assert rig.server.responses["asks"]["result"] == {"decision": "decline"}
    rig.server.hold = False
    rig.fake.post_as(OWNER, "and now touch it", "topic")
    await until(lambda: rig.store().held(row["id"]))
    assert not any(ASKS.format("on-request") in post for post in rig.posts("topic"))
    await rig.server.finish(row["native_id"], "LONG_DONE")
    await rig.turns(1)
    assert any("LONG_DONE" in post for post in rig.posts("topic"))
    await shown(rig, ASKS.format("on-request"))
    assert not rig.server.requests("turn/steer")
    assert "ran nothing, and Codex didn't get your message." in rig.posts("topic")[-1]
    assert "use !status" not in rig.posts("topic")[-1]
    rig.fake.post_as(OWNER, "!status", "topic")
    await shown(rig, ASKS.format("on-request"), times=2)
    assert len(rig.server.requests("turn/start")) == 1

    rig.fake.post_as(OWNER, "!detach", "topic")
    await until(lambda: session(rig)["state"] == "detached")
    rig.fake.post_as(OWNER, "@**Test Bot** !new --approval never\ntouch it", "topic")
    await rig.turns(1)
    last = rig.server.requests("turn/start")[-1]
    assert last["threadId"] != row["native_id"] and last["approvalPolicy"] == "never"
