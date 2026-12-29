"""A37's readers (#1031 item 7; `harness/every_workshop.py`, and A37's own in A18's module),
offline, against what the server's bot itself posts and records for a plan of every workshop:
through the bots of `botkit`, with the real `Runner` and the fake scripts of
`test_admin_runner.py`, as `test_admin_fleetwide.py` runs them, a rollout of every workshop
planned and approved once; its plan checked as A37 checks the rig's, its parts' results and
last line read back, through a `Talk` too, and its audit records checked and read by the
ledger. Then a part that fails, and the next one that runs all the same; a plan with a row
marked excluded as A37 marks zab-test-b, by the script itself; a trust fix's row told stopped
on apt's lock alone; and an `if-idle` skip told its VM's boot's alone."""

from __future__ import annotations

import csv
import inspect
import io
import json
import re
import stat
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from admin.botkit import ADMINS_CH, DREW, GLOBAL
from admin.test_admin_actions import FLEET, OTHER, layout
from admin.test_admin_fleetwide import ask, wheel
from admin.test_admin_fleetwide import every as parsed
from admin.test_admin_runner import approve, fake, posts, records, request, server, settle, site
from e2e.admin import test_scenarios_8_the_kept_fleet as a37
from e2e.admin.harness import every_workshop as every
from e2e.admin.harness.chat import (
    LINK,
    PLAN_S,
    POST_MARGIN_S,
    Plan,
    Refused,
    Talk,
    parse_plan,
    table,
)
from e2e.harness.config import CHECKOUT
from e2e.harness.rig_failure import RigTimeout
from zab.admin import runner
from zab.admin.fleet import is_excluded
from zab.admin.fleetwide import build_fleetwide

sys.path.insert(0, str(CHECKOUT / "workshop" / "admin"))
import push_config as pc  # the workshop scripts' own directory, as their tests have it
import trust_fix as tf

__all__ = ["layout", "server", "site"]  # fixtures, used by name

#: botkit's two workshops and their rows, in its admin.toml's order, as A37's `EVERY` is the
#: rig's; carol has no VM, so `all` leaves her out (#1559).
ROWS = {"harvard-2026": ("alice", "bob"), "zab-test": ("erin",)}
REGIONS = {"harvard-2026": "us-west-2", "zab-test": "us-east-1"}
#: status.py, faked: each row it is asked for (`--only`), stopped, as A37 finds the rig's VMs.
STOPPED = """\
names = [sys.argv[i + 1] for i, w in enumerate(sys.argv) if w == "--only"]
vms = [{"slug": n, "host": "ws-" + n, "bridge": "stopped", "zab_version": None,
        "running_turns": None, "idle_stop": None} for n in names]
print(json.dumps({"schema": 1, "vms": vms, "summary": {}, "ec2_error": None}, indent=2))
"""


def push_config(site, *, fails: str = "", skips: str = "") -> None:
    """push_config.py, faked: its apply prints the table the real one renders, each row
    installed and its VM started and stopped again (`pc.render`), the line under it, and its
    rows' own lines (`pc.auto_line`, #1938); the apply of workshop `fails` exits 1, and row
    `skips` is skipped as in use."""
    tables = {}
    for ws, slugs in ROWS.items():
        done = [pc.VmResult(slug=s, host=f"ws-{s}", skipped="not idle (1 turn(s) running)")
                if s == skips else pc.VmResult(slug=s, host=f"ws-{s}", installed=True,
                                               doctor_ok=True) for s in slugs]  # fmt: skip
        opts = pc.Options(tag="v0.2.5", if_idle=10 if skips else None)
        power = dict.fromkeys(slugs, "started, stopped again")
        again = a37.AGAIN.format(n=len(slugs))
        lines = [pc.auto_line(r, opts, power[r.slug]) for r in done]
        tables[ws] = "\n".join([pc.render(done, power=power), again, "", *lines])
    body = f"""\
        TABLES = {json.dumps(tables)}
        ws = next(w for w in TABLES if "workshop=" + w in sys.argv)
        if not DRY:
            print(TABLES[ws])
        sys.exit(int(not DRY and ws == {fails!r}))
    """
    fake(site, "admin/push_config.py", textwrap.dedent(body))


def whole_of(site, text: str) -> str:
    """A post, then its attachments, as `chat.whole` reads them from Zulip."""
    return "\n".join([text, *(site.realm.uploads[path.removeprefix("/user_uploads/")].decode()
                              for path in LINK.findall(text))])  # fmt: skip


async def rolled(
    site, server, monkeypatch, *, fails: str = "", words: str = "", skips: str = ""
) -> tuple[Plan, list[str]]:
    """`!rollout v0.2.5 every-workshop` (then `words`) planned, checked as A37 checks the rig's
    (`planned`, its wheel the release's, `stopped_vms`), approved with its phrase by Drew, a
    global admin, and applied: the plan as A37 reads it, and the server's bot's posts from its
    answer to the approval on."""
    monkeypatch.setattr(a37, "EVERY", ROWS)
    wheel(site)
    push_config(site, fails=fails, skips=skips)
    fake(site, "admin/status.py", STOPPED)
    stored = await ask(server, f"!rollout v0.2.5 every-workshop{words}")
    assert stored.state == "pending", stored.note
    said = posts(site, by=GLOBAL)
    head = next(p for p in said if p.startswith(f"**{stored.name}** · "))
    plan = parse_plan(whole_of(site, head))
    assert plan is not None and plan.phrase == "rollout 3", head[:300]
    a37.planned(plan, a37.PUSH, at_once=a37.AT_ONCE, regions=REGIONS, wheel=a37.wheel_of("v0.2.5"))
    # #1316's review, N1: a plan whose steps install another release's wheel fails
    with pytest.raises(AssertionError, match=r"harvard-2026's step installs \[.*0\.2\.5-py3"):
        a37.planned(plan, a37.PUSH, at_once=a37.AT_ONCE, regions=REGIONS,
                    wheel=a37.wheel_of("v0.2.4"))  # fmt: skip
    a37.stopped_vms(plan, ("alice", "bob", "erin"))
    assert "**Stopped VMs**" in plan.text, "the note of each part (#995)"
    for ws in ROWS:  # each part's own lines on the five settings (#1147)
        assert f"**{ws}:** {a37.SETTINGS}" in plan.text, ws
    await approve(server, stored, sender=DREW, bot=GLOBAL, stream=ADMINS_CH, phrase="rollout 3")
    await settle(server)
    said = posts(site, by=GLOBAL)
    first = next(i for i, p in enumerate(said) if p.startswith(f"✅ {stored.name} "))
    return plan, [whole_of(site, p) for p in said[first:]]


async def test_a37_reads_a_rollout_of_every_workshop_as_the_bot_posts_and_records_it(
    site, server, monkeypatch
):
    plan, said = await rolled(site, server, monkeypatch)
    parts, summary = every.read(said, plan.id)
    assert [p.workshop for p in parts] == list(ROWS)
    every.left_to_do(every.Applied("", parts, summary, said[-1]), plan.id, ROWS, {})  # #1938
    for part in parts:
        a37.ran_as(part, part.workshop, "!rollout v0.2.5 all")
        assert part.mark == "✅", part.said
        rows = a37.results(part.text)  # the table in the result's output, as A37 reads it
        for slug in ROWS[part.workshop]:
            assert (rows[slug]["install"], rows[slug]["power"]) == ("ok", "started, stopped again")
        assert a37.AGAIN.format(n=len(ROWS[part.workshop])) in part.text
    assert summary is not None and (summary.mark, summary.command) == (
        "✅", "!rollout v0.2.5 every-workshop")  # fmt: skip
    assert (summary.done, summary.total, summary.others) == (2, 2, ""), summary
    found = records(site)
    ledger = every.applied(found, plan.id, ROWS, verb="rollout", words=("v0.2.5", "all"))
    for ws, slugs in ROWS.items():  # what the bots read of it (#1221)
        mine = ledger.workshop(ws)
        assert mine is not None and mine.release == "v0.2.5"
        assert mine.releases == dict.fromkeys(slugs, "v0.2.5")
    # what `applied` refuses: a part's record without `part`, two parts the other way round,
    # a part's rows not the workshop's, another verb or word, an outcome it didn't have, a
    # `plan_end` that doesn't name the parts
    loose = [{k: v for k, v in r.items() if k != "part"} if r.get("event") == "apply_end" else r
             for r in found]  # fmt: skip
    with pytest.raises(AssertionError, match="apply_end of harvard-2026 without `part`"):
        every.applied(loose, plan.id, ROWS, verb="rollout", words=("v0.2.5",))
    with pytest.raises(AssertionError, match="apply records"):
        every.applied(found, plan.id, dict(reversed(ROWS.items())), verb="rollout", words=())
    with pytest.raises(AssertionError, match="apply_start of harvard-2026: targets"):
        every.applied(found, plan.id, {**ROWS, "harvard-2026": ("alice",)}, verb="rollout",
                      words=())  # fmt: skip
    with pytest.raises(AssertionError, match="verb 'rollout'"):
        every.applied(found, plan.id, ROWS, verb="trust-fix", words=())
    with pytest.raises(AssertionError, match=r"apply_start of harvard-2026: args \["):
        every.applied(found, plan.id, ROWS, verb="rollout", words=("if-idle",))
    with pytest.raises(AssertionError, match=r"apply_end of zab-test: \('done', 0\)"):
        every.applied(found, plan.id, ROWS, verb="rollout", words=(),
                      outcomes={"zab-test": "failed"})  # fmt: skip
    ends = [{**r, "parts": {}} if r.get("event") == "plan_end" else r for r in found]
    with pytest.raises(AssertionError, match=r"plan_end of the server's parts: \{\}"):
        every.applied(ends, plan.id, ROWS, verb="rollout", words=())


async def test_each_if_idle_part_is_named_by_its_workshops_own_command(site, server, monkeypatch):
    """#1316's review, N3: ADMIN §7's A37 row has every result named by its workshop's own
    command and saying where its commands go; an `if-idle` part's command, as the runner names
    it, is `!rollout <rc> all if-idle`, which A37 checks (`ran_as`). Another command, or a
    result without the line, fails."""
    plan, said = await rolled(site, server, monkeypatch, words=" if-idle")
    parts, _ = every.read(said, plan.id)
    assert [p.workshop for p in parts] == list(ROWS)
    for part in parts:
        a37.ran_as(part, part.workshop, "!rollout v0.2.5 all if-idle")
        with pytest.raises(AssertionError, match=r"ran `!rollout v0.2.5 all if-idle`, not `"):
            a37.ran_as(part, part.workshop, "!rollout v0.2.5 all")
        bare = every.Part(part.mark, part.workshop, part.command, part.said, part.said)
        with pytest.raises(AssertionError, match="no line on where commands go"):
            a37.ran_as(bare, part.workshop, "!rollout v0.2.5 all if-idle")


async def test_a37_reads_what_a_rollout_leaves_to_do(site, server, monkeypatch):
    """#1938: the last message and each part's, as the bot posts them, with a row skipped and with
    none; one that names another row or command, or an attachment without its workshop, fails."""
    monkeypatch.setattr(a37, "EVERY", ROWS)
    again, left = "!rollout v0.2.5 {} if-idle", {"harvard-2026": ("bob",)}
    plan, said = await rolled(site, server, monkeypatch, words=" if-idle", skips="bob")
    done = await every.approve(
        Talk(User(said, site.realm.uploads), GLOBAL, ADMINS_CH, "a37"), plan, within=5)  # fmt: skip
    every.left_to_do(done, plan.id, ROWS, left, again)
    for wrong, send in (({}, again), ({"zab-test": ("erin",)}, again), (left, again[:-8])):
        with pytest.raises(AssertionError, match="the last message"):
            every.left_to_do(done, plan.id, ROWS, wrong, send)
    done.part("zab-test").text = done.part("zab-test").text.replace("-zab-test-apply", "-apply")
    with pytest.raises(AssertionError, match="zab-test's part attaches no P-"):
        every.left_to_do(done, plan.id, ROWS, left, again)


class User:
    """A test user in a topic of the server's bot, whose next message the bot's `posts` follow,
    oldest first, as Zulip serves them; their attachments are the realm's `uploads`."""

    def __init__(self, posts: list[str], uploads: dict[str, bytes]) -> None:
        self.posts, self.uploads, self.messages = list(posts), uploads, list[dict]()
        self.client = SimpleNamespace(request=self._request, download=self._download)

    async def send(self, channel: int, topic: str, text: str) -> int:
        mine = 1000 + len(self.messages)
        self.messages.append({"id": mine, "sender_id": DREW, "content": text})
        for n, post in enumerate(self.posts, 1):
            self.messages.append({"id": mine + n, "sender_id": GLOBAL, "content": post})
        self.posts = []
        return mine

    async def after(self, narrow, after_id: int) -> list[dict]:
        return [m for m in self.messages if m["id"] > after_id]

    async def wait_reply(self, narrow, *, after_id, senders, pattern, within) -> dict:
        for m in await self.after(narrow, after_id):
            if m["sender_id"] in senders and re.search(pattern, m["content"], re.S):
                return m
        raise TimeoutError(pattern)

    async def _request(self, method: str, path: str) -> dict:
        return {"url": "/user_uploads/temporary/" + path.removeprefix("user_uploads/")}

    async def _download(self, url: str, most: int) -> tuple[bytes, str]:
        return self.uploads[url.removeprefix("/user_uploads/temporary/")], "text/plain"


async def test_a_part_that_fails_is_read_so_and_the_next_part_too(site, server, monkeypatch):
    """harvard-2026's part fails; zab-test's runs on after it, and the last line names the
    failed one; the records say so. Read through `approve`, as A37 reads the rig's bot."""
    plan, said = await rolled(site, server, monkeypatch, fails="harvard-2026")
    t = Talk(User(said, site.realm.uploads), GLOBAL, ADMINS_CH, "a37")
    done = await every.approve(t, plan, within=5)
    assert done.answered.startswith(f"✅ {plan.id} ") and plan.answered == done.answered
    first, then = done.part("harvard-2026"), done.part("zab-test")
    assert first.mark == "❌" and first.said.startswith("failed at step 1 of 2: "), first.said
    assert then.mark == "✅" and done.parts == [first, then]
    summary = done.summary
    assert summary is not None and (summary.mark, summary.done, summary.total) == ("❌", 1, 2)
    assert summary.others == "harvard-2026: failed" and done.last.startswith("❌ ")
    outcomes = {ws: every.OUTCOMES[done.part(ws).mark] for ws in ROWS}
    ledger = every.applied(records(site), plan.id, ROWS, verb="rollout", words=("v0.2.5", "all"),
                           outcomes=outcomes)  # fmt: skip
    assert ledger.workshop("zab-test").release == "v0.2.5"
    harvard = ledger.workshop("harvard-2026")
    assert harvard is not None and not harvard.release  # a part that failed records no release
    with pytest.raises(AssertionError, match=r"apply_end of harvard-2026: \('failed', 1\)"):
        every.applied(records(site), plan.id, ROWS, verb="rollout", words=())
    # Codex round 5: each part's exit exactly as its result said, `exited 1` or every step's 0:
    # a failed part killed (137), or a done one that halted its starts (3), is neither
    cases = (("harvard-2026", {"exit": 137}, r"\('failed', 137\)"),
             ("zab-test", {"exit": 3, "halted": True}, r"\('done', 3\)"))  # fmt: skip
    for ws, changed, said in cases:
        found = [{**r, **changed} if (r.get("event"), r.get("workshop")) == ("apply_end", ws)
                 else r for r in records(site)]  # fmt: skip
        with pytest.raises(AssertionError, match=rf"apply_end of {ws}: {said}"):
            every.applied(found, plan.id, ROWS, verb="rollout", words=(), outcomes=outcomes)


@pytest.mark.parametrize("code", [1, 137])
async def test_a_trust_fix_part_that_failed_is_told_by_its_exit(site, server, code):
    """Codex round 6 on #1316: a trust fix's part whose step exited 1 begins as A37 reads a
    part stopped on apt's lock (`trust_head`); one whose step was killed, `exited 137`, never,
    since the runner goes on `. Nothing after it ran`. The other part's `done in …`."""
    # its dry run is the apply's list without `--apply` (A24), and exits 0
    applied = "'--apply' in sys.argv and 'workshop=harvard-2026' in sys.argv"
    exits = f"sys.exit({code} if {applied} else 0)"
    fake(site, "admin/trust_fix.py", exits)
    fake(site, "admin/status.py", STOPPED)
    stored = await ask(server, "!trust-fix every-workshop")
    assert stored.state == "pending", stored.note
    await approve(server, stored, sender=DREW, bot=GLOBAL, stream=ADMINS_CH)
    await settle(server)
    parts, _ = every.read([whole_of(site, p) for p in posts(site, by=GLOBAL)], stored.name)
    first, then = parts
    assert first.mark == "❌" and first.said.startswith(a37.trust_head(False)) is (code == 1)
    assert then.mark == "✅" and then.said.startswith(a37.trust_head(True)), then.said


def test_a_part_reaches_its_own_rows_alone():
    """Codex round 5: a part's table with a row its plan didn't name (the excluded zab-test-b),
    or without one it named, fails A37 (`reached_only`), in the rollout's part and the fix's."""
    row = {"install": "ok", "power": "started, stopped again"}
    a37.reached_only({"zab-test-a": row}, "zab-admin-e2e", ("zab-test-a",))
    for rows in ({"zab-test-a": row, "zab-test-b": row}, {}):
        with pytest.raises(AssertionError, match=r"zab-admin-e2e's part reached \["):
            a37.reached_only(rows, "zab-admin-e2e", ("zab-test-a",))
    for part in (a37.test_a37_one_rollout_of_every_workshop,
                 a37.test_a37_if_idle_skips_the_busy_vm_and_goes_on,  # Codex round 6
                 a37.test_a37_one_trust_fix_of_every_workshop):  # fmt: skip
        source = inspect.getsource(part)
        assert "for ws, slugs in" in source and "reached_only(rows, ws, slugs)" in source
        assert "ran_as(part, ws, " in source, part.__name__  # #1316's review, N3


async def test_approve_says_what_became_of_the_approval():
    """A refused approval is `Refused`; a plan the runner didn't apply (`❌ P-12 is stale …:
    nothing was done.`) fails, naming it, as soon as it is said."""
    plan = Plan("P-12", "server", "!trust-fix every-workshop", "!approve P-12 abcdef",
                "abcdef", "")  # fmt: skip
    refused = Talk(User(["❌ P-12 can't be approved here"], {}), GLOBAL, ADMINS_CH, "a37")
    with pytest.raises(Refused):
        await every.approve(refused, plan, within=5)
    stale = ["✅ P-12 approved", "❌ P-12 is stale (a VM changed): nothing was done."]
    with pytest.raises(AssertionError, match="P-12 is stale"):
        await every.approve(Talk(User(stale, {}), GLOBAL, ADMINS_CH, "a37"), plan, within=5)


class Stamped(User):
    """`User`, each message 15 s after the one before by Zulip's times (`timestamp`), and a
    wait that finds nothing a `RigTimeout`, as when the rig couldn't look, if `blind`."""

    def __init__(self, posts: list[str], *, blind: bool = False) -> None:
        super().__init__(posts, {})
        self.blind = blind

    async def send(self, channel: int, topic: str, text: str) -> int:
        mine = await super().send(channel, topic, text)
        for n, message in enumerate(self.messages):
            message.setdefault("timestamp", NOW + 15 * n)
        return mine

    async def wait_reply(self, narrow, **kwargs) -> dict:
        try:
            return await super().wait_reply(narrow, **kwargs)
        except TimeoutError:
            if self.blind:
                raise RigTimeout(UNREACHABLE) from None
            raise


NOW = 1_800_000_000
UNREACHABLE = "Zulip unreachable for 60 s: the rig couldn't look"


async def test_the_apply_is_timed_by_zulip_from_the_approvals_answer_to_its_end():
    """Codex rounds 1 to 3 on #1342: `approve` marks Zulip's own times of the approval's
    answer, where its bound starts, and of the plan's end, before it reads the results; A37's
    note (`applied_in`) gives the time between, against the bound, whenever the rig saw them:
    30 s here, the end said to have come even when a result's attachment then fails to
    download, and the timing held to the bound (Codex round 4). With no end posted within the
    bound, an end the rig couldn't look for, the approval refused, or its answer never read
    (its outcome unknown: round 4), it says which."""
    plan = Plan("P-12", "server", "!trust-fix every-workshop", "!approve P-12 abcdef",
                "abcdef", "")  # fmt: skip
    part = "❌ **P-12** · zab-test · `!trust-fix all`: [the result](/user_uploads/1/gone.txt)"
    last = "❌ **P-12** · `!trust-fix every-workshop`: 0 of 1 workshops done in 5 s"
    bound = every.within("trust-fix", a37.counts(a37.EVERY))
    timed: list = []
    scenario = SimpleNamespace(notes=[], timing=lambda *args, **kw: timed.append((args, kw)))
    talk = Talk(Stamped(["✅ P-12 approved", part.split(":")[0] + ": done", last]), GLOBAL,
                ADMINS_CH, "a37")  # fmt: skip
    await a37.applied_in(scenario, talk, plan, "the fix", verb="trust-fix", timing="t")
    assert timed == [(("t", 30.0), {"high": bound})]
    unseen = f"(RigTimeout: {RigTimeout(UNREACHABLE)})"
    ok, cut = ["✅ P-12 approved", part, last], ["✅ P-12 approved", part]
    cases = (
        (Stamped(ok), "its end posted 30 s after the approval's answer"),
        (Stamped(cut), "no end posted within its bound of the approval's answer"),
        (Stamped(cut, blind=True), f"its end unseen, the rig couldn't look {unseen}"),
        (Stamped(["❌ P-12 can't be approved here"]),
         "its approval refused (Refused: ❌ P-12 can't be approved here)"),
        (Stamped([], blind=True), f"its approval's outcome unknown, its answer unread {unseen}"),
    )  # fmt: skip
    for user, said in cases:
        scenario = SimpleNamespace(notes=[], timing=lambda *args, **kw: None)
        talk = Talk(user, GLOBAL, ADMINS_CH, "a37")  # the download finds nothing
        with pytest.raises((KeyError, TimeoutError, Refused)):
            await a37.applied_in(scenario, talk, plan, "the fix", verb="trust-fix", timing="t")
        assert scenario.notes == [f"the fix: P-12, {said}, its bound {bound:.0f} s"]


async def test_approve_reads_up_to_the_plans_last_line():
    """#1316's review, N4: what the bot posts of the plan after its last line, such as a part's
    result posted once more, is none of the apply `approve` reads: its parts are those before."""
    plan = Plan("P-12", "server", "!trust-fix every-workshop", "!approve P-12 abcdef",
                "abcdef", "")  # fmt: skip
    part = "✅ **P-12** · zab-test · `!trust-fix all`: done in 5 s, every step exited 0"
    last = "✅ **P-12** · `!trust-fix every-workshop`: 1 of 1 workshops done in 5 s"
    again = "❌ **P-12** · zab-test · `!trust-fix all`: failed at step 1 of 1: x exited 1."
    talk = Talk(User(["✅ P-12 approved", part, last, again], {}), GLOBAL, ADMINS_CH, "a37")
    done = await every.approve(talk, plan, within=5)
    assert done.parts == [every.part_of(part, "P-12")] and done.part("zab-test").mark == "✅"
    assert done.summary is not None and done.summary.done == 1 and done.last == last


def test_the_last_line_and_a_parts_result_are_told_apart():
    """A part's result names its workshop, the last line none; another plan's lines are none of
    this one's; the last line's tail, what it says of the parts not done."""
    timed_out = "timed out after 1 h, at step 1 of 1"
    part = f"⏱ **P-12** · zab-test · `!trust-fix all`: {timed_out}"
    others = "harvard-2026: error (RuntimeError); not begun: zab-test"
    last = f"❌ **P-12** · `!trust-fix every-workshop`: 0 of 2 workshops done in 0 s; {others}"
    found = every.part_of(part, "P-12")
    assert found == every.Part("⏱", "zab-test", "!trust-fix all", timed_out, part)
    assert every.part_of(last, "P-12") is None and every.part_of(part, "P-1") is None
    assert every.summary_of(part, "P-12") is None and every.summary_of(last, "P-120") is None
    summary = every.summary_of(last, "P-12")
    assert summary == every.Summary("❌", "!trust-fix every-workshop", 0, 2, "0 s", others)
    progress = "⏳ **P-12** · zab-test · `!trust-fix all`: applying, step 1 of 1"
    assert every.read([progress, part, last], "P-12") == ([found], summary)
    for text in (last, "❌ P-12 is stale (x): nothing was done.", "❌ P-12: the audit log …"):
        assert re.search(every.ended("P-12"), text, re.S), text
    for text in (part, progress, "❌ P-120 is stale", "✅ P-12 approved"):
        assert not re.search(every.ended("P-12"), text, re.S), text


def test_each_workshops_step_is_told_by_its_scope_tag():
    push = "python3 /opt/x/workshop/admin/push_config.py --roster r --scope-tag {} --only {}"
    status = "python3 /opt/x/workshop/admin/status.py --scope-tag workshop=a --only a1"
    steps = [push.format("workshop=a", "a1"), status, push.format("workshop=b", "b1")]
    found = every.by_workshop(steps, "admin/push_config.py")
    assert list(found) == ["a", "b"] and found["b"][-1] == "b1"
    with pytest.raises(AssertionError, match=r"two admin/push_config\.py steps for a"):
        every.by_workshop([steps[0], steps[0]], "admin/push_config.py")
    with pytest.raises(AssertionError, match=r"workshop tags \[\]"):
        every.by_workshop([push.format("zab-role=test", "a1")], "admin/push_config.py")


def test_the_wait_is_each_parts_own_deadline_and_its_post(layout):
    """`within`, as the runner bounds each part (`runner.limit`: its action's own deadline, by
    its rows), and each result's post."""
    for command in ("!rollout v0.2.2 every-workshop", "!trust-fix every-workshop"):
        action = build_fleetwide(parsed(command), [FLEET, OTHER], layout=layout, bot=GLOBAL)
        rows = [len(part.targets) for part in action.parts]
        bound = sum(runner.limit(part) + POST_MARGIN_S for part in action.parts)
        assert every.within(action.verb, rows) == bound, command
    assert every.within("rollout", [400]) == 400 * 60 + POST_MARGIN_S  # a minute a row past 30
    # the `if-idle` part's busy job outlives the plan's wait and both parts' deadlines (Codex
    # round 1), whatever their rows
    assert a37.JOB_S >= PLAN_S + every.within("rollout", a37.counts(a37.EVERY))
    assert f"-- sleep {a37.JOB_S}" in a37.JOB_START[-1]


def exclude(cwd: Path, roster: Path, slug: str, mark: str) -> subprocess.CompletedProcess:
    """A37's `EXCLUDE` as the server runs it (`python3 -I -c`), on `roster`, for `slug`."""
    script = a37.EXCLUDE.replace("/var/lib/zab-admin/ws/zab-admin-e2e/roster.csv", str(roster))
    if slug not in ("zab-test-a", "zab-test-b"):  # botkit's rows: the script's own check
        script = script.replace('slug != "zab-test-b"', f"slug != {slug!r}")
    assert script.count(str(roster)) == 1
    return subprocess.run(  # noqa: S603 - this module's own fixed script
        [sys.executable, "-I", "-c", script, slug, mark], capture_output=True, text=True,
        timeout=60, cwd=cwd,
    )  # fmt: skip


def test_the_exclusion_marks_one_row_as_the_bot_reads_it_and_clears_it(tmp_path):
    """Codex round 1 (P1): `EXCLUDE` sets zab-test-b's `excluded` cell, which the bots read as
    `!roster remove`'s mark (`fleet.is_excluded`), keeping every other cell and row and the
    file's mode; clearing it leaves the row in `all` again. Any other row or mark is refused."""
    roster = tmp_path / "roster.csv"
    text = "slug,email,ip,region\nzab-test-a,a@example.com,,us-east-1\nzab-test-b,b@example.com,,\n"
    roster.write_text(text)
    roster.chmod(0o640)
    done = exclude(tmp_path, roster, "zab-test-b", "yes")
    assert done.returncode == 0 and json.loads(done.stdout) == {"zab-test-b": "yes"}, done.stderr
    rows = list(csv.DictReader(io.StringIO(roster.read_text())))
    assert [is_excluded(r) for r in rows] == [False, True] and rows[0]["email"] == "a@example.com"
    assert stat.S_IMODE(roster.stat().st_mode) == 0o640
    done = exclude(tmp_path, roster, "zab-test-b", "")
    assert done.returncode == 0 and json.loads(done.stdout) == {"zab-test-b": ""}, done.stderr
    rows = list(csv.DictReader(io.StringIO(roster.read_text())))
    assert [r["slug"] for r in rows] == ["zab-test-a", "zab-test-b"]
    assert not any(is_excluded(r) for r in rows)
    for slug, mark in (("zab-test-a", "yes"), ("zab-test-b", "no")):
        assert exclude(tmp_path, roster, slug, mark).returncode == 2, (slug, mark)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["roster.csv"]  # no temporary left


async def test_with_a_row_excluded_the_plan_has_the_others_alone(site, server, monkeypatch):
    """Codex rounds 1 and 2 (P1): with bob marked excluded as A37 marks zab-test-b, a plan of
    every workshop (`if-idle`'s here) leaves him out of harvard-2026's part, through the real
    bot's fleet read: its steps, its rows and its phrase are the others', as A37 checks them
    (`planned`)."""
    wheel(site)
    push_config(site)
    fake(site, "admin/status.py", STOPPED)
    roster = site.tmp / "ws" / "harvard-2026" / "roster.csv"
    assert exclude(site.tmp, roster, "bob", "yes").returncode == 0
    stored = await ask(server, "!rollout v0.2.5 every-workshop if-idle")
    assert stored.state == "pending", stored.note
    head = next(p for p in posts(site, by=GLOBAL) if p.startswith(f"**{stored.name}** · "))
    plan = parse_plan(whole_of(site, head))
    assert plan is not None, head[:300]
    left = {"harvard-2026": ("alice",), "zab-test": ("erin",)}
    steps = a37.planned(plan, a37.PUSH, at_once=a37.AT_ONCE, regions=REGIONS, rows=left)
    assert plan.phrase == a37.phrase_of(left) == "rollout 2"
    assert all(a37.values(argv, "--if-idle") == [a37.IF_IDLE] for argv in steps.values())


async def test_a_rows_own_setting_never_becomes_its_workshops(site, server, monkeypatch):
    """#1559: what A37 shows of zab-test-a's `steer=on` (`none_gained`), alice's here, with bob
    marked excluded as A37 marks zab-test-b, his VM there: the part of harvard-2026 says that it
    left him out, and harvard-2026's settings gain nothing. Records without the field, as before
    #1559, or of a workshop that gained the value, fail; no row with a value named is noted. And
    the plan says so (`said_so`): one without the line fails. Over a second on a runner: two
    rollouts, which the real runner applies."""
    monkeypatch.setattr(a37, "EVERY", ROWS)
    wheel(site)
    push_config(site)
    fake(site, "admin/status.py", STOPPED)
    one = await request(server, "!rollout v0.2.5 alice steer=on")
    await approve(server, one, mid=6000)
    await settle(server)
    roster = site.tmp / "ws" / "harvard-2026" / "roster.csv"
    assert exclude(site.tmp, roster, "bob", "yes").returncode == 0
    before = records(site)
    plan = await ask(server, "!rollout v0.2.5 every-workshop", mid=5001)
    text = whole_of(site, next(p for p in posts(site, by=GLOBAL) if p.startswith(f"**{plan.name}")))
    await approve(server, plan, mid=6001, sender=DREW, bot=GLOBAL, stream=ADMINS_CH,
                  phrase="rollout 2")  # fmt: skip
    await settle(server)
    found, name = records(site), plan.name
    left = {"harvard-2026": ("alice",), "zab-test": ("erin",)}
    ledger = every.applied(found, name, left, verb="rollout", words=("v0.2.5", "all"))
    note = a37.none_gained(ledger, found, name, "harvard-2026", "bob")
    assert note.endswith("(#1559): alice steer=on")
    bare = [r | {"settings": {"rows": {"alice": {}}}} for r in found]
    assert a37.none_gained(ledger, bare, name, "harvard-2026", "bob").endswith("nothing was tried")
    old = [{k: v for k, v in r.items() if k != "left_out"} for r in found]
    with pytest.raises(AssertionError, match=r"leave out \[None, None\], not bob"):
        a37.none_gained(ledger, old, name, "harvard-2026", "bob")
    gained = every.applied(old, name, left, verb="rollout", words=("v0.2.5", "all"))
    with pytest.raises(AssertionError, match=r"settings gained .*steer=on"):
        a37.none_gained(gained, found, name, "harvard-2026", "bob")

    def said(text, log=before, own=(("steer", "on"),)):
        return a37.said_so(text, log, "harvard-2026", "bob", dict(own), "!rollout v0.2.5 all")

    assert said(text).endswith("doesn't pass on steer=on (#1559)")
    assert said(text, own=()).endswith("line not tried")
    asked = {"event": "apply_start", "workshop": "harvard-2026", "plan": "P-9", "verb": "rollout",
             "args": ["v0.2.5", "all", "steer=on"], "targets": ["alice"]}  # fmt: skip
    assert said(text, [*before, asked]).endswith("line not tried")
    with pytest.raises(AssertionError, match=r"no line on \['steer=on'\]"):
        said(text.replace("**Not passed on** ", ""))
    for was, now in (("leaves out bob, ", "leaves out "), ("all steer=on`", "all steer=off`")):
        assert was in text
        with pytest.raises(AssertionError, match=r"\*\*Not passed on\*\* "):
            said(text.replace(was, now))


#: A trust fix's row as trust_fix.py's table has it, all done: its steps' cells, and the check.
FIXED = {"participant": "zab-test-c", "host": "ws-zab-test-c", "ca-certificates": "current",
         "uv": "current", "venv": "current", "certbot": "-", "uv tools": "current",
         "conda": "-", "claude store": "system, current", "check": "ok",
         "power": "started, stopped again"}  # fmt: skip
LOCKED = "FAILED: E: Could not get lock /var/lib/dpkg/lock-frontend. It is held by process 1"
BLOCKED = "blocked, nothing installed: the system store still holds a distrusted root"


def test_a_trust_fix_row_on_apts_lock_alone_is_told_from_another_failure():
    """Codex round 1 (P2): a row is let through as stopped on apt's lock only when its
    `ca-certificates` step names the lock and every other step that failed does too; one
    `blocked` behind it is that lock's (`trust_fix_remote`)."""
    locked = {**FIXED, "ca-certificates": LOCKED, "uv": BLOCKED, "check": "FAILED"}
    assert a37.on_apt_lock(locked)
    assert not a37.on_apt_lock(FIXED)  # no lock: a row whose check fails for another reason
    store = "FAILED: /etc/claude-code/managed-settings.json left as it is"
    assert not a37.on_apt_lock({**locked, "claude store": store})  # and an unrelated failure
    elsewhere = {**FIXED, "uv": LOCKED, "check": "FAILED"}  # the lock, but not on step 1
    assert not a37.on_apt_lock(elsewhere)


@pytest.mark.parametrize(
    ("apt", "alone"),
    [("", True), ("apt: nothing to repair", True), (f"FAILED: apt-get update: {LOCKED}", True),
     ("FAILED: apt_repair.py exited 1: a source it can't read", False)],
)  # fmt: skip
def test_the_apt_source_under_the_table_counts_too(apt, alone):
    """Codex round 3 (P2): trust_fix.py prints the `apt source` step, the expired source's
    repair before step 1, under its table, not in it (`trust_fix.summary`): read there for the
    row's VM, its own failure is not apt's lock (`apt_source`, `on_apt_lock`)."""
    steps = {"ca-certificates": LOCKED, "uv": BLOCKED, **({"apt source": apt} if apt else {})}
    result = tf.FixResult(slug="zab-test-c", host="ws-zab-test-c",
                          report={"ok": False, "steps": steps, "check": [LOCKED]})  # fmt: skip
    args = SimpleNamespace(known_hosts="known_hosts", admin_bot=True)
    text = "\n".join(tf.summary(result, args, power="started, stopped again"))
    shown = "" if apt.startswith("apt: nothing") else apt  # silent, as in the rollout's row
    assert a37.apt_source(text, "zab-test-c") == shown
    assert a37.apt_source(text, "zab-test-a") == ""  # another row's
    row = {**FIXED, "ca-certificates": LOCKED, "uv": BLOCKED, "check": "FAILED"}
    assert a37.on_apt_lock(row, a37.apt_source(text, "zab-test-c")) is alone


#: The check's lines of a VM whose step 1 stopped on apt's lock (`trust_fix_remote.check`): the
#: system store and the certifi bundles still hold the root, uv is the old one, Claude Code's
#: CA list is the system store.
HELD = ["DISTRUSTED: /etc/ssl/certs/ca-certificates.crt: emSign ECC Root CA - G3",
        "DISTRUSTED: /home/agent/venv/lib/python3.12/site-packages/certifi/cacert.pem: emSign "
        "ECC Root CA - G3", "uv 0.13.2, uvx 0.13.2", "claude: system"]  # fmt: skip


@pytest.mark.parametrize(
    ("more", "alone"),
    [(None, True),
     ("FAILED: claude: agent reads no certificate from /etc/ssl/certs/ca-certificates.crt", False),
     ("NO BUNDLE: nothing was checked under /opt/certbot", False),
     ("FAILED: conda's sage: its certifi or pip can't say where its bundle is", False)],
)  # fmt: skip
def test_the_checks_lines_under_the_table_count_too(more, alone):
    """Codex round 4 (P2): the check's lines that trust_fix.py prints under its table for a row
    (`trust_fix.summary`, read by `check_lines`): the stores the blocked steps leave holding the
    root are the lock's; a `FAILED` or `NO BUNDLE` line is a failure of its own."""
    steps = {"ca-certificates": LOCKED, "uv": BLOCKED, "venv": BLOCKED}
    check = [*HELD, *([more] if more else [])]
    result = tf.FixResult(slug="zab-test-c", host="ws-zab-test-c",
                          report={"ok": False, "steps": steps, "check": check})  # fmt: skip
    args = SimpleNamespace(known_hosts="known_hosts", admin_bot=True)
    text = "\n".join(tf.summary(result, args, power="started, stopped again"))
    shown = a37.check_lines(text, "zab-test-c")
    assert shown == [line for line in check if line.startswith(("FAILED", "DISTRUSTED", "NO B"))]
    assert a37.check_lines(text, "zab-test-a") == []
    row = {**FIXED, **steps, "check": "FAILED"}
    assert a37.on_apt_lock(row, "", shown) is alone


#: A reason that holds a boot reason's words, here in the VM's own answer to the gate's close,
#: isn't one: each reason is matched whole (`fullmatch`, never `search`; #1316's review, N4).
WORDS_OF_A_BOOT = (
    "skipped: not idle once the gate closed (the admission gate didn't close (load 0.73))"
)


@pytest.mark.parametrize(
    ("cell", "booting"),
    [
        ("skipped: not idle (load 0.73)", True),
        ("skipped: not idle (its bridge is activating, not active)", True),
        ("skipped: not idle (load 0.61; logged in: ubuntu@pts/0)", True),
        ("skipped: not idle once the gate closed (zab active 0 min ago)", True),
        ("skipped: not idle once the gate closed (the admission gate didn't close (x))", False),
        (WORDS_OF_A_BOOT, False),  # #1316's review, N4
        (f"skipped: {pc.NO_GATE}", False),
        (f"skipped: {pc.NO_GATED_BRIDGE}", False),
        ("skipped: Codex 0.168.0, and this release's 0.169.1 would restart its daemon: use "
         "!rollout without if-idle", False),
        ("skipped: not idle once the gate closed (sign-ins unknown)", False),
        ("skipped: not idle (its bridge is failed, not active)", False),  # Codex round 3
        ("skipped: not idle (its bridge is unknown, not active)", False),
        ("skipped: not idle (load unknown)", False),
        ("skipped: not idle (load >= 999.00)", False),
        ("skipped: not idle (its use can't be read: ssh: connect timed out)", False),
        # `push_config.render`'s notes after the skip (Codex round 4)
        ("skipped: not idle (load 0.73); note: ssh: connected on try 2 (x)", True),
        ("skipped: not idle (load unknown); note: ssh: connected on try 2 (x)", False),
        ("skipped: not idle (load 0.73; 1 background job(s) running)", False),
        ("", False),
    ],
)  # fmt: skip
def test_an_if_idle_skip_of_a_vm_just_started_is_its_boots_alone(cell, booting):
    """Codex round 2 (P2): zab-test-c, started for its row, may be skipped on its boot's load,
    its bridge still starting, a login or zab's activity at its start; never on a gate that is
    missing, has no bridge of its own or didn't close, a Codex that would move, or a sign-in
    the gate can't read, which the release A37 rolled out just before rules out."""
    assert a37.boot_skip(cell) is booting


def test_a_skips_cell_is_read_as_push_config_renders_it():
    """Codex round 4 (P2): a row skipped after a connect that its retry made, as
    `push_config.render` writes its `failures` cell, the note after the skip."""
    result = pc.VmResult(slug="zab-test-c", host="ws-zab-test-c", skipped="not idle (load 0.73)",
                         notes=["ssh: connected on try 2 (x)"])  # fmt: skip
    (row,) = table(pc.render([result], power={"zab-test-c": "started, stopped again"}),
                   "participant")  # fmt: skip
    assert row["failures"].endswith("; note: ssh: connected on try 2 (x)"), row
    assert row["install"] == "skipped" and a37.boot_skip(row["failures"]), row
