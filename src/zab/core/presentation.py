"""Core-owned card/status formatting with safe text boundaries (SPEC §4.9)."""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from zab.core.types import ErrorKind, InvalidSetting, ItemInfo, ItemKind, Renderer, TokenUsage
from zab.render.links import ZULIP_TIME
from zab.render.markdown import normalize, redact_secrets


def code(text: str) -> str:
    # Redacted, and again once on one line, which can make a key's context whole: `curl -u`
    # and a newline before the user, `ZULIP_API_KEY` and one before the `=` (SPEC §11.6, #666).
    text = redact_secrets(redact_secrets(text).replace("\n", " "))
    width = max((len(x) for x in re.findall(r"`+", text)), default=0) + 1
    fence = "`" * width
    return f"{fence} {text} {fence}"


def number(value: int) -> str:
    for scale, suffix in ((1_000_000, "M"), (1_000, "k")):
        if value >= scale:
            return f"{value / scale:.1f}".rstrip("0").rstrip(".") + suffix
    return str(value)


def turn_tokens(usage: TokenUsage | None) -> str | None:
    """A finished turn's token line (#1099): `Tokens: in 60 · cache write 15.3k · cache read
    179.5k · out 1.4k`, the fresh input being the input less the cache's reads and writes.
    None when the backend reported no input or output count, or only zeros (a turn that made
    no request). Never a cost: a subscription isn't billed per token."""
    if usage is None or usage.input_tokens is None or usage.output_tokens is None:
        return None
    read, write = usage.cache_read_tokens, usage.cache_write_tokens
    if usage.input_tokens + usage.output_tokens <= 0:
        return None
    parts = [f"in {number(max(0, usage.input_tokens - (read or 0) - (write or 0)))}"]
    if write is not None:
        parts.append(f"cache write {number(write)}")
    if read is not None:
        parts.append(f"cache read {number(read)}")
    parts.append(f"out {number(usage.output_tokens)}")
    return "Tokens: " + " · ".join(parts)


AGENT_NAMES = {"claude": "Claude", "codex": "Codex"}


#: The notes a backend appends to a turn's final text, as `bridge_note` marks them, which
#: recovery keeps after a snapshot's answer (`SessionActor.completion_notes`, #1227): Codex's
#: that sub-agents still run (`codex_events.subagent_note`) and Claude's that a background job
#: was stopped (`claude_stream.BACKGROUND_NOTE`). Their exact words, so that an agent's text
#: that merely starts as a bridge note isn't one; a test holds both backends to them.
COMPLETION_NOTE = re.compile(
    r"⚠️ \*\*Bridge\*\* \(not Codex\): (?:A sub-agent was|[0-9]+ sub-agents were) still "
    r"running when this turn ended\. (?:Its answer|Their answers) won't be posted here: ask "
    r"Codex about (?:it|them) in a new message, or send !stop to stop (?:it|them)\."
    r"|⚠️ \*\*Bridge\*\* \(not Claude\): A background job was still running when this turn "
    r"ended and has been stopped; ask again to run it in the foreground\."
)


def bridge_note(kind: str, text: str, level: str = "warning") -> str:
    """`text` marked as the bridge's own words, not the agent's (SPEC §4.9, B.4; issue #677):
    🔧 for information, ⚠️ for warnings and errors. `kind` is the bot's backend kind."""
    icon = "🔧" if level == "info" else "⚠️"
    return f"{icon} **Bridge** (not {AGENT_NAMES.get(kind, 'the agent')}): {text}"


def lost_line(kind: str) -> str:
    """The status message's line of a turn that starts without the conversation (#1811). Not
    why, which the bridge doesn't know, nor that the record is deleted: it isn't where the agent
    keeps this session's. Nor that the agent was told: the turn may fail before."""
    name = AGENT_NAMES.get(kind, "The agent")
    return (
        f"⚠️ {name} no longer has its own record of this conversation, so this turn starts "
        f"without it. {name} can read this topic's earlier messages."
    )


def moved_to(program: str, models: Mapping[str, str | None]) -> str:
    """What the status message adds to the turn's model when `program`, the one the agent runs in,
    had others answer (`TurnStarted.moved`, #1941): each by name, with what a safeguard flagged
    the conversation as, "" when that isn't said; None: `program` gave no reason, so none is."""
    said = []
    for model, flagged in models.items():
        name, why = code(model[:80]), f" as {code(flagged[:40])}" if flagged else ""
        said.append(name if flagged is None else f"{name} (flagged by safeguards{why})")
    return f"changed by {program} to " + ", then ".join(said)


#: What a participant can do about a failed turn, for the kinds where they can do something (SPEC
#: §7.9; the maintainer's decision on #1565). A kind says only so much: a usage limit can be a
#: spend limit, which may never reset and which another model may not avoid, and no reset time is
#: known well enough to print; a kind read from an error's text is a guess at a network error.
ADVICE: dict[str, str] = {
    ErrorKind.USAGE_LIMIT: (
        "Usage limit reached. Send your message again once the limit resets or is raised. If it "
        "applies to one model only, another may work (!model). !usage shows the limits the agent "
        "reports."
    ),
    ErrorKind.CONTEXT_WINDOW: (
        "The conversation doesn't fit in the model's context window. Start a new topic; if the "
        "agent still answers here, send !handover first, to have it write down where the work "
        "stands."
    ),
    ErrorKind.NETWORK: (
        "This looks like a network error, or an error at the model's service. Send your message "
        "again in a minute."
    ),
}


#: What stands for an error's message where the backend gave none: one that isn't a string
#: (`session.kept_error`), or a blank one of a kind without advice (`failure`)
NO_MESSAGE = "(no message)"


def failure(kind: str, message: str) -> str:
    """A failed turn's error for the bridge's note (SPEC §7.9): the kind's advice and the message,
    or, for a kind without advice, the kind and the message. The message is "the error", never
    what the agent said: it can be zab's own, such as "Codex turn failed" (#1565)."""
    if (advice := ADVICE.get(kind)) is None:
        return f"{kind}: {message if message.strip() else NO_MESSAGE}"
    return f"{advice} The error: {message}" if message.strip() else advice


def side_failure(agent: str, kind: str, message: str) -> str:
    """A side question's failure, in the words of `failure` (SPEC §7.13). `agent` is the backend's
    kind; `kind` is the error's, or the turn's status when it has no error."""
    name = AGENT_NAMES[agent]
    if kind in ADVICE:
        return f"{name} couldn't answer. {failure(kind, message)}"
    return f"{name} couldn't answer ({kind}): {message}"


def invalid_setting(error: InvalidSetting) -> str:
    name = error.field if error.field in ("model", "effort") else "setting"
    choices = ", ".join(error.valid) or "none reported"
    return f"Unknown {name} {code(error.value or 'default')}. Valid: {code(choices)}" + (
        ". " + code(error.message) if error.message else ""
    )


def block(text: str) -> str:
    text = redact_secrets(text)
    width = max(3, max((len(x) for x in re.findall(r"`+", text)), default=0) + 1)
    fence = "`" * width
    return f"{fence}\n{text}\n{fence}"


def card(row: dict[str, Any], machine: str, resume: str, turns: int) -> str:
    return (
        "**zab session** · 🤖 Session started. Write in this topic to continue (mention "
        "me if others are in the channel); !help lists commands, !session shows details."
    )


#: The states of a turn that ended: its status message's final edit (`EditBounds`, #754).
FINISHED = ("completed", "interrupted", "failed")
#: The agent's notes the status message shows while a turn runs, newest last (issue #654).
NOTES = 3
#: The longest a note may be on the status message; a longer one is cut after a word (#654).
NOTE_CHARS = 500


def _before_time(text: str, cut: int) -> int:
    """`cut`, or the start of the Zulip time (`links.ZULIP_TIME`) it would fall inside."""
    for m in ZULIP_TIME.finditer(text, 0, cut + 107):  # a time is at most 107 characters
        if m.start() >= cut:
            break
        if cut < m.end():
            return m.start()
    return cut


def clip(text: str, limit: int = NOTE_CHARS) -> str:
    """`text` on one line, at most `limit` characters: cut after a whole word, then `…`. Only a
    single word longer than that is cut inside it (issue #654). A Zulip time, `<time:…>`, is
    never cut: a cut inside one goes before it, since half of one shows as raw text (#673),
    and a time counts as one word, so a note that would be left empty is cut inside the word
    after it instead. Redact before: one line defeats the line-anchored rules of
    `redact_secrets` (SPEC §11.6)."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    space = text.rfind(" ", 0, limit)
    cut = _before_time(text, space if space > 0 else limit - 1)
    if cut == 0:  # the only space was inside a time at the start
        cut = _before_time(text, limit - 1)
    return text[:cut].rstrip() + "…"


def status(
    state: str,
    started: float,
    actions: list[ItemInfo],
    renderer: Renderer,
    limit: int,
    plan: tuple = (),
    notes: Sequence[str] = (),
    *,
    model: str | None = None,
    effort: str | None = None,
    effort_supported: bool | None = None,
    ended: float | None = None,
    usage: TokenUsage | None = None,
    line: str = "",
    moved: str = "",
) -> str:
    """The status message (SPEC §4.9, B.2). `notes` are the agent's interim texts, oldest
    first. Nothing in it changes only because time passes (#754): while the turn runs it shows
    when it started, as a Zulip time, and once it ended, how long it took, until `ended`. A
    finished turn's `usage` is a second line (`turn_tokens`), part of the summary's one edit.
    `line` is one of the bridge's own under them (`lost_line`), `moved` goes after the model."""
    heading = {
        "running": "⏳ **Working**",
        "completed": "✅ **Done**",
        "interrupted": "⏹ **Stopped**",
        "failed": "❌ **Failed**",
        "stopping": "⏹ stopping…",
        "error": "⚠️ **Error**",
    }.get(state) or f"**{state[:1].upper()}{state[1:]}**"  # e.g. "backend reconnecting"
    finished = state in FINISHED
    if finished:
        elapsed = max(0, int((ended or time.time()) - started))
        when = f"{elapsed // 60}m {elapsed % 60:02d}s"
    else:
        when = "started <time:" + datetime.fromtimestamp(int(started), UTC).isoformat() + ">"
    lines = [f"{heading} · {when} · {len(actions)} actions"]
    lines[0] += " · " + (code(model) if model else "model default") + (moved and f", {moved}")
    if effort_supported is not False:
        lines[0] += " · effort " + (code(effort) if effort else "default")
    if finished and (tokens := turn_tokens(usage)):
        lines.append(tokens)
    if line:
        lines.append(line)
    selected = actions[-50:] if finished else actions[-8:]
    detail = []
    for item in selected:
        title = (
            code(item.title)
            if item.kind in (ItemKind.COMMAND, ItemKind.FILE_CHANGE)
            else renderer.render_inline(item.title)
        )
        icon = {"in_progress": "⏳", "failed": "❌", "declined": "⛔"}.get(item.status, "✅")
        detail.append(f"- {icon} {title}")
    if plan and not finished:
        glyph = {"pending": "☐", "in_progress": "◐", "completed": "☑"}
        detail.append(
            "Plan: " + " · ".join(f"{glyph[s]} {renderer.render_inline(p)}" for p, s in plan)
        )
    if isinstance(notes, str):
        notes = [notes]  # one note, as callers passed it before #654
    if not finished:
        # Redacted, NULs first as `render_inline` does, before `clip` puts it on one line: the
        # zuliprc rule matches whole lines (SPEC §11.6; review of #658).
        notes = [clip(redact_secrets(normalize(n))) for n in notes if n.strip()][-NOTES:]
        # One quote, a paragraph per note: the `code` or **bold** a cut left open in one note
        # cannot pair with the next note's.
        detail += [
            (">\n> " if i else "> ") + renderer.render_inline(note) for i, note in enumerate(notes)
        ]
    budget = max(0, limit - 200 - len("\n".join(lines)) - 100)
    # Drop whole lines so code spans/mention neutralization cannot be cut open.
    while detail and len("\n".join(detail)) > budget:
        detail.pop(0)
    if detail and detail[0].startswith(">\n"):
        detail[0] = detail[0][2:]  # the first note went: no empty quote line on top
    body = "\n".join(detail)
    if body:
        lines.append("````spoiler Actions\n" + body + "\n````" if finished else body)
    return "\n".join(lines)
