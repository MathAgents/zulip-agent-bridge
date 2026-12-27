"""What a Codex topic left running outlives a restart of the bridge alone (#1794, SPEC §5.6,
§7.8.1), and a round's reopen that the end of the connection cuts is the next round's, not its
session's failure. The real `Runtime` on the fake Zulip and `FakeAppServer`; what is sent and in
which cases is in `tests/backends/test_codex_loaded_thread.py`."""

import json

import pytest
from test_fork import OWNER
from test_fork import restarts as restarts
from test_lazy_reopen import recovered, thread, until_true
from test_reopen_order import earlier_run
from websockets.exceptions import ConnectionClosedError

from backends.test_codex_loaded_thread import UNVERIFIED, terminals
from zab.backends import codex
from zab.backends.codex_rpc import CodexRpc
from zab.testing.fake_codex import RpcFailure

pytestmark = pytest.mark.integration


async def test_a_command_left_running_outlives_restarts_of_the_bridge(restarts):
    """And the topic's next turn has the session's identity: that of the thread's load, which
    stays."""
    rig = await restarts("codex")
    (sid,), _ = await earlier_run(rig, ("topic",))
    rig.server.commands[sid] = ["sleep 1500"]
    for n in (2, 3):
        runtime = await rig.start()
        await recovered(runtime)
        rig.fake.post_as(OWNER, "@**Test Bot** still there?", "topic")
        await rig.turns(n)
        (row,) = runtime.store.rows("sessions")
        await rig.stop()
    assert rig.server.commands == {sid: ["sleep 1500"]} and rig.server.loads == [sid]
    resumes = rig.server.requests("thread/resume")
    assert resumes == [{"threadId": sid, "excludeTurns": True}] * 2
    assert (environment(rig, sid)["ZAB_SESSION"], environment(rig, sid)["ZAB_BOT"]) == (
        row["id"],
        row["bot"],
    )


def environment(rig, sid: str) -> dict[str, str]:
    """What the shells of the thread's turns are given by its load."""
    return rig.server.threads[sid]["config"]["shell_environment_policy.set"]


def mark(rig, sid: str) -> list[str]:
    """The name of the disabled MCP server that the bridge gives with each load."""
    config = rig.server.threads[sid]["config"]
    return [k.removeprefix("mcp_servers.") for k in config if k.startswith("mcp_servers.")]


async def test_a_thread_attached_elsewhere_gets_its_new_session_at_the_next_start(
    restarts, monkeypatch
):
    """`!detach`, then `!attach` of the thread in another topic, while the bridge's connection
    holds it: Codex keeps the environment of the first session's load. The record of that load
    isn't taken for the new session's, so the next restart, which can, loads the thread again."""
    rig = await restarts("codex")
    (sid,), _ = await earlier_run(rig, ("topic",))
    runtime = await rig.start()
    await recovered(runtime)
    rig.fake.post_as(OWNER, "!detach", "topic")
    await until_true(lambda: rig.store().rows("sessions")[0]["state"] == "detached")
    real, records = codex.CodexBackend.open_session, []

    async def opened(self, native_id, spec):
        records.append(set(codex.APPLIED) & set(spec.settings.extra))
        return await real(self, native_id, spec)

    monkeypatch.setattr(codex.CodexBackend, "open_session", opened)
    rig.fake.post_as(OWNER, f"@**Test Bot** !attach {sid}", "elsewhere")
    await until_true(lambda: rig.store().rows("sessions", topic="elsewhere"))
    rig.fake.post_as(OWNER, "@**Test Bot** still there?", "elsewhere")
    await rig.turns(1, "elsewhere")
    assert records[0] == set()  # an `!attach` brings no record (§8.7)
    (first,), (second,) = (rig.store().rows("sessions", topic=t) for t in ("topic", "elsewhere"))
    assert environment(rig, sid)["ZAB_SESSION"] == first["id"] and not rig.server.reloads
    marks = [json.loads(row["settings_json"])["extra"]["applied_mark"] for row in (first, second)]
    assert marks[0] == marks[1] and mark(rig, sid) == marks[:1]  # what the thread was loaded with
    await rig.stop()
    await recovered(await rig.start())
    assert environment(rig, sid)["ZAB_SESSION"] == second["id"] and rig.server.reloads == [sid]
    assert mark(rig, sid) != marks[:1]


async def before_the_upgrade(rig) -> str:
    """A topic of a release before #1794, which loaded its thread without a mark, and whose store
    names none."""
    runtime = await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    sid = thread(rig, "topic")
    (row,) = runtime.store.rows("sessions")
    settings = json.loads(row["settings_json"])
    del settings["extra"]["applied_mark"]
    del rig.server.threads[sid]["config"][f"mcp_servers.{mark(rig, sid)[0]}"]
    actor = runtime.bridges[0].actors[sid]
    actor.state(settings_json=json.dumps(settings))
    return sid


async def test_the_upgrade_itself_still_loads_the_thread_again(restarts):
    """The restart after that one leaves the command alone."""
    rig = await restarts("codex")
    sid = await before_the_upgrade(rig)
    await rig.stop()
    await recovered(await rig.start())
    assert rig.server.reloads == [sid]
    await rig.stop()
    rig.server.commands[sid] = ["sleep 1500"]
    await recovered(await rig.start())
    assert rig.server.reloads == [sid] and rig.server.commands[sid] == ["sleep 1500"]


async def test_the_answer_of_a_turn_over_the_upgrade_is_posted_at_the_next_status(restarts):
    """The one-time price of the upgrade (SPEC §5.5): a turn that runs over it goes on, and its
    topic waits. A `!status` once it has ended posts its answer, and what was held runs."""
    rig = await restarts("codex")
    sid = await before_the_upgrade(rig)
    rig.server.hold = True
    rig.fake.post_as(OWNER, "@**Test Bot** a long proof", "topic")
    await until_true(lambda: rig.server.threads[sid]["turns"][-1]["status"] == "inProgress")
    await until_true(lambda: rig.store().rows("sessions")[0]["state"] == "running")
    await rig.stop()
    rig.server.hold = False
    await rig.start()
    await until_true(lambda: rig.store().rows("sessions")[0]["state"] == "error")
    before = rig.posts("topic")
    rig.fake.post_as(OWNER, "@**Test Bot** and then?", "topic")
    await until_true(lambda: rig.posts("topic")[-1].endswith("use !status to retry."))
    rig.fake.post_as(OWNER, "!status", "topic")
    await until_true(lambda: UNVERIFIED in rig.posts("topic")[-1])
    await rig.server.finish(sid, "THE ANSWER")
    await rig.runtime.bridges[0].backend.lookup_session(sid)  # nor does its end reach the bridge
    assert rig.posts("topic")[: len(before)] == before and before[-1].startswith("⏳ **Working**")
    assert rig.store().rows("sessions")[0]["state"] == "error"
    rig.fake.post_as(OWNER, "!status", "topic")
    await rig.turns(3)
    await until_true(lambda: rig.posts("topic")[-1].startswith("FAKE_OK"))
    assert "THE ANSWER" in rig.posts("topic") and rig.server.reloads == [sid]


LISTED, LEFT = "_mcpServerStatus_list", "_thread_unsubscribe"


@pytest.mark.parametrize("asked", [LISTED, LEFT])
@pytest.mark.parametrize(
    "nth, fails",  # before the resume with the configuration, or after it
    [(1, ""), (1, "a terminal"), (1, "the resume"), (2, ""), (2, "a terminal")],
)
async def test_a_turn_that_ends_as_its_reopen_fails_keeps_its_answer(
    restarts, monkeypatch, asked, nth, fails
):
    """The turn over the upgrade gave its answer while the bridge was away, and ends as the bridge
    reads the mark or leaves the thread, whose reopen then fails: refused, for a terminal there or
    since it was still running, or by Codex. Told of the end alone, the topic showed no answer for
    good, or read idle though its session was still to be reopened (Codex on #1798)."""
    rig = await restarts("codex")
    sid = await before_the_upgrade(rig)
    fake, thread = rig.server, rig.server.threads[sid]
    fake.hold = True
    rig.fake.post_as(OWNER, "@**Test Bot** a long proof", "topic")
    await until_true(lambda: rig.store().rows("sessions")[0]["state"] == "running")
    await rig.stop()
    fake.hold = False
    if fails == "a terminal":
        fake.attached.add(sid)
    real, times, resume = getattr(fake, asked), [], fake._thread_resume

    async def handle(params):
        times.append(1)
        if len(times) == nth:
            *_, end = fake._completion(thread, thread["turns"][-1], "completed", "THE ANSWER")
            await fake._send(end)
        return await real(params)

    async def overloaded(params):
        if fails == "the resume" and times == [1]:
            times.append(1)
            raise RpcFailure(-32001, "Server overloaded; retry later.")
        return await resume(params)

    monkeypatch.setattr(fake, asked, handle)
    monkeypatch.setattr(fake, "_thread_resume", overloaded)
    await rig.start()
    if refused := bool(fails) or nth == 2:
        await until_true(lambda: rig.store().rows("sessions")[0]["state"] == "error")
        rig.fake.post_as(OWNER, "@**Test Bot** and then?", "topic")
        await until_true(lambda: rig.posts("topic")[-1].endswith("use !status to retry."))
        fake.attached.clear()
        rig.fake.post_as(OWNER, "!status", "topic")
    await rig.turns(2 + refused)
    posts = rig.posts("topic")
    assert posts.count("THE ANSWER") == 1 and "(no final message)" not in posts


@pytest.mark.parametrize(
    "stays, begins", [(False, [LISTED]), *((True, n * [x]) for n in (1, 2) for x in (LISTED, LEFT))]
)
async def test_a_terminals_turn_the_bridge_left_is_not_shown_running(
    restarts, monkeypatch, stays, begins
):
    """A terminal that loaded the thread while the bridge was away begins a turn there as the
    bridge reads the load's mark, or leaves the thread, the first time or the second, and ends it
    once the bridge has left (Codex round 1 of #1798): the bridge heard of its start alone, and the
    topic stayed on "Working"."""
    rig = await restarts("codex")
    (sid,), _ = await earlier_run(rig, ("topic",))
    fake, thread = rig.server, rig.server.threads[sid]
    await terminals(fake, sid, told=False, stays=stays)
    theirs = {"id": "t9", "status": "inProgress", "items": [], "started": 0}
    asked = []

    def watch(name):
        real = getattr(fake, name)

        async def handle(params):
            asked.append(name)
            if asked.count(name) == len(begins) and name == begins[0]:
                thread["turns"].append(theirs)
                started = fake._note("turn/started", threadId=sid, turn=fake._turn_json(theirs))
                await fake._send(started)
            answer = await real(params)
            if name == LEFT and theirs in thread["turns"]:
                fake._completion(thread, theirs, "completed", "theirs")
            return answer

        monkeypatch.setattr(fake, name, handle)

    watch(LISTED)
    watch(LEFT)
    runtime = await rig.start()
    (actor,) = runtime.bridges[0].actors.values()
    if stays:
        await until_true(lambda: actor.row["state"] == "error")
    else:
        await recovered(runtime)
    await until_true(actor.inbox.empty)
    assert theirs["status"] == "completed" and len(runtime.store.rows("turns")) == 1
    assert not [post for post in rig.posts("topic") if "via terminal" in post]


async def test_a_reopen_cut_by_the_daemons_restart_is_the_next_rounds(restarts, monkeypatch):
    """Seen on the test VM at each restart of the daemon with the bridge up (#1794, criterion 5):
    a reopen whose request is sent as the connection ends, before the reader has said so, failed
    with websockets' `ConnectionClosedError`, its session went to `error`, and the notice of a
    message held for it said "needs recovery" until the reconnect's round answered it."""
    monkeypatch.setattr(codex.random, "uniform", lambda low, high: 0.01)  # the reconnect's pause
    rig = await restarts("codex")
    (sid,), _ = await earlier_run(rig, ("topic",))
    rig.fake.post_as(OWNER, "@**Test Bot** what did I ask?", "topic")
    real, cut = CodexRpc.call, []

    async def call(self, method, params, **kwargs):
        if method == "thread/read" and not cut:
            (actor,) = rig.runtime.bridges[0].actors.values()
            await until_true(lambda: rig.store().held(actor.row["id"]) and actor.inbox.empty())
            cut.append(params["threadId"])
            socket = self.socket

            async def send(payload):
                await socket.close()
                raise ConnectionClosedError(None, None)

            monkeypatch.setattr(socket, "send", send)
        return await real(self, method, params, **kwargs)

    monkeypatch.setattr(CodexRpc, "call", call)
    states, notes = [], []
    runtime = await rig.start()
    (actor,) = runtime.bridges[0].actors.values()
    set_state, edit = actor.state, actor.poster.edit

    def state(**fields):
        states.append(fields.get("state"))
        set_state(**fields)

    async def edited(message_id, text, *args, **kwargs):
        notes.append(text)
        return await edit(message_id, text, *args, **kwargs)

    monkeypatch.setattr(actor, "state", state)
    monkeypatch.setattr(actor.poster, "edit", edited)
    await rig.turns(2)
    assert cut == [sid] and rig.posts("topic")[-1] == "FAKE_OK 2"
    assert "error" not in states and not [n for n in notes if "needs recovery" in n]
