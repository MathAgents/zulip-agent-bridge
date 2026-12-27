from unittest.mock import AsyncMock

import pytest

from zab.backends import codex
from zab.backends.codex import CodexBackend, identity_config
from zab.backends.codex_rpc import RpcError
from zab.config import BackendConfig
from zab.core import types as t

pytestmark = pytest.mark.contract


def backend():
    b = CodexBackend("c", BackendConfig(kind="codex", codex_home="/isolated"))
    b.rpc = AsyncMock()
    b.rpc.up = True
    # Environment-policy RPCs are exercised separately in test_codex_identity.
    b._identity_config = AsyncMock(side_effect=identity_config)
    return b


def has_mark(params):
    """The answer to whether a thread's load has a mark (`load_mark`, #1794): it has."""
    return {"data": [{"name": params["serverName"]}]}


def answers(*results):
    """The scripted answers in turn, those to `has_mark`'s question beside them."""
    rest = iter(results)

    async def call(method, params, **_):
        return has_mark(params) if method == "mcpServerStatus/list" else next(rest)

    return call


def loaded(status="idle"):
    """`thread/read` of a thread the app-server holds loaded: `open_session` resumes it (#632)."""
    flags = {"activeFlags": []} if status == "active" else {}
    return {"thread": {"id": "s", "cwd": "/repo", "status": {"type": status, **flags}}}


async def test_create_and_steer_use_verified_fields():
    b = backend()
    b.rpc.call.side_effect = [
        {"thread": {"id": "s", "cwd": "/repo"}, "model": "m"},
        {},
        {"turn": {"id": "t"}},
        {},
    ]
    info = await b.create_session(
        t.SessionSpec(
            cwd="/repo",
            name="topic",
            context_prompt="context",
            settings=t.SessionSettings(approval="never"),
        )
    )
    assert info.native_id == "s"
    assert b.rpc.call.call_args_list[0].args[1]["developerInstructions"] == "context"
    assert await b.start_turn("s", t.UserInput(text="hello", client_id="one")) == "t"
    await b.steer("s", "t", t.UserInput(text="update", client_id="two"))
    assert b.rpc.call.call_args.args[1]["expectedTurnId"] == "t"
    b.rpc.call.side_effect = RpcError({"code": -1, "message": "cannot steer"})
    with pytest.raises(t.SteerRejected):
        await b.steer("s", "t", t.UserInput(text="late", client_id="three"))


DECLINED = {"result": {"decision": "decline"}}
UNSUPPORTED = {"error": {"code": -32601, "message": "not supported by zab"}}


@pytest.mark.parametrize(
    "method,answer",
    [
        ("item/commandExecution/requestApproval", DECLINED),
        ("item/fileChange/requestApproval", DECLINED),
        ("item/tool/requestUserInput", UNSUPPORTED),
    ],
)
async def test_a_request_of_an_own_turn_is_declined_and_no_other(method, answer, caplog):
    """SPEC §7.6, §8.5 (#1520): with a journal line, which has neither the command nor the
    request's words, and a Notice that says who is speaking. Nothing failed for the user, so it
    is information (🔧, issue #677). A terminal's turn asks in its terminal."""
    b = backend()
    params = {"threadId": "s", "turnId": "t", "command": "touch decoy", "reason": "decoy"}
    message = {"id": 7, "method": method, "params": params}
    await b._asked(message)
    assert b.queue.empty() and not caplog.records
    b.rpc.send.assert_not_called()
    b.own_turns.add(("s", "t"))
    await b._asked(message)
    b.rpc.send.assert_awaited_once_with({"id": 7, **answer})
    notice = b.queue.get_nowait()
    assert isinstance(notice, t.Notice) and notice.level == "info" and b.queue.empty()
    assert notice.message == (
        f"Codex asked for something the bridge can't do from Zulip (` {method} `), so the bridge "
        "declined it. Codex was told and can carry on."
    )
    (line,) = caplog.records
    assert (line.levelname, line.getMessage(), line.session) == (
        "WARNING",
        f"Codex asked ({method}) in a turn of the bridge's: declined",
        "s",
    )
    assert "decoy" not in caplog.text


async def test_a_turn_whose_early_request_cannot_be_declined_has_started(caplog):
    """Codex round 3 on #1727: a request that came before the answer to `turn/start` is declined
    after it. A connection lost there must not fail the start, or the prompt would be sent again."""
    b = backend()
    b.settings["s"], b.checked["s"] = t.SessionSettings(approval="never"), None

    async def call(method, params, **_):
        early = {"id": 7, "method": "item/fileChange/requestApproval"}
        await b._asked(early | {"params": {"threadId": "s", "turnId": "t"}})
        return {"turn": {"id": "t"}}

    b.rpc.call.side_effect = call
    b.rpc.send.side_effect = t.BackendUnavailable("Codex disconnected")
    assert await b.start_turn("s", t.UserInput(text="hello", client_id="one")) == "t"
    b.rpc.send.assert_awaited_once()
    assert ("s", "t") in b.own_turns and not b.pending_requests and b.queue.empty()
    assert [x.getMessage() for x in caplog.records] == [
        "Declining a request failed: BackendUnavailable"
    ]


@pytest.mark.parametrize("context", ["", "Bridge owner boundary"])
async def test_resume_gets_summary_and_active_turn(context):
    b = backend()
    b.rpc.call.side_effect = answers(
        loaded("active"),
        {"data": []},  # not loaded by another client: its off identity can be applied
        {"thread": {"id": "s", "cwd": "/repo"}},
        {
            "data": [
                {
                    "id": "running",
                    "status": "inProgress",
                    "items": [
                        {
                            "id": "u",
                            "type": "userMessage",
                            "content": [{"type": "text", "text": "latest question"}],
                        }
                    ],
                },
                {
                    "id": "done",
                    "status": "completed",
                    "items": [{"type": "agentMessage", "text": "answer"}],
                },
            ]
        },
    )
    info = await b.open_session(
        "s", t.SessionSpec(cwd="/repo", name="topic", context_prompt=context)
    )
    resume_params = b.rpc.call.call_args_list[2].args[1]
    if context:
        assert resume_params["developerInstructions"] == context
    else:
        assert "developerInstructions" not in resume_params
    assert info.active_turn_id == "running"
    assert info.preview == "latest question"
    assert info.last_turn.final_text == "answer"
    assert b.rpc.call.call_args_list[2].args[1]["excludeTurns"] is True


async def test_unavailable_backend_start_does_not_raise(tmp_path):
    b = CodexBackend("c", BackendConfig(kind="codex", codex_home=str(tmp_path)))
    await b.start()
    try:
        with pytest.raises(t.BackendUnavailable):
            await b.list_sessions(None)
    finally:
        await b.close()


@pytest.mark.parametrize("steer", [False, True])
async def test_attach_context_reaches_first_accepted_input_only(steer):
    b = backend()
    b.rpc.call.side_effect = answers(
        {"data": []},  # the thread is cold; its off identity can be applied
        {"thread": {"id": "s", "cwd": "/repo"}},
        {"data": []},
    )
    # the resume, at the open of a loaded thread or the next use of an unloaded one (#632)
    await b._resume(
        "s",
        t.SessionSpec(
            cwd="/repo",
            name="topic",
            context_prompt="Bridge context",
            settings=t.SessionSettings(approval="never"),
        ),
    )
    turn_input = t.UserInput(text="continue", client_id="one")

    async def submit():
        if steer:
            return await b.steer("s", "t", turn_input)
        return await b.start_turn("s", turn_input)

    b.rpc.call.side_effect = RpcError({"code": -1, "message": "not accepted"})
    with pytest.raises(t.SteerRejected if steer else RpcError):
        await submit()
    b.rpc.call.side_effect = None
    b.rpc.call.return_value = {"turn": {"id": "t"}}
    await submit()
    assert b.rpc.call.call_args.args[1]["input"][0]["text"] == (
        "<zab-context>\nBridge context\n</zab-context>\n\ncontinue"
    )
    assert turn_input.text == "continue"
    await submit()
    assert b.rpc.call.call_args.args[1]["input"][0]["text"] == "continue"


async def test_updated_settings_survive_closed_thread_reopen():
    b = backend()
    b.specs["s"] = t.SessionSpec(
        cwd="/repo", name="topic", settings=t.SessionSettings(approval="never", model="old")
    )
    await b.update_settings("s", t.SessionSettings(approval="never", model="new"))
    b.mapper.closed.add("s")
    b.rpc.call.side_effect = answers(
        {"data": []},  # not loaded by another client meanwhile (#632)
        {"thread": {"id": "s", "cwd": "/repo"}},
        {"data": []},
        {"turn": {"id": "t"}},
    )
    await b.start_turn("s", t.UserInput(text="continue", client_id="one"))
    assert b.rpc.call.call_args.args[1]["model"] == "new"


@pytest.mark.parametrize("signed_in", [True, False])
async def test_doctor_warns_on_versions_and_duplicate_processes(monkeypatch, signed_in):
    from types import SimpleNamespace

    monkeypatch.setenv("OPENAI_API_KEY", "decoy")
    backend = CodexBackend("test", BackendConfig(kind="codex", codex_home="/isolated"))
    backend._call = AsyncMock(return_value={"account": {"type": "chatgpt"} if signed_in else None})
    outputs = iter([b"codex-cli 0.0.0\n", b"2\n"])

    async def spawn(*argv, **kwargs):
        assert kwargs["env"]["CODEX_HOME"] == "/isolated"
        assert "OPENAI_API_KEY" not in kwargs["env"]
        return SimpleNamespace(
            returncode=0, communicate=AsyncMock(return_value=(next(outputs), b""))
        )

    monkeypatch.setattr("zab.backends.codex.asyncio.create_subprocess_exec", spawn)
    checks = {c.name: c for c in await backend.doctor()}
    assert checks["codex:login"].ok is signed_in
    assert checks["codex:login"].detail == (
        "signed in" if signed_in else "not signed in: send !login to this bot in a direct message"
    )
    assert checks["codex:version"].ok and checks["codex:version"].warning
    assert checks["codex:daemons"].warning


@pytest.mark.parametrize(
    "mode,kind",
    [
        ("read-only", "readOnly"),
        ("workspace-write", "workspaceWrite"),
        ("danger-full-access", "dangerFullAccess"),
    ],
)
async def test_next_turn_applies_updated_sandbox(mode, kind):
    b = backend()
    b.checked["s"] = None
    await b.update_settings("s", t.SessionSettings(approval="never", sandbox=mode))
    b.rpc.call.return_value = {"turn": {"id": "t"}}
    await b.start_turn("s", t.UserInput(text="hello", client_id="one"))
    policy = b.rpc.call.call_args.args[1]["sandboxPolicy"]
    assert policy == {"type": kind}


async def test_resume_restores_only_persisted_owned_turns():
    b = backend()
    b.rpc.call.side_effect = answers(
        loaded("active"),
        {"data": []},  # not loaded by another client: its off identity can be applied
        {"thread": {"id": "s", "cwd": "/repo"}},
        {"data": [{"id": "external", "status": "inProgress"}]},
    )
    await b.open_session(
        "s",
        t.SessionSpec(
            cwd="/repo",
            name="topic",
            settings=t.SessionSettings(extra={"owned_turn_ids": ["owned"]}),
        ),
    )
    assert ("s", "owned") in b.own_turns
    assert ("s", "external") not in b.own_turns


@pytest.mark.parametrize("succeeds", [True, False])
async def test_requests_during_a_start_are_declined_for_the_confirmed_turn_only(succeeds):
    b = backend()
    b.settings["s"], b.checked["s"] = t.SessionSettings(approval="never"), None

    async def call(*args, **_):
        for tid in ("external", "owned"):
            await b._asked(
                {
                    "id": tid,
                    "method": "item/commandExecution/requestApproval",
                    "params": {"threadId": "s", "turnId": tid, "command": "true"},
                }
            )
        assert b.queue.empty()
        b.rpc.send.assert_not_awaited()
        if not succeeds:
            raise RpcError({"code": -1, "message": "start failed"})
        return {"turn": {"id": "owned"}}

    b.rpc.call.side_effect = call
    if succeeds:
        await b.start_turn("s", t.UserInput(text="hi", client_id="one"))
        assert isinstance(b.queue.get_nowait(), t.Notice)
        b.rpc.send.assert_awaited_once_with({"id": "owned", **DECLINED})
    else:
        with pytest.raises(RpcError):
            await b.start_turn("s", t.UserInput(text="hi", client_id="one"))
        b.rpc.send.assert_not_awaited()
    assert b.queue.empty()
    assert not b.pending_requests


@pytest.mark.parametrize("notification", [None, "turn/started", "turn/completed"])
async def test_resume_reconciles_stale_active_without_overwriting_new_notifications(notification):
    b = backend()
    b.mapper.active["s"] = "old"

    async def call(method, params):
        if method == "thread/read":
            return loaded("active")
        if method == "thread/resume":
            return {"thread": {"id": "s", "cwd": "/repo"}}
        if method == "mcpServerStatus/list":
            return has_mark(params)
        if notification:
            b.mapper.notification(
                notification,
                {
                    "threadId": "s",
                    "turn": {"id": "new", "status": "completed"},
                },
            )
        # The list snapshot predates a notification delivered during this lookup.
        return {"data": [{"id": "old", "status": "inProgress"}] if notification else []}

    b.rpc.call.side_effect = call
    info = await b.open_session("s", t.SessionSpec(cwd="/repo", name="topic"))
    expected = "new" if notification == "turn/started" else None
    assert info.active_turn_id == b.mapper.active.get("s") == expected
    if expected is None:
        b.rpc.call.reset_mock()
        await b.interrupt("s")
        # no `turn/interrupt` for the stale turn; `!stop` still looks for sub-agents (#660)
        assert "turn/interrupt" not in [c.args[0] for c in b.rpc.call.await_args_list]


def notify(b, *messages):
    for method, params in messages:
        b.mapper.notification(method, {"threadId": "s", **params})


ANSWER = (
    "item/completed",
    {"turnId": "t1", "item": {"id": "m", "type": "agentMessage", "text": "A"}},
)
DONE = ("turn/completed", {"turn": {"id": "t1", "status": "completed"}})


async def test_resume_reports_a_turn_that_completed_after_the_list_was_read():
    """#306: the server read the list while t1 ran, and its turn/completed was handled before
    open_session resumed. The list shows t1 running; the stream saw it complete. Report t1
    with its answer, or recovery ends it as "no longer active" and drops the answer."""
    b = backend()
    notify(b, ("turn/started", {"turn": {"id": "t1"}}))

    async def call(method, params):
        if method == "thread/read":
            return loaded("active")
        if method == "thread/loaded/list":
            return {"data": []}
        if method == "thread/resume":
            return {"thread": {"id": "s", "cwd": "/repo"}}
        if method == "mcpServerStatus/list":
            return has_mark(params)
        notify(b, ANSWER, DONE)
        return {
            "data": [
                {"id": "t1", "status": "inProgress", "items": []},
                {"id": "t0", "status": "completed", "items": []},
            ]
        }

    b.rpc.call.side_effect = call
    info = await b.open_session("s", t.SessionSpec(cwd="/repo", name="topic"))
    assert info.active_turn_id is None
    assert info.last_turn == t.TurnSummary(
        turn_id="t1", status=t.TurnStatus.COMPLETED, final_text="A"
    )


async def test_resume_keeps_the_lists_last_turn_over_an_older_completion():
    """A completion the stream saw before the call is older than the list: t2 and t3 ran
    while zab was away, and t3 starts during the call. The list's t2 stands, not t1."""
    b = backend()
    notify(b, ("turn/started", {"turn": {"id": "t1"}}), ANSWER, DONE)

    async def call(method, params):
        if method == "thread/read":
            return loaded("active")
        if method == "thread/loaded/list":
            return {"data": []}
        if method == "thread/resume":
            return {"thread": {"id": "s", "cwd": "/repo"}}
        if method == "mcpServerStatus/list":
            return has_mark(params)
        notify(b, ("turn/started", {"turn": {"id": "t3"}}))
        items = [{"type": "agentMessage", "text": "B"}]
        return {"data": [{"id": "t2", "status": "completed", "items": items}]}

    b.rpc.call.side_effect = call
    info = await b.open_session("s", t.SessionSpec(cwd="/repo", name="topic"))
    assert info.active_turn_id == "t3"
    assert (info.last_turn.turn_id, info.last_turn.final_text) == ("t2", "B")


async def test_the_thread_list_is_read_in_pages_to_its_limit():
    """#1777: `!attach` looks through more threads than one page holds."""
    b = backend()
    asked = []

    async def call(method, params):
        assert method == "thread/list" and params["cwd"] is None
        start = int(params.get("cursor", 0))
        asked.append((start, params["limit"]))
        end = min(start + params["limit"], 250)
        data = [{"id": f"s{n}", "cwd": "/repo"} for n in range(start, end)]
        return {"data": data, "nextCursor": str(end) if end < 250 else None}

    b.rpc.call.side_effect = call
    for limit, pages in (
        (20, [(0, 20)]),
        (120, [(0, 100), (100, 20)]),
        (1000, [(0, 100), (100, 100), (200, 100)]),
    ):
        asked.clear()
        listed = [info.native_id for info in await b.list_sessions(None, limit)]
        assert listed == [f"s{n}" for n in range(min(limit, 250))] and asked == pages


async def test_lookup_reads_metadata_without_resuming_and_refuses_unknown_ids():
    b = backend()
    b.rpc.call.return_value = {"thread": {"id": "s", "cwd": "/native"}}
    info = await b.lookup_session("s")
    assert info.native_id == "s" and info.cwd == "/native"
    b.rpc.call.assert_awaited_once_with("thread/read", {"threadId": "s", "includeTurns": False})
    for message in ("thread not loaded: missing", "invalid thread id: malformed"):
        b.rpc.call.side_effect = RpcError({"code": -32600, "message": message})
        assert await b.lookup_session("missing") is None
    b.rpc.call.side_effect = RpcError({"code": -32603, "message": "backend failure"})
    with pytest.raises(RpcError):
        await b.lookup_session("s")


@pytest.mark.parametrize(
    "turn, status, pages",
    [("t9", None, 1), ("t8", "failed", 1), ("t2", "completed", 3), ("x", None, 4)],
)
async def test_lookup_of_a_turn_reads_the_list_until_it_comes(monkeypatch, turn, status, pages):
    """SPEC §7.8.1, #1802: one that runs, one that ended, an old one, and one that isn't there. A
    list that can't be read is no answer."""
    monkeypatch.setattr(codex, "THREAD_PAGE", 3)
    b, asked = backend(), []

    async def call(method, params):
        if method == "thread/read":
            return {"thread": {"id": "s", "cwd": "/native"}}
        assert method == "thread/turns/list" and params["threadId"] == "s"
        assert (params["limit"], params["sortDirection"]) == (3, "desc")
        asked.append(start := int(params.get("cursor", 0)))
        ids = range(9 - start, max(6 - start, -1), -1)
        states = {9: "inProgress", 8: "failed"}
        data = [{"id": f"t{n}", "items": [], "status": states.get(n, "completed")} for n in ids]
        return {"data": data, "nextCursor": str(start + 3) if start < 9 else None}

    b.rpc.call.side_effect = call
    info = await b.lookup_session("s", turn)
    assert asked == [0, 3, 6, 9][:pages]
    assert b.rpc.call.await_count == pages + 1  # the status again for one listed interrupted alone
    assert info.active_turn_id == (turn if turn == "t9" else None)
    assert (info.last_turn and (info.last_turn.turn_id, info.last_turn.status)) == (
        (turn, status) if status else None
    )
    b.rpc.call.side_effect = [
        {"thread": {"id": "s", "cwd": "/native"}},
        RpcError({"code": -32603, "message": "failed to read thread"}),
    ]
    with pytest.raises(RpcError):
        await b.lookup_session("s", turn)
