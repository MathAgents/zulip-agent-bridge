"""The suite's report (issue #263): one JSON file and a Markdown summary for the PR.

Every scenario records its outcome and its timings, each against the issue's threshold. A
timing marked `target` is recorded and shown but does not fail the run (the waker's 45 s).

A timing taken around a wait that the rig couldn't see through for a while (its calls to Zulip
failed and were retried just before the result, #943) keeps those seconds as its `outage`: what
it measured may have taken that much less. It is shown with them, and a bound is decided over
that range: met at both ends, missed at both, or else undecided, which is no FAIL but no result
for the scenario either (as a part that failed on the rig's side twice, #877).
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

#: The issue's scenarios: number → (title, group). The `slow` ones stop the bridge or the VM,
#: or wait for minutes, so they run together, once per batch (`run.py --scenarios slow`), with
#: a fast scenario's parts marked `slow` (`conftest.selected`).
SCENARIOS: dict[int, tuple[str, str]] = {
    1: ("Basics, both agents", "fast"),
    2: ("Catch-up", "fast"),
    3: ("Watchdog", "slow"),
    4: ("Zulip outage", "slow"),
    5: ("Steering", "fast"),
    6: ("!vm and !usage (#204)", "fast"),
    7: ("Commit identity (#214)", "fast"),
    8: ("Lean (#205)", "fast"),
    9: ("File server (#256)", "fast"),
    10: ("Waker", "slow"),
    11: ("Idle stop", "slow"),
    12: ("zab history (#248), !fork (#202) and !btw (#716)", "fast"),
    13: ("Negative: zab-tester2 is ignored", "fast"),
    14: ("Turn begun during startup", "fast"),  # the bridge stopped for seconds (#305)
    15: ("zab sentinel: DM !vm and !restart (#204)", "slow"),
    16: ("Commands as people type them (#709)", "fast"),
    17: ("Sub-agents across a turn's end (#660)", "fast"),
    # its part 6 stops the VM, so it is marked `slow`: it runs with `slow` or `all`, or when 18
    # is named by number or range (#978), never with `fast` alone (`conftest.selected`)
    18: ("Background jobs (#655)", "fast"),
}


def select(spec: str) -> list[int]:
    """`all`, `fast`, `slow`, or numbers and ranges (`1,2,5-7`) → scenario numbers, sorted."""
    chosen: set[int] = set()
    for part in filter(None, (p.strip() for p in spec.split(","))):
        if part == "all":
            chosen |= set(SCENARIOS)
        elif part in ("fast", "slow"):
            chosen |= {n for n, (_, group) in SCENARIOS.items() if group == part}
        else:
            lo, _, hi = part.partition("-")
            first, last = int(lo), int(hi or lo)
            numbers = set(range(first, last + 1))
            if not numbers or not numbers <= set(SCENARIOS):
                raise ValueError(f"no scenario {part!r} (1-{max(SCENARIOS)})")
            chosen |= numbers
    if not chosen:
        raise ValueError("no scenario selected")
    return sorted(chosen)


#: How the report names a bound the rig's outage left undecided
UNDECIDED = "no result for its threshold, which the rig's Zulip outage leaves undecided (#943)"


class Took(float):
    """Seconds measured from a start to a wait's result, with `outage`: those of them in which
    the rig couldn't look, its calls failing just before the result (`TestUser.blind`, #943).
    `Chat.reply` gives one, and `ScenarioResult.timing` reads it; any arithmetic on it gives a
    plain float, with no outage."""

    outage: float

    def __new__(cls, seconds: float, outage: float = 0.0) -> Took:
        took = super().__new__(cls, seconds)
        took.outage = outage
        return took


@dataclass
class Timing:
    name: str
    seconds: float
    low: float | None = None  # at least (idle stop: 10 minutes)
    high: float | None = None  # at most
    target: bool = False  # recorded, never a failure
    #: Seconds of `seconds` in which the rig couldn't see Zulip (#943): what was measured may
    #: have taken as little as `seconds - outage`
    outage: float = 0.0

    def _within(self, seconds: float) -> bool:
        return (self.low is None or seconds >= self.low) and (
            self.high is None or seconds <= self.high
        )

    @property
    def ok(self) -> bool:
        """Every bound met, at `seconds` and at `seconds - outage`."""
        return self._within(self.seconds) and self._within(self.seconds - self.outage)

    @property
    def missed(self) -> bool:
        """A bound missed whatever the outage: `high` by `seconds - outage` too, `low` by
        `seconds`."""
        return (self.high is not None and self.seconds - self.outage > self.high) or (
            self.low is not None and self.seconds < self.low
        )

    @property
    def undecided(self) -> bool:
        """Neither met nor missed for sure: the bound falls within the rig's outage (#943)."""
        return not self.ok and not self.missed

    @property
    def failed(self) -> bool:
        """Missed for sure, and no target: what fails the scenario."""
        return self.missed and not self.target

    def text(self) -> str:
        bounds = []
        if self.low is not None:
            bounds.append(f"≥ {self.low:g} s")
        if self.high is not None:
            bounds.append(f"≤ {self.high:g} s")
        limit = f" ({' and '.join(bounds)}{', target' if self.target else ''})" if bounds else ""
        mark = (
            ""
            if not bounds
            else " ✅"
            if self.ok
            else " ⚠️"
            if self.target
            else " ❔ undecided"
            if self.undecided
            else " ❌"
        )
        outage = f", {self.outage:.1f} s of it the rig's Zulip outage" if self.outage else ""
        return f"{self.name} {self.seconds:.1f} s{outage}{limit}{mark}"


@dataclass
class ScenarioResult:
    number: int
    name: str
    outcome: str = "passed"  # passed | failed | skipped
    seconds: float = 0.0
    timings: list[Timing] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    reason: str = ""  # why it failed or was skipped (one line)
    #: The parts (test functions) that were skipped, even when another part passed: a passed
    #: row with one is only partly tested (codex on #286)
    skipped_parts: list[str] = field(default_factory=list)
    #: Every part the scenario has (collected, selected or not) and the parts that passed: a
    #: part that never ran (a slow part left out of a fast run) keeps it incomplete
    parts: list[str] = field(default_factory=list)
    passed_parts: list[str] = field(default_factory=list)
    #: How the report names it, when not by its number (the admin suite's `A10`, #356)
    label: str = ""
    #: External causes, one line each: a Codex request OpenAI refused with a 429 (#842), or a
    #: failure on the rig's side (#877), and how the part's second run went (`harness.refusal`)
    external: list[str] = field(default_factory=list)
    #: The parts that ran in another form than their own, one line each: the admin suite's A2
    #: e-mail part, refused while the rig's organization hides an address (#1589). Named beside
    #: the scenario on the `Required:` line, and in its Details line or its line under *Not
    #: completely run*, its Result cell marked (#1594); the verdict is as before
    forms: list[str] = field(default_factory=list)

    @property
    def shown(self) -> str:
        return self.label or str(self.number)

    def open_skips(self) -> list[str]:
        """Skipped parts that no other report of the build passed."""
        return [p for p in self.skipped_parts if p not in self.passed_parts]

    def unrun(self) -> list[str]:
        """Parts that neither passed nor were skipped: left out of the selection, or cut off."""
        done = set(self.passed_parts) | set(self.skipped_parts)
        return [p for p in self.parts if p not in done]

    def undecided(self) -> list[Timing]:
        """The timings whose bound, no target, the rig's outage left undecided (#943)."""
        return [t for t in self.timings if t.undecided and not t.target]

    @property
    def complete(self) -> bool:
        """Every part of the scenario ran and passed, every bound decided: what `--require`
        asks for."""
        return (
            self.effective == "passed"
            and not self.open_skips()
            and not self.undecided()
            and all(p in self.passed_parts for p in self.parts)
        )

    @property
    def partial(self) -> bool:
        """Nothing failed, but the scenario, or a part of it, was skipped, or a bound was left
        undecided by the rig's outage: no result for it."""
        return self.effective == "skipped" or (
            self.effective == "passed" and bool(self.open_skips() or self.undecided())
        )

    def timing(
        self, name: str, seconds: float, *, outage: float | None = None, **limits: Any
    ) -> Timing:
        """`seconds` against `limits`; `outage`, the seconds of it in which the rig couldn't
        look (`TestUser.blind`), by default a `Took`'s own (#943)."""
        lost = getattr(seconds, "outage", 0.0) if outage is None else outage
        t = Timing(name, round(seconds, 1), **limits, outage=round(min(lost, seconds), 1))
        self.timings.append(t)
        return t

    @property
    def timings_ok(self) -> bool:
        return not any(t.failed for t in self.timings)

    @property
    def effective(self) -> str:
        """The outcome the report counts: a scenario whose checks passed but which missed a
        threshold (a target aside) failed."""
        return "failed" if self.outcome == "passed" and not self.timings_ok else self.outcome

    def explanation(self) -> str:
        missed = [t.text() for t in self.timings if t.failed]
        over = f"over its threshold: {', '.join(missed)}" if missed else ""
        undecided = [t.text() for t in self.undecided()]
        unsure = f"{UNDECIDED}: {', '.join(undecided)}" if undecided else ""
        external = [f"external cause: {e}" for e in self.external]
        return "; ".join(
            filter(None, [self.reason, over, unsure, *external, *self.forms, *self.notes])
        )


#: An IPv4 address: a VM's, in a cell or a line of a script's output that a scenario notes
#: (#1342), or any in summary.md (`postable`). The rigs' VMs have no other kind. Not the end of an
#: Ubuntu package's version, as in `20230311ubuntu0.24.04.1` (#1430), and that alone: after any
#: other letter it is masked, since the letter may end an escape (a `repr`'s `\\n`, a colour's
#: `\\x1b[0m`).
ADDRESS = re.compile(r"(?<![\d.])(?<!\dubuntu)(?:\d{1,3}\.){3}\d{1,3}(?!\.?\d)")


def masked(text: str) -> str:
    """`text` for a note: each IPv4 address in it written `<address>` (`ADDRESS`)."""
    return ADDRESS.sub("<address>", text)


#: What `postable` takes out beside the addresses `masked` does: an address dashed, in the test
#: files host's name (`203-0-113-5.sslip.io`), escaped too, as in the pattern a failed wait
#: quotes, or in AWS's for a VM (`ip-203-0-113-5`); an EC2 instance's ID, after a letter too,
#: which may end an escape (a `repr`'s `\\n`), but not the end of an image's or an interface's
#: (`ami-`, `eni-`); and an AWS account ID, any 12 digits in a row, but not a hash's: those
#: inside one, or a commit's or a digest's first 12, which a report writes after a backtick, `+`
#: (a version), `-` (a project's name) or the word `commit`.
HIDDEN = (
    (re.compile(r"(?<![\d-])(?:\d{1,3}\\*-){3}\d{1,3}(?=\\*\.sslip\\*\.io)"), "<address>"),
    (re.compile(r"(?:(?<=ip-)|(?<=ec2-))(?:\d{1,3}-){3}\d{1,3}(?!\d)"), "<address>"),
    (re.compile(r"(?<!am)(?<!en)i-[0-9a-f]{17}(?![0-9a-f])|\bi-[0-9a-f]{8,16}\b"), "<instance>"),
    (re.compile(r"(?<![0-9a-f`+-])(?<!commit )\d{12}(?![0-9a-f])"), "<account>"),
)


def postable(summary: str) -> str:
    """`summary.md`'s text, which goes on a pull request, from the report's: every IPv4 address,
    instance ID and AWS account ID in it hidden, wherever it stands: the header, a note of any
    scenario's, a run problem, the *Start-up* (#1430: the headers showed a VM's). Of one cut
    short before it came here, what is left may show."""
    text = masked(summary)
    for shown, instead in HIDDEN:
        text = shown.sub(instead, text)
    return text


def _known(path: Path, data: dict[str, Any], kind: type) -> dict[str, Any]:
    """`data` when each of its keys is a field of `kind` (`Report.read`); else ValueError."""
    if unknown := sorted(set(data) - {f.name for f in fields(kind)}):
        raise ValueError(
            f"{path} was written by a newer harness than this one: {kind.__name__} key(s) "
            f"{', '.join(unknown)} unknown here; read it with the harness that wrote it"
        )
    return data


_RANK = {"skipped": 0, "passed": 1, "failed": 2}


def combine(a: ScenarioResult, b: ScenarioResult) -> ScenarioResult:
    """One row from two parts of a scenario: the worse outcome, both parts' timings and notes."""
    return ScenarioResult(
        a.number,
        a.name,
        max(a.outcome, b.outcome, key=lambda o: _RANK.get(o, 2)),
        round(a.seconds + b.seconds, 1),
        a.timings + b.timings,
        a.notes + b.notes,
        "; ".join(filter(None, [a.reason, b.reason])),
        a.skipped_parts + b.skipped_parts,  # a skipped half stays visible under a passed one
        list(dict.fromkeys(a.parts + b.parts)),
        list(dict.fromkeys(a.passed_parts + b.passed_parts)),
        a.label or b.label,
        a.external + b.external,
        a.forms + b.forms,
    )


@dataclass
class Report:
    commit: str = ""
    wheel: str = ""
    vm: dict[str, str] = field(default_factory=dict)
    started: str = ""
    finished: str = ""
    deploy: str = ""  # the push_config outcome, one line
    results: list[ScenarioResult] = field(default_factory=list)
    #: What went wrong with the run itself (an aborted deploy, pytest's exit status): any fails it
    problems: list[str] = field(default_factory=list)
    #: Scenarios that must pass (`run.py --require`): a skip of one of these is a failure
    required: list[int] = field(default_factory=list)
    #: The summary's heading: the admin suite's report is another (#356)
    title: str = "End-to-end"
    #: The runner's start-up, one line per event (run.py, #690): EC2's states, each SSH probe,
    #: cloud-init, a deploy run again. Each line starts with its UTC time, to set beside the
    #: VM's journal
    boot: list[str] = field(default_factory=list)

    def missed(self) -> list[int]:
        """The required scenarios not completely passed: skipped, a part of them skipped, or
        without a row at all."""
        complete = {r.number for r in self.results if r.complete}
        return [n for n in self.required if n not in complete]

    @property
    def verdict(self) -> str:
        """`FAIL`: a run problem, a scenario failed, or a required one did not pass every part
        (a part skipped, or never run: `missed`). Else `NO-RESULT`: no scenario passed, or one
        was skipped in whole or in part: the run vouches for less than was asked, so it is no
        merge gate (reviewer on #286), except for its required scenarios (AGENTS.md §4.3 item 4).
        Else `PASS`. A part left out of the selection (a slow part in a fast run) counts only
        for a required scenario."""
        if self.problems or self.missed() or any(r.effective == "failed" for r in self.results):
            return "FAIL"
        passed = any(r.effective == "passed" for r in self.results)
        if not passed or any(r.partial for r in self.results):
            return "NO-RESULT"
        return "PASS"

    @property
    def passed(self) -> bool:
        return self.verdict == "PASS"

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")

    @classmethod
    def read(cls, path: Path) -> Report:
        """A report as `write` wrote it; a file of an older harness reads with the defaults of
        what it lacks. A key this harness doesn't know is refused, never dropped: a newer
        harness wrote it, and a row without its `forms` or `external` would say more than was
        run (#1594). That is a ValueError naming the key, as `merge` refuses another build."""
        data = _known(path, json.loads(path.read_text(encoding="utf-8")), cls)
        results = []
        for r in data.pop("results", []):
            timings = [Timing(**_known(path, t, Timing)) for t in r.pop("timings", [])]
            results.append(ScenarioResult(**_known(path, r, ScenarioResult), timings=timings))
        return cls(**data, results=results)

    def merge(self, other: Report) -> None:
        """Add another run's results (the slow scenarios, run after the fast ones). A scenario in
        both keeps both halves (scenario 8's fast checks and its slow cold import, codex on
        #286): their timings and notes, and the worse outcome, so nothing that failed is lost.
        Both runs must have tested the same known build: a merge across commits or wheels, or
        with a run whose build is unknown, would credit one build with another's results
        (codex on #276 and #283), so it raises ValueError."""
        for name in ("commit", "wheel"):
            mine, theirs = getattr(self, name), getattr(other, name)
            if not mine or not theirs or mine != theirs:
                raise ValueError(
                    f"cannot merge reports of different or unknown builds: {name} "
                    f"{mine or '?'} / {theirs or '?'}"
                )
        self.problems = self.problems + other.problems
        self.boot = self.boot + other.boot
        self.required = sorted(set(self.required) | set(other.required))
        rows = {r.number: r for r in self.results}
        for row in other.results:
            mine = rows.get(row.number)
            rows[row.number] = row if mine is None else combine(mine, row)
        self.results = sorted(rows.values(), key=lambda r: r.number)

    def markdown(self) -> str:
        counts = {o: sum(r.effective == o for r in self.results) for o in ("passed", "failed")}
        skipped = sum(r.effective == "skipped" for r in self.results)
        verdict = self.verdict
        vm = ", ".join(f"{k} {v}" for k, v in self.vm.items())
        lines = [
            f"## {self.title}: {verdict} ({counts['passed']} passed, {counts['failed']} failed, "
            f"{skipped} skipped)",
            "",
            f"Commit `{self.commit[:12]}` · wheel `{self.wheel}` · {vm}",
            f"Started {self.started} · finished {self.finished}",
        ]
        if self.deploy:
            lines.append(f"Deploy: {self.deploy}")
        lines += [f"**Run problem:** {p}" for p in self.problems]
        if self.required:
            names = {r.number: r.shown for r in self.results}
            forms = {r.number: f" ({'; '.join(r.forms)})" for r in self.results if r.forms}
            required = [names.get(n, str(n)) + forms.get(n, "") for n in self.required]
            missed = [names.get(n, str(n)) for n in self.missed()]
            lines.append(
                f"Required: {', '.join(required)}"
                + (f" · **not passed: {', '.join(missed)}**" if missed else "")
            )
        lines += ["", "| # | Scenario | Result | Time | Timings |", "|---|---|---|---|---|"]
        icon = {"passed": "✅ pass", "failed": "❌ FAIL", "skipped": "⏭ skip"}
        for r in sorted(self.results, key=lambda r: r.number):
            timings = "<br>".join(t.text() for t in r.timings) or "-"
            # a part refused by OpenAI and run again (#842), or run in another form (#1594):
            # never a plain pass in the table
            result = icon.get(r.effective, r.effective) + (" · ⚠️ external" if r.external else "")
            result += " · ⚠️ another form" if r.forms else ""
            lines.append(f"| {r.shown} | {r.name} | {result} | {r.seconds:.0f} s | {timings} |")
        skips = [r for r in self.results if r.effective != "failed" and not r.complete]
        if skips:
            lines += ["", "### Not completely run (no result for these parts)", ""]
            for r in skips:
                said = [f"skipped: {', '.join(r.open_skips())}"] if r.open_skips() else []
                said += [f"not run: {', '.join(r.unrun())}"] if r.unrun() else []
                parts = f" ({'; '.join(said)})" if said else ""
                # a refused part is named here too, and a part's form (#1589): such a row gets
                # no Details line (#842)
                external = [f"external cause: {e}" for e in r.external]
                undecided = [t.text() for t in r.undecided()]
                unsure = [f"{UNDECIDED}: {', '.join(undecided)}"] if undecided else []
                reason = r.reason or ("" if undecided else "no reason given")
                why = "; ".join(filter(None, [reason, *unsure, *external, *r.forms]))
                lines.append(f"- **{r.shown}. {r.name}**{parts}: {why}")
        details = [r for r in self.results if r.explanation() and r not in skips]
        if details:
            lines += ["", "### Details", ""]
            for r in details:
                lines.append(f"- **{r.shown}. {r.name}** ({r.effective}): {r.explanation()}")
        if self.boot:
            lines += ["", "### Start-up", "", *(f"- {line}" for line in self.boot)]
        return "\n".join(lines) + "\n"
