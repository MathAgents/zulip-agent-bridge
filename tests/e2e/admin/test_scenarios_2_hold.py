"""A10's hold parts: the restart's hold, live, on the rig at every release (docs/ADMIN.md §2.4
step 6, §7; #1298, #1325, #1337).

After the plans part (this file sorts after `test_scenarios_2_deploy_plans.py`), on A4's VMs,
with A10's own machinery: a `!protect on zab-test-a` approved and its `protect.py` stopped as
root as soon as it starts (`HOLD`, `SCRIPT`), so that it applies for as long as a part needs.
BOOTSTRAP's blocks are the document's own, unquoted as the deployer's shell hands them to `ssh`
(`harness/hold.py`), and run as `ubuntu` over the harness's SSH connection, as a deployer's
paste runs. The hold's files are read as `zab-admin`, their owner (`hold.STATE`).

1. **A check interrupted** (#1337 item 4): `inflight --hold --wait 600` while the apply is held,
   then SIGINT to it, as a Ctrl-C does: `Interrupted: the hold is withdrawn, and nothing
   changed.`, exit 3, and no `hold-request`. Approvals are taken again: one of another plan is
   answered exactly `busy: P-<n> is applying. …`, the answer with no hold (the review's N3).
2. **BOOTSTRAP §13.4's in-band restart block while the apply is held** (the review's case 5):
   its check says `Approvals held; waiting for P-<n>, …`, read as it says it (`hold.LOGGED`); the
   other plan's approval meanwhile gets exactly `busy: the bot restarts shortly …` and is
   recorded nowhere. The apply is then continued: its `✅` result comes before the restart, with
   no `⏹`; `hold-request` is gone; the approval sent again is taken (`taken_again`), and
   `handed` is empty after its apply.
3. **A granted hold refuses a second restart** (case 6): `inflight --hold` alone exits 0; then
   §13.4's block is refused with the other-check line, exit 3, the bot not restarted; through
   `deploy.sh` of the next rc, the hold's own refusal line, `current` unchanged, the refused
   release kept and marked (#1464), the other hold's request kept with its ID; an approval of a plan
   asked for then is answered `busy: …`. A `systemctl kill` keeps the hold: systemd starts the
   bot again, which answers that request `held` at once and the approval `busy: …` (#1356 item
   9). A plain restart then clears it, and the approval sent again is taken.
4. **§16 step 2's plain path** with a decoy secret, made up at run time (`e2e-decoy-<nonce>`,
   random bytes, never a real secret): it holds, installs it `root:zab-admin 640`, restarts the
   bot, and `hold-request` is gone; a request left on any way out is withdrawn by its ID. It
   needs no VM, nor A10's held apply: no `launched`, so that A10 selected alone runs it (#1356
   item 13).

**After a restart,** an approval sent again may find its plan expired (the rig's TTL is 2
minutes until A9): it must be taken, never `busy`, and a plan that expired is requested again
and applied (#1356 item 10). A failure that may have restarted the bots waits for them to answer
before the next part (the review's N4).

Not here: a plan requested after the bot's `held` answer, for `--none-planned` (it can't be timed
live: the offline tests cover it), and the hold's 10-minute expiry (slow).

**Time:** about 16 minutes on the rig, a deploy's build (case 6) the most of it.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import secrets
from pathlib import Path

import pytest

from e2e.admin.conftest import requires
from e2e.admin.harness import hold, upgrade
from e2e.admin.harness.chat import Plan, Talk, apply_s, expires_of
from e2e.admin.harness.release import Releases, kept_releases, next_version
from e2e.admin.harness.rig import E2E
from e2e.admin.harness.server import NotReady
from e2e.admin.test_scenarios_2_bot import A, ready, talk
from e2e.admin.test_scenarios_2_deploy_plans import BUILT, HOLD, READY, RELEASES, SCRIPT

#: A plan's end, as the bot posts it
ENDED = r"^((✅|❌|⏱|⏹) \*\*{id}\*\* · |(❌|⏹) {id}[ :])"
#: The bot's answer to an approval: approved, refused, or busy
APPROVAL = r"^(✅ {id} |❌|busy)"
#: Seconds the server's clock and Zulip's may differ by, its timestamps whole seconds
SKEW = 5


def bootstrap(admin_rig, rigged, tmp_path: Path) -> str:
    """BOOTSTRAP.md of the commit under test, as its release ships it (#1359's Codex), never
    this checkout's."""
    rel = Releases(admin_rig)
    return rel.extract(rigged.commit, "docs/BOOTSTRAP.md", tmp_path / "BOOTSTRAP.md").read_text(
        encoding="utf-8"
    )


def withdraw(server, rid: str) -> None:
    """The hold `rid` withdrawn, if it is still there: a part's clean-up, so that no hold is
    left to the next scenario."""
    server.as_admin(*hold.INFLIGHT, "--withdraw", rid, timeout=60)


def withdraw_left(server) -> None:
    """Whatever request is there now withdrawn by its ID: a failed part's clean-up once every
    check it started has ended, when the one there can only be its own (#1359's Codex, round 4:
    a block's check granted, and its restart failed)."""
    if (left := hold.state(server).request) is not None:
        withdraw(server, str(left.get("id", "")))


async def held_apply(server, t: Talk, nonce: str, tag: str) -> tuple[Plan, int, str]:
    """A `!protect on zab-test-a` approved, its apply stopped as it starts (A10's plans part):
    the plan, the approval's message ID, and the stopped script's PID."""
    plan = await t.request(f"!protect on {A}")
    ready_file = f"{READY}-{tag}-{nonce}"
    try:
        watch = await server.started(
            HOLD, SCRIPT, "180", ready_file, marker=ready_file, sudo=True, timeout=240,
            check=False,
        )  # fmt: skip
    except NotReady as e:  # nothing approved: what it stopped is no apply of ours
        if (other := e.result.stdout.strip()).isdigit():
            server.run(["sudo", "kill", "-CONT", other], check=False)
        raise
    try:
        sent = await t.say(plan.approve)
        answer = await t.reply(sent, APPROVAL.format(id=re.escape(plan.id)))
        assert answer["content"].startswith(f"✅ {plan.id} "), answer["content"][:300]
    except BaseException:  # the watcher may have stopped the apply all the same (#1359's Codex)
        stopped = await watch
        if (pid := stopped.stdout.strip()).isdigit():
            server.run(["sudo", "kill", "-CONT", pid], check=False)
        raise
    stopped = await watch
    pid = stopped.stdout.strip()
    assert stopped.ok and pid.isdigit(), f"{plan.id}'s apply never showed: {stopped.stderr[-300:]}"
    return plan, sent, pid


async def listening(t: Talk) -> None:
    """Once `t`'s bot answers again after a restart: each bot registers its own queue, and a
    message before it is never read (#1359's Codex; `ready` asks the server's bot)."""
    for _ in range(18):
        try:
            await t.ask("!help", r".", within=10)
            return
        except TimeoutError:
            await asyncio.sleep(5)
    raise AssertionError("the workshop's bot never answered after its restart")


async def ended(t: Talk, plan: Plan, after: int) -> dict:
    found = await t.reply(after, ENDED.format(id=re.escape(plan.id)), within=apply_s(plan))
    assert found["content"].startswith(f"✅ **{plan.id}**"), found["content"][:300]
    return found


async def applies(t: Talk, plan: Plan) -> None:
    """`plan`'s approval sent again, taken, and its apply ended ✅."""
    sent = await t.say(plan.approve)
    answer = await t.reply(sent, APPROVAL.format(id=re.escape(plan.id)))
    assert answer["content"].startswith(f"✅ {plan.id} "), answer["content"][:300]
    await ended(t, plan, sent)


async def refused_busy(t: Talk, plan: Plan, said: str | None = None) -> None:
    """`plan`'s approval answered exactly as a restart's hold answers it (or `said`), recorded
    nowhere."""
    sent = await t.say(plan.approve)
    answer = await t.reply(sent, APPROVAL.format(id=re.escape(plan.id)))
    assert answer["content"] == (said or hold.busy(plan.id)), answer["content"][:300]


async def kept_expiry(server, plan: Plan) -> float:
    """`plan`'s expiry as the store keeps it, to the second, read before any restart that the
    part tests: a restart that rewrote it earlier can't then move the bar (#1457's Codex, round
    3). The minute the plan published is never after it: its header is rendered before the
    plan's posts, and the store's TTL starts after them (round 2). Polled for, 30 s at most:
    the bot writes it once its approval message's send returns, which can come after
    `Talk.request` has seen that message (#1457's Codex, round 4; its review, B1)."""
    kept = await hold.kept(server, plan.id)
    published = expires_of(plan.text)
    assert published is not None and kept is not None and published <= kept, (published, kept)
    return kept


async def taken_again(t: Talk, plan: Plan, kept: float) -> str:
    """After the restart: `plan`'s approval sent again is taken, never `busy`. The rig's
    2-minute TTL can expire it first, a slow start of the bots enough (#1356 item 10): a plan
    asked for then is approved, and its apply ends ✅. That fallback only once the plan's
    expiry has come, by the answer's own time: `kept`, the expiry the store kept for it before
    the restart (`kept_expiry`): a restart that expired every pending plan early would pass it
    otherwise (#1422; #1399's Codex at 74bc8c1a; #1457's Codex). What applied, for the
    notes."""
    sent = await t.say(plan.approve)
    said = await t.reply(sent, APPROVAL.format(id=re.escape(plan.id)))
    answer = said["content"]
    if answer.startswith(f"✅ {plan.id} "):
        await ended(t, plan, sent)
        return plan.id
    expired = (f"❌ {plan.id} expired", f"❌ {plan.id} is expired, not pending")  # at the
    assert answer.startswith(expired), answer[:300]  # approval, or at a tick before (Codex)
    assert said["timestamp"] >= kept - SKEW, (  # give or take the clocks' skew and Zulip's
        f"{plan.id} expired at {said['timestamp']}, before its expiry {kept}"  # whole seconds
    )
    fresh = await t.request(f"!protect on {A}")
    await applies(t, fresh)
    return f"{fresh.id}, {plan.id} having expired"


async def settled(admins: Talk, t: Talk) -> None:
    """After a failure that may have restarted the bots: once they answer, the server's bot and
    the workshop's, each of which registers its own queue, so that the next part never talks to
    bots still registering theirs (the review's N4; #1377's Codex, round 4). Neither wait hides
    the part's own failure."""
    with contextlib.suppress(Exception, pytest.fail.Exception):  # `ready`'s, a BaseException
        await ready(admins)  # (#1377's Codex)
    with contextlib.suppress(Exception):
        await listening(t)


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A10")
@requires("launched")
async def test_a10_a_hand_restart_holds_through_an_apply(
    scenario, admin_rig, rigged, server, tester, tmp_path, nonce
):  # fmt: skip
    t = talk(tester, rigged, E2E.name, f"e2e-A10-hold-{nonce}")
    admins = talk(tester, rigged, "global", f"e2e-A10-hold-{nonce}")
    block = hold.remote(hold.in_band_restart(bootstrap(admin_rig, rigged, tmp_path)))
    plan, sent, pid = await held_apply(server, t, nonce, "case5")
    number = int(plan.id.removeprefix("P-"))
    continued = False
    rid = secrets.token_hex(8)  # the interrupted check's, withdrawn if it outlives a failure
    check = restart = None
    log = ""  # the block's standard error, read while it runs (round 4)
    try:
        try:
            found = hold.state(server)
            assert found.handed == [[E2E.name, number]] and found.marks is True, found

            # 1. a check interrupted: SIGINT, as a Ctrl-C
            check = asyncio.create_task(asyncio.to_thread(
                server.as_admin, *hold.INFLIGHT, "--hold", "--id", rid, "--wait", "600",
                timeout=700,
            ))  # fmt: skip
            await hold.answered(server)
            server.run(hold.INTERRUPT)
            done = await check
            assert done.returncode == hold.REFUSED, (done.returncode, done.stderr[-300:])
            assert done.stderr.strip().splitlines()[-1] == hold.INTERRUPTED, done.stderr[-300:]
            await hold.withdrawn(server)
            # approvals taken again: one meets the apply, and no hold (the review's N3)
            other = await t.request(f"!protect on {A}")
            other_kept = await kept_expiry(server, other)  # before part 2's restart
            await refused_busy(t, other, hold.applying_busy(plan.id, other.id))
            scenario.notes.append(
                f"a check held, interrupted (SIGINT): `{hold.INTERRUPTED}`, exit 3; "
                f"{other.id}'s approval then answered `busy: {plan.id} is applying …`, no hold"
            )

            # 2. §13.4's block while the apply is held
            before = hold.started(server)
            log = server.run(["mktemp"]).stdout.strip()
            restart = asyncio.create_task(asyncio.to_thread(
                server.script, hold.LOGGED, log, block, timeout=1200, check=False
            ))  # fmt: skip
            await hold.answered(server)
            # its line said before the apply goes on, or a check that reads its answer late
            # finds the apply ended, and rightly never says it (round 4)
            await hold.said(server, log, hold.waiting(plan.id, E2E.name))
            await refused_busy(t, other)
            server.run(["sudo", "kill", "-CONT", pid])
            continued = True
        finally:
            if not continued:  # a failure: nothing of this part left running (#1359's Codex)
                server.run(["sudo", "kill", "-CONT", pid], check=False)
                for task in (check, restart):  # joined: no restart after this part has ended
                    if task is not None:
                        await asyncio.gather(task, return_exceptions=True)
                withdraw(server, rid)  # once the check has ended, its lock with it (round 3)
                withdraw_left(server)  # the block's, granted (round 4)
                if restart is not None:  # which may have restarted the bots (N4)
                    await settled(admins, t)
        try:
            try:
                result = await ended(t, plan, sent)
            finally:  # joined whatever the result: no restart after this part (round 3)
                done = await restart
            assert done.ok, f"§13.4's block failed, exit {done.returncode}: {done.stderr[-400:]}"
            assert hold.waiting(plan.id, E2E.name).search(done.stderr), done.stderr[-400:]
            assert hold.HELD in done.stderr, done.stderr[-400:]
            after = hold.started(server)
            assert after > before and after >= result["timestamp"], (
                before, after, result["timestamp"]
            )  # fmt: skip
            await hold.withdrawn(server)  # the stopping bot removed the request it held for
        except BaseException:
            withdraw_left(server)  # the block's, granted, if its restart failed (round 4)
            await settled(admins, t)  # its restart, if it came (N4)
            raise
    finally:
        if log:
            server.run(["rm", "-f", "--", log], check=False)
    await ready(admins)
    await listening(t)
    said = await t.silent(sent, 0)
    assert not [m for m in said if m["content"].startswith(f"⏹ {plan.id}")], "interrupted"
    applied = await taken_again(t, other, other_kept)
    await hold.unmarked(server)  # after its result and the backup after it (#1321)
    scenario.notes.append(
        f"§13.4's restart block while {plan.id} applied: `Approvals held; waiting for "
        f"{plan.id} …`, {other.id}'s approval answered `busy: the bot restarts shortly …`; "
        f"{plan.id} then ended ✅ before the restart, no ⏹, no request left; applied after it: "
        f"{applied}"
    )


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A10")
@requires("launched")
async def test_a10_a_granted_hold_refuses_a_second_restart(
    scenario, admin_rig, rigged, server, tester, tmp_path, nonce
):  # fmt: skip
    """Case 6. The hold is asked for with a wait of 900 s, not 60: it must outlast the next rc's
    build, which `deploy.sh` makes before its check (its `until` is the wait and 10 minutes)."""
    t = talk(tester, rigged, E2E.name, f"e2e-A10-hold6-{nonce}")
    admins = talk(tester, rigged, "global", f"e2e-A10-hold6-{nonce}")
    block = hold.remote(hold.in_band_restart(bootstrap(admin_rig, rigged, tmp_path)))
    rid = secrets.token_hex(8)  # its ID, by which the clean-up withdraws it (#1359's Codex)
    bounced = done_ = False  # the bots restarted by this part; its end reached
    try:
        first = server.as_admin(*hold.INFLIGHT, "--hold", "--id", rid, "--wait", "900",
                                timeout=1000)  # fmt: skip
        assert first.ok and hold.HELD in first.stderr, (first.returncode, first.stderr[-300:])
        granted = hold.state(server)
        assert granted.request and granted.request["id"] == rid, granted
        assert granted.answer == {"version": 1, "id": rid, "held": True}, granted
        before = hold.started(server)
        second = server.run(["bash", "-c", block], timeout=300, check=False)
        assert second.returncode == hold.REFUSED, (second.returncode, second.stderr[-300:])
        assert hold.OTHER.search(second.stderr), second.stderr[-300:]
        assert hold.started(server) == before, "the refused block restarted the bot"

        rel = Releases(admin_rig)
        running = server.running()
        kept_names = kept_releases(server)  # never built again: past every one (#1464)
        version = next_version(rel.base_version(rigged.commit), running, kept_names)
        private = rel.release(rigged.commit, version)
        script = rel.extract(rigged.commit, "workshop/adminserver/deploy.sh",
                             tmp_path / "deploy.sh")  # fmt: skip
        reviewed = upgrade.reviewed_sha256(script, admin_rig.repo, admin_rig.etc, private,
                                           running, tmp_path)  # fmt: skip
        log = Path(os.environ["ZAB_ADMIN_E2E_STATE"]).parent / "a10-hold-deploy.log"
        done = await asyncio.to_thread(
            rel.deploy, script, version, "--expect-diff-sha256", reviewed, out=tmp_path, log=log
        )
        assert not done.ok, f"{version} deployed under another check's hold"
        said = done.result.stderr
        assert hold.DEPLOY_OTHER.search(said) and hold.REFUSED_HOLD in said, said[-600:]
        assert "a plan is applying or approved" not in said, said[-600:]
        assert server.running() == running, "the server changed release"
        kept = hold.state(server)
        assert kept.request == granted.request, (kept.request, granted.request)
        # refused after its build: kept, finished and marked at its commit (#1464); `test`'s 0
        # alone, never an SSH failure's 255 (#1377's Codex)
        marked = server.run(["cat", "--", f"{BUILT}/{version}"], check=False)
        assert marked.ok and marked.stdout.split()[:1] == [private], (marked.stdout, private)
        kept_dir = server.run(["test", "-d", f"{RELEASES}/{version}"], check=False)
        assert kept_dir.returncode == 0, (kept_dir.returncode, f"{RELEASES}/{version}")

        # a plan asked for now, not before the build, which outlasts the rig's TTL (Codex)
        plan = await t.request(f"!protect on {A}")
        plan_kept = await kept_expiry(server, plan)  # before the kill's restart and the plain one
        await refused_busy(t, plan)

        # a kill keeps the hold: systemd starts the bot again, which holds on (#1356 item 9)
        before = hold.started(server)
        bounced = True
        killed = server.run(["sudo", "systemctl", "kill", hold.BOT], check=False)
        assert killed.ok, f"systemctl kill: {killed.stderr.strip()[-200:]}"
        await hold.restarted(server, before)
        await hold.granted(server, rid)  # the next start's answer, its own lock held
        await listening(t)
        await refused_busy(t, plan)

        again = server.bot("restart")
        assert again.ok, f"systemctl restart: {again.stderr.strip()[-200:]}"
        await hold.withdrawn(server)  # the stopping bot removed the request it held for
        done_ = True
    finally:
        withdraw(server, rid)  # never a hold left to the next scenarios; none there: nothing
        if bounced and not done_:
            await settled(admins, t)
    await ready(admins)
    await listening(t)
    applied = await taken_again(t, plan, plan_kept)
    scenario.notes.append(
        "a granted hold: §13.4's block refused, exit 3, the bot not restarted; "
        f"deploy.sh {version} refused with the hold's own line, `current` and the request "
        f"unchanged, its release kept and marked; {plan.id}'s approval answered busy; a "
        "`systemctl kill` kept the hold (the next start answered `held`, the approval busy); "
        f"a plain restart cleared it; applied after it: {applied}"
    )


#: As root: the decoy secret `$1` (`e2e-decoy-…` alone), from standard input, root:zab-admin
#: 0640 as a secret is; or, with `$2` = remove, removed, with a staged sibling (`$1.<T>`)
#: an install that failed before its rename left.
DECOY = r"""set -eu
case $1 in e2e-decoy-*) ;; *) echo "refused: $1" >&2; exit 2 ;; esac
if [ "${2:-}" = remove ]; then
  rm -f -- "/etc/zab-admin/secrets/$1" "/etc/zab-admin/secrets/$1".*
  exit 0
fi
install -m 0640 -o root -g zab-admin /dev/stdin "/etc/zab-admin/secrets/$1"
"""


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A10")
async def test_a10_section_16_installs_a_secret_under_its_hold(
    scenario, admin_rig, rigged, server, tester, tmp_path, nonce
):  # fmt: skip
    admins = talk(tester, rigged, "global", f"e2e-A10-hold16-{nonce}")
    name = f"e2e-decoy-{nonce}"
    path = f"/etc/zab-admin/secrets/{name}"
    new = secrets.token_hex(16)  # made up here, never a real secret
    staging = ""
    ran = done_ = False  # the block run; this part's end reached
    asked: dict | None = None
    mine = ""  # the block's own request's ID, withdrawn on a failure until its removal shows
    read = False  # the read after the block went, or the removal showed: else read again
    try:  # the decoy's first install under the clean-up too (the review's N5)
        server.script(DECOY, name, sudo=True, input=secrets.token_hex(16))
        staging = server.run(["mktemp", "-d"]).stdout.strip()
        spliced = r"/tmp/tmp\.[A-Za-z0-9]{10}"  # noqa: S108 - mktemp's own form, checked (N5)
        assert re.fullmatch(spliced, staging), staging
        server.run(["install", "-m", "0600", "/dev/stdin", f"{staging}/new"], input=new)
        typed = hold.secret_install(bootstrap(admin_rig, rigged, tmp_path))
        line = hold.remote(typed, T=staging, F=name)
        before = hold.started(server)
        asked = hold.state(server).request  # none: any there after a failure is the block's
        ran = True
        done = server.run(["bash", "-c", line], timeout=1200, check=False)
        left = hold.state(server).request
        read = True  # (#1399's Codex, round 4)
        if left and left != asked:  # its own, never another check's that comes later
            mine = str(left.get("id", ""))  # (#1356 item 19)
        assert done.ok, f"§16 step 2 failed, exit {done.returncode}: {done.stderr[-400:]}"
        assert hold.HELD in done.stderr, done.stderr[-400:]
        assert f"root:zab-admin 640 {path}" in done.stdout, done.stdout[-300:]
        # by digest: no assertion prints a file of secrets/ (the review's N5)
        sha = hashlib.sha256(new.encode()).hexdigest()
        assert server.secret_sha256(name) == sha, "another value installed"
        assert hold.started(server) > before, "the bot never restarted"
        await hold.withdrawn(server)
        mine, read = "", True  # its removal shown: nothing of this part's to withdraw (item 19)
        await ready(admins)
        await listening(talk(tester, rigged, E2E.name, f"e2e-A10-hold16-{nonce}"))  # N4
        done_ = True
    finally:
        if ran and not done_:  # whatever failed: the block's request, if left, by its ID
            with contextlib.suppress(Exception):  # (#1356 items 11 and 19)
                if not read and (left := hold.state(server).request) and left != asked:
                    mine = str(left.get("id", ""))  # that read failed: again (Codex, round 4)
                if mine:
                    withdraw(server, mine)
            await settled(admins, talk(tester, rigged, E2E.name, f"e2e-A10-hold16-{nonce}"))
        server.script(DECOY, name, "remove", sudo=True, check=False)
        if staging:
            server.run(["rm", "-rf", "--", staging], check=False)
    scenario.notes.append(
        "§16 step 2 with a decoy secret: held, installed root:zab-admin 640, the bot restarted, "
        "no request left"
    )
