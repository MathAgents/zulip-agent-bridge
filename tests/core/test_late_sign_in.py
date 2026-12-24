"""A turn that answered, then failed on sign-in, end to end offline (#1329; SPEC §4.6, §9.7):
`BotBridge` on the fake Zulip, with Claude on `fake_claude.py`, steering on and off, and Codex on
`FakeAppServer`, in `test_fork.py`'s rig. The answer is posted as any answer is, then the
login line in a message of its own, with the turn's one mention of the owner; nothing of the
error reaches Zulip, and no "turn failed" ping follows. Nor the store's files, its log
included, nor the bridge's log lines (#1382)."""

from __future__ import annotations

import json
import logging

import pytest
from test_fork import OWNER, make_rig, parent  # noqa: F401 - make_rig is the rig fixture

from claude_recordings import recording
from zab.core.commands import login_required
from zab.render.redact import redact_secrets
from zab.testing import fake_claude as fc
from zab.zulip.client import ZulipError

pytestmark = pytest.mark.integration
RECORDING = recording("subagent_background_quick", "2.1.311")
DECOYS = ("decoy.participant@example.org", "sk-ant-oat01-DECOYTOKEN", "code=DECOYCODE")
SIGN_IN_LOST = (
    "Please run /login · API Error: 401 OAuth token revoked for decoy.participant@example.org "
    "(sk-ant-oat01-DECOYTOKEN); sign in at https://claude.ai/oauth/authorize?code=DECOYCODE"
)


def later_loop_fails(path) -> str:
    """The 2.1.311 recording of a background sub-agent, cut at the `init` of the loop that the
    sub-agent's notification starts, then the CLI's answer to a sign-in that stopped working,
    written to `path`. The first loop's answer, which the participant hasn't seen."""
    records = [json.loads(line) for line in RECORDING.read_text().splitlines()]
    i = [n for n, r in enumerate(records) if (r.get("data") or {}).get("subtype") == "init"][1]
    tail = fc.error_records(records[i]["t"], SIGN_IN_LOST, error="authentication_failed")
    path.write_text("".join(json.dumps(r) + "\n" for r in [*records[: i + 1], *tail]))
    return next(r["data"]["result"] for r in records if r.get("data", {}).get("type") == "result")


@pytest.mark.parametrize(
    ("kind", "steer"),
    [("claude", True), ("claude", False), ("codex", True)],
    ids=["claude-steer", "claude-no-steer", "codex"],
)
async def test_the_answer_before_a_sign_in_failure_is_posted_then_the_login_line(
    make_rig,  # noqa: F811
    monkeypatch,
    tmp_path,
    kind,
    steer,
):
    """Steering on is the fleet's setting; with it off the turn takes the same path since #1271.
    Two turns, the first to set the session up, as in `test_steer_off_results.py`."""
    rig = await make_rig(kind, steer=steer)
    await parent(rig)
    before = set(rig.fake.messages)
    sent = len(rig.fake.requests)
    if kind == "claude":
        answer = later_loop_fails(tmp_path / "late.jsonl")
        monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(tmp_path / "late.jsonl"))
        await rig.say("@**Test Bot** start a sub-agent in the background")
    else:
        answer = "The first half is done. The bound holds up to a million."
        rig.hold(True, monkeypatch)
        await rig.say("@**Test Bot** check the bound")
        await rig.held("check the bound")
        error = {"message": SIGN_IN_LOST, "codexErrorInfo": "unauthorized"}
        await rig.server.fail(rig.row()["native_id"], error, answer)
    turn = (await rig.turns(2))[-1]
    assert turn["state"] == "failed"
    (final,) = json.loads(turn["final_message_ids"])  # the answer, in one part
    shown = rig.fake.messages[final]["content"]
    first = answer.split(". ")[0]  # its first sentence, which the renderer leaves as it is
    assert first in shown and "!login" not in shown, shown
    bot = [
        (mid, m["content"])
        for mid, m in rig.fake.messages.items()
        if mid not in before and m["sender_id"] != OWNER and mid != turn["status_message_id"]
    ]
    assert bot[-2][0] == final  # the line comes right after the answer
    line = bot[-1][1]
    marker = "⚠️ **Bridge** (not " + kind.capitalize() + "): @**"
    assert line.startswith(marker) and line.endswith(f"|{OWNER}** " + login_required(kind))
    assert sum("@**" in content for _, content in bot) == 1  # the turn's one mention
    assert rig.fake.messages[turn["status_message_id"]]["content"].startswith("❌ **Failed**")
    assert not any("turn failed" in content for _, content in bot)  # no second failure ping
    out = json.dumps(rig.fake.requests[sent:], default=str)  # every post and edit since
    assert [d for d in DECOYS if d in out] == [] and "/login" not in out


#: An account's e-mail and a login URL's code, made up, as a sign-in error could carry them;
#: redaction leaves both (SPEC §11.6 has no rule for either), so the store can't rely on it
LEFT = ("zab-decoy-1382@example.org", "DECOY1382CODE")
LOST = (
    "OAuth token revoked for zab-decoy-1382@example.org · Please run /login · "
    "https://login.example.org/oauth/callback?code=DECOY1382CODE"
)


def sign_in_lost(path, shape: str) -> None:
    """The 2.1.311 recording cut at the second loop's `init`, as above, then a sign-in that
    stopped working, its text in every place stream-json has for it, written to `path`: the
    API-error message, the failed `result` and stderr (`api-error`, the CLI's own shape, as
    recorded in the `error` fixture); without the `result` (`no-result`); the failed
    `result` alone (`result-only`)."""
    records = [json.loads(line) for line in RECORDING.read_text().splitlines()]
    i = [n for n, r in enumerate(records) if (r.get("data") or {}).get("subtype") == "init"][1]
    message, result, end = fc.error_records(records[i]["t"], LOST, error="authentication_failed")
    stderr = {"kind": "stderr", "t": end["t"], "line": LOST}
    tail = {"api-error": [message, result], "no-result": [message], "result-only": [result]}
    lines = [*records[: i + 1], *tail[shape], stderr, end]
    path.write_text("".join(json.dumps(r) + "\n" for r in lines))


@pytest.mark.parametrize(
    ("kind", "shape", "steer"),
    [
        ("claude", "api-error", True),
        ("claude", "no-result", False),
        ("claude", "result-only", True),
        ("codex", "", True),
    ],
    ids=["claude-api-error", "claude-no-result", "claude-result-only", "codex"],
)
async def test_nothing_of_a_sign_in_error_reaches_the_stores_files(
    make_rig,  # noqa: F811
    monkeypatch,
    tmp_path,
    caplog,
    kind,
    shape,
    steer,
):
    """#1382 (SPEC §1.2, §6.3, §12): a sign-in failure's text, in each place either CLI puts
    it (Codex: the `error` notification's and the turn's `error`, `message` and
    `additionalDetails`), reaches neither `zab.db` nor its write-ahead log once the turn has
    settled, nor a log line of the bridge's. Before, `completion:{turn}` kept the error's
    redacted message while the answer's delivery waited, and the log kept it after (six
    copies here). Each shape takes its own path through the Claude parser to the error; the
    exit without a `result` runs with steering off, as the fake, with stdin open, waits for
    its end where the CLI would exit."""
    assert all(d in redact_secrets(LOST) for d in LEFT)
    caplog.set_level(logging.DEBUG)
    rig = await make_rig(kind, steer=steer)
    await parent(rig)
    if kind == "claude":
        sign_in_lost(tmp_path / "late.jsonl", shape)
        monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(tmp_path / "late.jsonl"))
        await rig.say("@**Test Bot** start a sub-agent in the background")
    else:
        rig.hold(True, monkeypatch)
        await rig.say("@**Test Bot** check the bound")
        await rig.held("check the bound")
        error = {"message": LOST, "codexErrorInfo": "unauthorized", "additionalDetails": LOST}
        await rig.server.fail(rig.row()["native_id"], error, "The first half is done.")
    turn = (await rig.turns(2))[-1]
    assert turn["state"] == "failed"
    last = max(rig.fake.messages.values(), key=lambda m: m["id"])
    assert last["content"].endswith(login_required(kind))  # the AUTH branch's line
    state = tmp_path / "state"
    wal = (state / "zab.db-wal").read_bytes()
    assert len(wal) > 32  # the turns' writes, in frames no checkpoint has taken yet
    files = (state / "zab.db").read_bytes() + wal
    assert [d for d in LEFT if d.encode() in files] == []
    logged = json.dumps([vars(r) for r in caplog.records], default=str)
    sent = json.dumps(rig.fake.requests, default=str)
    assert [d for d in LEFT if d in logged or d in sent] == []


@pytest.mark.parametrize("refused", ["answer", "line"])
@pytest.mark.parametrize("kind", ["claude", "codex"])
async def test_a_retried_delivery_keeps_and_posts_nothing_of_a_sign_in_error(
    make_rig,  # noqa: F811
    monkeypatch,
    tmp_path,
    caplog,
    kind,
    refused,
):
    """#1385 (SPEC §6.3, §12): Zulip refuses the answer of a turn that then failed on sign-in,
    or the login line after it, so the turn waits with its parts kept (`answer_parts:`). The
    retry (`redeliver`, as when Zulip answers again) posts what is left, each once: the
    answer, then the line, or the line alone. The error's text, in each place either CLI puts
    it (`sign_in_lost`'s `api-error`; Codex's `message` and `additionalDetails`), is in
    neither the parts kept, the store's files, a log line of the bridge's, nor a request to
    Zulip, while the turn waits or after it settles."""
    caplog.set_level(logging.DEBUG)
    rig = await make_rig(kind)
    await parent(rig)
    (actor,) = rig.bridge.actors.values()
    original = actor.post

    async def post(content, *args):  # refused once, as by Zulip's 502 while it restarts
        if target in content:
            actor.post = original
            raise ZulipError("SERVER_ERROR", 502)
        return await original(content, *args)

    if kind == "claude":
        sign_in_lost(tmp_path / "late.jsonl", "api-error")
        records = [json.loads(line) for line in RECORDING.read_text().splitlines()]
        answer = next(r["data"]["result"] for r in records if r.get("data", {}).get("result"))
        monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(tmp_path / "late.jsonl"))
    else:
        answer = "The first half is done. The bound holds up to a million."
        rig.hold(True, monkeypatch)
    first = answer.split(". ")[0]  # which the renderer leaves as it is
    target = first if refused == "answer" else login_required(kind)
    actor.post = post
    await rig.say("@**Test Bot** check the bound")
    if kind == "codex":
        await rig.held("check the bound")
        error = {"message": LOST, "codexErrorInfo": "unauthorized", "additionalDetails": LOST}
        await rig.server.fail(rig.row()["native_id"], error, answer)
    session = rig.row()["id"]
    pending = await rig.until(
        lambda: rig.store.rows("turns", session_id=session, state="delivery_pending"), "a wait"
    )
    kept = rig.store.get(f"answer_parts:{pending[0]['id']}")
    assert kept["answered"] and first in kept["parts"][0]
    state = tmp_path / "state"
    for _ in ("waiting", "settled"):
        files = b"".join((state / n).read_bytes() for n in ("zab.db", "zab.db-wal"))
        logged = json.dumps([vars(r) for r in caplog.records], default=str)
        sent = json.dumps(rig.fake.requests, default=str)
        assert [d for d in LEFT if d.encode() in files or d in logged or d in sent] == []
        if rig.bridge.retry_deliveries():
            turn = (await rig.turns(2))[-1]
    assert turn["state"] == "failed" and rig.store.get(f"answer_parts:{turn['id']}") is None
    posts = rig.posts("topic")
    assert sum(first in p for p in posts) == 1
    assert sum(p.endswith(login_required(kind)) for p in posts) == 1
    assert posts[-1].endswith(login_required(kind))
