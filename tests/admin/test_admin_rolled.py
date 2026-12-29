"""A rollout's summary (#1938; ADMIN §2.4 step 5): `zab.admin.rolled`, alone and through the bots
of `botkit` with the real `Runner` and `test_admin_runner.py`'s fake scripts, push_config.py's
lines being its own (`push_config.auto_line`). What each kind of row needs is
`tests/workshop/test_rollout_needs.py`'s."""

from __future__ import annotations

import asyncio
import json
import re
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from zab.admin import planning, rolled
from zab.admin import runner as runner_mod
from zab.admin.grammar import Command, Context, Roster, parse
from zab.admin.plans import APPLYING, DONE, FAILED, INTERRUPTED
from zab.admin.runner import Runner

from .botkit import ADMINS_CH, DREW, GLOBAL, ZULIP_ITALIC, fake_wheel, until
from .test_admin_actions import PRODUCTION
from .test_admin_fleetwide import STATUS, ask
from .test_admin_runner import approve, fake, posts, request, server, settle, site, start

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "workshop" / "admin"))
import push_config as pc

__all__ = ["server", "site"]  # fixtures, used by name

OPTS = pc.Options(tag="v0.2.5", if_idle=10)
UP = {"installed": True, "doctor_ok": True}
BUSY = {"skipped": "not idle (1 turn(s) running)"}


def vm(slug: str, **row) -> pc.VmResult:
    return pc.VmResult(slug, f"ws-{slug}", **row)


def output(rows, power=None) -> str:
    """push_config.py's output for `rows`: each one's line, as it ends, then the table."""
    lines = "\n".join(pc.auto_line(r, OPTS, (power or {}).get(r.slug, "")) for r in rows)
    return f"{lines}\n{pc.render(rows, power=power)}"


def read(rows, targets, *, outcome="done", args=("v0.2.5", "all", "if-idle"), more="", power=None):
    return rolled.read(output(rows, power) + more, "w", targets, args, outcome)


# --------------------------------------------------------------------------------- alone


def test_a_row_is_fine_only_by_its_own_line():
    """One line that reads, `updated`, with nothing to do. None, two, and one that doesn't read
    (the scrubber's cut, a field of another shape, a command that isn't one, `skipped` with
    nothing to say) are unknown, and listed, never counted as gone in."""
    rows = [vm("alice", **UP), vm("bob", **UP), vm("dave", **UP)]
    fine = read(rows, ("alice", "bob", "dave"))
    assert (fine.rows, fine.went_in, fine.needs) == (3, 3, ())
    twice = "\n" + pc.auto_line(vm("bob", **UP), OPTS)
    found = read(rows[:2], ("alice", "bob", "dave"), more=twice)
    assert found.went_in == 1 and [n.row for n in found.needs] == ["bob", "dave"]
    assert {(n.why, n.send, n.when) for n in found.needs} == {
        (rolled.UNREAD, "!rollout v0.2.5 {} if-idle", rolled.WHEN_UNREAD)}  # fmt: skip
    good = json.loads(pc.auto_line(vm("alice", **BUSY), OPTS).removeprefix(pc.AUTO))
    need = good["needs"][0]
    assert not read([], ("alice",), more=f"\n{pc.AUTO}{json.dumps(good)}").needs[0].why == (
        rolled.UNREAD)  # fmt: skip
    bad = [{**good, "needs": []}, {**good, "needs": None}, {**good, "pending": 0},
           {**good, "installed": "yes"}, {**good, "needs": ["x"]},
           {**good, "needs": [{**need, "send": "rm {}"}]},
           {**good, "needs": [{**need, "send": "!stop {}\n!stop all"}]},
           {**good, "needs": [{**need, "why": ""}]}]  # fmt: skip
    for data in (*map(json.dumps, bad), "{", "[]", "7", "[" * 99999):
        (only,) = read([], ("alice",), more=f"\n{pc.AUTO}{data}").needs
        assert only.why == rolled.UNREAD, data[:200]


def test_rows_that_need_one_command_are_joined_and_the_command_parses():
    """Criterion 6: one line of that command, and rows with one reason in one line too. A command
    is one that the workshop's own bot takes, whole."""
    kept = {**UP, "notes": [pc.DAEMON_KEPT], "daemon_kept": True}
    rows = [vm("alice", **BUSY), vm("bob", **BUSY), vm("carol", **kept), vm("dave", **UP)]
    power = {"dave": "started, left running: 1 job(s) running"}
    text = rolled.text([read(rows, ("alice", "bob", "carol", "dave"), power=power)], own=True)
    assert text == textwrap.dedent(f"""\
        **4 of 4 rows need something,** listed here. The release went in on 2 of 4.
        {pc.WHEN_IDLE}:
        ```text
        !rollout v0.2.5 alice bob if-idle
        ```
        - alice, bob: `not idle (1 turn(s) running)`
        {pc.WHEN_BREAK}:
        ```text
        !rollout v0.2.5 carol
        ```
        - carol: `its Codex daemon runs on under its old unit`
        {pc.WHEN_STOP}:
        ```text
        !stop dave
        ```
        - dave: `started, left running: 1 job(s) running`""")
    context = Context(901, "Workshop admin · harvard-2026", PRODUCTION,
                      Roster(("alice", "bob", "carol", "dave")))  # fmt: skip
    sent = re.findall(r"^!.*$", text, re.M)
    assert len(sent) == 3 and all(isinstance(parse(x, context), Command) for x in sent)


def test_a_row_sent_again_without_a_line_keeps_the_commands_words():
    args = ("v0.2.5", "alice", "bob", "lean-shared", "if-idle", "steer=off")
    found = rolled.read("", "w", ("alice", "bob"), args, "failed", "not reached: x")
    assert {n.send for n in found.needs} == {"!rollout v0.2.5 {} lean-shared if-idle steer=off"}


def test_the_head_says_what_went_in_and_that_nothing_is_left():
    """Criteria 1 and 3: every workshop's count; those waiting for a participant counted alone;
    never "nothing is left" where a run ended otherwise than done."""
    up = [vm("alice", **UP), vm("bob", **UP, sign_in_pending=True)]
    one = read(up, ("alice", "bob"))
    two = rolled.Rolled("v", "done", 1, 1)
    assert rolled.text([one, two], own=False) == (
        "**Nothing is left to do.** The release went in on 3 of 3: w 2 of 2, v 1 of 1. 1 waits for "
        "the participant, to sign in or to join Zulip: nothing to send."
    )
    halted = read(up, ("alice", "bob"), outcome="failed")
    said = rolled.text([halted, two], own=False)
    assert said.startswith("**No row needs anything.** ") and "Nothing is left" not in said
    assert "But the run of w didn't end well: its result says why." in said
    busy = vm("alice", **BUSY, sign_in_pending=True)  # with something to send: not "nothing"
    left = rolled.text([read([busy], ("alice",)), two], own=False)
    assert "waits for the participant" not in left
    assert (
        left.startswith("**1 of 2 rows needs something,** ") and "\n**w:** to its own bot" in left
    )
    assert "**v:**" not in left


def test_the_progress_message_shows_no_rows_line():
    """They are data, one as each row ends: the last line is the script's own."""
    job = SimpleNamespace(plan=SimpleNamespace(name="P-1", command="!x"), part="",
                          action=SimpleNamespace(applied=(1,)))  # fmt: skip
    said = f"power: alice: stopped again\n{pc.auto_line(vm('alice', **UP), OPTS)}\n"
    shown = Runner._progress(None, job, [], said)
    assert shown.endswith("\nlast line: `power: alice: stopped again`")


def test_what_a_vm_says_stays_in_its_code_span():
    said = "doctor: x: ` @**all** [x](http://x) ```"
    text = rolled.text([read([vm("alice", failures=[said])], ("alice",))], own=True)
    assert text.endswith(f"\n- alice: ```` {said} ````")


def test_a_cut_keeps_whole_commands_and_counts_what_it_leaves():
    rows = [vm(f"p{n}", skipped=f"not idle ({n + 1} turn(s) running)") for n in range(9)]
    kept = [vm("q", **UP, daemon_kept=True)]
    whole = rolled.text([read(rows + kept, tuple(r.slug for r in rows + kept))], own=True)
    assert rolled.fitted(whole, len(whole) + 1) == (whole, 0, 0)
    seen = set()
    for room in range(len(whole)):
        said, commands, left = rolled.fitted(whole, room)
        assert commands == 2 - said.count("\n!rollout ")
        assert len(said) <= room and whole.startswith(said) and not said.endswith(":")
        assert said.count("```") % 2 == 0 and left == 10 - said.count("\n- "), (room, said)
        seen.add(left)
    assert seen == set(range(1, 11))


async def test_a_cut_message_says_how_many_commands_and_lines_it_lacks():
    whole = rolled.text([read([vm("alice", **BUSY), vm("bob", **UP, daemon_kept=True)],
                              ("alice", "bob"))], own=True)  # fmt: skip

    async def fails():
        return None

    ends = {await rolled.posted(whole, room, fails) for room in range(150, len(whole) + 2)}
    notes = {end.rsplit("\n", 1)[1].partition(" left out")[0] for end in ends if "*Cut" in end}
    assert whole in ends and notes == {
        "*Cut to fit: 2 more commands and 2 more lines of rows",
        "*Cut to fit: 1 more command and 2 more lines of rows",
        "*Cut to fit: 1 more command and 1 more line of rows",
        "*Cut to fit: 1 more line of rows",
    }


# -------------------------------------------------------------------------- through the bots


def pushes(site, by_workshop: dict[str, str], *, code: int = 0, after: str = "") -> None:
    """push_config.py, faked: its apply prints what `by_workshop` has for its workshop, then runs
    `after`; status.py, its JSON as the real one prints it, 25 keys a VM."""
    fake(site, "admin/push_config.py", f"""\
        SAID = {by_workshop!r}
        ws = next((w for w in SAID if "workshop=" + w in sys.argv), "")
        if not DRY:
            print(SAID.get(ws, ""), flush=True)
            {after or "pass"}
            sys.exit({code})
    """)  # fmt: skip
    wide = STATUS.replace(
        '"running_turns"', '**{f"k{i}": None for i in range(25)}, "running_turns"'
    )
    fake(site, "admin/status.py", wide)


@pytest.fixture
def wheel(site):
    path = Path(site.paths.layout.wheels) / "zulip_agent_bridge-0.2.5-py3-none-any.whl"
    path.parent.mkdir(exist_ok=True)
    fake_wheel(path, faithful=True)


def attached(site, name: str) -> str:
    """The one attachment of that name."""
    (found,) = [v for k, v in site.realm.uploads.items() if k.endswith(f"/{name}")]
    return found.decode()


HARVARD_ROWS = [vm("alice", **BUSY), vm("bob", **UP, sign_in_pending=True)]


async def one(server, words="alice bob if-idle"):
    plan = await request(server, f"!rollout v0.2.5 {words}")
    phrase = " ".join(plan.requirement.phrase)
    await approve(server, plan, phrase=phrase)
    return plan


async def every(server):
    plan = await ask(server, "!rollout v0.2.5 every-workshop if-idle")
    await approve(server, plan, sender=DREW, bot=GLOBAL, stream=ADMINS_CH, phrase="rollout 3")
    return plan


async def test_a_workshops_rollout_begins_with_its_summary(site, server, wheel):
    """Criteria 4 and 5: under the title, then the script's table, never status.py's JSON or the
    rows' lines, which its attachment has."""
    pushes(site, {"harvard-2026": output(HARVARD_ROWS)})
    plan = await one(server)
    await settle(server)
    assert server.store.get(plan.id).state == DONE
    title, head, *rest = posts(site)[-1].split("\n")
    assert title.startswith(f"✅ **{plan.name}** · `!rollout v0.2.5 alice bob if-idle`: done in ")
    assert head == (
        "**1 of 2 rows needs something,** listed here. The release went in on 1 of 2. "
        "1 waits for the participant, to sign in or to join Zulip: nothing to send."
    )
    assert rest[:5] == [f"{pc.WHEN_IDLE}:", "```text", "!rollout v0.2.5 alice if-idle", "```",
                        "- alice: `not idle (1 turn(s) running)`"]  # fmt: skip
    shown = "\n".join(rest)
    assert "\nalice " in shown and "\nbob " in shown and "(its JSON is in the attachment)" in shown
    assert '"k7"' not in shown and pc.AUTO not in shown
    whole = attached(site, f"{plan.name}-apply.txt")
    assert '"k7"' in whole and whole.count(pc.AUTO) == 2 and whole.startswith("── admin/")


async def test_the_last_message_of_every_workshop_is_all_there_is_to_read(site, server, wheel):
    """Criteria 1 and 2, and each part's attachment: its name and its first line say which
    workshop of how many it is of, so that it isn't taken for the whole rollout's."""
    pushes(site, {"harvard-2026": output(HARVARD_ROWS), "zab-test": output([vm("erin", **UP)])})
    plan = await every(server)
    await settle(server)
    first, second, last = [p for p in posts(site, by=GLOBAL) if p.startswith("✅ **")][-3:]
    lines = last.split("\n")
    assert lines[0].startswith(f"✅ **{plan.name}** · `!rollout v0.2.5 every-workshop if-idle`: 2 ")
    assert lines[1] == (
        "**1 of 3 rows needs something,** listed here. The release went in on 2 of 3: harvard-2026 "
        "1 of 2, zab-test 1 of 1. 1 waits for the participant, to sign in or to join Zulip: "
        "nothing to send."
    )
    assert lines[2:-1] == [
        "**harvard-2026:** to its own bot, in its organizers' channel:", f"{pc.WHEN_IDLE}:",
        "```text", "!rollout v0.2.5 alice if-idle", "```",
        "- alice: `not idle (1 turn(s) running)`",
    ]  # fmt: skip
    assert "every-workshop" not in "\n".join(lines[1:])
    assert "\n**Nothing is left to do.** The release went in on 1 of 1.\n" in second
    assert "\n**1 of 2 rows needs something,** " in first
    for at, (ws, post) in enumerate((("harvard-2026", first), ("zab-test", second)), 1):
        name = f"{plan.name}-{ws}-apply.txt"
        assert f"[{name}](/user_uploads/" in post
        assert attached(site, name).split("\n")[0] == (
            f"{ws}: workshop {at} of 2 of {plan.name}, `!rollout v0.2.5 every-workshop if-idle`. "
            "Each workshop's output is a file of its own.")  # fmt: skip


async def test_a_row_without_a_line_and_a_part_that_failed_are_said(site, server, wheel):
    """Criteria 2 and 7: bob's line is missing, and zab-test's push refused its run (exit 2)."""
    pushes(site, {"harvard-2026": output([vm("alice", **UP)]), "zab-test": "refusing: x"},
           after="sys.exit(2 * (ws == 'zab-test'))")  # fmt: skip
    plan = await every(server)
    await settle(server)
    assert server.store.get(plan.id).state == FAILED
    last = posts(site, by=GLOBAL)[-1]
    assert "\n**2 of 3 rows need something,** " in last and "1 of 3: harvard-2026 1 of 2, " in last
    assert f"\n!rollout v0.2.5 bob if-idle\n```\n- bob: `{rolled.UNREAD}`\n" in last
    refused = "not reached: admin/push_config.py exited 2"
    assert f"\n!rollout v0.2.5 erin if-idle\n```\n- erin: `{refused}`\n" in last


async def test_a_step_that_fails_before_the_rollout_leaves_every_row_not_reached(
    site, server, wheel, monkeypatch
):
    """And a workshop never begun, after an error that ends the plan."""
    pushes(site, {})
    real = Runner._steps

    async def steps(self, job, *args, **kw):
        if job.part == "harvard-2026":
            raise RuntimeError("lost")
        return await real(self, job, *args, **kw)

    monkeypatch.setattr(Runner, "_steps", steps)
    await every(server)
    await settle(server)
    last = posts(site, by=GLOBAL)[-1]
    assert "\n**3 of 3 rows need something,** " in last, last
    assert f"\n!rollout v0.2.5 alice bob if-idle\n```\n- alice, bob: `{rolled.UNREAD}`\n" in last
    assert "\n- erin: `not reached: the run ended before this workshop`\n" in last


async def test_a_rollout_cut_by_its_deadline_names_the_rows_it_left(
    site, server, wheel, monkeypatch
):
    """Criterion 7: alice's line came, the rest was killed with the script."""
    monkeypatch.setitem(runner_mod.TIMEOUTS, "rollout", 1.0)
    monkeypatch.setattr(runner_mod, "limit", lambda action: 1.0)
    pushes(site, {"harvard-2026": output([vm("alice", **UP)])},
           after="signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)")  # fmt: skip
    await one(server)
    await settle(server)
    said = posts(site)[-1]
    assert said.startswith("⏱ ") and "\n**1 of 2 rows needs something,** " in said
    assert f"\n!rollout v0.2.5 bob if-idle\n```\n- bob: `{rolled.UNREAD}`\n" in said


@pytest.mark.parametrize("whole", [False, True])
async def test_the_bots_stop_leaves_the_summary_to_the_next_start(site, wheel, whole):
    """Criterion 7, SIGTERM: a rollout cut by a restart of the bots has no result; the next start's
    word on it has the summary, a workshop never begun included."""
    began = site.tmp / "began"
    pushes(site, {"harvard-2026": output(HARVARD_ROWS)},
           after=f"pathlib.Path({str(began)!r}).touch(); time.sleep(60)")  # fmt: skip
    srv = await start(site)
    by = GLOBAL if whole else 901
    try:
        plan = await (every(srv) if whole else one(srv))
        await until(began.exists)
        assert srv.store.get(plan.id).state == APPLYING
    finally:
        await srv.close()
    srv = await start(site)
    try:
        assert srv.store.get(plan.id).state == INTERRUPTED
    finally:
        await srv.close()
    said = posts(site, by=by)[-1]
    assert said.startswith(
        f"⏹ {plan.name} was interrupted by a restart of the bots: nothing resumes"
    )
    assert "\n!rollout v0.2.5 alice if-idle\n```\n- alice: `not idle (1 turn(s) running)`" in said
    rows = "**2 of 3 rows need something,**" if whole else "**1 of 2 rows needs something,**"
    assert f"What it did to each row, and what to send:\n{rows}" in said
    assert ("- erin: `not reached: the run ended before this workshop`" in said) is whole


async def test_a_stop_between_two_parts_leaves_the_summary_of_the_first(site, wheel):
    """Criterion 7: the bots stop while the second part's `apply_start` is being written."""
    pushes(site, {"harvard-2026": output(HARVARD_ROWS), "zab-test": output([vm("erin", **UP)])})
    srv = await start(site)
    real, began = srv.audit, asyncio.Event()

    async def audit(kind, **kw):
        if kind == "apply_start" and kw.get("workshop") == "zab-test":
            began.set()
            await asyncio.sleep(60)
        return await real(kind, **kw)

    srv.audit = audit
    try:
        await every(srv)
        await until(began.is_set)
    finally:
        await srv.close()
    srv = await start(site)
    await srv.close()
    said = posts(site, by=GLOBAL)[-1]
    assert " was interrupted " in said and "\n**2 of 3 rows need something,** " in said
    assert "- alice: `not idle (1 turn(s) running)`" in said
    assert "- erin: `not reached: the run ended before this workshop`" in said


async def test_the_restarts_message_leaves_room_for_the_rest_of_it(site, wheel):
    """A long summary, cut so that the message, its first words and its footer too, is one."""
    began = site.tmp / "began"
    pushes(site, {"harvard-2026": output(HARVARD_ROWS)},
           after=f"pathlib.Path({str(began)!r}).touch(); time.sleep(60)")  # fmt: skip
    srv = await start(site)
    try:
        plan = await one(srv)
        await until(began.exists)
    finally:
        await srv.close()
    rows = [vm(f"p{n}", skipped=f"not idle ({n + 1} turn(s) running)") for n in range(400)]
    whole = rolled.text([read(rows, tuple(r.slug for r in rows))], own=True)
    path = Path(site.paths.layout.runs) / plan.name / rolled.SAVED
    assert path.exists() and len(whole) > 10000
    path.write_text(whole)
    srv = await start(site)
    await srv.close()
    said = posts(site)[-1]
    assert " was interrupted " in said and 10000 - planning.REPORT_ROOM < len(said) <= 10000
    assert "\n*Cut to fit: " in said and attached(site, f"{plan.name}-summary.txt") == whole


@pytest.mark.parametrize("fails", [False, True])
async def test_a_summary_too_long_is_cut_with_its_count_and_attached(
    site, server, wheel, monkeypatch, fails
):
    """Criterion 6: whole in the attachment, and an attachment that fails is said; the table is
    still there. Criterion 7: scrubbed after its JSON is read, whose escapes can hide a token (here
    a U+200B in the middle of one)."""
    monkeypatch.setattr(runner_mod, "INLINE_CHARS", 600)
    token = "github_pat_" + "Z" * 40  # botkit's: a secret of the server's
    rows = [vm("alice", skipped="not idle (" + "x" * 280 + ")"), vm("bob", failures=["a SPLIT"])]
    split = output(rows).replace("a SPLIT", rf"a {token[:20]}\u200b{token[20:]}")
    pushes(site, {"harvard-2026": split})
    bot = next(b for b in server.bots if b.user_id == 901)
    plan = await request(server, "!rollout v0.2.5 alice bob if-idle")
    monkeypatch.setitem(bot.client.limits, "max_message_length", 2000)
    if fails:

        async def lost(name, data):
            raise OSError("lost")

        monkeypatch.setattr(bot.client, "upload", lost)
    await approve(server, plan, phrase=" ".join(plan.requirement.phrase))
    await settle(server)
    said = posts(site)[-1]
    (note,) = [x for x in said.split("\n") if x.startswith("*Cut to fit: ")]
    assert ZULIP_ITALIC.fullmatch(note), note
    if fails:
        assert note.endswith("left out, as attaching the whole failed.*")
        return
    assert f"[{plan.name}-summary.txt](/user_uploads/" in note and "\nbob " in said
    whole = attached(site, f"{plan.name}-summary.txt")
    left, commands = (whole.count(x) - said.count(x) for x in ("\n- ", "\n!rollout "))
    assert (left, commands) == (2, 2)
    assert note.startswith("*Cut to fit: 2 more commands and 2 more lines of rows in the whole ")
    assert "- bob: `a [redacted" in whole and "ZZZZ" not in whole.replace("\u200b", "")
