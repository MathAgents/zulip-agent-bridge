"""What kind of error a failed Claude `result` is read as where its text is missing or stderr
says something else (SPEC §7.9, §9.4, §9.10; what #1633 left of #1565).

A lost sign-in must not be read as something to retry, nor an error to retry as a lost sign-in.
No recorded failure has a blank `result`: the streams below are the CLI's shape for an API error
(`fake_claude.error_records`, from the `error` fixture) with the result's text taken out.
"""

from __future__ import annotations

import json

import pytest

from backends.claude_backend_helpers import drain, make_backend
from zab.backends import claude_stream as cs
from zab.backends.claude import run_turn
from zab.core.types import ErrorKind, SessionSpec, TurnCompleted, UserInput
from zab.testing import fake_claude as fc

pytestmark = pytest.mark.contract

HIGH_LOAD = "Opus is experiencing high load, please use /model to switch to Sonnet"
SPEND = "You've hit your monthly spend limit."
#: 2.1.337's text for the 1M context without usage credits (its bundle, read, not run)
LONG_CONTEXT = (
    "API Error: Usage credits required for 1M context · run /model to switch to standard context"
)
TOKEN = "ghp_" + "Z9y8X7w6" * 4 + "V5u4"
ABSENT = object()


def failure(error: str | None, text: str, result, subtype: str = "success") -> list[dict]:
    """The CLI's records for an API error: the message with `error` and `text`, then the failed
    result with `result` as its text, or with none."""
    records = fc.error_records(0.0, text, error=error)
    data = records[1]["data"]
    data["subtype"] = subtype
    if result is ABSENT:
        del data["result"]
    else:
        data["result"] = result
    return records


def turns_error(records: list[dict]):
    """The error of the turn's last completion, the one the core gets."""
    parser = cs.StreamParser("s", "s:t", multi_result=True)
    events = [ev for r in records if r["kind"] == "stdout" for ev in parser.feed(r["data"])]
    return [e for e in events if isinstance(e, TurnCompleted)][-1].error


def said(text: str, role: str = "assistant", **more) -> dict:
    """An ordinary record: the model's answer, or a user text."""
    message = {"id": "m", "model": "claude-opus-5-5", "role": role}
    message["content"] = [{"type": "text", "text": text}]
    return {"kind": "stdout", "t": 0.0, "data": {"type": role, "message": message, **more}}


# ------------------------------------------------------------------------------- a blank result


@pytest.mark.parametrize("result", [ABSENT, "", " \n"], ids=["absent", "empty", "blank"])
@pytest.mark.parametrize(
    ("error", "text", "kind"),
    [
        ("rate_limit", HIGH_LOAD, ErrorKind.NETWORK),  # by its code alone, a usage limit
        ("rate_limit", SPEND, ErrorKind.USAGE_LIMIT),
        # a sign-in failure with no code: `other`, with nothing to say so, before
        (None, "Not logged in · Please run /login", ErrorKind.AUTH),
        ("invalid_request", "Prompt is too long", ErrorKind.CONTEXT_WINDOW),
        ("unknown", "Request failed", ErrorKind.OTHER),
    ],
    ids=["high-load", "spend-limit", "sign-in", "context", "other"],
)
def test_a_blank_result_is_read_from_the_api_errors_text(error, text, kind, result):
    """The kind and the message of a failure whose text is in the API-error message alone."""
    for subtype in ("success", "error_during_execution"):
        info = turns_error(failure(error, text, result, subtype))
        assert (info.kind, info.message) == (kind, text)


MISSING = "There's an issue with the selected model (no-such-model). It may not exist."


@pytest.mark.parametrize("beside", [ABSENT, "", None], ids=["absent", "empty", "text"])
@pytest.mark.parametrize(
    ("error", "text"),
    [("rate_limit", fc.CREDITS_TEXT), ("model_not_found", MISSING)],
    ids=["credits", "missing"],
)
def test_a_model_that_needs_credits_is_named_beside_a_blank_result_too(error, text, beside):
    """N2 of #1677's review: the note says how to pick another model, and the turn's model is
    marked as unavailable, wherever the CLI's sentence stands; of a model that doesn't exist the
    same (the review of #1752, N2). No limit's advice (#1077)."""
    parser = cs.StreamParser("s", "s:t", multi_result=True)
    for record in failure(error, text, text if beside is None else beside):
        if record["kind"] == "stdout":
            parser.feed(record["data"])
    assert parser.info.model_unavailable and parser.info.error.kind is ErrorKind.OTHER
    message = parser.info.error.message
    assert "Pick another with `!model`" in message
    assert (fc.CREDITS_TEXT[:25] in message) == (error == "rate_limit")


@pytest.mark.parametrize("text", ["Try later", fc.CREDITS_TEXT], ids=["later", "credits"])
def test_a_sign_in_code_is_a_sign_in_failure_whatever_a_blank_result_says(text):
    """Also where the text names a model that needs credits (Codex round 2 on #1752)."""
    assert turns_error(failure("authentication_failed", text, "")).kind is ErrorKind.AUTH


def test_the_api_errors_text_is_redacted_as_a_results_is():
    """That text is shown where a blank result showed zab's own words before (SPEC §11.6)."""
    message = turns_error(failure("unknown", f"Request failed for {TOKEN}", "")).message
    assert "ghp_" not in message and message.startswith("Request failed for [redacted")


@pytest.mark.parametrize("result", [ABSENT, ""], ids=["absent", "empty"])
@pytest.mark.parametrize("first", ["Not logged in", "API Error: Overloaded"])
def test_an_earlier_errors_text_is_not_a_later_ones(first, result):
    """Codex round 3 on #1677: two API errors in one process, the later one with no text."""
    earlier = failure(None, first, "")[:1]
    info = turns_error([*earlier, *failure("rate_limit", "", result)])
    assert info.kind is ErrorKind.USAGE_LIMIT and first not in info.message


@pytest.mark.parametrize("result", [ABSENT, ""], ids=["absent", "empty"])
@pytest.mark.parametrize(
    "text",
    ["The CI log says 401 Unauthorized", "usage limit reached", fc.REFRESH_RACE_TEXT],
)
def test_the_users_text_is_shown_but_not_read_as_the_error(text, result):
    """With no error text anywhere the message is zab's own, and the last user text ends it."""
    failed = failure(None, "", result, "error_during_execution")[1:]
    info = turns_error([said(text, "user"), *failed])
    assert info.kind is ErrorKind.OTHER
    assert info.message == f"claude reported error_during_execution: {text}"
    # the code is the backend's word
    lost = failure("authentication_failed", "", result, "error_during_execution")
    assert turns_error([said(text, "user"), *lost]).kind is ErrorKind.AUTH


def test_the_users_text_is_redacted_before_its_cut():
    failed = failure(None, "", "", "error_during_execution")[1:]
    message = turns_error([said("x" * 940 + " " + TOKEN, "user"), *failed]).message
    assert "ghp_" not in message and len(message) <= 1000


LOST = ("authentication_failed", "Not logged in · Please run /login")


#: Records that don't show the model answering (Codex on #1677); no recording has either
NO_MESSAGE = {"kind": "stdout", "t": 0.0, "data": {"type": "assistant"}}
NO_MODEL = said("Working on it")
del NO_MODEL["data"]["message"]["model"]


def test_an_error_the_model_answered_after_is_over():
    """A first loop lost its sign-in and failed; the model answers in the next, which fails with
    no text of its own: that isn't the sign-in."""
    failed = failure(None, "", "", "error_during_execution")[1]
    info = turns_error([*failure(*LOST, LOST[1])[:2], said("Working on it"), failed])
    assert (info.kind, info.message) == (ErrorKind.OTHER, "claude reported error_during_execution")


@pytest.mark.parametrize(
    "other",
    [
        said("From a sub-agent", parent_tool_use_id="toolu_1"),
        fc.error_records(0.0, "No response requested.", error=None)[0],
        NO_MESSAGE,
        NO_MODEL,
    ],
    ids=["sub-agent", "the-clis-own", "no-message", "no-model"],
)
def test_an_error_nothing_but_the_model_ends_is_kept(other):
    data = {**other["data"], "is_api_error_message": False}
    failed = failure(None, "", "")[1]
    records = [failure(*LOST, "")[0], {**other, "data": data}, failed]
    assert turns_error(records).kind is ErrorKind.AUTH


@pytest.mark.parametrize(
    ("first", "text"),
    [(LOST, "Request failed"), ((None, LOST[1]), "")],
    ids=["its-code", "its-text"],
)
def test_a_further_error_without_a_code_keeps_a_lost_sign_in(first, text):
    records = [failure(*first, "")[0], *failure(None, text, "")]
    assert turns_error(records).kind is ErrorKind.AUTH


def test_a_result_with_text_is_read_from_that_text():
    info = turns_error(failure("unknown", "Prompt is too long", "fetch failed"))
    assert (info.kind, info.message) == (ErrorKind.NETWORK, "fetch failed")


def test_a_blank_result_with_nothing_said_is_zabs_own_words():
    info = turns_error(failure("unknown", "", "", "error_during_execution"))
    assert (info.kind, info.message) == (ErrorKind.OTHER, "claude reported error_during_execution")
    info = turns_error(failure("rate_limit", "", ""))
    assert info.kind is ErrorKind.USAGE_LIMIT
    assert info.message == "claude exited without a result (rate_limit)"


# ------------------------------------------------------------------- the words of a busy service


@pytest.mark.parametrize("code", ["rate_limit", None])
def test_the_1m_context_without_credits_is_no_usage_limit(code):
    """The CLI gives it the code of a limit, but nothing resets: its own sentence is shown."""
    info = cs.classify_error(code, LONG_CONTEXT, "")
    assert (info.kind, info.message) == (ErrorKind.OTHER, LONG_CONTEXT)
    assert cs.classify_error(code, LONG_CONTEXT, "401 Unauthorized").kind is ErrorKind.AUTH


@pytest.mark.parametrize(
    "text", ["You're out of usage credits.", "Fast mode requires usage credits"]
)
def test_other_words_on_credits_are_still_a_limit(text):
    assert cs.classify_error("rate_limit", text, "").kind is ErrorKind.USAGE_LIMIT


@pytest.mark.parametrize(
    ("code", "text", "kind"),
    [
        (None, "You've hit your usage limit", ErrorKind.USAGE_LIMIT),
        ("rate_limit", SPEND, ErrorKind.USAGE_LIMIT),  # a limit by its code alone
        (None, "Prompt is too long", ErrorKind.CONTEXT_WINDOW),
        # nothing the text reports: stderr says what happened
        ("unknown", "Request failed", ErrorKind.NETWORK),
        ("rate_limit", "", ErrorKind.NETWORK),  # the CLI's code for a busy service too
        ("rate_limit", HIGH_LOAD, ErrorKind.NETWORK),
    ],
    ids=["usage-limit", "spend-limit", "context", "unnamed", "code-alone", "busy"],
)
def test_a_busy_service_on_stderr_beside_the_results_text(code, text, kind):
    """The second text names a usage limit to say that it is none (Codex round 1 on #1677)."""
    busy = "API Error: Server is temporarily limiting requests (not your usage limit)"
    for stderr in ("Error: overloaded", busy):
        assert cs.classify_error(code, text, stderr).kind is kind


def test_a_limits_reset_time_is_not_a_busy_services():
    """Codex round 2 on #1677: stderr's delay is the busy service's, not the limit's."""
    busy = "Error: overloaded, try again in 5 seconds"
    info = cs.classify_error("rate_limit", SPEND, busy)
    assert (info.kind, info.retry_after_s) == (ErrorKind.USAGE_LIMIT, None)
    info = cs.classify_error("rate_limit", "", "try again in 5 seconds")
    assert (info.kind, info.retry_after_s) == (ErrorKind.USAGE_LIMIT, 5.0)


def test_a_full_context_is_one_whatever_limit_stderr_names():
    info = cs.classify_error(None, "Prompt is too long", "usage limit reached")
    assert info.kind is ErrorKind.CONTEXT_WINDOW
    assert cs.classify_error(None, "Prompt is too long", "401").kind is ErrorKind.AUTH


@pytest.mark.parametrize(
    ("code", "text"), [(None, "API Error: Overloaded"), ("overloaded_error", "Request failed")]
)
def test_overloaded_alone_is_a_busy_service(code, text):
    """With no 529 beside it, which is a network error by itself."""
    assert cs.classify_error(code, text, "").kind is ErrorKind.NETWORK


#: As a killed turn on a model that works gave it for its reason (2.1.311, on the test VM)
WARNING = '[claude-code:unrecognized_model] {"model":"claude-opus-5-6","query_source":"sdk"}'


@pytest.mark.parametrize(
    ("end", "message"),
    [
        ("kill -KILL $$", "claude was killed by signal 9 without a result"),
        ("echo boom >&2; exit 3", "claude exited with code 3 without a result: boom"),
        ("exit 1", "claude exited with code 1 without a result"),
    ],
    ids=["killed", "after-a-reason", "exited"],
)
async def test_the_clis_warning_of_an_unknown_model_is_no_reason(tmp_path, end, message):
    script = f"cat >/dev/null; echo '{WARNING}' >&2; {end}"
    ended = await run_turn(["/bin/sh", "-c", script], env={}, cwd=str(tmp_path), prompt="go")
    (done,) = [e for e in cs.StreamParser("s", "t").finish(*ended) if isinstance(e, TurnCompleted)]
    assert (done.error.kind, done.error.message) == (ErrorKind.OTHER, message)


# ------------------------------------------------------------------------------- a side question


async def test_a_side_question_gives_no_warning_as_its_reason(home, monkeypatch):
    records = [{"kind": "stderr", "t": 0.0, "line": WARNING}, *failure(None, "", ABSENT)[1:]]
    assert WARNING[:12] not in await refusal(home, monkeypatch, records)


async def refusal(home, monkeypatch, records: list[dict]) -> str:
    """The refusal of a `!btw` whose process sends `records`."""
    backend = make_backend(home)
    await backend.start()
    await backend._events.get()
    info = await backend.create_session(SessionSpec(cwd=str(home["work"]), name="topic"))
    await backend.start_turn(info.native_id, UserInput(text="remember orchid", client_id="1"))
    await drain(backend, extra=1)  # and its UsageUpdated
    fixture = home["work"].parent / "side-failure.jsonl"
    fixture.write_text("".join(json.dumps(r) + "\n" for r in records))
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_SIDE_FIXTURE", str(fixture))
    with pytest.raises(ValueError) as refused:
        await backend.side_question(info.native_id, "what was the codeword?", timeout_s=30)
    return str(refused.value)


async def test_a_side_question_reads_the_api_errors_text_too(home, monkeypatch):
    shown = await refusal(home, monkeypatch, failure("rate_limit", HIGH_LOAD, ""))
    assert shown.startswith("Claude couldn't answer. This looks like a network error")
    assert shown.endswith(f"The error: {HIGH_LOAD}")


@pytest.mark.parametrize(
    ("earlier", "code", "refused"),
    [
        (LOST[1], "rate_limit", "Claude couldn't answer. Usage limit reached."),
        (SPEND, "authentication_failed", "This agent isn't connected to your Claude subscription"),
    ],
    ids=["then-a-limit", "then-a-lost-sign-in"],
)
async def test_a_side_question_keeps_no_earlier_errors_text(
    home, monkeypatch, earlier, code, refused
):
    """Codex on #1677: two API errors, the later one with a code and no text."""
    records = [failure(None, earlier, "")[0], *failure(code, "", "")]
    assert (await refusal(home, monkeypatch, records)).startswith(refused)


@pytest.mark.parametrize("record", [NO_MESSAGE, NO_MODEL], ids=["no-message", "no-model"])
async def test_a_side_question_keeps_an_error_past_a_record_with_no_model(
    home, monkeypatch, record
):
    records = [failure(*LOST, "")[0], record, *failure(None, "", "")[1:]]
    shown = await refusal(home, monkeypatch, records)
    assert shown.startswith("This agent isn't connected to your Claude subscription")


async def test_a_side_question_forgets_an_error_the_model_answered_after(home, monkeypatch):
    failed = failure(None, "", "", "error_during_execution")[1:]
    records = [failure(*LOST, "")[0], said("Working on it"), *failed]
    shown = await refusal(home, monkeypatch, records)
    assert shown == "Claude couldn't answer (other): claude reported error_during_execution"


ASKS_LOGIN = "This agent isn't connected to your Claude subscription yet"


@pytest.mark.parametrize(
    ("after", "refused"),
    [
        ([said("Working on it")], ASKS_LOGIN),
        # a later loop that fails on its own error, with no result: a turn says that one
        ([said("On it"), failure("rate_limit", SPEND, "")[0]], "Claude couldn't answer. Usage"),
    ],
    ids=["answered", "failed-again"],
)
async def test_a_side_questions_last_result_keeps_the_error_it_came_with(
    home, monkeypatch, after, refused
):
    """Codex's finding on #1677 (reproduced by its review): a loop fails on a lost sign-in, whose
    result says only "Request failed", and the model answers in a further loop that the process
    exits in, with no result. The refusal named no way on."""
    lost = failure("authentication_failed", "", "Request failed")
    records = [*lost[:2], *after, *lost[2:]]
    assert (await refusal(home, monkeypatch, records)).startswith(refused)


async def test_a_side_question_keeps_an_error_past_a_sub_agents_answer(home, monkeypatch):
    """N1 of #1677's review: a sub-agent's answer isn't the question's, and ends no error."""
    sub = said("Found it", parent_tool_use_id="toolu_1")
    records = [failure("authentication_failed", "", "")[0], sub, *failure(None, "", "")[1:]]
    assert (await refusal(home, monkeypatch, records)).startswith(ASKS_LOGIN)


async def test_a_side_question_passes_over_a_sub_agents_error(home, monkeypatch):
    """A sub-agent's API error is not the question's: here it would ask for `!login`."""
    sub = fc.error_records(0.0, "Not logged in", error="authentication_failed")[0]
    sub["data"]["parent_tool_use_id"] = "toolu_1"
    shown = await refusal(home, monkeypatch, [sub, *failure(None, "", "Request failed")[1:]])
    assert shown == "Claude couldn't answer (other): Request failed"
