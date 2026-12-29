"""A plan of every workshop, read as the server's bot posts it and the runner records it (#995,
#1031 item 7; docs/ADMIN.md §2.2, §2.4; `zab.admin.fleetwide`): A37's readers.

`!rollout VERSION every-workshop …` and `!trust-fix every-workshop` go to the global admin bot.
Its plan is one plan of the server (`server` in its head), whose targets are the workshops; once
approved, its apply (`runner.Runner._parts`) runs each workshop's part in turn, as that
workshop's own `!rollout VERSION all …` or `!trust-fix all`, and posts in the plan's topic:

- **a result per part,** in admin.toml's order: `✅ **P-12** · <workshop> · `!rollout v… all`:
  done in …` (`❌ … failed at …`, `⏱ … timed out …`), with its script's table and the line
  saying that its commands go to that workshop's own bot;
- **then one line for them all:** `✅ **P-12** · `!rollout v… every-workshop`: 2 of 2 workshops
  done in 3 min 5 s`, or `❌ …: 1 of 2 workshops done in …; <workshop>: failed`; under a
  rollout's, what is left to do in each workshop (#1938, `zab.admin.rolled`; `left_to_do`).

In the audit log, each part has its `apply_start` and `apply_end` under its own workshop, with
`part`, as that workshop's own plan would, so that the ledger reads it as one (`fleet.Ledger`);
`plan_end` follows the last, with each part's outcome. Nothing here posts or reads Zulip but
`approve`, through a `Talk`; the rest is pure, and tested offline against the real runner.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from e2e.admin.harness.chat import POST_MARGIN_S, Plan, Refused, Talk, whole
from zab.admin import fleet
from zab.admin.actions import ROLLOUT_FLOOR_S, ROLLOUT_ROW_S, TRUST_FIX_FLOOR_S, TRUST_FIX_ROW_S

#: A part's result (`runner.Runner._result` with `job.part`): its mark, plan, workshop, the
#: workshop's own command, and what became of it.
PART = re.compile(r"^(✅|❌|⏱) \*\*(P-\d+)\*\* · ([^\s`]+) · `([^`]*)`: ([^\n]*)")
#: The plan's last line (`runner.Runner._parts`): its mark, plan, command, the workshops done of
#: all, the time, and what it says of the others (`<workshop>: failed`, `not begun: …`, a halt).
SUMMARY = re.compile(
    r"^(✅|❌) \*\*(P-\d+)\*\* · `([^`]*)`: (\d+) of (\d+) workshops done in "
    r"([^;\n]+)(?:; ([^\n]*))?"
)
#: The apply's audit events, in the order each part writes them; `plan_end` follows the last.
EVENTS = ("apply_start", "apply_end")
#: Each part's outcome in `plan_end` (`runner.Runner._parts`), by its result's mark.
OUTCOMES = {"✅": "done", "❌": "failed", "⏱": "timed out"}
#: The exit a part's `apply_end` records for the outcomes A37 expects (`applied`): every step
#: done, or its one script's `exited 1` (Codex round 5).
EXITS = {"done": 0, "failed": 1}


@dataclass
class Part:
    """One workshop's part, as its result says: its mark, workshop, command and headline, and
    the result's whole text (its attachments too)."""

    mark: str
    workshop: str
    command: str
    said: str
    text: str = ""


@dataclass
class Summary:
    mark: str
    command: str
    done: int
    total: int
    took: str
    others: str  # "" when every part was done


@dataclass
class Applied:
    """What the bot said of an approved plan of every workshop: its answer to the approval,
    each part's result in the order posted, and its last line, whole."""

    answered: str
    parts: list[Part] = field(default_factory=list)
    summary: Summary | None = None
    last: str = ""

    def part(self, workshop: str) -> Part:
        found = [p for p in self.parts if p.workshop == workshop]
        assert len(found) == 1, f"{workshop}'s results: {[p.said for p in found]}"
        return found[0]


def part_of(text: str, plan_id: str) -> Part | None:
    """`text` as the result of a part of `plan_id`, or None."""
    found = PART.match(text)
    if not found or found.group(2) != plan_id:
        return None
    mark, _, workshop, command, said = found.groups()
    return Part(mark, workshop, command, said, text)


def summary_of(text: str, plan_id: str) -> Summary | None:
    """`text` as the last line of `plan_id`, or None."""
    found = SUMMARY.match(text)
    if not found or found.group(2) != plan_id:
        return None
    mark, _, command, done, total, took, others = found.groups()
    return Summary(mark, command, int(done), int(total), took.strip(), others or "")


def left_to_do(done: Applied, plan_id: str, rows: Mapping[str, Sequence[str]],
               left: Mapping[str, Sequence[str]], again: str = "") -> None:  # fmt: skip
    """An approved rollout's last message is all that must be read (#1938): how many of `rows`, by
    workshop, the release went in on, and for the workshops of `left`, in order, the command
    `again`, `{}` for their rows left; with none, that nothing is left to do. Each part's result
    says so of its own rows, and attaches its output under its workshop's name, the first line
    saying which of how many it is of. AssertionError otherwise."""

    def head(mine: Sequence[str]) -> str:
        n, need = sum(len(rows[ws]) for ws in mine), sum(len(left.get(ws, ())) for ws in mine)
        said = "**Nothing is left to do.**"
        if need:
            said = f"**{need} of {n} rows need{'s' * (need == 1)} something,** listed here."
        each = [f"{ws} {len(rows[ws]) - len(left.get(ws, ()))} of {len(rows[ws])}" for ws in mine]
        more = f": {', '.join(each)}" * (len(mine) > 1)
        return f"{said} The release went in on {n - need} of {n}{more}."

    def sent(mine: Sequence[str]) -> list[str]:
        return [again.replace("{}", " ".join(left[ws])) for ws in mine if left.get(ws)]

    said = [("the last message", done.last, list(rows))]
    said += [(f"{ws}'s part", done.part(ws).text, [ws]) for ws in rows]
    for what, text, mine in said:
        lines = text.split("\n")
        assert lines[1].startswith(head(mine)), f"{what}: {lines[1]!r}, not {head(mine)!r}"
        # its commands alone, in their fences: a part's output, below, begins no line with one
        got = [line for line in lines if line.startswith("!")]
        assert got == sent(mine), f"{what} says to send {got}, not {sent(mine)}"
    for at, ws in enumerate(rows, 1):
        text, name = done.part(ws).text, f"{plan_id}-{ws}-apply.txt"
        assert f"[{name}](" in text, f"{ws}'s part attaches no {name}"
        first = f"\n{ws}: workshop {at} of {len(rows)} of {plan_id}, `"
        assert first in text, f"{name} doesn't begin with its workshop"


def ended(plan_id: str) -> str:
    """What `approve` waits for after the approval: the plan's last line, or the runner's word
    that nothing was done (`❌ P-12 is stale (…): nothing was done.`, the audit log unwritable)."""
    last = rf"(✅|❌) \*\*{plan_id}\*\* · `[^`]*`: \d+ of \d+ workshops done in "
    return rf"^({last}|❌ {plan_id}[ :])"


def read(texts: Sequence[str], plan_id: str) -> tuple[list[Part], Summary | None]:
    """The parts' results and the last line of `plan_id` among the bot's messages `texts`,
    oldest first: everything else (the approval's answer, progress) is left out."""
    parts = [p for t in texts if (p := part_of(t, plan_id)) is not None]
    found = [s for t in texts if (s := summary_of(t, plan_id)) is not None]
    assert len(found) <= 1, f"{plan_id} has {len(found)} last lines"
    return parts, (found[0] if found else None)


async def approve(
    t: Talk, plan: Plan, *, within: float, marks: list[float] | None = None
) -> Applied:
    """`plan` approved as it says, then every result of its apply, once its last line is
    posted, within `within` seconds of the approval's answer: `Refused` when the approval is
    refused; AssertionError when the runner says that nothing was done. `marks` gets Zulip's
    own times (`timestamp`) of the approval's answer, where `within` starts, and of the last
    line (or the runner's word), each as soon as it is read, before the results are (Codex
    rounds 1 to 3 on #1342: the apply's own time, against that bound, whenever the rig saw
    it)."""
    sent = await t.say(plan.approve)
    answer = await t.reply(sent, rf"^(✅ {plan.id} |❌|busy)")
    if not answer["content"].startswith(f"✅ {plan.id} "):
        raise Refused(answer)
    plan.answered = answer["content"].split("\n", 1)[0]
    marks = [] if marks is None else marks
    marks.append(float(answer.get("timestamp", "nan")))
    last = await t.reply(sent, ended(plan.id), within=within)
    marks.append(float(last.get("timestamp", "nan")))
    text = await whole(t.user, last)
    assert summary_of(text, plan.id), f"{plan.id}: {text.split(chr(10))[0]}"
    said = [m for m in await t.user.after(t.narrow, sent)
            if m["sender_id"] == t.bot and m["id"] <= last["id"]]  # fmt: skip
    texts = [await whole(t.user, m) if part_of(m["content"], plan.id) else m["content"]
             for m in said]  # fmt: skip
    parts, summary = read(texts, plan.id)
    return Applied(plan.answered, parts, summary, text)


def within(verb: str, rows: Sequence[int]) -> float:
    """How long the apply of a plan of every workshop may take, its last line posted: each
    part's own deadline (`actions._build_rollout`'s and `_build_trust_fix`'s, by its `rows`),
    and its result's post, in turn."""
    floor, per_row = {"rollout": (ROLLOUT_FLOOR_S, ROLLOUT_ROW_S),
                      "trust-fix": (TRUST_FIX_FLOOR_S, TRUST_FIX_ROW_S)}[verb]  # fmt: skip
    return sum(max(floor, n * per_row) + POST_MARGIN_S for n in rows)


def by_workshop(commands: Sequence[str], script: str) -> dict[str, list[str]]:
    """The plan's steps that run `script`, as argument lists, by the workshop their scope tag
    names (`--scope-tag workshop=<name>`): one each, or AssertionError."""
    out: dict[str, list[str]] = {}
    for line in commands:
        argv = line.split()
        if not any(word.endswith(script) for word in argv):
            continue
        tags = [argv[i + 1] for i, w in enumerate(argv[:-1]) if w == "--scope-tag"]
        named = [tag.removeprefix("workshop=") for tag in tags if tag.startswith("workshop=")]
        assert len(named) == 1, f"a {script} step with workshop tags {named}: {line}"
        assert named[0] not in out, f"two {script} steps for {named[0]}"
        out[named[0]] = argv
    return out


def applied(
    records: Sequence[Mapping[str, Any]],
    plan_id: str,
    parts: Mapping[str, Sequence[str]],
    *,
    verb: str,
    words: Sequence[str],
    outcomes: Mapping[str, str] | None = None,
) -> fleet.Ledger:
    """`plan_id`'s apply in the audit log `records`, as the runner writes it: for each workshop
    of `parts` in turn, its `apply_start` then its `apply_end`, each with `part`, the verb, the
    command's `words` among its arguments and the workshop's rows as `targets`, the end's
    outcome and exit exactly as `outcomes` says (`EXITS`: `done` and 0, by default, or `failed`
    and 1, as its result said `exited 1`; Codex round 5); then `plan_end`, of the server
    (`workshop` ""), with every part's outcome. AssertionError otherwise. Returns the ledger of
    these records alone (`fleet.Ledger`): what the bots take them to mean."""
    outcomes = {ws: (outcomes or {}).get(ws, "done") for ws in parts}
    events = (*EVENTS, "plan_end")
    mine = [r for r in records if r.get("plan") == plan_id and r.get("event") in events]
    seen = [(r["event"], r.get("workshop")) for r in mine]
    want = [(event, ws) for ws in parts for event in EVENTS] + [("plan_end", "")]
    assert seen == want, f"{plan_id}'s apply records: {seen}, not {want}"
    ledger = fleet.Ledger()
    for record in mine:
        ledger.observe(record)
        ws, event, verbed = record["workshop"], record["event"], record.get("verb")
        said = f"{event} of {ws or 'the server'}"
        assert verbed == verb, f"{said}: verb {verbed!r}"
        if event == "plan_end":
            ok = all(o == "done" for o in outcomes.values())
            assert record.get("parts") == outcomes, f"{said}'s parts: {record.get('parts')}"
            ended = (record.get("outcome"), record.get("exit"))
            assert ended == (("done", 0) if ok else ("failed", 1)), f"{said}: {ended}"
            continue
        assert record.get("part") is True, f"{said} without `part`"
        args = record.get("args") or []
        assert all(w in args for w in words), f"{said}: args {args}"
        assert record.get("targets") == list(parts[ws]), f"{said}: targets {record.get('targets')}"
        if event == "apply_end":
            end = fleet.ApplyEnd.read(record)
            assert end is not None, f"{said} doesn't read back: {sorted(record)}"
            ended = (record.get("outcome"), end.exit)
            assert ended == (outcomes[ws], EXITS.get(outcomes[ws])), f"{said}: {ended}"
    return ledger
