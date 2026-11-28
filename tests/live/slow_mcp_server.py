"""A minimal MCP server over stdio that takes `argv[1]` seconds to answer `initialize`, for
`test_claude_mcp_wait_live.py` (#1095): one tool, `ping`, which answers `pong`.

Newline-delimited JSON-RPC, as Claude Code's stdio client speaks it. Requests other than
`initialize`, `tools/list`, `tools/call` and `ping` get "method not found"; notifications
are ignored.
"""

from __future__ import annotations

import json
import sys
import time

TOOL = {
    "name": "ping",
    "description": "Answers pong.",
    "inputSchema": {"type": "object", "properties": {}},
}


def answer(request_id: object, result: dict | None = None, error: dict | None = None) -> None:
    reply: dict = {"jsonrpc": "2.0", "id": request_id}
    reply.update({"error": error} if error is not None else {"result": result})
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()


def main() -> None:
    delay = float(sys.argv[1]) if len(sys.argv) > 1 else 0.0
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if "id" not in message:  # a notification
            continue
        method, request_id = message.get("method"), message["id"]
        if method == "initialize":
            time.sleep(delay)
            version = message.get("params", {}).get("protocolVersion", "2025-06-18")
            answer(
                request_id,
                {
                    "protocolVersion": version,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "slow", "version": "1"},
                },
            )
        elif method == "tools/list":
            answer(request_id, {"tools": [TOOL]})
        elif method == "tools/call":
            answer(request_id, {"content": [{"type": "text", "text": "pong"}]})
        elif method == "ping":
            answer(request_id, {})
        else:
            answer(request_id, error={"code": -32601, "message": f"no method {method}"})


if __name__ == "__main__":
    main()
