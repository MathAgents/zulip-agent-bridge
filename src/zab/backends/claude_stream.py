"""Claude Code stream-json → contract events (SPEC §9.4).

Pure: `StreamParser` is fed one parsed stdout object at a time and returns the events to emit,
so it can be exercised against recorded fixtures without a process (`tests/backends/`). The
shapes were checked against Claude Code 2.1.283 (docs/DECISIONS.md, §9.4 rows).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from zab.backends.claude import BackgroundTasks, StreamInput, run_turn, shorten
from zab.backends.claude_usage import MODEL_COUNTS, model_counts
from zab.core import presentation as view
from zab.core.types import (
    BackendEvent,
    ErrorInfo,
    ErrorKind,
    ItemCompleted,
    ItemInfo,
    ItemKind,
    ItemStarted,
    ItemStatus,
    Notice,
    PlanUpdated,
    SessionChanged,
    TokenUsage,
    TurnCompleted,
    TurnStarted,
    TurnStatus,
)
from zab.render.redact import redact_secrets

log = logging.getLogger("zab.backends.claude")

PlanStep = tuple[str, str]  # (text, "pending" | "in_progress" | "completed")


# ------------------------------------------------------------------------ item mapping (§9.4)

_FILE_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}
_READ_TOOLS = {"Read", "Grep", "Glob", "LS"}
_WEB_TOOLS = {"WebSearch", "WebFetch"}
_SUBAGENT_TOOLS = {"Task", "Agent"}
_PLAN_TOOLS = {"TodoWrite", "TaskCreate", "TaskUpdate"}
_TITLE_MAX = 120


def _one_line(text: str, limit: int = _TITLE_MAX) -> str:
    return shorten(text, limit)


def _relative(path: str, cwd: str | None) -> str:
    if cwd and path.startswith(cwd.rstrip("/") + "/"):
        return path[len(cwd.rstrip("/")) + 1 :]
    return path


def classify_tool(
    name: str, tool_input: Mapping[str, Any], cwd: str | None = None
) -> tuple[ItemKind, str]:
    """Tool name and input → (`ItemKind`, one-line title), as in the §9.4 table."""
    inp = tool_input or {}
    if name == "Bash":
        return ItemKind.COMMAND, _one_line(inp.get("command") or "")
    if name in _FILE_TOOLS:
        path = inp.get("file_path") or inp.get("notebook_path") or ""
        return ItemKind.FILE_CHANGE, _one_line(_relative(str(path), cwd))
    if name in _READ_TOOLS:
        target = inp.get("file_path") or inp.get("pattern") or inp.get("path") or ""
        return ItemKind.TOOL_CALL, _one_line(f"{name} {_relative(str(target), cwd)}".rstrip())
    if name in _WEB_TOOLS:
        return ItemKind.WEB_SEARCH, _one_line(inp.get("query") or inp.get("url") or name)
    if name in _SUBAGENT_TOOLS:
        return ItemKind.SUBAGENT, _one_line(inp.get("description") or inp.get("prompt") or name)
    if name in _PLAN_TOOLS:
        return ItemKind.PLAN, _one_line(inp.get("subject") or "plan")
    m = re.fullmatch(r"mcp__(.+?)__(.+)", name)
    if m:
        return ItemKind.TOOL_CALL, _one_line(f"{m.group(1)}.{m.group(2)}")
    return ItemKind.OTHER, _one_line(name)


#: A sign-in failure's words, for a text without the API-error message's sign-in `error` code: a
#: failed `result` alone, stderr, and `!btw`'s result, which is classified without any code.
#: "Failed to authenticate" begins several of the CLI's sign-in texts ("…: OAuth session expired
#: and could not be refreshed", 2.1.283's bundle, DECISIONS 2026-10-14; "…: this login reached
#: its time limit" and "…. API Error: …", 2.1.345's binary), where a pattern groups it with "not
#: logged in" and "invalid api key"; "Invalid bearer token" is among that binary's token errors
#: (verification log, 2026-12-10; #1439).
_AUTH_RE = re.compile(
    r"not logged in|login expired|please run /login|authentication[_ ]failed|invalid api key"
    r"|failed to authenticate|invalid bearer token|oauth token|\b401\b|unauthori[sz]ed",
    re.I,
)
#: The one refresh failure the CLI calls transient: the access token had expired and another
#: process held the OAuth refresh lock, or exited holding it. In `-p` mode the CLI reports it as
#: an API error (`error: "server_error"`) with "Failed to refresh OAuth token: another Claude
#: Code process is refreshing it or exited mid-refresh. This is usually transient; retry in a
#: minute, …"; the interactive text says "Could not refresh your login because another Claude
#: Code process is refreshing it (or exited mid-refresh)", and the internal error "… another
#: Claude Code process is holding the refresh lock" (the same in 2.1.251, 2.1.283 and 2.1.299,
#: DECISIONS). Checked before `_AUTH_RE`, which its "OAuth token" also matches: the account is
#: still signed in, so the answer is to retry, never `!login`.
_REFRESH_RACE_RE = re.compile(
    r"another claude code process is (?:refreshing|holding the refresh lock)|exited mid-refresh",
    re.I,
)
#: What the user reads when a turn still loses the refresh race after the backend's retries.
REFRESH_RACE_MESSAGE = (
    "Claude could not refresh its sign-in because another Claude process was in the middle of "
    "refreshing it; send your message again in a minute."
)
#: The service is busy, which is no limit of the account's: `NETWORK`, as Codex's
#: `serverOverloaded` is (#1565). Checked before the limits, since the CLI gives some of these
#: `error: "rate_limit"` too: "Server is temporarily limiting requests (not your usage limit)" and
#: "Opus is experiencing high load, …" (the 2.1.337 bundle, read, not run; DECISIONS).
_BUSY_RE = re.compile(r"overloaded|not your usage limit|experiencing high load", re.I)
_USAGE_RE = re.compile(r"usage limit|rate limit|limit reached|too many requests|\b429\b", re.I)
_LIMIT_CODES = frozenset({"rate_limit", "rate_limit_error", "usage_limit"})
#: A request for the 1M context on an account without usage credits: `error: "rate_limit"` too,
#: but no limit was reached and none will reset. `OTHER`, whose note is the CLI's sentence, with
#: its way on (2.1.337's bundle, read, not run; not in a recording; #1565).
_LONG_CONTEXT_RE = re.compile(r"\s*(?:API Error: )?Usage credits required for 1M context\b", re.I)
_CONTEXT_RE = re.compile(r"context window|prompt is too long|context length|too many tokens", re.I)
_NETWORK_RE = re.compile(
    r"\b(?:econnreset|econnrefused|enotfound|etimedout|eai_again)\b|fetch failed|network error"
    r"|socket hang up|\b(?:50[234]|529)\b",
    re.I,
)
_RESET_RE = re.compile(
    r"(?:resets?|try again|available)(?: at| in)?\s+(?:in\s+)?(\d+)\s*(second|minute|hour)s?", re.I
)


def classify_error(
    code: str | None,
    text: str,
    stderr: str,
    *,
    reset_at: float | None = None,
    now: float | None = None,
) -> ErrorInfo:
    """`ErrorInfo` from the API error code, the result text and the stderr tail (§9.4, §7.9)."""
    haystack = f"{code or ''}\n{text}\n{stderr}"
    if is_refresh_race(haystack):
        # retry advice (§7.9): the CLI's own lock is stale after 60 s
        return ErrorInfo(
            kind=ErrorKind.BACKEND_UNAVAILABLE, message=REFRESH_RACE_MESSAGE, retry_after_s=60.0
        )
    # Where the text reports a limit or a full context, stderr is read for a sign-in alone: what
    # else it says ("overloaded", "not your usage limit") doesn't change that (#1565). A limit's
    # code with no text leaves it to stderr: the CLI gives a busy service that code too.
    limited = code in _LIMIT_CODES and bool(text.strip())
    limited = limited or bool(_USAGE_RE.search(text) or _CONTEXT_RE.search(text))
    words = f"{code or ''}\n{text}" if limited else haystack
    kind = ErrorKind.OTHER
    retry: float | None = None
    if code in {"authentication_failed", "invalid_api_key", "unauthorized"} or _AUTH_RE.search(
        haystack
    ):
        kind = ErrorKind.AUTH
    elif _LONG_CONTEXT_RE.match(text):
        pass  # `OTHER`
    elif _BUSY_RE.search(words):
        kind = ErrorKind.NETWORK
    elif code in _LIMIT_CODES or _USAGE_RE.search(words):
        kind = ErrorKind.USAGE_LIMIT
        if reset_at is not None:
            retry = max(0.0, reset_at - (time.time() if now is None else now))
        else:
            m = _RESET_RE.search(words)
            if m:
                unit = {"second": 1, "minute": 60, "hour": 3600}[m.group(2).lower()]
                retry = float(m.group(1)) * unit
    elif _CONTEXT_RE.search(words):
        kind = ErrorKind.CONTEXT_WINDOW
    elif code in {"network", "connection_error"} or _NETWORK_RE.search(words):
        kind = ErrorKind.NETWORK
    message = _redacted(text)
    lines = _redacted(stderr).splitlines()  # may be none
    if not message and lines:
        message = lines[-1]
    if not message:
        message = f"claude exited without a result ({code or 'unknown error'})"
    return ErrorInfo(kind=kind, message=message[:1000], retry_after_s=retry)


def _redacted(text: str) -> str:
    """An error's text to show, not cut yet. Redacted, NULs dropped first as the renderer does,
    before a line is taken out of it and before the cut: either can leave too little of a secret
    for its rule (SPEC §11.6, #661). Stripped before it, too: `.strip()` takes blanks that end no
    line (U+3000, U+00A0), so `boom\\nkey=<32>` + U+3000 is a whole zuliprc line only after it
    (#666)."""
    return redact_secrets(text.replace("\x00", "").strip())


def api_error(
    obj: Mapping[str, Any], code: str | None, said: str | None
) -> tuple[str | None, str | None]:
    """The process's API error, its `error` code and its text, after an `assistant` record; `code`
    and `said` are the one before it. A new code replaces both, a text without a code the text
    alone; the model's answer ends the error, so that a later failure isn't read as this one
    (#1565). A sub-agent's record changes nothing, nor one that is no error and names no model
    or `<synthetic>`, the CLI's own. A turn and a side question both read it here."""
    if obj.get("parent_tool_use_id"):
        return code, said
    message = obj.get("message")
    message = message if isinstance(message, Mapping) else {}
    new = str(obj["error"]) if obj.get("error") else None
    if new is None and not obj.get("is_api_error_message"):
        answered = message.get("model") not in (None, "", "<synthetic>")
        return (None, None) if answered else (code, said)
    content = message.get("content")
    texts = [
        b["text"]
        for b in (content if isinstance(content, list) else [])
        if isinstance(b, Mapping) and b.get("type") == "text" and isinstance(b.get("text"), str)
    ]
    text = next((text for text in reversed(texts) if text.strip()), None)
    return new or code, text or (None if new else said)


def with_error_text(obj: Mapping[str, Any], said: str | None) -> Mapping[str, Any]:
    """A `result` as its failure is read: a blank one says as little as none, and is read as if
    it held the text of the process's last `api_error`, `said` (#1565)."""
    text = obj.get("result")
    if isinstance(text, str) and text.strip():
        return obj
    return {**obj, "result": said or ""}


def result_error(
    obj: Mapping[str, Any],
    code: str | None,
    said: str | None,
    *,
    stderr: str = "",
    detail: str | None = None,
    reset_at: float | None = None,
) -> ErrorInfo:
    """A failed `result`'s `ErrorInfo`, a turn's or a side question's (§9.4, §9.10). `code` and
    `said` are the process's last `api_error`. When neither has any text, the message is zab's
    own, with `detail`, the last user text: shown, but no part of what the kind is read from.
    `stderr` is a side question's alone: a turn's result comes before its process has exited."""
    obj = with_error_text(obj, said)
    text, subtype = obj["result"], str(obj.get("subtype") or "")
    own = None
    if not text.strip() and not stderr.strip() and subtype.startswith("error"):
        own = f"claude reported {subtype}" + (f": {detail}" if detail else "")
    # the race from the result text or the API-error message, as `finish` reads it
    race = f"{text}\n{said or ''}\n{stderr}"
    if is_refresh_race(race):
        return classify_error(None, race, "")
    code = code or (subtype if subtype.startswith("error") else None)
    error = classify_error(code, text, stderr, reset_at=reset_at)
    if own is not None:
        error = replace(error, message=_redacted(own)[:1000])
    if error.kind is not ErrorKind.AUTH and is_model_unavailable(obj):
        # never `usage_limit`, which the credits answer's 429 would give (#1077); a sign-in
        # failure stays one, so that a side question shows nothing of its text (§4.6)
        return ErrorInfo(kind=ErrorKind.OTHER, message=error.message)
    return error


def is_refresh_race(text: str) -> bool:
    """Whether an error text is the CLI's transient OAuth refresh failure (`_REFRESH_RACE_RE`)."""
    return bool(_REFRESH_RACE_RE.search(text))


def model_answered(obj: Mapping[str, Any]) -> bool:
    """Whether a stdout object shows the model answering, so the CLI is past its sign-in: it
    refreshes the OAuth token before its first request. An API-error message or an error
    `result` does not count, as a lost refresh race ends that way (#307, #450)."""
    kind = obj.get("type")
    if kind == "assistant":
        return not (obj.get("error") or obj.get("is_api_error_message"))
    if kind == "result":
        return not obj.get("is_error")
    if kind == "system":
        return obj.get("subtype") == "thinking_tokens"
    return kind in ("stream_event", "rate_limit_event")


def _as_int(value: Any) -> int:
    """A count from the CLI, or 0 when the field is missing or not a number."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


#: A turn's counts: (`usage` key, `modelUsage` key) for fresh input, cache write and read, output
_COUNTS = (
    ("input_tokens", "inputTokens"),
    ("cache_creation_input_tokens", "cacheCreationInputTokens"),
    ("cache_read_input_tokens", "cacheReadInputTokens"),
    ("output_tokens", "outputTokens"),
)


def _result_counts(obj: Mapping[str, Any]) -> tuple[list[int], bool]:
    """A `result`'s [fresh input, cache write, cache read, output], and whether they come from
    `modelUsage`, summed over its models: it has the sub-agents' calls, which `usage`, the main
    loop's alone, leaves out (`subagent_background_quick`: a cache write of 25,121 against
    11,228; review of #1101). `modelUsage` adds up over the process, from what the CLI restored
    for a resumed session (`StreamParser._restored`). Without a count in `modelUsage`, they come
    from `usage`, the result's own loop. An odd shape counts as zero (PM review on PR #44)."""
    model_usage = obj.get("modelUsage")
    models = model_usage.values() if isinstance(model_usage, Mapping) else []
    counted = [m for m in models if isinstance(m, Mapping) and any(k in m for _, k in _COUNTS)]
    if counted:
        return [sum(_as_int(m.get(key)) for m in counted) for _, key in _COUNTS], True
    u = obj.get("usage")
    u = u if isinstance(u, Mapping) else {}
    return [_as_int(u.get(key)) for key, _ in _COUNTS], False


#: An `assistant` record's `message.usage` keys, as `MODEL_COUNTS` but thinking, not reported
_CALL_COUNTS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


@dataclass(slots=True)
class _Call:
    """An API call streamed before a process's first `result` (`StreamParser._count_call`)."""

    model: str | None
    main: bool  # the main loop's, not a sub-agent's
    counts: list[int]  # as `MODEL_COUNTS`: the output as streamed so far, no thinking


def _usage_key(model: str | None, model_usage: Any, names: Collection[str]) -> str | None:
    """The `modelUsage` entry, among `names`, that counts a call to `model`: the same name, or
    the one whose name before any `[…]`, or whose `canonicalModel`, is the call's; else the
    only entry; else none."""
    names = list(names)
    if model in names:
        return model
    base = (model or "").split("[")[0]
    entries = model_usage if isinstance(model_usage, Mapping) else {}

    def canonical(name: str) -> Any:
        entry = entries.get(name)
        return entry.get("canonicalModel") if isinstance(entry, Mapping) else None

    hits = [n for n in names if base and base in (n.split("[")[0], canonical(n))]
    if len(hits) == 1:
        return hits[0]
    return names[0] if len(names) == 1 else None


def _usage_from_result(obj: Mapping[str, Any], counts: list[int]) -> TokenUsage:
    """The turn's `counts` (`_result_counts`, less what was restored), with the context window
    and cost from a `result`; an odd shape in any field (a string `usage`, a list `modelUsage`,
    a non-numeric cost) leaves that part empty instead of failing the turn (PM review on PR
    #44)."""
    inp, write, read, out = counts
    model_usage = obj.get("modelUsage")
    windows = [
        _as_int(m.get("contextWindow"))
        for m in (model_usage.values() if isinstance(model_usage, Mapping) else [])
        if isinstance(m, Mapping)
    ]
    cost = obj.get("total_cost_usd")
    try:
        cost_usd = float(cost) if cost is not None and not isinstance(cost, bool) else None
    except (TypeError, ValueError):
        cost_usd = None
    return TokenUsage(
        input_tokens=inp + read + write,
        output_tokens=out,
        total_tokens=inp + read + write + out,
        context_window=max(windows) if windows else None,
        cost_usd=cost_usd,
        cache_read_tokens=read,
        cache_write_tokens=write,
    )


def _sum_usage(total: TokenUsage | None, more: TokenUsage, cumulative: bool) -> TokenUsage:
    """Two results of one process: `total_cost_usd` and `modelUsage` already add up over the
    process (2.1.283, DECISIONS), so counts from `modelUsage` (`cumulative`) are the later
    result's, while those from `usage`, each result's own loop, add up."""
    if total is None:
        return more

    def add(a: int | None, b: int | None) -> int | None:
        if cumulative:
            return b if b is not None else a
        return None if a is None and b is None else (a or 0) + (b or 0)

    return TokenUsage(
        input_tokens=add(total.input_tokens, more.input_tokens),
        output_tokens=add(total.output_tokens, more.output_tokens),
        total_tokens=add(total.total_tokens, more.total_tokens),
        context_window=more.context_window or total.context_window,
        cost_usd=more.cost_usd if more.cost_usd is not None else total.cost_usd,
        cache_read_tokens=add(total.cache_read_tokens, more.cache_read_tokens),
        cache_write_tokens=add(total.cache_write_tokens, more.cache_write_tokens),
    )


# ---------------------------------------------------------------------------- parser (§9.4)


#: A model the account can use only with usage credits (#1077): 2.1.311 answers it with a 429
#: whose text starts with the model's name, "Fable requires usage credits. Switch to another
#: model, …" ("Fable 5.1 requires …" for `fable`), as the CLI's own test of the text has it.
#: A reached limit ("You've reached your Fable limit.", "You've hit your …", "You're out of
#: usage credits"), fast mode's "Fast mode requires usage credits", and a sentence that only
#: mentions credits further on are no such answer (DECISIONS, 2026-11-18).
_CREDITS_RE = re.compile(r"(?!fast mode )[\w .-]{1,60} requires usage credits\b", re.I)


def needs_usage_credits(obj: Mapping[str, Any]) -> str | None:
    """The CLI's sentence when a failed `result` says the model needs usage credits, redacted
    and cut to one line (§7.9, #1077); None otherwise."""
    text = obj.get("result")
    if not obj.get("is_error") or not isinstance(text, str):
        return None
    if not _CREDITS_RE.match(text.lstrip()):
        return None
    line = " ".join(redact_secrets(text.replace("\x00", "")).split())
    return line[:300]


def is_model_unavailable(obj: Mapping[str, Any]) -> bool:
    """Whether a failed `result` means the model does not exist or the account cannot use it.

    The CLI answers a missing model with exit 1, `api_error_status` 404 and "There's an issue
    with the selected model (X)…" (2.1.283 and 2.1.289, DECISIONS; the `error` fixture), and a
    model that needs usage credits on this account with a 429 that says so (2.1.311,
    `needs_usage_credits`); any other 429 is a limit, not the model. Its stderr
    `[claude-code:unrecognized_model]` tag is no evidence: it also marks models that work.
    """
    text = obj.get("result")
    return bool(obj.get("is_error")) and (
        obj.get("api_error_status") == 404
        or (isinstance(text, str) and "issue with the selected model" in text)
        or needs_usage_credits(obj) is not None
    )


def model_unavailable_message(model: str | None, said: str | None = None) -> str:
    """The error text for a turn that failed on its model (§7.9), with the CLI's own sentence
    when it says what would enable the model (`needs_usage_credits`)."""
    name = f"`{model.replace('`', '')}`" if model else "The selected model"
    cli = f" {CLAUDE_CODE} said: “{said}”" if said else ""
    return (
        f"Model {name} isn't available on this Claude account, so the turn did not run.{cli} "
        'Pick another with `!model` (for example `!model opus`), or `!model ""` for the default.'
    )


@dataclass(slots=True)
class _Pending:
    name: str
    kind: ItemKind
    title: str
    started: float


@dataclass(slots=True)
class TurnInfo:
    """What the parser learned about the turn, for cards, logs and `zab dev claude-turn`."""

    session_id: str
    turn_id: str
    model: str | None = None  # as `system/init` reports it: resolved, e.g. claude-opus-5-5
    effort: str | None = None  # the `--effort` of the argv; None = the CLI's default
    effort_supported: bool | None = None  # `per_turn_effort_active` of `system/init`
    model_unavailable: bool = False  # the turn failed on its model (is_model_unavailable)
    refresh_race: bool = False  # the turn failed on the CLI's transient refresh race
    permission_mode: str | None = None
    cli_version: str | None = None
    final_text: str | None = None
    status: TurnStatus | None = None
    error: ErrorInfo | None = None
    usage: TokenUsage | None = None
    rate_limits: Mapping[str, Any] | None = None  # the last `rate_limit_event`'s unifiedWindows
    result: Mapping[str, Any] | None = None  # the `result` object, for `claude_usage`
    #: the turn's own counts per model, as `MODEL_COUNTS`: its last `result`'s `modelUsage` less
    #: what the CLI restored on `--resume` (`StreamParser._restored`, #1105)
    model_counts: dict[str, list[int]] | None = None
    num_tool_calls: int = 0
    denials: list[str] = field(default_factory=list)


_VERSION_RE = re.compile(r"claude-([a-z]+-\d{1,2}(?:-\d{1,2})?)(?!\d)")


def model_version(name: Any) -> str | None:
    """`opus-5-5` from `claude-opus-5-5`, with a `[1m]`, a date or a provider's own parts around
    it: names of one model give the same. None for an alias, `<synthetic>` and any other name,
    which can't be compared."""
    found = _VERSION_RE.search(name) if isinstance(name, str) else None
    return found[1].removesuffix("-0") if found else None


class AnsweringModels:
    """The models that a process's main loop ran on beside the one it began with (#1941, SPEC
    §9.4). Claude Code goes on with another when its safeguards flag the conversation, and keeps
    it: a later loop's `init` names that one. A sub-agent's own model is none of these."""

    def __init__(self) -> None:
        self.asked: Any = None  # the model of the first `system/init`
        self.others: dict[str, str] = {}  # version → the name the CLI gave it, in order
        self.answered = False  # whether a model has answered at all: `asked`, if not `others`
        self._flagged: dict[str | None, str] = {}  # version → what the safeguards named, or ""

    def observe(self, obj: Mapping[str, Any]) -> None:
        kind, subtype, name = obj.get("type"), obj.get("subtype"), None
        if obj.get("parent_tool_use_id"):
            return
        if kind == "assistant" and isinstance(message := obj.get("message"), Mapping):
            name = message.get("model")
        elif kind == "system" and subtype == "init":
            name = obj.get("model")
            self.asked = self.asked or name
        elif kind == "system" and subtype == "model_refusal_fallback":
            if obj.get("scope") != "local":  # a sub-agent's, or Claude Code's own side question's
                why = str(obj.get("api_refusal_category") or "")
                self._flagged[model_version(obj.get("fallback_model"))] = why
        version, asked = model_version(name), model_version(self.asked)
        if version and asked and version != asked:
            self.others.setdefault(version, str(name))
        if kind == "assistant" and name not in (None, "", "<synthetic>") and model_answered(obj):
            self.answered = True

    def words(self) -> str:
        """`TurnStarted.moved`, or "" while the model asked for has answered alone."""
        models = {name: self._flagged.get(version) for version, name in self.others.items()}
        return view.moved_to("Claude Code", models) if models else ""

    def noted(self, answer: str) -> str:
        """A side question's answer (§9.10), which has no status to say it in."""
        if not answer or not (words := self.words()):
            return answer
        told = f"The model of this answer, {view.code(str(self.asked))}, was {words}."
        return f"{answer.rstrip()}\n\n{view.bridge_note('claude', told, 'info')}"


#: The states of an MCP server in `system/init`'s `mcp_servers` that hold no turn up: one that
#: answers, and one turned off on purpose. Claude Code (2.1.330, 2.1.335) knows `connected`,
#: `failed`, `needs-auth`, `pending` and `disabled`; any other, or one not known, is logged
#: (`mcp_not_connected`, #1106).
MCP_FINE = frozenset({"connected", "disabled"})


#: The most MCP servers the warning names (`_log_mcp`); the rest are counted (Codex on #1212)
MCP_SHOWN = 20


def mcp_not_connected(servers: Any) -> tuple[list[tuple[str, str]], int]:
    """`(name, status)` of the first `MCP_SHOWN` MCP servers that `system/init` lists in a state
    other than `MCP_FINE`, in its order, and how many it lists so (#1106). Names and states
    only, each redacted (§11.6), then cut to 64 characters with the characters that don't print
    replaced: they come from the CLI's output, which is untrusted (§9.1), and nothing of a
    server's configuration is read. Only the servers shown are redacted (#1227)."""

    def shown(value: Any) -> str:
        text = redact_secrets(value) if isinstance(value, str) else type(value).__name__
        return "".join(c if c.isprintable() else "?" for c in text[:64])

    def fine(status: Any) -> bool:  # a status of another type is no key (Codex on #1212)
        return isinstance(status, str) and status in MCP_FINE

    missing = [
        server
        for server in (servers if isinstance(servers, list) else [])
        if isinstance(server, Mapping) and not fine(server.get("status"))
    ]
    return [
        (shown(server.get("name")), shown(server.get("status"))) for server in missing[:MCP_SHOWN]
    ], len(missing)


#: Appended to a completed turn that ends with a background job still running (PM on issue #36,
#: Wed 17:40).
BACKGROUND_NOTE = view.bridge_note(
    "claude",
    "A background job was still running when this turn ended and has been stopped; "
    "ask again to run it in the foreground.",
)


def ends_with_note(text: str | None) -> bool:
    """Whether `text` ends with the bridge's own `BACKGROUND_NOTE`: a paragraph of its own at
    the end, as the parser appends it, or the whole text. A quote of it (`> …`) is no note
    (Codex on #1266 and #1268). A final paragraph that is the note byte for byte, the agent's
    or the bridge's, counts as the bridge's, which is acceptable: it is that very warning."""
    text = (text or "").rstrip()
    return text == BACKGROUND_NOTE or text.endswith("\n\n" + BACKGROUND_NOTE)


def without_note(text: str | None) -> str | None:
    """`text` less its trailing `BACKGROUND_NOTE` (`ends_with_note`), else as it is."""
    if not ends_with_note(text):
        return text
    return (text or "").rstrip()[: -len(BACKGROUND_NOTE)].rstrip()


class StreamParser:
    """Maps stream-json objects to contract events (§9.4). Pure: no I/O, no clock reads except
    `time.monotonic()` for item durations (injectable through `clock`).

    Feed each parsed stdout object to `feed()`, then call `finish()` with the exit code and
    stderr tail; it emits the final `TurnCompleted` if the CLI never produced a `result`.
    Events inside subagents (`parent_tool_use_id` set) are folded into their `SUBAGENT` item
    and not reported individually.

    `multi_result` is for a turn that can run several loops, each ending in its own `result`: a
    steered turn (`StreamInput`), and with steering on or off one that a background task keeps
    going, whose notification starts a loop (#1271); the backend sets it for every turn. Every
    `result` then emits a `TurnCompleted` for the whole turn so far, with the texts of all
    results in order and their usage summed, and the caller keeps the last one. A loop that
    starts after a `result` and never ends in one fails the turn.

    `steers` maps the uuid of each steer written (`StreamInput.client_ids`, filled as they are
    written) to the core's `client_id`: the CLI's echo of one (`isReplay`), which comes when the
    model takes it in, is reported as `ItemCompleted(USER_MESSAGE)` with that id (#654), once;
    so is a steer that a `result` lists in `user_message_uuids` without its echo.
    """

    def __init__(
        self,
        session_id: str,
        turn_id: str,
        *,
        pgid: int | None = None,
        cwd: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        plan: Mapping[str, PlanStep] | None = None,
        effort: str | None = None,
        model: str | None = None,
        multi_result: bool = False,
        steers: Mapping[str, str] | None = None,
    ) -> None:
        self.info = TurnInfo(session_id=session_id, turn_id=turn_id, effort=effort)
        # the model zab expects, which `TurnStarted` names until `system/init` names its own
        # (#1085): the first status names a configured model, not `model default`
        self._model = model
        self._steers: Mapping[str, str] = steers if steers is not None else {}
        self._taken_in: set[str] = set()  # the steers reported taken in (#654)
        #: called once, at the first object that shows the model answering (`model_answered`)
        self.on_answer: Callable[[], None] | None = None
        self._multi = multi_result
        self._texts: list[str] = []  # multi_result: the text of each result so far
        self._loop_text: str | None = None  # the last agent text since the previous result
        self._loop_open = False  # multi_result: a loop started after the last result
        self._usage_total: TokenUsage | None = None  # multi_result: summed over the results
        self.models = AnsweringModels()
        self._moved = ""  # its words, as last reported
        self._calls: dict[str, _Call] = {}  # by message id, until the first result
        self._restored_models: dict[str, list[int]] | None = None  # `_restored`, at that result
        self._providers: set[str] = set()  # third-party providers already reported
        self._reasons: dict[str, str] = {}  # tool_use_id → Claude Code's reason for a denial
        self._denied: set[str] = set()  # the tool_use_ids of denials already reported
        self._expected_session = session_id
        self.pgid = pgid
        self.lost = False  # the conversation's transcript is gone: `TurnStarted.lost` (#1811)
        self._cwd = cwd
        self._clock = clock
        self._started = False
        self._spawned: float | None = None  # `clock()` when the process was spawned (`start`)
        self._mcp_checked = False  # the first init's MCP servers were looked at (#1106)
        self._completed = False
        self._pending: dict[str, _Pending] = {}
        # task id (or index) → step; seeded from the previous turn so the plan outlives a turn
        self.plan: dict[str, PlanStep] = dict(plan or {})
        self._last_agent_text: str | None = None
        self._output = False  # an item, a plan step or a successful result was reported
        self._model_output = False  # a main-thread assistant message was seen in this process
        self._held_result: Mapping[str, Any] | None = None  # see `_result`
        self._tasks = BackgroundTasks()  # the CLI's own list, from `background_tasks_changed`
        self._stopped_late = False  # the CLI stopped a background task after the last `result`
        self._api_error: str | None = None
        self._api_error_text: str | None = None
        self._last_user_text: str | None = None
        self._usage_reset_at: float | None = None

    @property
    def completed(self) -> bool:
        return self._completed

    @property
    def output_seen(self) -> bool:
        """Whether the turn did or said anything: a tool call, agent text, a plan step, or a
        successful result (a steered turn's earlier loop). An API error message is none of these.
        """
        return self._output

    # --- entry points

    def feed(self, obj: Mapping[str, Any]) -> list[BackendEvent]:
        """Map one stdout object to events; a malformed object is logged by type and skipped.

        The CLI's output is treated as untrusted input (§9.1): a valid but unexpected JSON
        shape must never end the turn, so every branch runs under one guard and only type
        names, never content, reach the log (§14).
        """
        if not isinstance(obj, Mapping):
            log.warning("claude: skipped a non-object stdout record (%s)", type(obj).__name__)
            return []
        if self.on_answer is not None and model_answered(obj):
            answered, self.on_answer = self.on_answer, None
            answered()
        kind = obj.get("type")
        try:
            if kind == "system":
                return [*self._system(obj), *self._answering(obj)]
            if kind == "assistant":
                self._count_call(obj)
                return [*self._assistant(obj), *self._answering(obj)]
            if kind == "user":
                return self._user(obj)
            if kind == "result":
                return self._result(obj)
            if kind == "rate_limit_event":
                self._rate_limit(obj)
        except Exception as exc:  # deliberate breadth: the turn must survive (§9.1)
            log.warning("claude: skipped a malformed %r event (%s)", kind, type(exc).__name__)
        return []

    def finish(self, exit_code: int | None, stderr_tail: str) -> list[BackendEvent]:
        """Called after the process exited (§9.4 last row)."""
        events: list[BackendEvent] = []
        if self._completed and not self._loop_open:
            return events
        if self._held_result is not None and exit_code == 0 and not self._model_output:
            # an empty result that nothing followed (a lone `/compact`): it was the turn's end
            return self._result(self._held_result, hold=False)
        if not self._started:
            events.extend(self._start())
        events.extend(self._abandon_pending())
        classified = classify_error(
            self._api_error, self._api_error_text or "", stderr_tail, reset_at=self._usage_reset_at
        )
        killed = exit_code is not None and exit_code < 0  # by a signal, as asyncio gives it
        end = f"was killed by signal {-exit_code}" if killed else f"exited with code {exit_code}"
        message = f"claude {end} without a result"
        tail = redact_secrets((self._api_error_text or stderr_tail).replace("\x00", ""))  # #661
        last_line = tail.strip().splitlines()[-1:]
        if last_line:
            # the line again, alone: after this prefix no whole-line rule can match it
            message = f"{message}: {redact_secrets(last_line[0])[:500]}"
        error = ErrorInfo(
            kind=classified.kind, message=message, retry_after_s=classified.retry_after_s
        )
        self.info.refresh_race = is_refresh_race(f"{self._api_error_text or ''}\n{stderr_tail}")
        if self.info.refresh_race:
            error = classified  # the clear message, not the CLI's "sign in again"
        self._completed = True
        self._loop_open = False
        self.info.status = TurnStatus.FAILED
        self.info.error = error
        final_text = self._last_agent_text
        parts = [*self._texts, *([self._loop_text] if self._loop_text else [])]
        if self._multi and parts:
            final_text = "\n\n".join(parts)  # the results so far, and the unfinished loop's text
        events.append(
            TurnCompleted(
                session_id=self.info.session_id,  # the id after any SessionChanged (§9.3)
                turn_id=self.info.turn_id,
                status=TurnStatus.FAILED,
                final_text=final_text,
                error=error,
                usage=self._usage_total,
            )
        )
        return events

    # --- helpers

    def start(self) -> list[BackendEvent]:
        """Emit `TurnStarted` now, with the pgid, because the process exists (§9.6, §7.8.1).

        Called from the spawn callback so that the core can persist the process group before
        any output arrives. `system/init` then repeats `TurnStarted` with the resolved model
        (SPEC B.2 amendment, issue #36).
        """
        if self._spawned is None:
            self._spawned = self._clock()
        return [] if self._started else self._start()

    def _start(self) -> list[BackendEvent]:
        self._started = True
        return [self._turn_started()]

    def _turn_started(self) -> TurnStarted:
        """The turn's actual settings so far: the argv's effort, and the model zab expects
        until init names the one it resolved (B.2, #1085)."""
        return TurnStarted(
            session_id=self._expected_session,
            turn_id=self.info.turn_id,
            pgid=self.pgid,
            model=self.info.model or self._model,
            effort=self.info.effort,
            effort_supported=self.info.effort_supported,
            lost=self.lost,
        )

    def _answering(self, obj: Mapping[str, Any]) -> list[BackendEvent]:
        """Another model than the turn's answered, or why it did is now known (#1941)."""
        self.models.observe(obj)
        if (words := self.models.words()) == self._moved:
            return []
        self._moved = words
        sid, turn_id = self.info.session_id, self.info.turn_id
        return [TurnStarted(session_id=sid, turn_id=turn_id, moved=words)]

    def _system(self, obj: Mapping[str, Any]) -> list[BackendEvent]:
        if self._tasks.observe(obj):
            # The CLI lists the running tasks and drops a finished one (2.1.283, checked live for
            # the PM on #193: `[task]` → `[]` when it completes). A waited task, a background
            # sub-agent (#660) or a main-thread command (#1065), is never stopped at the turn's
            # end: the CLI waits for it, and its notification's loop ends in a further `result`.
            return []
        if (
            obj.get("subtype") == "task_notification"
            and not obj.get("parent_tool_use_id")
            and obj.get("status") in ("stopped", "killed")
            and self._completed
            and not self._loop_open
        ):
            # ... unless it stops one after all, past the last `result`, and says so: 2.1.283
            # and 2.1.311 at their 5 s kill of a sub-agent's command (`subagent_background_quick`),
            # and 2.1.311 at a command's time limit, with a loop after that takes it back (#1065's
            # live checks L3, L4). `noted` adds the note when no loop follows
            self._stopped_late = True
            return []
        if obj.get("subtype") != "init":
            return []  # hook_started, hook_response, thinking_tokens, … (DECISIONS §9.4)
        if self._multi and self._completed:
            self._loop_open = True  # a steer started a further loop
        events: list[BackendEvent] = []
        model = self.models.asked or obj.get("model")  # the turn's, whatever a later loop's is
        self.info.model = model if isinstance(model, str) and model else None
        if obj.get("model") == model:  # not of the model that a later loop fell back to
            active = obj.get("per_turn_effort_active")
            self.info.effort_supported = active if isinstance(active, bool) else None
        # One TurnStarted if the spawn callback has not sent it yet; otherwise a repeat for the
        # same turn, now with the model, which the core folds into the turn's snapshot (B.2).
        events.extend(self._start() if not self._started else [self._turn_started()])
        self.info.permission_mode = obj.get("permissionMode")
        self.info.cli_version = obj.get("claude_code_version")
        events.extend(self._check_session(obj.get("session_id")))
        if not self._mcp_checked:  # a process's first init: a steer's or a task's loop repeats it
            self._mcp_checked = True
            try:  # a diagnostic: never at the cost of the init's events (Codex on #1212)
                self._log_mcp(obj.get("mcp_servers"))
            except Exception as exc:  # deliberate breadth, as `feed`'s (§9.1)
                log.warning("claude: skipped init's MCP servers (%s)", type(exc).__name__)
        source = obj.get("apiKeySource")
        if source not in (None, "none"):
            # Phase 1 runs on the account's own login (D5); a key in the environment or the
            # settings would bill someone else and bypass the account directory.
            events.append(
                Notice(
                    session_id=self.info.session_id,
                    level="warning",
                    message=f"{CLAUDE_CODE} is using an API key (source: "
                    f"{view.code(str(source))}) instead of a Claude account sign-in.",
                )
            )
        return events

    def _log_mcp(self, servers: Any) -> None:
        """One warning for the process, naming each MCP server not connected at its first init,
        with the time since its spawn (#1106): with `CLAUDE_CODE_MCP_STARTUP_WAIT_MS`, a server
        that hangs holds every turn's first request up to the wait (§9.1), and nothing else
        shows it."""
        missing, count = mcp_not_connected(servers)
        if not count:
            return
        waited = (
            f"{self._clock() - self._spawned:.1f} s" if self._spawned is not None else "unknown"
        )
        named = ", ".join(f"{name}={status}" for name, status in missing)
        if count > len(missing):
            named += f", +{count - len(missing)} more"
        log.warning(
            "claude: turn %s: MCP servers not connected at init (%s after spawn): %s",
            self.info.turn_id,
            waited,
            named,
        )

    def _check_session(self, reported: Any) -> list[BackendEvent]:
        if isinstance(reported, str) and reported and reported != self.info.session_id:
            old, self.info.session_id = self.info.session_id, reported
            return [SessionChanged(session_id=old, new_session_id=reported)]
        return []

    def _assistant(self, obj: Mapping[str, Any]) -> list[BackendEvent]:
        if obj.get("parent_tool_use_id"):
            return []
        self._model_output = True
        if self._multi and self._completed:
            self._loop_open = True
        events: list[BackendEvent] = []
        if not self._started:
            events.extend(self._start())
        self._api_error, self._api_error_text = api_error(
            obj, self._api_error, self._api_error_text
        )
        message = obj.get("message")
        if not isinstance(message, Mapping):
            message = {}
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, Mapping):
                continue
            try:  # one odd block must not drop the rest of the message (PM review on PR #44)
                events.extend(self._assistant_block(obj, message, block, len(events)))
            except Exception as exc:  # deliberate breadth, as in feed() (§9.1)
                log.warning("claude: skipped a malformed assistant block (%s)", type(exc).__name__)
        return events

    def _assistant_block(
        self, obj: Mapping[str, Any], message: Mapping[str, Any], block: Mapping[str, Any], n: int
    ) -> list[BackendEvent]:
        btype = block.get("type")
        if btype == "text":
            text = block.get("text") or ""
            if not isinstance(text, str) or not text.strip():
                return []
            if obj.get("is_api_error_message") or obj.get("error"):
                return []  # kept above (`api_error`)
            self._output = True
            self._last_agent_text = self._loop_text = text
            return [
                ItemCompleted(
                    session_id=self.info.session_id,
                    turn_id=self.info.turn_id,
                    item=ItemInfo(
                        item_id=f"{message.get('id') or 'msg'}:{n}",
                        kind=ItemKind.AGENT_MESSAGE,
                        status=ItemStatus.COMPLETED,
                        title=_one_line(text.splitlines()[0] if text.splitlines() else text),
                        text=text,
                    ),
                )
            ]
        if btype == "tool_use":
            return self._tool_use(block)
        return []

    def _tool_use(self, block: Mapping[str, Any]) -> list[BackendEvent]:
        self._output = True
        name = str(block.get("name") or "")
        tool_id = str(block.get("id") or f"tool{self.info.num_tool_calls}")
        tool_input = block.get("input") or {}
        kind, title = classify_tool(name, tool_input, self._cwd)
        self._pending[tool_id] = _Pending(name=name, kind=kind, title=title, started=self._clock())
        events: list[BackendEvent] = []
        if kind is not ItemKind.PLAN:  # plan tools only move the plan (§9.4 TodoWrite row)
            self.info.num_tool_calls += 1
            events.append(
                ItemStarted(
                    session_id=self.info.session_id,
                    turn_id=self.info.turn_id,
                    item=ItemInfo(
                        item_id=tool_id, kind=kind, status=ItemStatus.IN_PROGRESS, title=title
                    ),
                )
            )
        if name == "TodoWrite":
            self.plan = {
                str(i): (str(t.get("content") or ""), _plan_status(t.get("status")))
                for i, t in enumerate(tool_input.get("todos") or [])
            }
            events.append(self._plan_event())
        elif name == "TaskUpdate":
            task_id = str(tool_input.get("taskId") or "")
            status = tool_input.get("status")
            if task_id in self.plan and status in {"deleted", "removed"}:
                del self.plan[task_id]
            elif task_id:
                text = str(tool_input.get("subject") or self.plan.get(task_id, ("",))[0])
                current = self.plan.get(task_id, (text, "pending"))[1]
                self.plan[task_id] = (text or f"task {task_id}", _plan_status(status, current))
            events.append(self._plan_event())
        return events

    def _plan_event(self) -> PlanUpdated:
        steps = tuple(self.plan[k] for k in sorted(self.plan, key=_task_sort_key))
        return PlanUpdated(session_id=self.info.session_id, turn_id=self.info.turn_id, steps=steps)  # type: ignore[arg-type]

    def _user(self, obj: Mapping[str, Any]) -> list[BackendEvent]:
        if obj.get("isReplay") and not obj.get("parent_tool_use_id"):
            return self._echo(obj)
        if obj.get("parent_tool_use_id") or obj.get("isReplay"):
            return []  # a subagent's, or the CLI's echo of a line zab wrote (`StreamInput`)
        events: list[BackendEvent] = []
        message = obj.get("message")
        if not isinstance(message, Mapping):
            return events
        content = message.get("content")
        if not isinstance(content, list):
            return events
        structured = obj.get("tool_use_result")
        for block in content:
            if not isinstance(block, Mapping):
                continue
            try:  # one odd block must not drop the rest of the message (PM review on PR #44)
                events.extend(self._user_block(block, structured))
            except Exception as exc:  # deliberate breadth, as in feed() (§9.1)
                log.warning("claude: skipped a malformed user block (%s)", type(exc).__name__)
        return events

    def _echo(self, obj: Mapping[str, Any]) -> list[BackendEvent]:
        """The CLI's echo of a line zab wrote: the model has taken it in. A steer's is the
        moment the core marks its message read (#654); the prompt's, and any other, is no event.
        """
        message = obj.get("message")
        content = message.get("content") if isinstance(message, Mapping) else None
        if isinstance(content, list):
            content = "\n".join(
                str(b.get("text") or "")
                for b in content
                if isinstance(b, Mapping) and b.get("type") == "text"
            )
        return self._taken(str(obj.get("uuid")), content if isinstance(content, str) else "")

    def _taken(self, uid: str, text: str | None) -> list[BackendEvent]:
        """A steer taken in, once: its echo, or a result listing it (`user_message_uuids`)."""
        client_id = self._steers.get(uid)
        if not client_id or uid in self._taken_in:
            return []
        self._taken_in.add(uid)
        return [
            ItemCompleted(
                session_id=self.info.session_id,
                turn_id=self.info.turn_id,
                item=ItemInfo(
                    item_id=uid,
                    kind=ItemKind.USER_MESSAGE,
                    status=ItemStatus.COMPLETED,
                    title=_one_line(text or "") or "message",
                    text=text,
                    client_id=client_id,
                ),
            )
        ]

    def _user_block(self, block: Mapping[str, Any], structured: Any) -> list[BackendEvent]:
        events: list[BackendEvent] = []
        if block.get("type") == "text" and str(block.get("text") or "").strip():
            self._last_user_text = str(block["text"]).strip()  # e.g. "[Request interrupted]"
        if block.get("type") != "tool_result":
            return events
        tool_id = str(block.get("tool_use_id") or "")
        if block.get("is_error") and (reason := _approval_reason(block.get("content"))):
            self._reasons[tool_id] = reason  # for the denial notice at the `result` (#677)
        pending = self._pending.pop(tool_id, None)
        if pending is None:
            return events
        is_error = bool(block.get("is_error"))
        detail, exit_code = _result_detail(block.get("content"), structured)
        if pending.name == "TaskCreate" and isinstance(structured, Mapping):
            task = structured.get("task") or {}
            task_id = str(task.get("id") or len(self.plan) + 1)
            self.plan[task_id] = (str(task.get("subject") or pending.title), "pending")
            events.append(self._plan_event())
        if pending.kind is ItemKind.PLAN:
            return events
        events.append(
            ItemCompleted(
                session_id=self.info.session_id,
                turn_id=self.info.turn_id,
                item=ItemInfo(
                    item_id=tool_id,
                    kind=pending.kind,
                    status=ItemStatus.FAILED if is_error else ItemStatus.COMPLETED,
                    title=pending.title,
                    detail=detail,
                    exit_code=exit_code,
                    duration_ms=int((self._clock() - pending.started) * 1000),
                ),
            )
        )
        return events

    def _rate_limit(self, obj: Mapping[str, Any]) -> None:
        info = obj.get("rate_limit_info") or {}
        if isinstance(info.get("unifiedWindows"), Mapping):  # account limits, for `!usage`
            self.info.rate_limits = info["unifiedWindows"]
        reset = info.get("resetsAt")
        if isinstance(reset, int | float) and info.get("status") not in (None, "allowed"):
            self._usage_reset_at = float(reset)

    def _count_call(self, obj: Mapping[str, Any]) -> None:
        """An API call's model, whether the main loop made it, and its counts as `MODEL_COUNTS`
        (the output as streamed so far), the sub-agents' calls included, until the first
        result: each `assistant` record of a call repeats them, under the call's message id."""
        message = obj.get("message")
        if self._restored_models is not None or not isinstance(message, Mapping):
            return
        usage = message.get("usage")
        if isinstance(usage, Mapping) and isinstance(message.get("id"), str):
            model = message.get("model")
            self._calls[message["id"]] = _Call(
                model=model if isinstance(model, str) else None,
                main=obj.get("parent_tool_use_id") is None,
                counts=[*(_as_int(usage.get(key)) for key in _CALL_COUNTS), 0],  # no thinking
            )

    def _restored(
        self, obj: Mapping[str, Any], models: Mapping[str, list[int]]
    ) -> dict[str, list[int]]:
        """What the process's first `result`'s `modelUsage` holds per model besides this
        process's work, as `MODEL_COUNTS`. On `--resume`, the CLI restores the session's
        earlier counts (the `resume` fixture's `modelUsage` has 11,627 cache writes against its
        only loop's 104; the `background_resume` preamble has counts with no API call), so a
        turn's own are the last result's less these (review of #1101, #1105).

        The input counts are exact: each model's in `modelUsage` less those of the calls
        streamed so far that it made (`_usage_key`). A model none of whose input was restored
        had nothing restored: a new session's, a sub-agent's of another model, or the model a
        `!model` switched to. Outputs and thinking are not streamed in full, so a model with
        restored input has its output less the result's own loop's (`usage`, the whole main
        loop's, whatever its models), when every main-loop call streamed so far was that
        model's (or no call was streamed and it is the only model); otherwise less what its
        calls streamed. The error is never an overcount: when a sub-agent of a restored model,
        or a main loop that changed models, ran before the first result of a resumed process,
        what that model's calls output and did not stream yet is left out of the turn's
        (review of #1107: subtracting the whole loop's `usage` from the last call's model
        counted the earlier model's output twice)."""
        streamed = {name: [0] * len(MODEL_COUNTS) for name in models}
        mains: set[str | None] = set()  # the models of the main loop's calls, None: unmatched
        for call in self._calls.values():
            name = _usage_key(call.model, obj.get("modelUsage"), models)
            if name is not None:
                streamed[name] = [a + b for a, b in zip(streamed[name], call.counts, strict=True)]
            if call.main:
                mains.add(name)
        main = next(iter(mains)) if len(mains) == 1 else None
        if not self._calls and len(models) == 1:
            main = next(iter(models))
        usage = obj.get("usage")
        usage = usage if isinstance(usage, Mapping) else {}
        details = usage.get("output_tokens_details")
        details = details if isinstance(details, Mapping) else {}
        loop = [_as_int(usage.get("output_tokens")), _as_int(details.get("thinking_tokens"))]
        restored: dict[str, list[int]] = {}
        for name, counts in models.items():
            left = [max(0, a - b) for a, b in zip(counts, streamed[name], strict=True)]
            inp, _out, read, write, _thinking = left
            if not (inp or read or write):
                restored[name] = [0] * len(MODEL_COUNTS)
                continue
            out, thinking = loop if name == main else (streamed[name][1], 0)
            restored[name] = [inp, max(0, counts[1] - out), read, write]
            restored[name].append(max(0, counts[4] - thinking))
        return restored

    def noted(self, ev: BackendEvent) -> BackendEvent:
        """The turn's completion, with `BACKGROUND_NOTE` when the CLI stopped a background task
        after the last `result` and no loop told the agent of it (Codex round 2 on #1266), as
        for a sub-agent's command, which the CLI stops 5 s after stdin closes (§9.7).
        `run_parsed_turn` applies it to the last completion, once the process has exited. Only
        the bridge's own note at the end is one already there (`ends_with_note`): a quote of it
        is no reason to leave it out, at the end of the answer or before (Codex on #1268)."""
        if (
            not self._stopped_late
            or not isinstance(ev, TurnCompleted)
            or ev.status is not TurnStatus.COMPLETED
            or ends_with_note(ev.final_text)
        ):
            return ev
        return replace(ev, final_text=(ev.final_text or "").rstrip() + "\n\n" + BACKGROUND_NOTE)

    def _result(self, obj: Mapping[str, Any], *, hold: bool = True) -> list[BackendEvent]:
        subtype = str(obj.get("subtype") or "")
        failed = bool(obj.get("is_error")) or subtype.startswith("error")
        text = obj.get("result")
        # a steer the result lists as taken in, if its echo never came: `StreamInput` counts it
        # delivered, and the core marks it read (#654)
        listed = obj.get("user_message_uuids")
        taken = [
            e
            for u in (listed if isinstance(listed, list) else [])
            for e in self._taken(str(u), None)
        ]
        if (
            hold
            and not failed
            and obj.get("num_turns") == 0
            and not (isinstance(text, str) and text.strip())
            and not self._model_output
        ):
            # An empty result before any model output is not necessarily the turn's end. When a
            # resumed session has a background task's notification left from the previous
            # process, Claude Code (2.1.283) reports it first: `task_notification`, `init`, then
            # this result (`num_turns: 0`, no model call), and only then runs the prompt, with a
            # second `init` and the real result. Completing here posted "(no final message)"
            # and dropped the answer (issue #36, Drew's end-to-end test, Wed Oct 7). A lone
            # `/compact` ends with the same shape, so the result is held, not dropped: `finish`
            # uses it when the process exits without anything else.
            self._held_result = obj
            return taken
        events: list[BackendEvent] = []
        self._stopped_late = False  # a loop after a stop told the agent of it
        if not self._started:
            events.extend(self._start())
        events.extend(taken)
        events.extend(self._check_session(obj.get("session_id")))
        events.extend(self._abandon_pending())
        # On failure `result` holds the error text, which the core renders from ErrorInfo (§7.9);
        # the final text is then the last real agent message, if any.
        final_text = self._last_agent_text
        if not failed and isinstance(text, str) and text.strip():
            final_text = text
        counts, cumulative = _result_counts(obj)
        models = model_counts(obj)
        if cumulative:
            if self._restored_models is None:
                self._restored_models = self._restored(obj, models)
            none = [0] * len(MODEL_COUNTS)
            models = {
                name: [
                    max(0, a - b)
                    for a, b in zip(c, self._restored_models.get(name, none), strict=True)
                ]
                for name, c in models.items()
            }
            # the turn's own [fresh input, cache write, cache read, output], over its models
            counts = [sum(c[i] for c in models.values()) for i in (0, 3, 2, 1)]
        self.info.model_counts = models  # the last result's, for `!usage`'s totals (#1105)
        usage = _usage_from_result(obj, counts)
        if self._multi:
            # every result of a steered turn, in order (PM on issue #36, Fri Oct 9): a steer
            # that came too late for one loop gets its own loop and result. A failed loop keeps
            # its last agent text, as a failed turn does, never the result's error text
            has_text = isinstance(text, str) and bool(text.strip())
            part = text if has_text and not failed else self._loop_text
            if part:
                self._texts.append(part)
            final_text = "\n\n".join(self._texts) if self._texts else self._last_agent_text
            usage = _sum_usage(self._usage_total, usage, cumulative)
            self._usage_total = usage
            self._loop_text = None
            self._loop_open = False
        if not failed and self._tasks.stopped():
            # `-p` stops the other background tasks, a sub-agent's own command among them, about
            # 5 s after the result, and nothing can wake the agent for them (PM on issue #36, Wed
            # 17:40; the instructions say so, #189)
            final_text = (final_text or "").rstrip() + "\n\n" + BACKGROUND_NOTE
        model_usage = obj.get("modelUsage")
        providers = sorted(
            {
                str(m.get("provider"))
                for m in (model_usage.values() if isinstance(model_usage, Mapping) else [])
                if isinstance(m, Mapping) and m.get("provider") not in (None, "firstParty")
            }
            - self._providers  # `modelUsage` adds up over a process's results
        )
        self._providers.update(providers)
        if providers:
            events.append(
                Notice(
                    session_id=self.info.session_id,
                    level="warning",
                    message=f"{CLAUDE_CODE} used a third-party provider for this turn: "
                    + ", ".join(view.code(p) for p in providers)
                    + ".",
                )
            )
        error: ErrorInfo | None = None
        if failed:
            error = result_error(
                obj,
                self._api_error,
                self._api_error_text,
                detail=self._last_user_text,
                reset_at=self._usage_reset_at,
            )
            self.info.refresh_race = error.kind is ErrorKind.BACKEND_UNAVAILABLE
            told = obj  # what the API error says of the model hides no sign-in failure (§9.9)
            if error.kind not in (ErrorKind.AUTH, ErrorKind.BACKEND_UNAVAILABLE):
                told = with_error_text(obj, self._api_error_text)
            if is_model_unavailable(told):
                self.info.model_unavailable = True
                said = needs_usage_credits(told)
                error = ErrorInfo(
                    kind=ErrorKind.OTHER, message=model_unavailable_message(self.info.model, said)
                )
        denials = obj.get("permission_denials") or []
        if not isinstance(denials, list):
            denials = []
        # once each, should a later result of the process list them again (as `modelUsage`)
        fresh = [d for d in denials if not _denial_id(d) or _denial_id(d) not in self._denied]
        self._denied.update(_denial_id(d) for d in fresh)
        self.info.denials.extend(_denial_text(d) for d in fresh)
        if fresh:  # one notice for all of this result's denials
            events.append(
                Notice(
                    session_id=self.info.session_id,
                    level="warning",
                    message=_denial_notice(fresh, self._reasons),
                )
            )
        self._completed = True
        self._output = self._output or not failed
        self.info.result = obj
        self.info.status = TurnStatus.FAILED if failed else TurnStatus.COMPLETED
        self.info.final_text = final_text
        self.info.error = error
        self.info.usage = usage
        events.append(
            TurnCompleted(
                session_id=self.info.session_id,
                turn_id=self.info.turn_id,
                status=self.info.status,
                final_text=final_text,
                error=error,
                usage=usage,
            )
        )
        return events

    def _abandon_pending(self) -> list[BackendEvent]:
        events: list[BackendEvent] = []
        for tool_id, pending in self._pending.items():
            if pending.kind is ItemKind.PLAN:
                continue
            events.append(
                ItemCompleted(
                    session_id=self.info.session_id,
                    turn_id=self.info.turn_id,
                    item=ItemInfo(
                        item_id=tool_id,
                        kind=pending.kind,
                        status=ItemStatus.FAILED,
                        title=pending.title,
                        detail="no result before the turn ended",
                        duration_ms=int((self._clock() - pending.started) * 1000),
                    ),
                )
            )
        self._pending.clear()
        return events


def _plan_status(value: Any, default: str = "pending") -> str:
    if value in ("pending", "in_progress", "completed"):
        return str(value)
    if value in ("done", "complete", "resolved"):
        return "completed"
    if value in ("active", "started"):
        return "in_progress"
    return default


def _task_sort_key(k: str) -> tuple[int, int | str]:
    return (0, int(k)) if k.isdigit() else (1, k)


_EXIT_RE = re.compile(r"exit code[: ]+(\d+)", re.I)
_DETAIL_MAX = 2000


def _result_detail(content: Any, structured: Any) -> tuple[str | None, int | None]:
    """An output tail for the status log and the exit code when one is reported."""
    text = ""
    if isinstance(structured, Mapping) and ("stdout" in structured or "stderr" in structured):
        out, err = str(structured.get("stdout") or ""), str(structured.get("stderr") or "")
        text = out if not err else f"{out}\n[stderr]\n{err}" if out else err
    elif isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "\n".join(str(c.get("text") or "") for c in content if isinstance(c, Mapping))
    text = text.strip()
    exit_code: int | None = None
    m = _EXIT_RE.search(text)
    if m:
        exit_code = int(m.group(1))
    if not text:
        return None, exit_code
    return (text if len(text) <= _DETAIL_MAX else "…" + text[-_DETAIL_MAX:]), exit_code


def _denial_text(d: Any) -> str:
    if not isinstance(d, Mapping):
        return str(d)
    name = str(d.get("tool_name") or d.get("tool") or "tool")
    inp = d.get("tool_input") or {}
    _kind, title = classify_tool(name, inp if isinstance(inp, Mapping) else {})
    return f"{name}({title})" if title and title != name else name


def _denial_id(d: Any) -> str:
    """A denial's `tool_use_id`, "" without one."""
    return str((d.get("tool_use_id") if isinstance(d, Mapping) else None) or "")


def _denied_call(d: Any) -> str:
    """What a denial blocked, as its notice shows it: the command's start, else as in logs."""
    if isinstance(d, Mapping) and d.get("tool_name") == "Bash":
        inp = d.get("tool_input")
        return classify_tool("Bash", inp if isinstance(inp, Mapping) else {})[1] or "Bash"
    return _denial_text(d)


#: Who blocks a call, for a participant who has never used Claude Code (issue #677).
CLAUDE_CODE = "Claude Code, the program Claude runs in,"
#: Where Claude Code's reason starts in a denied call's `tool_result` (2.1.283, issue #677).
_APPROVAL = "What required approval: "
_REASON_MAX = 300


def _approval_reason(content: Any) -> str | None:
    """Claude Code's reason for a denial, from the denied call's `tool_result`: the first two
    lines after "What required approval: ", on one line and clipped, back to the last whole
    sentence when there is one; None without it (#677). NULs go before the redaction (§11.6)."""
    if isinstance(content, list):
        content = "\n".join(str(c.get("text") or "") for c in content if isinstance(c, Mapping))
    if not isinstance(content, str) or _APPROVAL not in content:
        return None
    rest = content.replace("\x00", "").split(_APPROVAL, 1)[1]
    lines = [line for line in rest.splitlines() if line.strip()]
    reason = view.clip(redact_secrets("\n".join(lines[:2])), _REASON_MAX)
    if reason.endswith("…") and (end := reason.rfind(". ")) > 0:
        reason = reason[: end + 1]  # not a fragment of the next sentence (review of #678)
    return reason or None


def _denial_notice(denials: list[Any], reasons: Mapping[str, str]) -> str:
    """One notice for a result's denied calls, in plain words (SPEC §9.4, issue #677): who
    blocked them and why they did not run, then each call's start and, when its `tool_result`
    gave one, Claude Code's reason."""
    n = len(denials)
    bash = all(isinstance(d, Mapping) and d.get("tool_name") == "Bash" for d in denials)
    what = ("command" if bash else "action") + ("" if n == 1 else "s")
    it = "It" if n == 1 else "They"
    these = "this" if n == 1 else f"these {n}"
    lines = [
        f"{CLAUDE_CODE} blocked {these} {what} under its safety rules. {it} needed approval, "
        f"which can't be given from Zulip, so {it.lower()} did not run. Claude was told and "
        "can carry on."
    ]
    for d in denials:
        lines.append("- " + view.code(_denied_call(d)))
        if reason := reasons.get(_denial_id(d)):
            lines.append("  Claude Code's reason: " + view.code(reason))
    return "\n".join(lines)


async def run_parsed_turn(
    argv: list[str],
    *,
    env: Mapping[str, str],
    cwd: str,
    prompt: str,
    parser: StreamParser,
    on_event: Callable[[BackendEvent], Any] | None = None,
    on_raw: Callable[[str, str, float], None] | None = None,
    on_start: Callable[[Any], Any] | None = None,
    turn_holder: list[Any] | None = None,
    stream_input: StreamInput | None = None,
) -> tuple[TurnInfo, int]:
    """`run_turn` with the parser attached: every stdout object becomes events (§9.4).

    `on_event` may be a coroutine function or a plain callable; `on_start` receives the
    `ClaudeTurn` once its process exists; `stream_input` makes the turn steerable. Returns
    (`TurnInfo`, exit code).

    A `TurnCompleted` is held until the next event or the process's end, so that the last
    one, and the returned `TurnInfo`, carry the note of a background task the CLI stopped
    after the last `result` (`StreamParser.noted`; Codex round 3 on #1266), which the CLI
    tells of in objects that are no events. Every caller gets the same events, in their order
    (round 4), the last completion once the process has gone.
    """
    held: list[TurnCompleted] = []

    async def deliver(ev: BackendEvent) -> None:
        if on_event is not None:
            res = on_event(ev)
            if asyncio.iscoroutine(res):
                await res

    async def emit(events: list[BackendEvent]) -> None:
        for ev in events:
            if held:  # any event after it, a further loop's first: it wasn't the last
                await deliver(held.pop())
            if isinstance(ev, TurnCompleted):
                held.append(ev)
            else:
                await deliver(ev)

    async def started(turn: Any) -> None:
        parser.pgid = turn.pgid
        if on_start is not None:
            res = on_start(turn)
            if asyncio.iscoroutine(res):
                await res
        await emit(parser.start())  # TurnStarted carries the pgid before any output (§7.8.1)

    async def on_object(obj: dict[str, Any]) -> None:
        await emit(parser.feed(obj))

    try:
        code, stderr_tail = await run_turn(
            argv,
            env=env,
            cwd=cwd,
            prompt=prompt,
            on_object=on_object,
            on_raw=on_raw,
            on_start=started,
            turn_holder=turn_holder,
            stream_input=stream_input,
        )
        await emit(parser.finish(code, stderr_tail))
    finally:
        if held:  # the process is gone, or the run failed: the last completion, noted
            last = held.pop()
            kept = parser.noted(last)
            if kept is not last:
                parser.info.final_text = kept.final_text
            await deliver(kept)
    return parser.info, code
