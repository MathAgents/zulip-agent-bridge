"""docs/ORGANIZERS.md quotes the product (#389, and the review of #390).

The runbook is for organizers who will type what it shows and match what the bot answers. So:

- **Commands.** Each code span that starts with `!` parses with the bot's own grammar
  (`zab.admin.grammar.parse`), against a roster of the slugs the examples use, and the command
  reference lists every usage of `grammar.SPECS`, word for word.
- **Answers.** The bot's answers are rendered by the product, then compared, whole, with the
  runbook's code spans (`Quotes`): a conversation with the real bot, planner and runner
  (`botkit`, `Runner`, scripts faked as `test_admin_runner` fakes them); the plans of
  `push_config.py` and `power.py`, from the scripts' own dry runs (`test_admin_plan_fit`); and
  the runner's progress and result lines and the 5-minute guard's texts, from their own
  functions. Plan IDs, hashes, mentions and the audit footer are normalized on both sides; in a
  span, `…` and a `<placeholder>` stand for any text.
- **Both ways.** Every rendered answer the runbook should quote matches a span; every span that
  quotes an answer (it starts with ✅, ❌, ⚠, …) matches a rendered answer, except those in
  `UNPINNED`, each with the reason.
"""

import asyncio
import calendar
import itertools
import json
import re
import sys
import time
import zipfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from zab.admin import autogrow, kept
from zab.admin import runner as runner_mod
from zab.admin.actions import (
    PROTECT_SETTLE,
    ActionError,
    Ending,
    Protection,
    Row,
    build,
    protect_applying,
)
from zab.admin.approvals import DESTRUCTIVE_VERBS, PHRASE_ABOVE_HALF
from zab.admin.bot import ACK
from zab.admin.fleet import REINSTALL, TOUCH, read_roster, read_spares
from zab.admin.grammar import _GROUPS, LATER, SPECS, Command, Context, Roster, Selection, parse
from zab.admin.kept import Setting
from zab.admin.planning import STATUS_COLUMNS, Planning, growth_busy, left_out
from zab.admin.plans import APPLYING, PENDING, PLANNING, REFUSED, Plan, Requirement
from zab.admin.reads import _cell
from zab.admin.runner import TIMEOUT, TIMEOUTS, Ran, Runner, roster_wait
from zab.admin.wakerdown import (
    MISSING_LINE,
    UNREAD_LINE,
    config_back_text,
    down_line,
    down_text,
    entry_lines,
    missing_text,
    named_down_text,
    named_up_text,
    none_missing_text,
    up_text,
)
from zab.core.session import WAITING
from zab.waker.service import STARTING

from .botkit import (
    CODEX_BOB,
    DREW,
    HARVARD,
    HARVARD_CH,
    OLGA,
    OSCAR,
    PAT,
    TEST,
    TEST_CH,
    incoming,
    make_site,
    record_wheel,
    until,
)
from .test_admin_actions import FLEET
from .test_admin_plan_fit import POWER, SRC_CONFIG, Ec2, ScriptRunner, fleet_files, plan_of
from .test_admin_runner import RETAGGED, adopt_spare, calls, fake

DOC = Path(__file__).resolve().parents[2] / "docs" / "ORGANIZERS.md"
BOT = "Workshop admin · harvard-2026"
PRODUCTION = re.compile(r"^v\d+\.\d+\.\d+$", re.ASCII)  # admin.toml's release = "final"
ROSTER = Roster(("alice", "bob", "carol", "dave"), ("zab-spare-1", "zab-spare-2"))
CTX = Context(901, BOT, PRODUCTION, ROSTER)
UPLOAD = " [roster.csv](/user_uploads/2/ab/xyzXYZ_-12/roster.csv)"
#: Commands of the participants' own bots, which the runbook names.
PARTICIPANT = frozenset(
    {"!login", "!tools", "!vm", "!restart", "!restart codex", "!session", "!detach", "!new"}
    | {"!unmentioned", "!unmentioned all", "!unmentioned last"}  # #878
    | {"!effort"}  # a session's, which the workshops' default starts (#1098)
    | {"!stop NAME", "!stop jobs"}  # a topic's background jobs (#655), not the admin bot's !stop
)
#: A command named by its verb alone, as prose does: `!teardown`, `!roster import`, `!waker on`;
#: and `!` itself.
NAMES = frozenset(
    ["!", *("!" + name for name in (*SPECS, *_GROUPS, *LATER))]
    + [f"!{verb} {on}" for verb in ("protect", "waker") for on in ("on", "off")]
)
_RUN = re.compile(r"`+")
#: What starts a quoted answer of the bot.
MARKS = ("✅", "❌", "⚠", "⏳", "⏱", "⌛", "⏹", "🚫", "busy:")
#: Quoted answers that no rendering here reaches, and why.
UNPINNED = {
    "⚠ **P-42**: the encrypted backup after it failed: …. The apply is unaffected; a deployer "
    "should look (docs/ADMIN.md §1.7).": "needs an apply that changes ws/; test_admin_backup",
}


def spans(text: str) -> list[str]:
    """The inline code spans of `text` (CommonMark: a run of n backticks to the next run of
    exactly n), outside fenced blocks, with a table cell's `\\|` read as `|`."""
    out: list[str] = []
    prose = "\n".join(line for line in _unfenced(text.split("\n")) if line is not None)
    pos = 0
    while (opening := _RUN.search(prose, pos)) is not None:
        n = len(opening.group())
        closing = next(
            (m for m in _RUN.finditer(prose, opening.end()) if len(m.group()) == n), None
        )
        if closing is None:
            pos = opening.end()
            continue
        body = prose[opening.end() : closing.start()].replace("\n", " ")
        if len(body) > 2 and body.startswith(" ") and body.endswith(" "):
            body = body[1:-1]
        out.append(body.replace("\\|", "|"))
        pos = closing.end()
    return out


def _unfenced(lines: list[str]) -> list[str | None]:
    """The lines outside fenced code blocks; None for those inside (and the fences)."""
    inside, out = False, list[str | None]()
    for line in lines:
        if line.lstrip().startswith("```"):
            inside = not inside
            out.append(None)
        else:
            out.append(None if inside else line)
    return out


TEXT = DOC.read_text(encoding="utf-8")
SPANS = spans(TEXT)
USAGES = {spec.usage for spec in SPECS.values()}


# ---------------------------------------------------------------------------------- commands


def test_the_runbooks_nothing_to_change_answers_are_the_bots() -> None:
    """#708: each `☑` answer the runbook quotes is `planning.unchanged_title`'s, for its plan
    and its command as the grammar normalizes it."""
    from zab.admin.planning import unchanged_title
    from zab.admin.plans import UNCHANGED
    from zab.admin.runner import NOTHING_TO_CHANGE

    quoted = [s for s in SPANS if s.startswith("☑ ")]
    assert len(quoted) >= 4, quoted
    for span in quoted:
        found = re.fullmatch(r"☑ \*\*P-(\d+)\*\* · `([^`]+)`: .*", span)
        assert found, span
        plan = Plan(int(found[1]), "harvard-2026", HARVARD, OLGA, found[2], UNCHANGED, 0.0,
                    None, (), "", None, None, None, "", None)  # fmt: skip
        assert span == unchanged_title(plan, NOTHING_TO_CHANGE), span
        upload = UPLOAD if found[2] == "!roster import" else ""
        parsed = parse(found[2] + upload, CTX)
        assert isinstance(parsed, Command) and parsed.text() == found[2], span


def test_the_runbook_names_every_command_that_answers_nothing_to_change() -> None:
    """§2.3's list of the commands that answer `☑` is the verbs whose dry run may say so
    (`actions.Verb.nothing`), each named, and no other (review of #817, B1)."""
    from zab.admin.actions import VERBS

    found = re.search(r"Only (`!roster sync`[^\n]*?) answer this way\.", TEXT)
    assert found, "§2.3's list of the commands that answer ☑"
    named = set(re.findall(r"`!([a-z -]+?)`", found[1]))
    assert named == {verb for verb, spec in VERBS.items() if spec.nothing}, named


def test_the_doc_has_commands_to_check() -> None:
    assert len([s for s in SPANS if s.startswith("!")]) > 100


def test_the_region_refusals_the_runbook_quotes_are_the_bots() -> None:
    """§3.7's two refusals of a named row recorded for another region (#1559): one with a VM
    there, and one with no VM, each word for word as `actions.build` says it."""
    for row, slots in (
        (Row("erin", "198.51.100.7", "us-east-2"), {}),
        (Row("erin", region="us-east-2"), {"erin": "<slug>", "us-east-2": "<its region>"}),
    ):
        fleet = replace(FLEET, rows=(row,))
        with pytest.raises(ActionError) as refused:
            build(Command("stop", selection=Selection(slugs=("erin",))), fleet)
        said = str(refused.value)
        for word, slot in ({"us-west-2": "<region>"} | slots).items():
            assert word in said, (word, said)
            said = said.replace(word, slot)
        assert said in SPANS, said


def test_the_launch_note_the_runbook_quotes_is_the_bots() -> None:
    """§3.5's line of a `!launch` that gives a row with a record a new VM (#1559), and §4.1's row
    on the multi-party switch, which needs nothing named again since."""
    had = {key: Setting(value, False, "P-1") for key, value in kept.DEFAULTS.items()}
    had["raw-log"] = Setting("meta", True, "P-1")
    fleet = replace(FLEET, rows=(Row("alice"),), kept={"alice": had})
    (note,) = build(Command("launch", selection=Selection(slugs=("alice",))), fleet).notes
    assert f"``{note}``" in TEXT
    assert "A row that had no VM at that rollout gets the switch with its next one" in TEXT
    assert "name `multi-party=off` in that row's first rollout" not in TEXT


def test_every_command_in_the_runbook_parses_with_the_bots_grammar() -> None:
    bad = []
    for span in SPANS:
        if span.startswith(f"@**{BOT}** !"):
            command = span
        elif span.startswith("!") and span not in USAGES | NAMES | PARTICIPANT:
            command = span + UPLOAD if span.startswith("!roster import") else span
        else:
            continue
        result = parse(command, CTX)
        if not isinstance(result, Command):
            bad.append(f"{span!r}: {getattr(result, 'reason', getattr(result, 'why', ''))}")
    assert not bad, "\n".join(bad)


def test_the_command_reference_lists_every_usage_word_for_word() -> None:
    missing = sorted(USAGES - set(SPANS))
    assert not missing, missing


def test_the_rules_the_runbook_states_are_the_bots() -> None:
    """The phrase and two-approver classes (§1.2), the time limits (§2.4), the wait after a
    `!protect` (§5.4) and the plans that make a row's sync forgotten (§5.1)."""
    assert PHRASE_ABOVE_HALF == {"stop", "rollout", "idle-stop", "uninstall"}
    assert "| `!stop`, `!rollout`, `!idle-stop` or `!uninstall` of more than half the" in TEXT
    # #1559: its fleet as `approvals.requirement` counts it, here and in ADMIN §2.5; the count
    # itself is pinned by test_admin_retire (a retired row) and test_admin_approvals (excluded)
    assert "*the fleet* means the rows that have a VM, but not those a `!retire` ended" in TEXT
    assert (
        "A row `!roster remove` excluded counts while it has a VM, though `all` leaves it out."
        in TEXT
    )
    admin = (DOC.parent / "ADMIN.md").read_text(encoding="utf-8")
    assert (
        "the fleet is the rows with a VM (an `ip` or `instance` in the roster) that no `!retire` "
        "ended (§3.3), an excluded one included, though `all` leaves it out;" in admin
    )
    assert DESTRUCTIVE_VERBS == {"teardown", "deactivate-bots", "retire", "month-end schedule"}
    assert (
        "| `!retire`, `!teardown`, `!deactivate-bots` or `!month-end schedule` | 2 different "
        "people, or 1 global admin |" in TEXT
    )
    assert (TIMEOUT, TIMEOUTS) == (900, {"launch": 3600, "trust-fix": 3600} | dict.fromkeys(
        ("rollout", "final-sync", "export", "teardown", "upgrade-server", "upgrade-files"),
        1800))  # fmt: skip
    assert (
        "The limits are 60 minutes for `!launch`; for `!trust-fix`, 60 minutes, or 2.5 minutes "
        "a row above 24 (§4.4); for `!rollout`, 30 minutes, or a minute a row above 30 (§3.5); "
        "30 minutes for `!final-sync`, "
        "`!export`, `!teardown`, `!upgrade-server` and `!upgrade-files`; for "
        "`!retire`, 60 minutes, "
        "or 20 minutes a row above three, "
        "and 55 minutes more a row with `export` (§5.3); 15 minutes for anything else." in TEXT
    )
    from zab.admin.actions import (
        EXPORT_ROW_S,
        RETIRE_FLOOR_S,
        RETIRE_ROW_S,
        ROLLOUT_FLOOR_S,
        ROLLOUT_ROW_S,
        START_AT_ONCE,
        TRUST_FIX_FLOOR_S,
        TRUST_FIX_ROW_S,
    )

    assert (TRUST_FIX_FLOOR_S, TRUST_FIX_ROW_S) == (3600, 150)  # #992, §4.4; #995
    assert (ROLLOUT_FLOOR_S, ROLLOUT_ROW_S, START_AT_ONCE) == (1800, 60, 8)  # #995, §3.5
    assert "At most 8 at a time." in TEXT and "`power`" in TEXT
    assert "within 60 minutes, or 2.5 minutes a row above 24 (103 minutes for 41 rows)" in TEXT

    assert (RETIRE_FLOOR_S, RETIRE_ROW_S, EXPORT_ROW_S) == (3600, 1200, 3300)  # the review of #566
    assert "The apply stops at 60 minutes, or 20 minutes a row above three, and 55" in TEXT
    assert PROTECT_SETTLE == 300 and "for 5 minutes:" in TEXT
    assert TOUCH == {"launch", "adopt-spare", "start", "rollout", "final-sync", "retire"}
    assert REINSTALL == {"launch", "adopt-spare", "rollout"}
    assert (
        "- `!launch`, `!adopt-spare`, `!start`, `!rollout`, `!final-sync` or `!retire` makes the "
        "bot forget the row's sync;\n- `!launch`, `!adopt-spare` and `!rollout`, which "
        "bring" in TEXT
    )
    assert all(column in SPANS for column in STATUS_COLUMNS)  # the plan's status table (§2.2)


def status_examples() -> list[str]:
    """§3.6's `!status alice` and `!status all`, rendered by the product (#439) from rows of
    status.py's own (`fleet_json`): alice runs a Claude turn, bob's allowlist waits for his
    Zulip ID, carol is stopped (EC2's state alone), dave's memory and disk are under strain and
    his sentinel is down (#588)."""
    from zab.admin.planning import status_reply
    from zab.admin.scrub import Scrubber

    from .test_admin_plan_fit import STATUS

    def vm(slug, bridge, logins, **kw):
        row = STATUS.VmStatus(slug=slug, host="198.51.100.1", bridge=bridge, zab_version="0.2.15")
        row.codex_login, row.claude_login = logins
        row.sentinel = "ok"  # #588
        row.idle_stop = {"enabled": True, "active": True, "minutes": 60, "last_verdict": None}
        row.running_turns, row.active_sessions = [], 0
        row.metrics = {"load1": 0.4, "cpus": 8, "mem_total_kib": 32_594_412,
                       "mem_available_kib": 29_557_000, "disk_percent": 23}  # fmt: skip
        for key, value in kw.items():
            setattr(row, key, value)
        return row

    at = calendar.timegm((2026, 10, 27, 14, 5, 0))
    turn = {"bot": "claude", "backend": "claude", "started_at": "2026-10-27T13:58:00Z"}
    verdict = "2026-10-27T14:00:00Z stay up: zab active 3 min ago"
    alice = vm(
        "alice",
        "active",
        ("ok", "no"),
        last_activity=float(at),
        running_turns=[turn],
        idle_stop={"enabled": True, "active": True, "minutes": 60, "last_verdict": verdict},
    )
    failure = (
        "codex:allowlist: no allowed user yet: no Zulip user with the allowed e-mail "
        "visible to this bot (not joined yet, or the address is hidden from members)"
    )
    bob = vm(
        "bob",
        "active, doctor FAIL",
        ("ok", "ok"),
        doctor_failures=[failure],
        last_error=STATUS.first_line(failure, 80),
    )
    carol = STATUS.VmStatus(slug="carol", host="198.51.100.3", bridge="stopped")
    full = "/dev/root 203056560 178000000 15600000 92% /"  # 15 GB left (#552)
    dave = vm("dave", "active, sign-in pending", ("no", "no"), mem="29/31G !",
              disk=STATUS.load_columns(full)["disk"], sentinel="down")  # fmt: skip
    dave.metrics = {**dave.metrics, "mem_available_kib": 2_000_000,
                    **STATUS.load_numbers(full)}  # fmt: skip
    return [status_reply(json.dumps(STATUS.fleet_json(rows)), Scrubber(), limit=10000).text
            for rows in ([alice], [alice, bob, carol, dave])]  # fmt: skip


def test_the_status_examples_are_the_bots() -> None:
    """§3.6 shows `!status`'s answers as Zulip does: each line of each, the fences aside."""
    lines = TEXT.split("\n")
    for answer in status_examples():
        missing = [
            x for x in answer.split("\n") if x and not x.startswith("```") and x not in lines
        ]
        assert not missing, "\n".join(missing)


# ----------------------------------------------------------------------------------- quotes


def normalize(text: str) -> str:
    """A plan's ID, its hash and a silent mention as Zulip shows it (the name alone)."""
    text = re.sub(r"@_\*\*([^|*]+)\|\d+\*\*", r"\1", text)
    text = re.sub(r"\bP-\d+\b", "P-n", text)
    text = re.sub(r"(?<![0-9a-f])[0-9a-f]{12}(?![0-9a-f])", "<hash12>", text)
    return re.sub(r"(!approve P-n )[0-9a-f]{6}\b", r"\1<hash6>", text)


def pattern(span: str) -> re.Pattern[str]:
    """A span as a pattern: `…` and a `<placeholder>` (not the hashes) stand for any text."""
    parts = re.split(r"(…|<[a-z ]+>)", normalize(span))
    return re.compile("".join(".+?" if i % 2 else re.escape(p) for i, p in enumerate(parts)))


PATTERNS = [(span, pattern(span)) for span in SPANS]


#: A span quotes a line only with this many characters besides its wildcards: `<n>` alone, or
#: `**P-42** · …`, would quote anything.
LITERAL = 12


def quoted(line: str) -> str | None:
    """The span that quotes `line` whole, or None."""
    text = normalize(line)
    return next((span for span, p in PATTERNS if literal(span) and p.fullmatch(text)), None)


def literal(span: str) -> bool:
    return len(re.sub(r"…|<[a-z ]+>", "", normalize(span))) >= LITERAL


def lines(posts: list[str]) -> list[str]:
    """Each post's lines, its audit footer left out."""
    footer = re.compile(r"`audit #\d+ · chain [0-9a-f]{12}`")
    return [x for post in posts for x in post.split("\n") if x and not footer.fullmatch(x)]


#: Where the plans start: the doc's examples are P-42.
FLOOR = 41
#: The doc's plan time: posted at 15:41 UTC, it expires at 15:51 (§2.2's header).
POSTED = calendar.timegm((2026, 10, 28, 15, 41, 0))
VMS = {"alice": "i-1", "bob": "i-2"}


@pytest.fixture
def run_site(tmp_path, monkeypatch):
    """botkit's server with the real `Runner` and faked scripts, as `test_admin_runner`'s."""
    site = make_site(tmp_path)
    layout = replace(site.paths.layout, release=str(tmp_path / "release"), python=sys.executable)
    site.paths = replace(site.paths, layout=layout)
    for name, value in (("PROGRESS", 0.05), ("GRACE", 0.3), ("STOP_GRACE", 0.3), ("DRAIN", 1.0)):
        monkeypatch.setattr(runner_mod, name, value)
    wait = "while os.path.exists({!r}): time.sleep(0.02)\n"
    long = (
        'if DRY and "--all" in sys.argv:\n    print("\\n".join(f"line {n}" for n in range(45)))\n'
    )
    fake(site, "aws/power.py", wait.format(str(tmp_path / "hold-power")) + long
         + 'print("would stop")')  # fmt: skip
    answer = {"schema": 1, "vms": [], "summary": {}, "ec2_error": None}
    fake(site, "admin/status.py", wait.format(str(tmp_path / "hold-status"))
         + f"print(json.dumps({answer!r}))")  # fmt: skip
    fake(site, "admin/zulip_provision.py", 'print("would deactivate")')
    fake(site, "aws/teardown.py", 'print("terminate i-2 ws-bob (running, participant bob)")')
    (tmp_path / "state" / "runs" / f"P-{FLOOR}").mkdir(parents=True)
    site.clock.now = float(POSTED)
    return site


async def start(site):
    srv = site.server()
    srv.planner = Planning(Runner(srv, vms=lambda fleet, names: {n: VMS.get(n) for n in names}))
    await srv.start()
    return srv


async def settle(srv):
    while srv.planner.tasks:
        await asyncio.gather(*list(srv.planner.tasks), return_exceptions=True)


def _write(path: Path, text: str) -> None:
    path.write_text(text)


def _read(path: Path) -> str:
    return path.read_text()


def _hold(path: Path, on: bool) -> None:
    """A fake script waits while `path` exists (`run_site`)."""
    if on:
        path.touch()
    else:
        path.unlink()


def _wheel(site) -> None:
    """`test_admin_plan_fit`'s wheel of v0.2.15, all that a dry run reads of the release."""
    wheels = Path(site.paths.layout.wheels)
    wheels.mkdir()
    wheel = wheels / "zulip_agent_bridge-0.2.15-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as whl:
        whl.write(SRC_CONFIG, "zab/config.py")
    record_wheel(wheel)


async def converse(site) -> list[str]:
    """§1.3, §2.1 to §2.5 and §5.3's answers, from the real bot, planner and runner."""
    async with asyncio.timeout(120):  # a fake script that waits never hangs the suite
        return await _converse(site)


async def _converse(site) -> list[str]:
    roster = site.tmp / "ws" / "harvard-2026" / "roster.csv"
    spares = site.tmp / "ws" / "harvard-2026" / "out" / "spares.json"
    srv = await start(site)
    ids = itertools.count(10**6)  # after every post of the fake realm
    bots = {HARVARD: next(b for b in srv.bots if b.user_id == HARVARD)}
    bots[TEST] = next(b for b in srv.bots if b.user_id == TEST)

    async def say(text, sender=OLGA, bot=HARVARD, stream=HARVARD_CH, wait=True, **kw):
        await bots[bot].on_message(incoming(sender, text, stream=stream, mid=next(ids), **kw))
        if wait:
            await settle(srv)

    def plan(n):
        return srv.store.get(n)

    try:
        whole = _read(roster)
        _write(roster, whole.split("\n", 1)[0] + "\n")
        await say("!roster show")
        _write(roster, whole)
        for text in ("!help", "!plans", "!console", "!status", "!status all\n!stop all",
                     "!status erin", "!rebind", "!roster import", "!retire all",
                     "!roster import [roster.txt](/user_uploads/2/ab/roster.txt)"):  # fmt: skip
            await say(text)
        await say("!plans", stream=None, to=(HARVARD,))
        await say("`!stop bob`")  # §2.1: a command sent as code (#546)
        glued = "@**Workshop admin · harvard-2026**!status all"  # §2.1: no space (#650)
        await say(glued, flags=("mentioned",))
        await say("!status\u00a0all")  # §2.1: a no-break space between the words (#1533)
        await say("!status all", sender=PAT)
        await say("hello", sender=CODEX_BOB)
        site.realm.subscribers[HARVARD_CH].add(PAT)
        site.realm.privacy[HARVARD_CH] = "public"  # §1.2: the check that it is private (#347)
        await srv.membership(bots[HARVARD])
        site.realm.subscribers[HARVARD_CH].discard(PAT)
        del site.realm.privacy[HARVARD_CH]
        _write(spares, "{")
        await say("!status all")
        spare = {"harvard-2026/us-west-2/zab-spare-1": {"ip": "198.51.100.9"}}
        _write(spares, json.dumps(spare))
        _hold(site.tmp / "hold-status", True)
        await say("!status alice", wait=False)
        await until(lambda: "harvard-2026" in srv.planner.reading)
        await say("!status bob", wait=False)
        _hold(site.tmp / "hold-status", False)
        await settle(srv)
        # P-42, a change; P-43, above half the fleet; P-44, destructive
        await say("!stop bob")
        assert plan(42).state == PENDING
        h42 = plan(42).hash[:6]
        await say("!approve P-42 000000", sender=OSCAR)
        await say(f"!approve P-42 {h42} stop 1", sender=OSCAR)
        await say("!stop all")
        await say(f"!approve P-43 {plan(43).hash[:6]}")
        await say("!deactivate-bots alice")
        h44 = plan(44).hash[:6]
        await say(f"!approve P-44 {h44} deactivate-bots 1")
        await say(f"!approve P-44 {h44} deactivate-bots 1")
        await say("!reject P-44", sender=OSCAR)
        await say(f"!approve P-44 {h44} deactivate-bots 1", sender=OSCAR)
        await say(f"!approve P-42 {h42}", sender=DREW, bot=TEST, stream=TEST_CH)
        # refused: P-45 to P-48
        for text in ("!rollout v0.2.15 alice", "!adopt-spare carol zab-spare-1",
                     "!waker on alice", "!teardown bob"):  # fmt: skip
            await say(text)
        # STALE: P-42 after a roster edit; P-49 after its row is renamed
        edited = whole.replace("carol,Carol", "carol,Caroline")
        _write(roster, edited)
        await say(f"!approve P-42 {h42}")
        await say("!stop bob")
        _write(roster, edited.replace("bob,Bob", "robert,Bob"))
        await say(f"!approve P-49 {plan(49).hash[:6]}")
        _write(roster, whole)
        # P-50, still being prepared; then busy behind P-43 applying
        _hold(site.tmp / "hold-power", True)
        await say("!stop alice", wait=False)
        await until(lambda: plan(50) is not None and plan(50).state == PLANNING)
        await say("!approve P-50 000000", sender=OSCAR, wait=False)
        _hold(site.tmp / "hold-power", False)
        await settle(srv)
        srv.store.move(43, (PENDING,), APPLYING)
        await say(f"!approve P-50 {plan(50).hash[:6]}")
        srv.store.move(43, (APPLYING,), PENDING)
        # expired: an approval after the TTL, then the tick
        site.clock.now += srv.config.plan_ttl_minutes * 60
        await say(f"!approve P-50 {plan(50).hash[:6]}")
        await srv.planner.tick()
        # P-51 (its rows' heading), completed by a global admin's approval alone (#558); P-52,
        # by two organizers'; each then STALE, the roster edited since, so nothing applies
        await say("!teardown bob unsynced")
        await say("!deactivate-bots bob")
        h51, h52 = plan(51).hash[:6], plan(52).hash[:6]
        _write(roster, edited)
        await say(f"!approve P-51 {h51} teardown 1 unsynced", sender=DREW)
        await say(f"!approve P-52 {h52} deactivate-bots 1")
        await say(f"!approve P-52 {h52} deactivate-bots 1", sender=OSCAR)
        _write(roster, whole)
        # interrupted: P-53 applying when the bots restart
        await say("!stop alice")
        srv.store.move(53, (PENDING,), APPLYING)
        # §3.7: P-54, `!stop all` of a workshop whose rows record no VM, refused at once (#1550)
        _write(roster, whole.replace("198.51.100.1,", ",").replace("198.51.100.2,", ","))
        await say("!stop all")
        _write(roster, whole)
    finally:
        await srv.close()
    srv = await start(site)
    await srv.close()
    return [post["content"] for by in (HARVARD, TEST) for post in site.realm.posts(by)]


#: The lines of each plan's dry run that §2.2 and §3.5 quote, by their start: each command must
#: print exactly these, so that a renamed prefix fails here rather than leave nothing to compare.
DRY = {
    "!rollout v0.2.15 alice": ("multi_party:", "claude steer:", "dry-run alice (198.51.100.1): "),
    "!uninstall alice": ("dry-run alice (198.51.100.1): ",),
    "!idle-stop 60 alice": ("dry-run alice (198.51.100.1): ",),
    "!idle-stop 0 alice": ("dry-run alice (198.51.100.1): ",),
    "!stop bob": ("bob i-", "would stop "),
}


async def dry_runs(site) -> list[str]:
    """The dry-run lines of §2.2's table and list, from push_config.py and power.py."""
    out = []
    for text, starts in DRY.items():
        _, message, _ = await plan_of(
            site, ScriptRunner(), text, sender=OLGA, bot=HARVARD, stream=HARVARD_CH
        )
        found = [x for x in message.split("\n") if x.startswith(starts)]
        assert [next(s for s in starts if x.startswith(s)) for x in found] == list(starts), (
            text,
            found,
        )
        out += found
    return out


class Said(Runner):
    """The runner's own progress and result lines (§2.4), posted nowhere."""

    def __init__(self) -> None:
        self.posted: list[str] = []

    async def _post(self, job, text):
        self.posted.append(text)

    async def _attach(self, bot, name, scrubbed):
        return f"[{name}](/user_uploads/x)"


async def results() -> list[str]:
    """§2.4: `!rollout v0.2.15 all`'s progress, success, failure, timeout and cut output."""
    plan = Plan(42, "harvard-2026", HARVARD, OLGA, "!rollout v0.2.15 all", APPLYING, 0.0,
                Requirement("above-half", 1, ("rollout", "2")), (), "0" * 64, None, None,
                None, "", None)  # fmt: skip
    action = SimpleNamespace(steps=(1, 2), applied=(1, 2), verb="rollout", timeout=None)
    job = SimpleNamespace(plan=plan, bot=None, action=action, part="")
    said, push = Said(), "admin/push_config.py"
    outcomes = (
        ("done", [Ran(push, 0), Ran("admin/status.py", 0)], 245, "ok\n" * 100),
        ("failed", [Ran(push, 1)], 1, "x\n"),
        ("timed out", [Ran(push, -15, ended="timeout")], 1, "x\n"),
    )
    for outcome, ran, ago, output in outcomes:
        await said._result(job, plan, outcome, ran, output, time.monotonic() - ago, None)
    progress = Runner._progress(said, job, [Ran(push)], "")
    heads = [post.split("\n", 1)[0] for post in said.posted]
    cut = [x for post in said.posted for x in post.split("\n") if x.startswith("*The last")]
    assert len(cut) == 1, said.posted  # the note under the cut output, never left out unseen
    return [progress, *heads, *cut]


def guard(rendered: list[str]) -> list[str]:
    """§5.4: the 5-minute guard's refusal and its STALE, in the bot's own frames (a refused plan
    and a plan that no longer builds, from the conversation), and its wait while applying."""
    at = calendar.timegm((2026, 11, 1, 14, 48, 0))
    why = Protection("P-49", "protect", float(at)).wait(float(at + 60))
    refused = next(x for x in rendered if re.match(r"❌ P-\d+ refused: no wheel", x))
    stale = next(x for x in rendered if " is stale: it no longer builds: " in x)
    head, tail = re.fullmatch(r"(❌ P-\d+ refused: ).*(; nothing was done)", refused).groups()
    one, two = re.fullmatch(r"(❌ P-\d+ is stale: it no longer builds: ).*(\. Request again\.)",
                            stale).groups()  # fmt: skip
    applying = protect_applying("P-49", "protect")
    return [head + why + tail, one + why + two, head + applying + tail]


def retire_results() -> list[str]:
    """§5.3: `!retire alice bob`'s result headlines, every row through and bob stopped at his
    sync, in the runner's own words (`Runner._rows`)."""
    from zab.admin.actions import STAGES, Step
    from zab.admin.runner import Rows

    out = []
    for failing, unsynced in (("", False), ("bob", False), ("bob", True)):
        steps = tuple(Step(("x",), row=r, stage=s, tolerated=unsynced and s == "final-sync")
                      for r in ("alice", "bob") for s in STAGES)  # fmt: skip
        rows = Rows(SimpleNamespace(applied=steps), {"alice": "i-1", "bob": "i-2"})
        for step in steps:
            if not rows.skip(step):
                failed = step.row == failing and step.stage == "final-sync"
                rows.ran(step, Ran("admin/final_sync.py", 1 if failed else 0))
        outcome = "failed" if rows.stopped else "done"
        mark, text = Runner._rows(rows, outcome, time.monotonic() - 125, ("", ""))
        out.append(f"{mark} **P-50** · `!retire alice bob{' unsynced' * unsynced}`: {text}")
    return out


def retired_line() -> str:
    """§5.1: the line under `!status all` that names a row a `!retire` ended (#559, #651)."""
    from .test_admin_actions import FLEET

    return left_out(replace(FLEET, retired={"alice": "P-50 at 2026-10-29 14:02 UTC"}))


def roster_waits() -> list[str]:
    """§2.3: a roster plan that waits for another workshop's (#646)."""
    plan = SimpleNamespace(name="P-41", workshop="harvard-2026")
    return [roster_wait(plan, [SimpleNamespace(name="P-40", workshop="zab-test")])]


def vms_stale(rendered: list[str]) -> str:
    """§5.5: a `!retire` gone STALE because a row's VM appeared (#559), in the bot's own frame
    (P-42's STALE, from the conversation) with `Runner._diff`'s words."""
    frame = next(x for x in rendered if "; since the plan: roster.csv changed)" in x)
    base = {"release": "v1", "steps": "s", "inputs": {}, "dry_run": "d"}
    then, now = {**base, "vms": {}}, {**base, "vms": {"dave": "i-4"}}
    return frame.replace("roster.csv changed", "; ".join(Runner._diff(then, now)))


def ends_stale(rendered: list[str]) -> str:
    """§5.5: a teardown with `unsynced` gone STALE because a row's state changed (#376), in the
    bot's own frame (P-42's STALE through its hash, from the conversation) with `Runner._diff`'s
    words for the row: `alice` synced after its uninstall, then `!start`ed."""
    frame = next(x for x in rendered if "; since the plan: roster.csv changed)" in x)
    base = {"release": "v1", "steps": "s", "inputs": {}, "vms": {}}
    then, now = ({**base, "ends": {"alice": f}} for f in ([True] * 3, [True, False, False]))
    return frame.replace("roster.csv changed", "; ".join(Runner._diff(then, now)))


#: The quoted parts of the conversation's answers that aren't one line of their own: refusals'
#: reasons, which the runbook quotes alone (§1.1, §3.5, §4.2).
REASON = re.compile(r"❌ P-\d+ refused: (.*); nothing was done")


async def test_the_bots_answers_are_quoted_whole_both_ways(run_site, tmp_path_factory, monkeypatch):
    rendered = lines(await converse(run_site))
    fit = make_site(tmp_path_factory.mktemp("fit"))
    _wheel(fit)
    monkeypatch.setattr(POWER, "Ec2", Ec2)
    fleet_files(fit, "harvard-2026", ["alice", "bob"], "us-west-2")
    plans = await dry_runs(fit)
    endings = [
        Ending(uninstalled="P-41 at 2026-11-01 14:02 UTC", synced="P-43 at 2026-11-01 14:20 UTC",
               counts=True, after="P-41 at 2026-11-01 14:02 UTC").line("alice"),
        Ending(uninstalled="P-41 at 2026-11-01 14:02 UTC").line("bob"),
        Ending(synced="P-43 at 2026-11-01 14:20 UTC").line("alice"),
    ]  # fmt: skip
    answers = [x for x in rendered if x.startswith(MARKS)]
    expected = {
        # the conversation's other lines the runbook quotes (§1.3, §2.1, §2.2, §2.3)
        "**harvard-2026's bot** takes:",
        "No plan is pending on this bot.",
        "The roster has no participants yet: `!roster import`, with the CSV attached.",
        "`erin` is in zab-test: ask @_**Workshop admin · zab-test|902**",
        "**Status** of the targets, read for this plan (shown, not hashed):",
    }
    assert expected <= set(rendered), sorted(expected - set(rendered))
    header = next(x for x in rendered if x.startswith("**P-42** · harvard-2026 · `!stop bob`"))
    plan_line = next(x for x in rendered if x.startswith("**Plan** ") and "P-42`" in x)
    approvals = [x for x in rendered if re.match(r"P-(42|43|44) `", x)]
    assert len(approvals) == 3
    # a phrase plan's approval message (#542, P-43 and P-44): its last paragraph too
    approvals += [x for x in rendered if re.fullmatch(r"It takes .*`!reject P-4[34]`\.", x)]
    assert len(approvals) == 5
    alone = ("no wheel for ", "no !provision zulip or !rollout ", "no alerts_channel ")
    reasons = [
        m[1] for x in rendered if (m := REASON.fullmatch(x)) and any(k in m[1] for k in alone)
    ]
    assert len(reasons) == len(alone), reasons
    framed = [x for x in rendered if x.startswith(("*Cut to fit: ", "**Participant rows** "))]
    framed += [x for x in rendered if x.startswith("── ") and x.endswith(" exited 0")][:1]
    assert len(framed) == 3, framed
    for frame in ("── <script>", "── <script> exited 0"):  # §2.2's frame, for one script
        assert frame in SPANS and frame.replace("<script>", "aws/power.py") in rendered, frame
    must = [*answers, *expected, header, plan_line, *approvals, *reasons, *plans, *endings, *framed,
            *await results(), *guard(rendered), ends_stale(rendered), STARTING, *waker_down(),
            *retire_results(), vms_stale(rendered), retired_line(), *roster_waits(),
            WAITING, disk_grown(), growth_busy("alice", "P-42")]  # fmt: skip
    unquoted = [x for x in must if quoted(x) is None]
    assert not unquoted, "rendered by the product, not quoted whole by the runbook:\n" + "\n".join(
        unquoted
    )
    every = [normalize(x) for x in must]
    stale = [
        span for span, p in PATTERNS
        if span.startswith(MARKS) and len(span) > 6 and span not in UNPINNED
        and not any(p.fullmatch(x) for x in every)
    ]  # fmt: skip
    assert not stale, "quoted by the runbook, rendered by nothing here:\n" + "\n".join(stale)
    assert all(span in SPANS for span in UNPINNED)


def disk_grown() -> str:
    """The automatic growth's line in fleet-alerts (#998; §4.1's disk row)."""
    r = {"outcome": "grown", "instance": "i-1", "from": 80, "to": 120, "fs": "grown", "used": 58,
         "again": None, "reason": ""}  # fmt: skip
    read = calendar.timegm((2026, 10, 28, 14, 2, 0))
    return autogrow.alert("alice", 87, read, r, autogrow.Vm()) or ""


def waker_down() -> list[str]:
    """The waker down (#717): `!status`'s line, and the alert and its "back" in fleet-alerts;
    its config missing or unreadable (#1178); and down too for the rows still named (#1200). And
    an entry that is no longer its row's (#1407), for `unlike`'s reason (test_admin_wakerdown)."""
    since, now = 1_800_000_000.0, 1_800_003_600.0
    return [down_line(since), down_text("harvard-2026", since), up_text(since, now),
            MISSING_LINE, missing_text("harvard-2026"), UNREAD_LINE,
            named_down_text("harvard-2026", since), named_up_text(now),
            config_back_text("harvard-2026", since, {"alice"}, {"alice"}),
            config_back_text("harvard-2026", since, {"carol"}, {"alice", "carol"}),
            none_missing_text("harvard-2026", since),
            *entry_lines({"alice": ("i-4", "names another VM than the roster's")}, 1)]  # fmt: skip


# ------------------------------------------------------------------- the acknowledgement (#466)


#: The organization's `max_message_length` (DECISIONS, the 2026-09-27 row).
MAX_MESSAGE = 10000
#: Where §3.8 item 6 splits the quick-start in two messages: before this heading.
QUICKSTART_SPLIT = "## Commands (type them in the topic)"


def test_the_quickstart_goes_in_two_messages_that_fit() -> None:
    """§3.8 item 6 posts `docs/quickstart.md` as two messages, split before its commands'
    heading as its `awk` lines split it: each part must fit in one Zulip message."""
    lines = (DOC.parent / "quickstart.md").read_text(encoding="utf-8").splitlines(keepends=True)
    cuts = [i for i, line in enumerate(lines) if line.startswith("## Commands ")]
    assert [lines[i].rstrip("\n") for i in cuts] == [QUICKSTART_SPLIT]
    parts = "".join(lines[: cuts[0]]), "".join(lines[cuts[0] :])
    assert all(0 < len(part) < MAX_MESSAGE for part in parts), [len(p) for p in parts]
    item = section("3.8")
    assert f"`{QUICKSTART_SPLIT}`" in item
    assert "awk '/^## Commands /{exit} {print}' quickstart.md > ~/quickstart-1.md" in item
    assert "awk '/^## Commands /{p=1} p' quickstart.md > ~/quickstart-2.md" in item
    assert "not in `#announcements`, which reaches every workshop in the organization" in item


def test_the_quickstart_says_what_a_report_turn_is_and_costs() -> None:
    """#1097, criterion 4: one sentence on what a report turn is, when it comes (a job of 2
    minutes or more, at most one in a row without the participant's message), and that one
    after a job longer than an hour reads the whole conversation again (SPEC §7.14)."""
    text = " ".join((DOC.parent / "quickstart.md").read_text(encoding="utf-8").split())
    assert (
        "when the job ends, zab posts in the topic and, for a job of 2 minutes or more, starts "
        "one more turn of the agent, a report turn, at most one in a row without a message from "
        "you; it uses your plan like a message, and after a job longer than an hour it costs as "
        "much as a long message, since the agent reads the whole conversation again."
    ) in text


def test_the_quickstart_says_an_answers_link_opens_what_that_answer_linked() -> None:
    """#1596 (D4): an answer's link opens a copy of the files that answer linked and of every
    file that turn changed, those its list of changes leaves out under "(n more)" too, with a
    linked page's folder, for 30 days, never the whole repository; and an agent can revoke it
    sooner (PR 2)."""
    flat = " ".join((DOC.parent / "quickstart.md").read_text(encoding="utf-8").split())
    assert (
        "get links to `files.mathagents.org`, a copy of the files that answer linked and the "
        "files changed during that turn (for a page in a folder, that whole folder), as they "
        "were when it was posted. They open in any browser, for anyone who has the link, HTML "
        "pages included, for 30 days; one link opens every file of that answer, not only the "
        "linked one; ask your agent to revoke it if it should stop sooner."
    ) in flat
    assert "a copy of your repository" not in flat and "whole copy" not in flat
    assert "list of changes linked" not in flat


def test_the_quickstart_says_how_to_ask_for_a_live_link() -> None:
    """#1109 criterion 4: one sentence in *Sharing results*, and a row of the commands' table."""
    text = (DOC.parent / "quickstart.md").read_text(encoding="utf-8")
    flat = " ".join(text.split())
    assert "ask your agent for a live link to it; it keeps the same URL as it updates." in flat
    assert "| *a live link to `dashboard/`* | Not a command: ask your agent for it, in words." in (
        text
    )


def test_the_runbook_names_the_bots_acknowledgement() -> None:
    """§2.1, §2.5, §6.1 and §8.1 name the reaction that the bot adds to a command it took, as
    the bot adds it (`test_admin_ack` pins when)."""
    eyes = chr(int(ACK["emoji_code"], 16))
    assert f"- **{eyes} means the bot took it.** The bot adds a {eyes} reaction" in section("2.1")
    assert f"nothing you sent was seen,** and it has no {eyes}." in section("2.5")
    assert f"| `{eyes}`, a reaction on your command | the bot took it," in section("6.1")
    assert f"1. **Look for the bot's {eyes} on it** (§2.1)." in section("8.1")


# ------------------------------------------------------------------ a spare not running (#455)


def section(number: str) -> str:
    """§`number` of the runbook (`3.7`), from its heading to the next one."""
    head = re.search(rf"^### {re.escape(number)} .*$", TEXT, re.MULTILINE)
    assert head is not None, number
    rest = TEXT[head.end() :]
    after = re.search(r"^#{2,3} ", rest, re.MULTILINE)
    return rest[: after.start() if after else len(rest)]


def quotes(number: str, line: str) -> bool:
    """Whether a span of §`number` quotes `line` whole."""
    text = normalize(line)
    return any(literal(s) and pattern(s).fullmatch(text) for s in spans(section(number)))


async def test_a_spare_that_isnt_running_is_refused_as_quoted(run_site):
    """§3.7 quotes `!adopt-spare`'s refusal of a stopping spare (#715), and that of a running
    spare whose SSH doesn't answer yet (#455): the bot's answers, from the real bot, planner and
    runner, with `adopt_spare.py`'s own dry run against a fake EC2. The plan is refused, and
    nothing ran but the dry run. §3.7 also quotes the dry run's line for a stopped spare, which
    is started for the adoption, not refused."""
    site = run_site
    _wheel(site)  # the fleet's release: v0.2.15
    srv = await start(site)
    bot, answers, ids = srv.bots[0], {}, itertools.count(10**6)
    assert bot.user_id == HARVARD
    try:
        state = adopt_spare(site, srv)
        for case, spare in (("stopping", {"state": "stopping", "ssh": True}),
                            ("no ssh", {"state": "running", "ssh": False})):  # fmt: skip
            _write(state, json.dumps(spare))
            text = "!adopt-spare carol zab-spare-1"
            await bot.on_message(incoming(OLGA, text, stream=HARVARD_CH, mid=next(ids)))
            await settle(srv)
            answers[case] = lines([site.realm.posts(HARVARD)[-1]["content"]])
        assert [srv.store.get(n).state for n in (42, 43)] == [REFUSED, REFUSED]
    finally:
        await srv.close()
    ran = calls(site, "aws/adopt_spare.py")
    assert len(ran) == 2 and all(call["dry"] for call in ran), ran
    assert not any(RETAGGED in x for said in answers.values() for x in said)
    head = "❌ P-n refused: the dry run failed: aws/adopt_spare.py exited 1; nothing was done"
    for said in answers.values():
        assert normalize(said[0]) == head and quoted(said[0]) is not None, said
    refusing = {case: next(x for x in said if x.startswith("refusing: "))
                for case, said in answers.items()}  # fmt: skip
    assert "zab-spare-1 is stopping: request again" in refusing["stopping"], refusing
    assert "198.51.100.9:22" in refusing["no ssh"], refusing
    for case, where in (("stopping", ("3.7",)), ("no ssh", ("3.7",))):
        missing = [number for number in where if not quotes(number, refusing[case])]
        assert not missing, f"not quoted in §{', §'.join(missing)}: {refusing[case]!r}"
    # a stopped spare: the plan's line (`adopt_spare.started`, its test pins the text), not a
    # refusal (#715)
    for number in ("3.7", "4.1"):
        assert quotes(number, "zab-spare-1: stopped, started for the adoption"), number


# ----------------------------------------- a spare handed over by hand (#1490, review of #1491)


def test_a_spare_handed_over_by_hand_goes_to_no_teardown_or_adoption() -> None:
    """§4.1's "A VM is broken" and §7.2's word to the organizers after a hand-over by hand (the
    review of #1491, C4 and C5): no `!teardown spares`, and that spare in no `!adopt-spare`.
    `test_setup_runbook` pins what they say of the bot: it still offers that spare, and an
    adoption would retag the participant's VM."""
    row = next(x for x in section("4.1").split("\n") if x.startswith("| A VM is broken. |"))
    assert "send no `!teardown spares` in this workshop" in row
    assert "never name that spare in `!adopt-spare`" in row
    told = next(x for x in section("7.2").split("\n") if x.startswith("**Then tell the"))
    assert "not to send `!teardown spares`" in told
    assert "never to name this spare in `!adopt-spare`" in told


@pytest.mark.parametrize(
    "doc",
    [
        "ORGANIZERS.md",
        "BOOTSTRAP.md",
        pytest.param(
            "runbooks/workshop-setup.md",
            marks=pytest.mark.skipif(
                not (DOC.parent / "runbooks" / "workshop-setup.md").exists(),
                reason="docs/runbooks/ is private: the exported tree has none",
            ),
        ),
    ],
)
def test_every_teardown_of_the_spares_has_its_condition_near(doc) -> None:
    """#1488: each `!teardown spares` a guide gives says, in its own paragraph (one line, in the
    first two), that a spare may have been handed over by hand; the setup runbook, whose lines
    wrap, in its step E2, which asks that question first, or by naming that step."""
    text = (DOC.parent / doc).read_text(encoding="utf-8")
    lines = text.splitlines()
    if doc.startswith("runbooks/"):
        start = next(n for n, line in enumerate(lines) if line.startswith("E2. "))
        end = next(n for n, line in enumerate(lines) if line.startswith("E3. "))
        assert "did a deployer give any participant a spare by hand" in "\n".join(lines[start:end])
        lines = lines[:start] + lines[end:]
    said = [line for line in lines if "!teardown spares" in line]
    assert said
    for line in said:
        forbids = "not to send `!teardown spares`" in line  # §7.2's own word on it
        assert "by hand" in line or forbids or (doc.startswith("runbooks/") and "E2" in line), line


def test_what_the_other_commands_do_with_a_spare_handed_over_by_hand(monkeypatch) -> None:
    """Codex round 1 on #1668: `!protect on all` names the rows alone, never the VM that keeps
    a spare's tag; and `spares=N` names `zab-spare-1` to `zab-spare-N`, that VM among them, so
    BOOTSTRAP §17 has no replacement launched then."""
    from .test_setup_runbook import make

    (step,) = make("!protect on all", FLEET).steps
    assert not [arg for arg in step.argv if arg.startswith("zab-spare-")]
    assert "but not one handed over by hand, which keeps its spare's tag (§7.2)" in TEXT
    # with the broken VM gone, no VM has that row's tag: the dry run fails, so the plan is refused
    monkeypatch.syspath_prepend(str(DOC.parents[1] / "workshop" / "aws"))
    import protect

    said: list[str] = []
    ec2 = SimpleNamespace(find_instances=lambda tags, states: [])
    assert protect.protect(ec2, {"workshop": "ws1"}, only=["alice"], log=said.append) == 1
    assert said == ["alice: no live instance with workshop=ws1"]
    assert "with nothing protected (`alice: no live instance with …`): name the other rows" in TEXT
    launch = make("!launch all spares=2", FLEET).steps[0].argv
    assert [arg for arg in launch if arg.startswith("zab-spare-")] == ["zab-spare-1", "zab-spare-2"]
    guide = (DOC.parent / "BOOTSTRAP.md").read_text(encoding="utf-8")
    (line,) = [x for x in guide.splitlines() if x.startswith("   2. `!launch all spares=2`")]
    assert "If a deployer gave a row a spare by hand, skip this" in line
    # Codex rounds 2 and 3: the VM that the backup's roster doesn't name, that one or the broken
    # one it replaced, keeps the suspected key, so step 8 doesn't delete it meanwhile
    assert "that one or the broken one it replaced, keeps it" in guide
    assert "step 8 doesn't delete the old key while a VM still has it" in guide
    assert "not while a VM that `join_server.py` didn't reach still has the old key" in guide


def test_only_the_servers_current_copy_keeps_a_spare_handed_over_from_the_bot(tmp_path) -> None:
    """§7.2's last paragraphs (the review of #1491, C6 and C7): until the server's copy is
    current, the bot still lists a spare handed over by hand; once it is, `read_spares` hides it
    and `!teardown zab-spare-1` is refused. (`test_setup_runbook` pins the stale case.)"""
    from .test_setup_runbook import handed_over

    text = " ".join(section("7.2").split())
    assert "Until the server's copy is current, the bot still lists it as a spare" in text
    assert "nor, once the server's copy is current, by one of the spares" in text
    for current, listed in ((False, ("zab-spare-1",)), (True, ())):
        folder = tmp_path / ("current" if current else "stale")
        folder.mkdir()
        ws, roster, _ = handed_over(folder, current=current)
        assert read_spares(ws, read_roster(str(roster))) == listed
    ctx = Context(901, BOT, PRODUCTION, Roster(("alice",), ()))
    refused = parse("!teardown zab-spare-1", ctx)
    assert not isinstance(refused, Command) and "is not an available spare" in refused.reason


def test_the_protection_sentence_and_what_to_do_are_quoted_as_the_code_gives_them(monkeypatch):
    """§5.3 (#1484): the sentence a stopped `!retire` row's line may end with, in its two forms
    (`actions.protection_note`); the frame of the protection off's output in a result
    (`runner.Ran.label`), the line of it that names a VM it lifted, and the line of `!protect on
    bob`'s dry run that names the VM it would protect (`protect.py`, against a fake EC2): each as
    the code gives it, so that an organizer can match the instance in the one to the other."""
    from zab.admin.actions import protection_note

    text = " ".join(section("5.3").split())
    ran = protection_note({"protect": "ok", "teardown": "not run"})
    may = protection_note({"protect": "failed: exit 1", "teardown": "not run"})
    assert ran.startswith("Its protection off ran: ") and may.startswith("Its protection off may ")
    assert f"`{ran}`" in text and f"`{may}`" in text, (ran, may)
    frame = f"── {runner_mod.Ran('aws/protect.py', row='bob').label}"
    assert f"`{frame}`" in text, frame
    monkeypatch.syspath_prepend(str(DOC.parents[1] / "workshop" / "aws"))
    import protect

    iid, scope = "i-0123456789abcdef0", {"workshop": "harvard-2026"}
    tags = [{"Key": "participant", "Value": "bob"}, {"Key": "workshop", "Value": "harvard-2026"}]
    vm = {"InstanceId": iid, "State": {"Name": "running"}, "Tags": tags}

    def run(*, off: bool) -> list[str]:
        """protect.py's lines: `--off` applied to a protected VM, or `on`'s dry run."""
        state = {"on": off}
        ec2 = SimpleNamespace(
            find_instances=lambda tags, states: [vm],
            protection=lambda i: (state["on"], "stop"),
            set_termination_protection=lambda i, on: state.update(on=on),
            termination_protection=lambda i: state["on"],
        )
        out: list[str] = []
        protect.protect(ec2, scope, only="bob", off=off, dry_run=not off, log=out.append,
                        sleep=lambda s: None, clock=lambda: 0.0)  # fmt: skip
        return out

    lifted = f"bob {iid} (running): set termination protection off"
    assert lifted in run(off=True) and f"`{lifted}`" in text, lifted
    assert "`bob i-`" in text and lifted.startswith("bob i-")
    named = f"bob {iid} (running): would set termination protection on"
    assert named in run(off=False) and f"`{named}`" in text, named


def test_the_lines_of_a_stopped_or_cut_retire_are_quoted_as_the_code_gives_them() -> None:
    """§5.3's stopped-row and restart lines, and §5's of a cancelled month-end row (#1484, items
    20, 24 and 26; #1238), each held to the function that writes it. In the restart list the doc
    drops the backticks inside a line, and cuts its lists of steps with `…`."""
    from zab.admin.actions import NO_VM, STAGES, UNRECORDED
    from zab.admin.fleet import RowEnd
    from zab.admin.planning import Planning, noted_vm
    from zab.admin.runner import CANCELLED_CELL, stopped_row

    from .test_admin_actions import FLEET

    text = " ".join(section("5.3").split())
    order = [s for s in STAGES if s != "export"]
    fleet = replace(FLEET, release="v0.2.15", waker=True, settings=(), releases={})
    iid = "i-0123456789abcdef0"

    def cells(stage: str, cell: str) -> dict[str, str]:
        n = order.index(stage)
        return {s: "ok" if i < n else cell if i == n else "not run" for i, s in enumerate(order)}

    def said(slug: str, stage: str, cell: str, words: frozenset[str] = frozenset()) -> list[str]:
        return [x.strip() for x in stopped_row(fleet, slug, cells(stage, cell), words).split("\n")]

    sync = said("bob", "final-sync", "failed: exit 1")
    moved = said("bob", "teardown", f"stopped: its VM changed ({iid} → none)")
    assert len(sync) == 2 and len(moved) == 1
    for line in (*sync, *moved, noted_vm("x", iid).removeprefix("x ")):
        assert f"`{line}`" in text, line
    export = {**dict.fromkeys(order[:5], "ok"), "export": "failed: exit 1"}
    refused = stopped_row(fleet, "bob", export, frozenset({"export"}))
    for part in ("Fix the cause, then send `!retire bob export` again, or `!retire bob` to end it "
                 "without the archive.", refused.split("\n")[1].strip()):  # fmt: skip
        assert part in refused and f"`{part}`" in text, part
    for cell in (runner_mod.NAMED_CELL, runner_mod.KEPT_CELL, runner_mod.GONE_CELL):
        assert f"`failed: {cell}`" in text, cell
    assert f"`{runner_mod.NO_ARCHIVE}`" in text
    assert f"`{UNRECORDED}`" in text and "`stopped: its VMs can't be read`" in text
    # §5's: a month-end run's row, cancelled before its sync
    whole = " ".join(TEXT.split())
    cancelled = said("alice", "final-sync", CANCELLED_CELL)
    assert len(cancelled) == 2 and all(f"`{line}`" in whole for line in cancelled), cancelled
    # §5's: a row an earlier run had begun; §5.3's: the way back where the fleet's waker isn't on
    assert f"`{runner_mod.RESUMED.format('alice')}`" in whole
    alone = runner_mod._put_back(replace(fleet, waker=False), "bob", cells("protect", "not run"))
    assert "(if it wasn't opted in, " in alone and alone in text, alone

    def cut(slug: str, got: dict[str, str], command: str = "!retire x") -> str:
        ends = {slug: RowEnd(tuple(got.items()), got["bots"] == "ok")}
        return Planning._left(SimpleNamespace(command=command), ends).split("\n")[1]

    none = {**dict.fromkeys(order, "not run"), "start": NO_VM, "idle-stop": NO_VM, "waker": "ok"}
    gail = cells("teardown", "stopped: its VM changed (i-… → none)")
    lines_ = {
        "alice": cut("alice", dict.fromkeys(order, "ok")),
        "bob": cut("bob", cells("bots", "not run")),
        "carol": cut("carol", cells("protect", "not run")),
        "dave": cut("dave", cells("teardown", "not run")),
        "gail": cut("gail", gail),
        "frank": cut("frank", none, "!retire frank unsynced"),
    }
    listed = text[text.index("**When the bots restart during a `!retire`**") :]
    for slug, line in lines_.items():
        quote = re.search(rf"`(- {slug}: [^`]*)`", listed)
        assert quote is not None, slug
        parts = [re.escape(p) for p in re.split(r"…", quote[1])]
        assert re.match(".*".join(parts), line.replace("`", "")), (quote[1], line)
    assert "`retired, torn down unsynced (final-sync failed)`" in listed
    assert cut("erin", dict.fromkeys(order, "ok") | {"final-sync": "failed: exit 1"}) == (
        "- erin: retired, torn down unsynced (final-sync failed)."
    )


# ------------------------------------------------------------ the e-mail visibility (#1538)


def test_the_first_morning_sends_nobody_to_the_e_mail_setting() -> None:
    """#1538: §3.8 item 2 is a stub, and keeps its number, so that §3.8's items 3 to 6 keep
    theirs; no item of §3.8 sends anyone to the organization's e-mail setting, which §1.1 states
    and only an administrator changes."""
    text = section("3.8")
    items = re.split(r"\n(?=\d\. )", text.strip())
    assert [item.split(".", 1)[0] for item in items] == ["1", "2", "3", "4", "5", "6"]
    assert items[1] == (
        "2. **The e-mail visibility** needs no check on the morning (#1538): the organization's "
        "default is §1.1's, and only an administrator changes it."
    )
    for words in ("Who can access", "Default user settings", "checks that the e-mail visibility"):
        assert words not in text, words


def test_the_announcement_speaks_to_those_a_sync_left_out() -> None:
    """#1548, question 4: §3.8's announcement tells people with a VM from an earlier workshop,
    who read it too, to keep using its bots."""
    assert (
        'Where the sync left people out (`o` lines, §3.1), who read it too, add: "If you keep a '
        'VM from an earlier workshop, keep using its bots and sandbox."'
    ) in section("3.8")


def test_a_rows_e_mail_is_gits_user_email_on_its_vm(monkeypatch) -> None:
    """#1538, design E: §3.1's *The e-mail* says what `aws_common.git_identity` sets, git's
    `user.name` and `user.email`, from the row's name and its e-mail, a placeholder included;
    and, from #1551's review, that the agents' commits carry their bots' identity instead:
    `[backends.*] git_identity` is `auto` by default, the bot's Zulip name and e-mail (SPEC
    §5.5)."""
    from zab.config import BackendConfig
    from zab.core import types as t
    from zab.core.git_identity import resolve

    monkeypatch.syspath_prepend(str(DOC.parents[1] / "workshop" / "aws"))
    import aws_common

    row = {"slug": "alice", "name": "Alice Smith", "email": "user1234567@example.zulipchat.com"}
    assert aws_common.git_identity(row) == (row["name"], row["email"])
    bot = ("Claude · alice", "claude-alice-bot@example.zulipchat.com")
    assert resolve(BackendConfig().git_identity, *bot) == t.GitIdentity(*bot)
    assert (
        "and git's `user.name` and `user.email` on their VM are their Zulip name and this e-mail; "
        "the agents' commits carry their bots' instead (SPEC §5.5)."
    ) in " ".join(section("3.1").split())


def test_a_hidden_persons_earlier_row_is_looked_for_on_each_line_it_can_be_on() -> None:
    """#1538: §3.1's sentence on a roster that also has rows from a CSV names each line a
    row without a Zulip ID that no subscriber matched is on: `-` (it holds nothing), `=`
    (it holds something) or `x` (excluded), as `roster_sync.plan_sync` gives them
    (`tests/workshop/test_roster_sync.py`, the hidden new row beside such a row, and an
    excluded one)."""
    assert (
        "so a person who hides theirs may already have a row, on a `-`, `=` or `x` line of "
        "the same plan: compare its name in `!roster show` with the `+` line's (for a row without "
        "a name, where `!roster show` has `-`, go by its slug and its e-mail, and ask the "
        "participant which address they registered with), and if it is theirs, reject the plan"
    ) in " ".join(section("3.1").split())
    assert _cell({"slug": "ada", "email": "ada@example.org"}, "name") == "-"  # #1558


def test_a_syncs_e_mail_lines_are_quoted_as_the_script_prints_them(monkeypatch) -> None:
    """#1629: §3.1's `~` and `=` lines of a row's e-mail, and the count a sync ends its summary
    with, are `roster_sync.render_sync`'s own."""
    root = DOC.parents[1] / "workshop"
    monkeypatch.syspath_prepend(str(root / "aws"))
    monkeypatch.syspath_prepend(str(root / "admin"))
    import roster_sync as rs

    old, new = "alice@example.edu", "alice@example.org"
    view = rs.View({"user_id": 1, "full_name": "zab-provisioner"}, frozenset(), [])
    moved = rs.render_sync(rs.Sync([], readdressed=[("alice", old, new)] * 2), view)
    kept = rs.render_sync(rs.Sync([], clashes=[("alice", old, new, "bob")]), view)
    text = section("3.1")
    assert f"- `{moved.splitlines()[-1]}`: an address changed in Zulip" in text
    assert f"- `{kept.splitlines()[-1]}`: two rows never have one address" in text
    assert moved.splitlines()[1].endswith(" with a VM elsewhere, 2 with a new e-mail")
    assert "`, 2 with a new e-mail`" in text and "new e-mail" not in kept
    assert f"**`{rs.GAVE_UP.format('alice')}`**, near the plan's end" in text
    assert f"**`{rs.HELD.format('alice')}`**, on the next line" in text  # #1587


def test_an_answers_link_after_the_vm_is_a_deployers_to_revoke() -> None:
    """#1596 (PR 3): §5.9's row of answers' links names the deployer's command for after the
    VM, and the troubleshooting row both of the files host's commands for answers, the first
    with the link itself (#1606); neither tells a deployer to give an answer to `unshare`."""
    assert (
        "| Their answers' links | end 30 days after each answer; sooner, one of their agents "
        "while the VM runs (`zab share --revoke-answers`); after that, a deployer, with "
        "`server.py unshare-answers <slug>` on the files host, for every answer it has fetched "
        "(`workshop/files/README.md`, *Share links*) |"
    ) in section("5.9")
    assert (
        "After the VM has ended, a deployer revokes an answer's link: `server.py unshare-answer "
        "<slug> '<link>'`, the link as it was posted, or `server.py "
        "unshare-answers <slug>` for every answer the files host has fetched (*Share links*); "
        "else it ends 30 days after its answer, or once the files host has removed its copy of "
        "the deleted repository (§5.9)."
    ) in TEXT
    assert "unshare <slug> answers" not in TEXT and "named `answers`" not in TEXT
