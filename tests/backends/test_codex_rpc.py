import asyncio
import gc
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from websockets.asyncio.server import unix_serve

from zab.backends import codex_rpc
from zab.backends.codex_rpc import CodexRpc
from zab.core.types import BackendUnavailable

pytestmark = pytest.mark.contract


async def test_rpc_demultiplexes_requests_and_notifications_without_waiting(tmp_path):
    received = []

    async def handler(ws):
        async for raw in ws:
            message = json.loads(raw)
            received.append(message)
            if message.get("method") == "initialize":
                await ws.send(
                    json.dumps({"id": message["id"], "result": {"codexHome": str(tmp_path)}})
                )
            elif message.get("method") == "account/read":
                await ws.send(
                    json.dumps(
                        {
                            "id": "approval",
                            "method": "item/fileChange/requestApproval",
                            "params": {},
                        }
                    )
                )
                await ws.send(json.dumps({"method": "turn/started", "params": {}}))
                await ws.send(json.dumps({"id": message["id"], "result": {"account": None}}))

    path = str(tmp_path / "rpc.sock")
    async with unix_serve(handler, path):
        rpc = CodexRpc()
        await rpc.connect(home=str(tmp_path), socket=path)
        assert await rpc.call("account/read", {}) == {"account": None}
        assert (await rpc.incoming.get())["id"] == "approval"
        assert (await rpc.incoming.get())["method"] == "turn/started"
        assert received[0]["params"]["capabilities"]["experimentalApi"]
        assert received[1] == {"method": "initialized"}
        for method in ["command/exec", "thread/shellCommand", "process/spawn"]:
            with pytest.raises(ValueError, match="unsupported"):
                await rpc.call(method, {})
        await rpc.close()


async def test_disconnect_fails_pending_requests(tmp_path):
    async def handler(ws):
        message = json.loads(await ws.recv())
        await ws.send(json.dumps({"id": message["id"], "result": {"codexHome": str(tmp_path)}}))
        await ws.recv()
        await ws.recv()
        await ws.close()

    path = str(tmp_path / "rpc.sock")
    async with unix_serve(handler, path):
        rpc = CodexRpc()
        await rpc.connect(home=str(tmp_path), socket=path)
        with pytest.raises(BackendUnavailable):
            await asyncio.wait_for(rpc.call("account/read", {}), 1)
        await rpc.close()


async def test_a_send_that_fails_with_the_connection_leaves_no_unread_error():
    """#1646: the reader ends while a request is being sent, and fails its waiter; the send then
    fails too, so nobody awaits that waiter. asyncio logged "Future exception was never
    retrieved" for it once it was collected. The send fails as the waiter does: Codex is down,
    whichever of the two sees the connection's end first (#1794)."""
    logged, loop = [], asyncio.get_running_loop()
    loop.set_exception_handler(lambda loop, context: logged.append(context["message"]))
    rpc = CodexRpc()

    async def recv():
        raise ConnectionError

    async def send(payload):
        await asyncio.wait({rpc.reader})
        raise ConnectionError

    rpc.socket, rpc.up = SimpleNamespace(recv=recv, send=send), True
    rpc.reader = asyncio.create_task(rpc._read())
    with pytest.raises(BackendUnavailable):
        await rpc.call("account/read", {})
    gc.collect()
    assert not rpc.pending and logged == []


async def test_a_request_past_its_limit_ends_as_a_timeout(monkeypatch):
    """The reviews of #1751 (N4) and #1754 (N5): its waiter is cancelled by then, and to read an
    error off it would raise `CancelledError`, which no caller takes for a failed request."""
    monkeypatch.setattr(codex_rpc, "CALL_TIMEOUT_S", 0.01)
    rpc = CodexRpc()
    rpc.socket, rpc.up = SimpleNamespace(send=AsyncMock()), True
    with pytest.raises(TimeoutError):
        await rpc.call("account/read", {})
    assert not rpc.pending


async def test_close_clears_socket_for_stdio_reconnect():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    rpc = CodexRpc()
    socket = AsyncMock()
    rpc.socket = socket
    await rpc.close()
    socket.close.assert_awaited_once()
    stdin = SimpleNamespace(write=Mock(), drain=AsyncMock())
    rpc.process = SimpleNamespace(stdin=stdin)
    rpc.up = True
    await rpc.send({"method": "initialized"})
    assert json.loads(stdin.write.call_args.args[0]) == {"method": "initialized"}
    socket.send.assert_not_awaited()


async def test_close_passes_on_a_cancellation_of_its_caller():
    """Review of #965: `close()` waits for the reader it cancelled. A cancel of its caller
    meanwhile (`CodexBackend.close()` cancelling `_run`, which closes the connection on its
    way out of a lost one) is no reader's end: swallowed, `_run` went on to reconnect, and
    `CodexBackend.close()` waited for it forever."""
    rpc = CodexRpc()
    unwinding = asyncio.Event()

    async def reader():
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            unwinding.set()
            await asyncio.sleep(0.2)  # a reader slow to unwind
            raise

    rpc.reader = asyncio.create_task(reader())
    await asyncio.sleep(0)
    closing = asyncio.create_task(rpc.close())
    await asyncio.wait_for(unwinding.wait(), 5)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(closing, 5)
    await asyncio.wait_for(asyncio.gather(rpc.reader, return_exceptions=True), 5)
    other = CodexRpc()  # the reader's own cancellation still ends a close() normally
    other.reader = asyncio.create_task(asyncio.sleep(3600))
    await asyncio.wait_for(other.close(), 5)
    assert other.reader is None
