"""Read-only resolved settings for commands and details (SPEC §4.6, §7.9)."""

import inspect
import logging
import re
from collections.abc import Mapping
from dataclasses import replace

from zab.config import Config
from zab.core import presentation as view
from zab.core import types as t


def effective_settings(backend: t.Backend, session_id: str) -> t.SessionSettings | None:
    """Tolerate backends without the display hook during the additive rollout."""
    hook = getattr(backend, "effective_settings", None)
    if hook is None or inspect.iscoroutinefunction(hook):
        return None
    try:
        result = hook(session_id)
        return result if isinstance(result, t.SessionSettings) else None
    except Exception as exc:
        logging.getLogger(__name__).warning("Settings display unavailable: %s", type(exc).__name__)
        return None


#: The key of a session's stored `extra` that holds the fields a `!model ""` or `!effort ""`
#: cleared and no turn has run without yet, each with the value the backend resolved it to, or
#: None while that isn't known (#1588). A stored `None` alone can't tell a reset from
#: a field never set, and both agents resume a conversation on the model it last ran on.
RESET = "reset"


def reset_fields(settings: t.SessionSettings) -> dict[str, str | None]:
    """The fields among "model" and "effort" marked as reset (`RESET`), with their values. One
    the settings set isn't: a release before the mark sets a value and keeps the mark."""
    marked = settings.extra.get(RESET)
    if not isinstance(marked, dict):
        return {}
    return {f: marked[f] for f in ("model", "effort") if f in marked and not getattr(settings, f)}


def with_resets(settings: t.SessionSettings, marked: Mapping[str, str | None]) -> t.SessionSettings:
    """`settings` with exactly `marked` as reset, in an `extra` of its own."""
    extra = {k: v for k, v in settings.extra.items() if k != RESET}
    if marked:
        extra[RESET] = dict(marked)
    return replace(settings, extra=extra)


def new_topic_defaults(config: Config, backend: str) -> t.SessionSettings:
    """The model and effort a new topic's session is given (§7.2 step 2), as `!model`, `!effort`
    and `!session` name it (#1529): the backend's configured defaults. None where the config
    names none, and for a field a project's `backend_defaults` names for this backend: which
    project a channel has, those answers don't look up."""
    defaults = config.backends[backend].defaults if backend in config.backends else {}
    named = {key for p in config.projects for key in p.backend_defaults.get(backend, {})}
    return t.SessionSettings(
        **{k: None if k in named else defaults.get(k) or None for k in ("model", "effort")}
    )


#: The date a full Claude model name can end in: `claude-haiku-4-5-20251001`, before any `[1m]`.
_DATED = re.compile(r"-\d{8}(?=$|\[)")


def _another_model(one: str, other: str) -> bool:
    """Whether two Claude model names are known to differ, as names: a retired one that Claude
    Code runs as another model counts as its own (§7.9). Only full `claude-…` names tell:
    what an alias (`opus`, `best`, `default`) means is Claude Code's to say, for the account and
    the day (DECISIONS 2026-10-04 and 2026-11-18). A name without its date can mean the dated
    one."""
    one, other = one.casefold(), other.casefold()
    if not (one.startswith("claude-") and other.startswith("claude-")):
        return False
    return one != other and _DATED.sub("", one) != other and one != _DATED.sub("", other)


def _not_the_default(field: str, kind: str, stored: str, value: str, default: str) -> bool:
    """Whether `value`, shown for a topic that stores `stored`, is known not to be `default`
    (#1588). Codex has one name per model (its catalog's `id` is its `model`: codex-rs at 0.169.1
    and 0.177.3), and a terminal can change what a thread runs on, not what the topic stores: the
    value shown decides. On Claude the stored value decides first: a new topic's default is
    stored by its configured name too, and shown as Claude Code resolves it."""
    if kind == "claude" and stored.casefold() == default.casefold():
        return False
    if kind == "claude" and field == "model":
        return _another_model(value, default)
    return value != default


def display_setting(
    field: str,
    overrides: t.SessionSettings,
    effective: t.SessionSettings | None,
    default: str | None = None,
    *,
    kind: str = "",
    asked: bool = True,
) -> str:
    """The value of `field` that `!model`, `!effort` and `!session` show, as Markdown (§7.9).
    Where it differs from `default`, what a new topic is given (`new_topic_defaults`), it names
    `default` too, whether the topic stores a value (#1588) or not (#1529), and neither why they
    differ (a session from before the default, a value set there, a configured model the agent
    refused at creation, `!model ""`, a terminal) nor a command: a bare one can reach the
    topic's other agent too (§4.6), and an agent may refuse it again. For a stored value, `kind`,
    the backend's, says how names compare; where they can't tell, the value stands alone. So it
    does in the reply to a command that sets or clears it (not `asked`). Not set in the topic, it
    reads ` (default)` where it is `default`, or where that is unknown."""
    explicit = getattr(overrides, field)
    resolved = getattr(effective, field) if effective else None
    value = resolved or explicit
    if not value:
        return view.code("default")
    if explicit is None and (default is None or default == value):
        return view.code(value + " (default)")
    if not asked or default is None:
        return view.code(value)
    if explicit is not None and not _not_the_default(field, kind, explicit, value, default):
        return view.code(value)
    return f"{view.code(value)} (the default for new topics is {view.code(default)})"
