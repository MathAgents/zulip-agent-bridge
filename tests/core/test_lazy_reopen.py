"""A VM's boot or wake loads no Codex thread until its topic is used (issue #632, SPEC §7.8.1).

The real `Runtime` on the fake Zulip and `FakeAppServer`, stopped and started again on the same
state with the app-server restarted in between, as a VM's boot or wake does (`Restarts`, from
the `!fork` tests). Each thread the app-server holds loaded runs its own `lean-lsp-mcp` on the
VMs, so the loaded threads after the reopen are what the boot costs."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from test_fork import OWNER
from test_fork import restarts as restarts  # the fixture

from zab.backends import codex
from zab.core.session import DAMAGED, RETRY, SessionActor
from zab.testing.fake_codex import RpcFailure

pytestmark = pytest.mark.integration


def thread(rig, topic: str) -> str:
    return rig.store().rows("sessions", topic=topic)[0]["native_id"]


async def recovered(runtime) -> None:
    """The backend's reopen round and what follows it (`Runtime.finish_recovery`) are done."""
    async with asyncio.timeout(30):
        while not runtime.recoveries:  # noqa: ASYNC110 - the pump's first BackendStatus(up)
            await asyncio.sleep(0.05)
        await asyncio.gather(*runtime.recoveries.values())


async def test_a_boot_loads_only_the_thread_of_the_topic_that_woke_it(restarts):
    """Three Codex topics; the VM stops, and a message in one wakes it: that topic is
    answered, its thread alone is loaded, and the others load at their next message."""
    rig = await restarts("codex")
    await rig.start()
    topics = ("one", "two", "three")
    for topic in topics:
        rig.fake.post_as(OWNER, f"@**Test Bot** remember {topic}", topic)
        await rig.turns(1, topic)
    assert rig.server.loaded == {thread(rig, t) for t in topics}
    await rig.stop()
    rig.server.restart()  # the boot: the app-server starts with no thread loaded

    rig.fake.post_as(OWNER, "@**Test Bot** what did I ask?", "two")  # wakes the VM
    runtime = await rig.start()
    await rig.turns(2, "two")
    await recovered(runtime)
    assert rig.server.loaded == {thread(rig, "two")}
    assert not [p for t in topics for p in rig.posts(t) if "⚠️" in p]
    assert {r["state"] for r in runtime.store.rows("sessions")} == {"idle"}

    rig.fake.post_as(OWNER, "@**Test Bot** and you?", "three")
    await rig.turns(2, "three")
    assert rig.server.loaded == {thread(rig, "two"), thread(rig, "three")}
    assert rig.posts("three")[-1] == "FAKE_OK 2"


async def test_a_turn_the_boot_ended_is_settled_without_loading_its_thread(restarts):
    """A turn running when the VM went down (a crash; an idle stop waits for idle) is listed
    `interrupted` from the rollout, as a resume would list it, and recovery ends it so
    (§7.8.1) with its thread unloaded; the topic's next message then runs as usual."""
    rig = await restarts("codex")
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    rig.server.hold = True
    rig.fake.post_as(OWNER, "@**Test Bot** long job", "topic")
    async with asyncio.timeout(30):
        while not any(r["state"] == "running" for r in rig.store().rows("sessions")):  # noqa: ASYNC110
            await asyncio.sleep(0.05)
    await rig.stop()
    rig.server.hold = False
    rig.server.restart()

    runtime = await rig.start()
    await rig.turns(2)
    await recovered(runtime)
    first, cut = rig.ended("topic")
    assert (first["state"], cut["state"]) == ("completed", "interrupted")
    assert rig.server.loaded == set()
    assert rig.posts("topic")[-2:] == [
        "⏹ **Stopped** · 0m 00s · 0 actions · ` gpt-fake ` · effort default",
        "(no final message)",
    ]
    rig.fake.post_as(OWNER, "@**Test Bot** again", "topic")
    await rig.turns(3)
    assert rig.server.loaded == {thread(rig, "topic")}


async def test_a_bridge_restart_after_a_wake_refuses_the_thread_a_terminal_loaded(restarts):
    """Review of #818 (B1, §5.5), through the store: after a wake, one topic's thread is loaded
    by the bridge (a message), the other's by a terminal's client first. The bridge alone
    restarts: the first topic is answered, the identity its load applied having been persisted;
    the second is refused, its message held for `!status`, and no turn runs there."""
    rig = await restarts("codex")
    await rig.start()
    for topic in ("mine", "terminal"):
        rig.fake.post_as(OWNER, f"@**Test Bot** remember {topic}", topic)
        await rig.turns(1, topic)
    await rig.stop()
    rig.server.restart()  # the wake
    await recovered(await rig.start())
    rig.fake.post_as(OWNER, "@**Test Bot** still there?", "mine")
    await rig.turns(2, "mine")
    rig.server.loaded.add(thread(rig, "terminal"))  # a terminal's `codex resume`
    await rig.stop()  # the bridge alone restarts: the app-server holds both threads

    runtime = await rig.start()
    await recovered(runtime)
    rig.fake.post_as(OWNER, "@**Test Bot** and now?", "mine")
    await rig.turns(3, "mine")
    rig.fake.post_as(OWNER, "@**Test Bot** hello", "terminal")
    async with asyncio.timeout(30):
        while not any("needs recovery" in p for p in rig.posts("terminal")):  # noqa: ASYNC110
            await asyncio.sleep(0.05)
    (row,) = runtime.store.rows("sessions", topic="terminal")
    assert row["state"] == "error" and runtime.store.held(row["id"])
    other = thread(rig, "terminal")
    assert all(r["threadId"] != other for r in rig.server.requests("turn/start")[2:])


async def until_true(check) -> None:
    async with asyncio.timeout(30):
        while not check():  # noqa: ASYNC110 - the runtime's tasks, on the fake Zulip
            await asyncio.sleep(0.05)


async def test_a_boot_refuses_the_thread_a_terminal_loaded_before_the_reopen(restarts):
    """#830 (§5.5): the VM boots and a terminal's client loads one topic's thread before the
    bridge reopens it. The identity record its load left in the earlier run vouches for
    nothing: that topic is refused, its message held and no turn run there; the other topic
    is answered."""
    rig = await restarts("codex")
    await rig.start()
    for topic in ("mine", "terminal"):
        rig.fake.post_as(OWNER, f"@**Test Bot** remember {topic}", topic)
        await rig.turns(1, topic)
    other = thread(rig, "terminal")
    await rig.stop()
    rig.server.restart()  # the boot
    rig.server.loaded.add(other)  # the terminal's `codex resume`, first

    runtime = await rig.start()
    await recovered(runtime)
    rig.fake.post_as(OWNER, "@**Test Bot** still there?", "mine")
    await rig.turns(2, "mine")
    rig.fake.post_as(OWNER, "@**Test Bot** hello", "terminal")
    await until_true(lambda: any("needs recovery" in p for p in rig.posts("terminal")))
    (row,) = runtime.store.rows("sessions", topic="terminal")
    assert row["state"] == "error" and runtime.store.held(row["id"])
    assert all(r["threadId"] != other for r in rig.server.requests("thread/resume"))


async def test_attach_after_a_detach_checks_the_thread_as_unknown(restarts):
    """#830 (§8.7, §5.5): `!attach` doesn't carry the identity record the detached binding
    left. Detached, the bridge restarts; a minute after it left, the app-server unloads the
    thread, and a terminal's client loads it, in its own environment but in the same run of
    the app-server, for which that record would have vouched. The attach is refused and loads
    nothing; once the terminal quits and the thread unloads, `!attach` binds it, and the
    topic's next message loads it, checked."""
    rig = await restarts("codex")
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "one")
    await rig.turns(1, "one")
    sid = thread(rig, "one")
    rig.fake.post_as(OWNER, "!detach", "one")
    await until_true(lambda: rig.store().rows("sessions", topic="one")[0]["state"] == "detached")
    await rig.stop()
    rig.server.unload(sid)  # a minute after the bridge left
    rig.server.loaded.add(sid)  # the terminal's `codex resume`

    await recovered(await rig.start())
    resumes = len(rig.server.requests("thread/resume"))
    rig.fake.post_as(OWNER, f"@**Test Bot** !attach {sid}", "two")
    await until_true(lambda: any(p.startswith("Attach failed") for p in rig.posts("two")))
    assert "unverified git identity" in rig.posts("two")[-1]
    assert len(rig.server.requests("thread/resume")) == resumes
    assert not rig.store().rows("sessions", topic="two")

    rig.server.unload(sid)  # the terminal quit
    rig.fake.post_as(OWNER, f"@**Test Bot** !attach {sid}", "two")
    await until_true(lambda: rig.store().rows("sessions", topic="two"))
    rig.fake.post_as(OWNER, "@**Test Bot** what did I ask?", "two")
    await rig.turns(1, "two")
    assert rig.server.loaded == {sid}
    assert rig.server.requests("thread/resume")[-1]["threadId"] == sid


async def test_attach_right_after_a_detach_trusts_the_bridges_own_load(restarts):
    """#830: within one run of the bridge, the thread its connection started is still loaded
    by that load, so `!attach` after `!detach` resumes it, without a refusal."""
    rig = await restarts("codex")
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "one")
    await rig.turns(1, "one")
    sid = thread(rig, "one")
    rig.fake.post_as(OWNER, "!detach", "one")
    await until_true(lambda: rig.store().rows("sessions", topic="one")[0]["state"] == "detached")
    rig.fake.post_as(OWNER, f"@**Test Bot** !attach {sid}", "two")
    await until_true(lambda: rig.store().rows("sessions", topic="two"))
    rig.fake.post_as(OWNER, "@**Test Bot** what did I ask?", "two")
    await rig.turns(1, "two")
    assert not any(p.startswith("Attach failed") for p in rig.posts("two"))
    assert not rig.server.requests("thread/loaded/list")


async def test_a_topic_whose_turn_ran_through_a_refused_reopen_says_what_unblocks_it(restarts):
    """Review of #854, B1 (§7.3): a topic's Codex turn runs when the bridge stops, and the new
    bridge's reopen refuses its thread, loaded under a record that vouches for nothing now (one
    from before #830 at the rollout). The session is in `error` with its turn's row still
    running: its next message is held with the needs-recovery note, not with ⏳ alone."""
    rig = await restarts("codex")
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "busy")
    await rig.turns(1, "busy")
    rig.server.hold = True
    rig.fake.post_as(OWNER, "@**Test Bot** long job", "busy")
    await until_true(lambda: rig.store().rows("sessions", topic="busy")[0]["state"] == "running")
    await rig.stop()
    rig.server.instance = "another run"  # the turn runs on; the record vouches for nothing

    runtime = await rig.start()
    await recovered(runtime)
    rig.fake.post_as(OWNER, "@**Test Bot** and then?", "busy")
    await until_true(lambda: any("needs recovery" in p for p in rig.posts("busy")))
    (row,) = runtime.store.rows("sessions", topic="busy")
    assert row["state"] == "error" and runtime.store.held(row["id"])
    assert runtime.store.rows("turns", session_id=row["id"], state="running")


@pytest.mark.parametrize("fault", ["overloaded", "closed"])
async def test_a_topics_first_load_that_fails_holds_its_message(restarts, monkeypatch, fault):
    """As a participant sees it: after a wake, Codex answers the `thread/resume` of a topic's
    first message "Server overloaded", which isn't sent again (#1592, §8.2), or closes the thread
    before the turn goes out (#1626). The topic gets one line, its message is held, and `!status`
    runs it."""
    rig = await restarts("codex")
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    await rig.stop()
    rig.server.restart()  # the wake
    name = "_thread_resume" if fault == "overloaded" else "_thread_turns_list"
    answer, failed = getattr(rig.server, name), []

    async def fails_once(params):
        if not failed and rig.server.requests("thread/resume"):
            failed.append(params)
            if fault == "overloaded":
                raise RpcFailure(-32001, "Server overloaded; retry later.")
            await rig.server.closed(params["threadId"])
        return await answer(params)

    monkeypatch.setattr(rig.server, name, fails_once)
    runtime = await rig.start()
    await recovered(runtime)
    rig.fake.post_as(OWNER, "@**Test Bot** what did I ask?", "topic")
    said = codex.CLOSED if fault == "closed" else "RpcError; use !status to retry."
    line = f"⚠️ **Bridge** (not Codex): {said}"
    await until_true(lambda: line in rig.posts("topic"))
    (row,) = runtime.store.rows("sessions", topic="topic")
    assert row["state"] == "error" and runtime.store.held(row["id"])
    assert len(rig.server.requests("thread/resume")) == 1

    rig.fake.post_as(OWNER, "@**Test Bot** !status", "topic")
    await rig.turns(2)
    assert any("recovery attempted" in p for p in rig.posts("topic"))
    assert rig.posts("topic")[-1] == "FAKE_OK 2"


async def test_a_bridge_restart_reopens_the_threads_the_app_server_is_closing(
    restarts, monkeypatch
):
    """#1646, as seen on the test VM on 2026-12-23: the bridge alone restarts, and the
    app-server is closing its idle threads when the reopens reach them, so it refuses each
    `thread/resume`. Every session opens all the same, without a `!status`, each resume sent
    once; one whose message waited for the reopen answers it once its thread has closed."""
    monkeypatch.setattr(codex, "CLOSING_LOOK_S", 0.02)
    rig = await restarts("codex")
    await rig.start()
    topics = [f"topic {n}" for n in range(8)]
    for topic in topics:
        rig.fake.post_as(OWNER, f"@**Test Bot** remember {topic}", topic)
        await rig.turns(1, topic)
    ids = [thread(rig, topic) for topic in topics]
    await rig.stop()
    for sid in ids:
        rig.server.close_thread(sid)
    rig.fake.post_as(OWNER, "@**Test Bot** what did I ask?", "topic 3")

    runtime = await rig.start()
    await recovered(runtime)
    assert {r["state"] for r in runtime.store.rows("sessions")} == {"idle"}
    assert sorted(r["threadId"] for r in rig.server.requests("thread/resume")) == sorted(ids)
    waited = thread(rig, "topic 3")
    assert len(rig.server.requests("turn/start")) == len(topics)  # its turn waits for the close
    for sid in ids:
        await rig.server.closed(sid)
    await rig.turns(2, "topic 3")
    assert rig.posts("topic 3")[-1] == "FAKE_OK 2"
    assert rig.server.loaded == {waited}
    rig.fake.post_as(OWNER, "@**Test Bot** and you?", "topic 5")
    await rig.turns(2, "topic 5")
    assert not [p for topic in topics for p in rig.posts(topic) if "⚠️" in p]


@pytest.mark.parametrize("record", ["dropped", "stored"])
async def test_a_second_bridge_restart_while_a_thread_closes(restarts, monkeypatch, caplog, record):
    """#1646, item 13 of what #1664 left: the bridge restarts, opens a session whose thread is
    closing, and restarts again before the thread has closed. The first open dropped the
    session's identity record (§5.5), so the second is refused: `Session recovery failed:
    SessionRefused`. The session stays in `error` after the thread has closed, its next message
    held with the line that says what to do, and `!status` runs it. A session whose thread the
    first restart resumed, not yet closing (`stored`), has its record, and opens as after one
    restart."""
    monkeypatch.setattr(codex, "CLOSING_LOOK_S", 0.02)
    rig = await restarts("codex")
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    sid = thread(rig, "topic")
    await rig.stop()
    if record == "dropped":
        rig.server.close_thread(sid)
    await recovered(await rig.start())
    await rig.stop()
    rig.server.close_thread(sid)
    runtime = await rig.start()
    await recovered(runtime)
    (row,) = runtime.store.rows("sessions", topic="topic")
    failed = "Session recovery failed: SessionRefused" in caplog.text
    assert (row["state"], failed) == (("error", True) if record == "dropped" else ("idle", False))
    await rig.server.closed(sid)

    rig.fake.post_as(OWNER, "@**Test Bot** what did I ask?", "topic")
    if record == "dropped":
        await until_true(lambda: any("needs recovery" in p for p in rig.posts("topic")))
        assert len(rig.ended("topic")) == 1 and runtime.store.held(row["id"])
        rig.fake.post_as(OWNER, "@**Test Bot** !status", "topic")
    await rig.turns(2)
    assert rig.posts("topic")[-1] == "FAKE_OK 2"


@pytest.mark.parametrize("terminal", [True, False])
async def test_a_reopen_refused_as_closing_leaves_no_stored_record(restarts, monkeypatch, terminal):
    """The review of #1690, N1 (§5.5): after a bridge restart the reopen is refused as closing
    and the turn list fails too, so the session stays in `error`; the thread closes, and the
    bridge restarts again in the same run of the app-server. The stored identity record is gone:
    a thread a terminal's client loaded meanwhile is refused, where the record had it resumed
    and a turn run in that client's environment. With no other client the session opens, and its
    next message loads the thread and stores a record anew, without a `!status`."""
    rig = await restarts("codex")
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    sid = thread(rig, "topic")

    def recorded(runtime):
        (row,) = runtime.store.rows("sessions", topic="topic")
        return row["state"], "applied_instance" in json.loads(row["settings_json"])["extra"]

    await rig.stop()
    rig.server.close_thread(sid)

    async def unreadable(params):
        raise RpcFailure(-32603, "failed to read thread")

    with monkeypatch.context() as patch:
        patch.setattr(rig.server, "_thread_turns_list", unreadable)
        runtime = await rig.start()
        await recovered(runtime)
        await until_true(lambda: recorded(runtime) == ("error", False))
        await rig.stop()
    await rig.server.closed(sid, tell=False)
    if terminal:
        rig.server.loaded.add(sid)
    runtime = await rig.start()
    await recovered(runtime)
    assert recorded(runtime) == ("error" if terminal else "idle", False)
    rig.fake.post_as(OWNER, "@**Test Bot** what did I ask?", "topic")
    if terminal:
        await until_true(lambda: any("needs recovery" in p for p in rig.posts("topic")))
        assert len(rig.server.requests("thread/resume")) == len(rig.ended("topic")) == 1
        rig.server.unload(sid)  # the terminal quit
        rig.fake.post_as(OWNER, "@**Test Bot** !status", "topic")
    await rig.turns(2)
    assert rig.posts("topic")[-1] == "FAKE_OK 2"
    await until_true(lambda: recorded(runtime) == ("idle", True))


NO_ROLLOUT = "no rollout found for thread id {}"


async def test_a_refused_resume_after_a_bridge_restart_is_named_in_the_log(
    restarts, monkeypatch, caplog
):
    """#1646: the bridge alone restarts, the app-server keeps the topic's thread loaded and
    refuses its `thread/resume` twice, in words Codex 0.177.3's source has. The log names the
    request, the code and the message, redacted, at the reopen and at `!status`; the topic sees
    neither. The session stays in `error` though the app-server would now accept, until a
    `!status`, which the line says to send."""
    rig = await restarts("codex")
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    native, secret = thread(rig, "topic"), "sk-" + "a1B2" * 8
    await rig.stop()
    resume, refusals = rig.server._thread_resume, 2

    async def refusing(params):
        nonlocal refusals
        if refusals:
            refusals -= 1
            raise RpcFailure(-32600, NO_ROLLOUT.format(native) + f"\n{secret}")
        return await resume(params)

    monkeypatch.setattr(rig.server, "_thread_resume", refusing)
    runtime = await rig.start()
    await recovered(runtime)
    said = f"{NO_ROLLOUT.format(native)} [redacted openai key]"
    named = f"RpcError method=thread/resume code=-32600: {said}"
    logged = [r.getMessage() for r in caplog.records]
    assert f"Session recovery failed: {named}" in logged
    (row,) = runtime.store.rows("sessions", topic="topic")
    assert row["state"] == "error"
    assert len(rig.server.requests("thread/resume")) == 1  # nothing tries again by itself

    rig.fake.post_as(OWNER, "@**Test Bot** !status", "topic")
    line = "⚠️ Error: RpcError; use !status to retry · recovery attempted"
    await until_true(lambda: any(p.startswith(line) for p in rig.posts("topic")))
    assert f"Status refresh failed: {named}" in [r.getMessage() for r in caplog.records]
    assert secret not in caplog.text and not any("rollout" in p for p in rig.posts("topic"))

    rig.fake.post_as(OWNER, "@**Test Bot** !status", "topic")
    await until_true(lambda: any("Idle" in p for p in rig.posts("topic")))
    assert runtime.store.rows("sessions", topic="topic")[0]["state"] == "idle"


@pytest.mark.parametrize(
    ("stored", "way_out"),
    [
        ('{"model": "opus", "extra": {"origin": "imported"}}', RETRY),
        ('{"extra": null}', DAMAGED),
        ('{"account": [1]}', DAMAGED),
        ('{"no such": 1}', DAMAGED),
        (f'{{"extra": {"[" * 100_000}', DAMAGED),
    ],
    ids=["whole", "extra", "account", "unknown", "deep"],
)
def test_the_way_out_of_an_error_depends_on_the_stored_settings(stored, way_out):
    """#1628: `!status` helps only where a reopen can read them (Codex on #1754)."""
    assert SessionActor.way_out(SimpleNamespace(row={"settings_json": stored})) == way_out


async def test_a_damaged_settings_row_holds_up_its_own_session_alone(restarts, caplog):
    """#1628: a Claude session whose stored settings are no JSON object, as only a hand edit leaves
    them, kept every bot of the VM from starting. Now its reopen fails, and the other topic is
    answered. Its own message is held, never run on other settings than it had; `!status` says
    why, and `!detach`, then a mention, starts a session there. The real `Runtime`, whose start
    is what failed: about 3 s."""
    rig = await restarts("claude")
    await rig.start()
    for topic in ("hurt", "well"):
        rig.fake.post_as(OWNER, f"@**Test Bot** remember {topic}", topic)
        await rig.turns(1, topic)
    for damaged in ("[]", "null", '{"account": [1]}', "[" * 100_000, "{"):
        rig.store().update("sessions", {"topic": "hurt"}, settings_json=damaged)
        (row,) = rig.store().rows("sessions", topic="hurt")
        hint = rig.runtime.bridges[0].resume_hint(row)
        assert f"CLAUDE_CONFIG_DIR={rig.tmp}/account claude" in hint
    await rig.stop()

    for topic in ("hurt", "well"):
        rig.fake.post_as(OWNER, "@**Test Bot** and the colour?", topic)
    runtime = await rig.start()
    await rig.turns(2, "well")
    await recovered(runtime)
    way_out = "its stored settings can't be read, so !status fails each time: !detach, then a"
    line = f"This session needs recovery; {way_out} mention, starts a new session here."
    await until_true(lambda: any(line in p for p in rig.posts("hurt")))
    assert "Session recovery failed: JSONDecodeError" in caplog.text
    assert len(rig.ended("hurt")) == 1
    rig.fake.post_as(OWNER, "@**Test Bot** !status", "hurt")
    status = f"⚠️ Error: JSONDecodeError; {way_out} mention"
    await until_true(lambda: rig.posts("hurt")[-1].startswith(status))
    rig.fake.post_as(OWNER, "@**Test Bot** !detach", "hurt")
    await until_true(lambda: rig.posts("hurt")[-1].startswith("Detached."))
    rig.fake.post_as(OWNER, "@**Test Bot** the colour again?", "hurt")
    await rig.turns(1, "hurt")
