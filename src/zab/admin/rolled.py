"""A rollout's summary (#1938; docs/ADMIN.md §2.4 step 5): what is left for a person to do, first in
each `!rollout`'s result, and at the end of one of every workshop (#995).

- **The facts are push_config.py's** (`push_config.needs`): it alone knows what a row's failure,
  skip or note means. The rollout's step passes `--auto-result`, so it prints one line a row, `AUTO`
  and JSON, as the row ends: a script that is killed leaves those of the rows it was done with.
  No text of a VM's begins a line of its output, so none can forge one.
- **A row is fine only by its own line** (`read`): one line, `updated`, that needs nothing. A row
  without one, with two, or with one that doesn't read is unknown, and listed.
- **The text** (`text`): how many rows went in, then each command once for the rows that need it,
  when to send it, and each row's reason. What a VM said is in a code span (`scrub.span`). The
  runner scrubs it, saves it as `runs/P-<n>/summary.txt`, and posts what fits (`fitted`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from zab.admin.scrub import fence, span

VERB = "rollout"
#: The summary as the runner saves it, in `runs/P-<n>/`
SAVED = "summary.txt"
#: The start of push_config.py's line for a row (`push_config.AUTO`, a test keeps them equal)
AUTO = "auto result: "
#: A command as push_config.py names it, `{}` for its rows: one of the admin bots', on one line
_SEND = re.compile(
    r"![a-z][a-z-]{0,20}(?: [A-Za-z0-9.=-]{1,40}){0,8} \{\}(?: [a-z0-9=-]{1,40}){0,8}"
)
#: status.py's JSON in a rollout's output, in the runner's frame of its step
_STATUS = re.compile(r"(?ms)^(── admin/status\.py\n)(.*?)^\{.*?(?=^── admin/status\.py |\Z)")
#: What a cut keeps or leaves whole (`fitted`): a fenced command, or a line
_UNIT = re.compile(r"(?ms)^(`{3,})text\n.*?\n\1$|^[^\n]*$")
UNREAD = "no result of its own to read: what became of it is unknown"
WHEN_UNREAD = "After a look at `!status`"
WHEN_NOT_REACHED = "Now, or once the cause of the failure is fixed"


@dataclass(frozen=True, slots=True)
class Need:
    row: str
    why: str
    send: str
    when: str


@dataclass(frozen=True, slots=True)
class Rolled:
    """One workshop's rows after its rollout; `outcome`, the run's own (`done`, `failed`, …)."""

    workshop: str
    outcome: str
    rows: int
    went_in: int = 0  # the release installed, whatever came after
    pending: int = 0  # waiting for their participants alone
    needs: tuple[Need, ...] = ()


def _row(data: Any) -> tuple[bool, bool, list[tuple[str, str, str]]] | None:
    """A row's line, checked: whether its release went in, whether it waits for its participant,
    and its needs; None for one that doesn't read, or that isn't `updated` and needs nothing."""
    went_in, pending, listed = (data.get(k) for k in ("installed", "pending", "needs"))
    if type(went_in) is not bool or type(pending) is not bool or not isinstance(listed, list):
        return None
    out = []
    for need in listed:
        got = [need.get(k) for k in ("why", "send", "when")] if isinstance(need, dict) else []
        if not got or not all(isinstance(x, str) and x and "\n" not in x for x in got):
            return None
        if not _SEND.fullmatch(got[1]):
            return None
        out.append((got[0], got[1], got[2]))
    if not out and not (data.get("outcome") == "updated" and went_in):
        return None
    return went_in, pending, out


def read(
    output: str, workshop: str, targets: Sequence[str], args: Sequence[str], outcome: str,
    not_reached: str = "",
) -> Rolled:  # fmt: skip
    """`output`, a rollout's, scrubbed, for the rows `targets`; `args`, its command's words, which
    a row without a line is sent again with; `not_reached`, why no row was begun, or ""."""
    lines: dict[str, list[Any]] = {}
    for line in output.split("\n"):
        if line.startswith(AUTO):
            try:
                data = json.loads(line.removeprefix(AUTO))
            except (ValueError, RecursionError):
                continue
            if isinstance(data, dict) and isinstance(data.get("slug"), str):
                lines.setdefault(data["slug"], []).append(data)
    kept = (w for w in args[1:] if w != "all" and w not in targets)
    again = " ".join(("!rollout", *args[:1], "{}", *kept))
    went_in = waiting = 0
    needs: list[Need] = []
    for row in targets:
        found = lines.get(row, [])
        got = _row(found[0]) if len(found) == 1 else None
        if got is None:
            when = WHEN_NOT_REACHED if not_reached else WHEN_UNREAD
            needs.append(Need(row, not_reached or UNREAD, again, when))
            continue
        went_in += got[0]
        waiting += got[1] and not got[2]
        needs += [Need(row, *need) for need in got[2]]
    return Rolled(workshop, outcome, len(targets), went_in, waiting, tuple(needs))


def text(parts: Sequence[Rolled], *, own: bool) -> str:
    """The summary of `parts`, one a workshop; `own`: of one workshop alone, in its own bot's
    channel, which takes the commands."""
    rows, went_in = sum(p.rows for p in parts), sum(p.went_in for p in parts)
    left = sum(len({n.row for n in p.needs}) for p in parts)
    bad = [p.workshop for p in parts if p.outcome != "done" and not p.needs]
    if left:
        head = f"**{left} of {rows} rows need{'s' * (left == 1)} something,** listed here."
    elif bad:
        head = "**No row needs anything.**"
    else:
        head = "**Nothing is left to do.**"
    head += f" The release went in on {went_in} of {rows}"
    if len(parts) > 1:
        head += ": " + ", ".join(f"{p.workshop} {p.went_in} of {p.rows}" for p in parts)
    head += "."
    if bad:
        head += f" But the run of {', '.join(bad)} didn't end well: its result says why."
    if waiting := sum(p.pending for p in parts):
        head += (f" {waiting} wait{'s' * (waiting == 1)} for the participant, to sign in or to "
                 "join Zulip: nothing to send.")  # fmt: skip
    out = [head]
    for part in (p for p in parts if p.needs):
        if not own:
            out.append(f"**{part.workshop}:** to its own bot, in its organizers' channel:")
        for send, when in dict.fromkeys((n.send, n.when) for n in part.needs):
            mine = [n for n in part.needs if (n.send, n.when) == (send, when)]
            names = " ".join(dict.fromkeys(n.row for n in mine))
            out += [f"{when}:", fence(send.replace("{}", names))]
            for why in dict.fromkeys(n.why for n in mine):
                out.append(f"- {', '.join(n.row for n in mine if n.why == why)}: {span(why)}")
    return "\n".join(out)


def fitted(whole: str, room: int) -> tuple[str, int, int]:
    """The first units of a scrubbed summary that fit in `room` characters, each whole, and how
    many of its commands and of its rows' lines that leaves out."""
    units, kept, size = [m.group() for m in _UNIT.finditer(whole)], list[str](), 0
    for unit in units:
        size += len(unit) + 1
        if size > room:
            break
        kept.append(unit)
    if len(kept) == len(units):
        return whole, 0, 0
    while kept and kept[-1].endswith(":"):  # a heading without what it heads
        kept.pop()
    rest = units[len(kept) :]
    commands, lines = (sum(u.startswith(start) for u in rest) for start in ("```", "- "))
    return "\n".join(kept), commands, lines


async def posted(whole: str, room: int, attach: Callable[[], Awaitable[str | None]]) -> str:
    """The summary `whole` as a message has it: cut to `room`, it says what that leaves out, and
    links the whole, which `attach` attaches, or says that this failed."""
    said, commands, left = fitted(whole, room)
    if not left:
        return whole
    link = await attach()
    got = f"in the whole of it, {link}" if link else "left out, as attaching the whole failed"
    more = f"{commands} more command{'s' * (commands != 1)} and " * bool(commands)
    return f"{said}\n*Cut to fit: {more}{left} more line{'s' * (left != 1)} of rows {got}.*"


def shown(output: str) -> str:
    """A rollout's output as its result shows it: without the rows' lines and status.py's JSON,
    which stay in the attachment, so that the last lines hold the script's table."""
    lines = (x for x in output.split("\n") if not x.startswith(AUTO))
    return _STATUS.sub(r"\1\2(its JSON is in the attachment)\n", "\n".join(lines))
