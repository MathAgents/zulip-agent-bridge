"""A turn that answered, then failed on sign-in (#1329; SPEC §4.6, §9.7). The backends'
`TurnCompleted` is `FAILED`/`AUTH` and its `final_text` is the agent's own text so far, which the
core posts before the login line; nothing of the error's text is in it, nor in any other event.

The sign-in error's text below carries decoys a real one could: an account e-mail, a token
fragment and a URL with a code. Claude Code makes every `authentication_failed` message an
API-error message (`error`, `is_api_error_message`; 2.1.337's bundle, DECISIONS 2026-12-07),
in the shape of the recorded `error` fixture. For Codex what is shown is the backend's part:
it takes the error from the `error` notification and the turn's `error`, and `final_text`
from `agentMessage` items alone. `FakeAppServer.fail` sends them in the shapes of the schemas
the test checks them against (`CHECKED`: the pin's, 0.177.3, and any newer one committed);
0.157.1's and 0.169.1's take them too. That Codex itself never writes a sign-in error into an agent
message is neither recorded nor read in its source (Codex round 4 on #1366)."""

from __future__ import annotations

import asyncio
import itertools
import json
from dataclasses import asdict, replace

import pytest

from backends.codex_schemas import CHECKED, validator
from claude_recordings import recording
from zab.backends import claude_stream as cs
from zab.backends.codex import CodexBackend
from zab.config import BackendConfig
from zab.core import types as t
from zab.testing import fake_claude as fc
from zab.testing.fake_codex import FakeAppServer

pytestmark = pytest.mark.contract

DECOYS = ("decoy.participant@example.org", "sk-ant-oat01-DECOYTOKEN", "code=DECOYCODE")
SIGN_IN_LOST = (
    "Please run /login · API Error: 401 OAuth token revoked for decoy.participant@example.org "
    "(sk-ant-oat01-DECOYTOKEN); sign in at https://claude.ai/oauth/authorize?code=DECOYCODE"
)
RECORDING = recording("subagent_background_quick", "2.1.311")


def recording() -> list[dict]:
    return [json.loads(line) for line in RECORDING.read_text().splitlines()]


def stdout(records: list[dict]) -> list[dict]:
    return [r["data"] for r in records if r["kind"] == "stdout"]


def answers() -> list[str]:
    return [o["result"] for o in stdout(recording()) if o.get("type") == "result"]


def leaked(events: list) -> list[str]:
    """The decoys found in `events`, a completion's error aside: the one place they may be."""
    shown = [replace(e, error=None) if isinstance(e, t.TurnCompleted) else e for e in events]
    text = json.dumps([asdict(e) for e in shown], default=str)
    return [d for d in DECOYS if d in text]


def later_loop_fails(at: str, error: str = SIGN_IN_LOST) -> tuple[list[dict], str | None]:
    """The 2.1.311 recording of a background sub-agent, whose notification starts a second
    loop, cut in that loop: at its `init`, or after its text (`at`). Then the CLI's answer to a
    sign-in that stopped working (`error`): the API-error message and the failed `result`, exit
    1. With the loop's own text, if any, which a failed turn keeps."""
    records = recording()
    i = [n for n, r in enumerate(records) if (r.get("data") or {}).get("subtype") == "init"][1]
    text = None
    if at == "text":
        i, text = next(
            (n, block["text"])
            for n, r in enumerate(records[i:], i)
            if (r.get("data") or {}).get("type") == "assistant"
            for block in r["data"]["message"]["content"]
            if block.get("type") == "text"
        )
    tail = fc.error_records(records[i]["t"], error, error="authentication_failed")
    return [*records[: i + 1], *tail], text


@pytest.mark.parametrize(
    ("at", "shape"),
    [
        ("init", "api_error"),  # the CLI's own shape: the message, then the failed result
        ("text", "api_error"),  # the loop said something first: that text is the agent's
        ("init", "result_only"),  # a failed result with no API-error message before it
        ("init", "no_result"),  # the API-error message, then an exit with no result
    ],
)
def test_the_completion_keeps_the_agents_text_never_the_errors(at, shape):
    """Every shape the sign-in error can take in stream-json: the earlier loop's answer is the
    completion's text (with the failing loop's own text, if it had any), and the error's text
    is in the error alone, never in an item, a note or the text."""
    records, own = later_loop_fails(at)
    objects = stdout(records)
    stderr = ""
    if shape == "result_only":
        objects = [o for o in objects if not o.get("is_api_error_message")]
    elif shape == "no_result":
        objects, stderr = objects[:-1], SIGN_IN_LOST
    parser = cs.StreamParser("s", "s:t", multi_result=True)  # as the backend parses every turn
    events = [ev for obj in objects for ev in parser.feed(obj)] + parser.finish(1, stderr)
    done = [e for e in events if isinstance(e, t.TurnCompleted)][-1]  # the one the core gets
    assert done.status is t.TurnStatus.FAILED
    assert done.error is not None and done.error.kind is t.ErrorKind.AUTH
    assert done.final_text == "\n\n".join([answers()[0], *([own] if own else [])])
    assert leaked(events) == []
    assert "/login" not in (done.final_text or "")


#: Sign-in texts that none of `_AUTH_RE`'s words matched before #1439 (#1421's review, N3): a
#: failed `result` alone, with no API-error message and so no `error` code, classified `other`,
#: and its text was posted and kept. The first is 2.1.283's (DECISIONS 2026-10-14) and in
#: 2.1.345's binary; the second is in 2.1.345's binary.
UNMARKED = (
    "Failed to authenticate: OAuth session expired and could not be refreshed",
    "Invalid bearer token",
)


@pytest.mark.parametrize("text", UNMARKED)
def test_a_failed_result_alone_with_a_sign_in_text_is_auth(text):
    """#1439: the result-only shape, the first loop's answer kept, the error `AUTH`."""
    records, _ = later_loop_fails("init", text)
    objects = [o for o in stdout(records) if not o.get("is_api_error_message")]
    parser = cs.StreamParser("s", "s:t", multi_result=True)
    events = [ev for obj in objects for ev in parser.feed(obj)] + parser.finish(1, "")
    done = [e for e in events if isinstance(e, t.TurnCompleted)][-1]
    assert done.status is t.TurnStatus.FAILED and done.final_text == answers()[0]
    assert done.error is not None and done.error.kind is t.ErrorKind.AUTH
    assert cs.classify_error(None, "", text).kind is t.ErrorKind.AUTH  # on stderr alone too


async def test_a_codex_turn_that_fails_on_sign_in_keeps_its_last_agent_message(tmp_path):
    """A turn failed with an `unauthorized` error after an agent message, in the `error`
    notification and the turn's `error` (`FakeAppServer.fail`, checked against the schemas):
    the backend's completion text is the turn's last agent message, and the error's text is
    in its error alone."""
    fake = FakeAppServer(str(tmp_path))
    fake.hold = True
    path = str(tmp_path / "s.sock")
    error = {"message": SIGN_IN_LOST, "codexErrorInfo": "unauthorized"}
    async with fake.serve(path):
        backend = CodexBackend(
            "c", BackendConfig(kind="codex", codex_home=str(tmp_path), socket=path)
        )
        await backend.start()
        try:
            await asyncio.wait_for(backend.ready.wait(), 5)
            spec = t.SessionSpec(
                cwd=str(tmp_path), name="n", settings=t.SessionSettings(approval="never")
            )
            sid = (await backend.create_session(spec)).native_id
            await backend.start_turn(sid, t.UserInput(text="go", client_id="c1"))
            await fake.fail(sid, error, "The first half is done.")
            events = []
            async with asyncio.timeout(5):
                while not isinstance(event := await backend.queue.get(), t.TurnCompleted):
                    events.append(event)
            events.append(event)
        finally:
            await backend.close()
    done = events[-1]
    assert done.status is t.TurnStatus.FAILED
    assert done.error is not None and done.error.kind is t.ErrorKind.AUTH
    assert done.final_text == "The first half is done."
    assert leaked(events) == []
    methods = ("error", "turn/completed")
    sent = [m for d, m in fake.wire if d == "receive" and m.get("method") in methods]
    assert [m["method"] for m in sent] == list(methods)
    for schemas, message in itertools.product(CHECKED, sent):
        validator("ServerNotification", schemas).validate(message)
