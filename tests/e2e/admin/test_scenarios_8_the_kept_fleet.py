"""A18: a VM launched without the server's key joins a second workshop (docs/ADMIN.md §7;
#356, #358), the kept fleet's move onto the admin server (its runbook's O4 to O6 and C3, ADMIN
§8.4 at v0.2.15), rehearsed on `zab-admin-e2e2`.

the development machine plays Drew's laptop (`harness/kept.Laptop`). **Setup:** the bots as
they are after O6's move, the test provisioner's (`zab-tester`), by `zulip_provision.py --hold`
with zab-tester's key; `launch.py` with the rig's key pair `zab-test` (the development machine's
key, the break-glass key here) and the second workshop's scope; `scan_hosts.py`; and, a stand-in
until Q9, an empty git repository as the project checkout that `zab setup-repo` left on the kept
VMs (`kept.STANDIN`: the real one needs the MathAgents token, `provision_repos.py`). **Then:**
O4, the stage (on the development machine, then on the server; first a stage that also holds a
slug of `zab-admin-e2e`'s roster, refused); O5, `join_server.py` with `!status` before and
after; a rollout; O6, `move_bots.py`'s dry run (VERIFY V15) and the provisioner's dry run; C3,
`!waker on`, a wake and `!waker off`; the fallback's `join_server.py --remove`. At the end the
bots are deactivated. The run's teardown terminates the VM, as every test workshop's instance,
and checks it (`run.teardown`).

It runs after A9 and A17, or A7's stop, so that at most three instances run (§7): with more of the
rig's VMs running, the first part skips, naming them, and the others with it. A previous run's
bots, deactivated at its end, are first reactivated by their owner, zab-tester
(`kept.restore_bots`), and a sandbox zab-tester can't see is renamed out of its way
(`kept.restore_sandbox`).

**Needs an organization administrator's key (#758), and is not run:** `move_bots.py --apply`,
O6's move. Since Nov 2, Zulip Cloud lets only an organization administrator change a bot's owner,
the bot's owner included, and the rig's test users are a Moderator and a Member, by Drew's
decision. So A18 starts from the bots the move would leave, runs the move's dry run with
zab-tester2's key, which must say that the key isn't an administrator's, and names the step in
its notes. The fallback's `move_bots.py --to me` needs one too. `tests/workshop/test_kept_fleet.py`
covers both offline, against a fake realm that refuses as Zulip Cloud does.

**While Q9 is open,** every part runs but the move's dry run and the provisioner's: they need the
test provisioner's zuliprc, `zab-tester`'s, placed only after Drew's yes.

**A37, the every-workshop form** (#1031 item 7; ADMIN §2.2), runs in this module, between the
move and the wake: only from A18's rollout to its key's removal does `zab-admin-e2e2` have a VM
the server reaches, `zab-test-c`. Its parts are below, after A18's own.

**A36, a kept VM named by its instance** (#917; `harness/rekey.py`), runs here too, after A37
and before the wake, on zab-test-c, for the same reason: `launch.py` of the last release before
#917 gives it an Elastic IP, and the server's row is named by that address, as the kept fleets'
are; then `scan_hosts.py --rekey`, `!status` and a rollout by its instance alone, a stop and a
start that keep the Elastic IP, its release while the VM is stopped, a start at an address AWS
assigns, and `launch.py` of the release under test on the row rekeyed, and on one left named by
the address released.
"""

from __future__ import annotations

import csv
import io
import re
import shutil
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

from e2e.admin import test_scenarios_4_trust_fix as trust
from e2e.admin.conftest import DONE, masked, note_ssh, requires
from e2e.admin.harness import every_workshop as every
from e2e.admin.harness import kept, rekey
from e2e.admin.harness.chat import (
    ANSWER,
    NOT_PASSED_ON,
    PLAN_S,
    SETTINGS,
    STATUS_ANSWER,
    Plan,
    Refused,
    Talk,
    parse_plan,
    status_of,
    status_rows,
    whole,
)
from e2e.admin.harness.chat import table as plan_table
from e2e.admin.harness.gate import tags_of
from e2e.admin.harness.kept import KINDS, SLUG, TRANSITION_S, Laptop, row_of, table
from e2e.admin.harness.rig import E2E, E2E2
from e2e.admin.harness.settle import until
from e2e.admin.test_scenarios_2_bot import (
    PROVISIONER_Q9,
    A,
    B,
    email_of,
    ip_of,
    last_seq,
    on_vm,
    records,
    talk,
    vm_state,
    vm_states,
    wait_state,
    wake_check,
    waker_on,
)
from e2e.admin.test_scenarios_3_late_joiner import room_for, values
from e2e.admin.test_scenarios_4_waking_rollout import AT_ONCE
from e2e.admin.test_scenarios_4_without_interrupting import (
    IF_IDLE,
    after_run,
    interrupted,
    job_gone,
    job_unit,
    pid_of,
    read,
    skipped_busy,
)
from e2e.admin.test_scenarios_8_the_end import admin_json, statuses
from e2e.harness.cleanup import failed_with, left
from e2e.harness.flows import DM_STATUS_RE
from e2e.harness.rig_failure import RigTimeout
from e2e.harness.zulip_user import dm_narrow
from zab.admin.fleet import Ledger
from zab.admin.fleetwide import HALTS, LOCKS

WS = "/var/lib/zab-admin/ws"
WAKER = "/var/lib/zab-admin/waker/config.toml"  # push_waker.py --config-dir's


@pytest.fixture(scope="module")
def laptop(admin_rig):
    """§8.4's laptop on the development machine: a private directory in the rig's, with the roster
    and the bots' keys (`kept.laptop_dir`), removed after the module, whatever ended it."""
    with kept.laptop_dir(admin_rig) as path:
        yield Laptop(path, admin_rig)


def vm_of(aws) -> dict[str, Any] | None:
    mine = (E2E2.name, SLUG)
    found = [i for i in aws.participants()
             if (tags_of(i).get("workshop"), tags_of(i).get("participant")) == mine]  # fmt: skip
    assert len(found) <= 1, f"two instances of {SLUG}: {[i['InstanceId'] for i in found]}"
    return found[0] if found else None


def state(aws) -> str:
    vm = vm_of(aws)
    return vm["State"]["Name"] if vm else "absent"


async def in_state(aws, wanted: str) -> None:
    """Until EC2 shows zab-test-c `wanted`, after a stop, a start or a wake (`settle`)."""
    await until(lambda: state(aws), lambda s: s == wanted, what=f"{SLUG} {wanted}",
                within=TRANSITION_S, every=10)  # fmt: skip


async def status(t: Talk) -> dict[str, Any]:
    """`!status zab-test-c` through the second workshop's bot: its cells in the answer's table,
    and its last error (`state`, …, `last error`; #439)."""
    answer = await t.ask(f"!status {SLUG}", STATUS_ANSWER, within=PLAN_S)
    assert not answer["content"].startswith("❌"), answer["content"][:300]
    return status_of(await whole(t.user, answer))[SLUG]


def joined(laptop: Laptop, **flags: bool) -> str:
    """join_server.py's result for the kept row (`ok: added`, `would remove 1`, `FAILED: …`),
    the only row it may touch: the torn-down one isn't in keep.txt."""
    done = laptop.join(**flags)
    touched = [r["slug"] for r in table(done.stdout, "slug")]
    assert touched == [SLUG], f"join_server.py --keep reached {touched}: {kept.tail(done)}"
    return row_of(done, "slug")["result"]


async def bots_now(user, emails: dict[str, str]) -> dict[str, dict[str, Any]]:
    """The row's bots as Zulip has them now, by kind (`GET /users/{email}`): no key."""
    found = {}
    for kind, email in emails.items():
        found[kind] = (await user.client.request("GET", f"users/{quote(email, safe='@')}"))["user"]
    return found


def slugs_on(server, workshop: str) -> list[str]:
    """The slugs of a workshop's roster on the server."""
    text = server.read(f"{WS}/{workshop}/roster.csv")
    return [r["slug"] for r in csv.DictReader(io.StringIO(text)) if r.get("slug")]


def bound(server) -> bool:
    """Whether the server's row of zab-test-c has a `zulip_user_id`, which the monitor needs."""
    text = server.read(f"{WS}/{E2E2.name}/roster.csv")
    rows = [r for r in csv.DictReader(io.StringIO(text)) if r.get("slug") == SLUG]
    return bool(rows and (rows[0].get("zulip_user_id") or "").strip())


def opted_in(server) -> bool:
    """Whether the waker's config names zab-test-c (exit 1 of grep: it doesn't)."""
    found = server.run(["sudo", "grep", "-qF", "-e", SLUG, "--", WAKER], check=False)
    assert found.returncode in (0, 1), f"grep {WAKER}: exit {found.returncode}"
    return found.returncode == 0


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A18")
async def test_a18_a_vm_launched_without_the_servers_key(
    scenario, admin_rig, rigged, aws, tester, tester2, laptop
):
    if others := aws.crowd(launching=1):
        pytest.skip(f"A18 runs after A9 or A7's stop: at most three instances (§7); {others} up")
    ids = rigged.ids()
    emails = kept.bot_emails(ids.bots[E2E2.bot][1].rpartition("@")[2])
    scenario.notes.extend(await kept.restore_bots(tester.client, ids, emails))
    scenario.notes.append(await kept.restore_sandbox(tester.client, tester2.client))
    laptop.write_roster(await email_of(tester2), admin_rig.region)
    # the test provisioner's key: no test user may give it the bots (#758)
    done = laptop.provision(admin_rig.tester_zuliprc, "--hold")
    bots = row_of(done, "participant")["bots"]
    held = re.fullmatch(r"codex: (created|reused), claude: (created|reused)", bots)
    assert done.ok and held, kept.tail(done)
    made = {kind: laptop.bot_email(kind) for kind in KINDS}
    DONE["kept_bots"] = made
    assert made == emails, f"the next run's restore_bots looks for {emails}, not {made}"
    owners = {k: u.get("bot_owner_id") for k, u in (await bots_now(tester2, made)).items()}
    assert owners == dict.fromkeys(KINDS, ids.tester), f"the bots' owners: {owners}"
    scenario.notes.append(f"held with zab-tester's key, who owns the bots, as after O6: {bots}")
    # the server's address, and the development machine's
    sources = [f"{rigged.ip}/32", *aws.ssh_sources(aws.vpc())]
    started = time.monotonic()
    done = laptop.launch(ami=rigged.ami, group=rigged.groups[E2E2.name], ssh_from=sources)
    scenario.timing("launch.py from the development machine", time.monotonic() - started)
    assert done.ok, kept.tail(done)
    vm = await until(lambda: vm_of(aws), lambda v: v is not None, what=f"{SLUG}'s instance")
    tags = tags_of(vm)
    assert {k: tags.get(k) for k in E2E2.tags} == E2E2.tags and "zab-admin" not in tags, tags
    assert vm.get("KeyName") == admin_rig.key_pair, f"its key pair: {vm.get('KeyName')}"
    scan = row_of(laptop.scan(), "participant")
    assert (scan["key"], scan["console"]) == ("added", "verified"), scan
    # a kept VM has its project checkout (Oct 9's `zab setup-repo`), which the rollout's doctor
    # checks; the real one needs the MathAgents token (Q9), so an empty repository stands in
    done = laptop.stand_in_checkout(log=note_ssh)  # its connect failures: A18's notes
    checkout = done.stdout.strip()
    assert done.ok and checkout in ("initialized", "exists"), kept.tail(done)
    scenario.notes.append(
        f"STAND-IN until Q9: ~agent/work/{SLUG} is an empty git repository ({checkout}), not the "
        "checkout of MathAgents/zab-test-c that provision_repos.py makes once the token is placed"
    )
    DONE["kept_launched"] = vm["InstanceId"]


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A18")
@requires("roster", "kept_launched")
def test_a18_a_slug_of_another_workshop_is_refused(scenario, server, laptop):
    """§2.1, O4 step 3: nothing lands in ws/ when a staged slug is another workshop's."""
    theirs = slugs_on(server, E2E.name)
    assert theirs, f"{E2E.name}'s roster on the server has no row"
    server.script(kept.FRESH, E2E2.name, sudo=True)
    before = server.run(["sudo", "ls", "-1A", "--", WS]).stdout.split()
    stage, refused = laptop.dir / "stage", laptop.dir / "stage-refused"
    try:
        assert (done := laptop.stage(stage)).ok, kept.tail(done)
        kept.refused_stage(stage, refused, theirs[0])
        done = server.script(kept.STAGE, E2E2.name, sudo=True, input=kept.stage_tar(refused),
                             check=False)  # fmt: skip
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(refused, ignore_errors=True)
    assert done.returncode == 2 and f"{theirs[0]} is in {E2E.name}" in done.stderr, kept.tail(done)
    after = server.run(["sudo", "ls", "-1A", "--", WS]).stdout.split()
    assert after == before and E2E2.name not in after, f"ws/ was {before}, is {after}"
    scenario.notes.append(f"a stage with {theirs[0]}: refused, nothing in ws/")


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A18")
@requires("kept_launched")
def test_a18_the_stage_lands_on_the_server(scenario, server, laptop):
    """O4: the row, its bots' keys and known_hosts staged on the development machine, then on the
    server."""
    server.script(kept.FRESH, E2E2.name, sudo=True)
    stage = laptop.dir / "stage"
    try:
        done = laptop.stage(stage)  # the kept row alone: the torn-down one isn't in keep.txt
        assert done.ok and "staged 1 rows, 2 bot keys" in done.stdout, kept.tail(done)
        done = server.script(kept.STAGE, E2E2.name, sudo=True, input=kept.stage_tar(stage),
                             check=False)  # fmt: skip
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    assert done.ok and "staged 1 rows, 2 bot keys and known_hosts" in done.stdout, kept.tail(done)
    assert slugs_on(server, E2E2.name) == [SLUG], "the server's roster"
    for kind in KINDS:
        path = f"{WS}/{E2E2.name}/out/{SLUG}/{kind}.zuliprc"
        assert server.run(["sudo", "test", "-f", path], check=False).ok, f"no {path}"
    key = server.read("/var/lib/zab-admin/.ssh/id_ed25519.pub").strip()
    assert key.startswith("ssh-ed25519 "), "the server's public key"
    laptop.server_key.write_text(key + "\n", encoding="utf-8")
    DONE["kept_staged"] = True


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A18")
@requires("kept_staged")
async def test_a18_the_vm_joins_over_the_break_glass_key(scenario, tester2, rigged, laptop, nonce):
    t2 = talk(tester2, rigged, E2E2.name, f"e2e-A18-{nonce}")
    before = await status(t2)
    assert before.get("state") == "unreachable", f"before the join: {before}"
    scenario.notes.append(f"before the join: unreachable ({before.get('last error')})")
    results = [joined(laptop, dry_run=True), joined(laptop), joined(laptop)]
    assert results == ["would add", "ok: added", "ok: already there"], results
    after = await status(t2)
    assert after.get("state") not in (None, "?", "unreachable"), f"after the join: {after}"
    scenario.notes.append(f"after the join: {after.get('state')}")
    DONE["kept_joined"] = True


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A18")
@requires("kept_joined")
async def test_a18_a_rollout_through_the_bot(scenario, tester2, rigged, nonce):
    t2 = talk(tester2, rigged, E2E2.name, f"e2e-A18-{nonce}")
    started = time.monotonic()
    _, text = await t2.run(f"!rollout {rigged.release} {SLUG}")
    scenario.timing("rollout of 1 VM", time.monotonic() - started)
    assert re.search(rf"{SLUG}\b[^\n]*ok \(sign-in pending\)", text), text[-500:]
    DONE["kept_rolled_out"] = True


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A18")
@requires("kept_bots")
async def test_a18_the_bots_move_to_the_provisioner(
    scenario, admin_rig, rigged, tester, tester2, laptop
):
    """O6, as far as the rig's keys go: the move's dry run with zab-tester2's key, a Member's,
    as the runbook's "How to tell it worked" expected it after the move (`ok: owned already`),
    the kept row's bots only (`--keep`), and saying that the key isn't an administrator's. The
    move itself, `--apply`, **needs an organization administrator's key** (#758), and the rig
    has none: it is named in the notes, and covered offline (`tests/workshop/test_kept_fleet.py`).
    Then the provisioner's dry run reuses the bots."""
    if not rigged.provisioner:
        pytest.skip(PROVISIONER_Q9)
    ids, emails = rigged.ids(), DONE["kept_bots"]
    name = str((await tester.me())["full_name"])
    rc, provisioner = admin_rig.tester2_zuliprc, admin_rig.provisioner_zuliprc
    done = laptop.move(rc, provisioner, name, ids.tester, apply=False)
    head = done.stdout.split("\n", 1)[0]
    assert done.ok and f"to {name} <" in head and f"({ids.tester}, " in head, kept.tail(done)
    assert head.startswith("DRY RUN: "), head
    who = (await tester2.me())["full_name"]
    said = f"NOT AN ADMINISTRATOR'S KEY: {who} ({ids.tester2}) is a "
    lines = [line for line in done.stdout.splitlines() if line.startswith(said)]
    assert len(lines) == 1 and "only an organization administrator" in lines[0], kept.tail(done)
    rows = table(done.stdout, "slug")
    assert {r["slug"] for r in rows} == {SLUG}, f"move_bots.py --keep reached {rows}"
    moved = {r["bot"]: r["result"] for r in rows}
    assert moved == dict.fromkeys(KINDS, "ok: owned already"), moved
    owners = {k: u.get("bot_owner_id") for k, u in (await bots_now(tester2, emails)).items()}
    assert owners == dict.fromkeys(KINDS, ids.tester), f"after the dry run: {owners}"
    scenario.notes.append(
        f"the move's dry run with zab-tester2's key: ok: owned already, by {name} "
        f"({ids.tester}); the key is said not to be an administrator's"
    )
    scenario.notes.append(
        "NEEDS AN ORGANIZATION ADMINISTRATOR'S KEY, not run: move_bots.py --apply (O6). Zulip "
        "Cloud refuses a bot's owner change to anyone else since Nov 2 (#758), and no test user "
        "is one; covered offline (tests/workshop/test_kept_fleet.py)"
    )
    dry = row_of(laptop.provision(provisioner, "--dry-run"), "participant")
    assert dry["bots"] == "codex: reused, claude: reused", dry
    scenario.notes.append(f"the provisioner's dry run: {dry['bots']}; channel {dry['channel']}")


# --------------------------------------------------------------------------------------- A37
#
# A37, a plan of every workshop (#995; #1031 item 7; ADMIN §2.2, §2.4, `zab.admin.fleetwide`):
# the release path of the kept fleets, `!rollout <rc> every-workshop`,
# with `if-idle` too, and `!trust-fix every-workshop`, from `Workshop admin · test` in
# `#zab-dev-admins`, approved once by `zab-tester`, a global admin. Each has a part per workshop,
# in admin.toml's order: zab-admin-e2e's `all`, zab-test-a, then zab-admin-e2e2's, zab-test-c
# (A18's). Their VMs:
#
# - **At most three instances run** (§7), the server's included, even when the product's use
#   check fails: a VM that it leaves running ("left running": a use read, or none) stays up
#   into the next part, and its breaker trips only at the third. So each workshop's part has
#   one row: zab-test-b is stopped and marked excluded in the roster first (`EXCLUDE`;
#   Codex rounds 1 and 2), and zab-test-c is stopped. The rollout and the fix then start
#   zab-test-a, then zab-test-c; `if-idle` runs zab-test-a, held busy, and starts zab-test-c.
#   One stopped again may still be `stopping` for a minute as the next part starts its own.
# - **Left stopped,** each, whatever happened (`every_stopped`), zab-test-b's mark cleared
#   first, as A18's wake wants zab-test-c (it stops a running one first) and as A7 left the
#   others; zab-test-a is started for the `if-idle` part alone.
# - **Not in a full run:** A9 terminates zab-admin-e2e's VMs, and runs before A18 by file name,
#   so A37 skips there, naming why. Its own run: `--scenarios A2,A4-A7,A18,A37` (`RUN`).
# - **Its notes** (#1342): each plan's id, and how long its apply took against its bound
#   (`every.within`); EC2's states of the test workshops' VMs at each part's start; each trust
#   fix part's outcome, `✅`, or `❌` on apt's lock, and when no part was `✅`, that no fix was
#   shown in this form; and zab-test-b's `excluded` cell read back after each part.

#: A37's workshops and their rows, in admin.toml's order, which the plan's parts take, with
#: zab-test-b excluded (above).
EVERY = {E2E.name: (A,), E2E2.name: (SLUG,)}
#: A selection that runs A37: A9 left out, which ends zab-admin-e2e's VMs before A18.
RUN = "A2,A4-A7,A18,A37"
PUSH = "admin/push_config.py"
#: trust_fix.py's `--start-stopped` (`actions.TRUST_FIX_AT_ONCE`)
TRUST_AT_ONCE = "6"
#: A part's line under its table once each of its `n` stopped VMs was started and stopped again
AGAIN = "\nstopped VMs: {n} started, {n} stopped again"
#: A37's background job on zab-test-a, the busy VM of the `if-idle` part, as A30's: outside any
#: session it runs unattached, with no report turn (SPEC §7.14). It lasts past the plan's
#: longest wait and both parts' deadlines (Codex round 1); it is stopped in a `finally`.
JOB = "e2e-a37-hold"
JOB_S = round(PLAN_S + every.within("rollout", [len(slugs) for slugs in EVERY.values()]) + 600)
_ZAB_JOB = "cd / && sudo -u agent -H /home/agent/.local/bin/zab job"
JOB_START = ["sh", "-c", f"{_ZAB_JOB} start --no-report --name {JOB} -- sleep {JOB_S}"]
JOB_STOP = ["sh", "-c", f"{_ZAB_JOB} stop {JOB}"]
#: As zab-admin: zab-test-b's `excluded` cell in zab-admin-e2e's roster set to `yes` (`!roster
#: remove`'s mark, which `all` leaves out: `Fleet.in_all`) or cleared, the file replaced whole,
#: its mode kept, as A17's `EDIT` does. By hand: `!roster remove` refuses a row that has a VM or
#: bots (§3.1a). zab-test-b alone, in zab-admin-e2e alone; it prints the row's mark as it is now,
#: read back from the file once replaced (#1342), or `{}` when the row isn't there once.
EXCLUDE = r"""
import contextlib, csv, json, os, sys, tempfile
slug, mark = sys.argv[1:]
if slug != "zab-test-b" or mark not in ("yes", ""):
    sys.exit(2)
path = "/var/lib/zab-admin/ws/zab-admin-e2e/roster.csv"
with open(path, newline="", encoding="utf-8-sig") as f:
    reader = csv.DictReader(f)
    fields, rows = list(reader.fieldnames), list(reader)
hits = [r for r in rows if (r.get("slug") or "").strip() == slug]
if len(hits) != 1:
    sys.exit(f"{slug}: {len(hits)} rows")
fields += ["excluded"] * ("excluded" not in fields)
hits[0]["excluded"] = mark
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix="roster.csv.", suffix=".tmp")
try:
    with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, restval="")
        writer.writeheader()
        writer.writerows(rows)
    os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)
except BaseException:  # no temporary file left, as `write_roster` (#1433)
    with contextlib.suppress(FileNotFoundError):
        os.remove(tmp)
    raise
with open(path, newline="", encoding="utf-8-sig") as f:
    back = [r for r in csv.DictReader(f) if (r.get("slug") or "").strip() == slug]
print(json.dumps({slug: back[0].get("excluded") or ""} if len(back) == 1 else {}))
"""
#: What a clean-up that failed left (`cleanup.left`).
EVERY_LEFT = "a VM of A37's still running, its job, or zab-test-b still excluded"


def phrase_of(rows: dict[str, tuple[str, ...]]) -> str:
    """A rollout's phrase: every part's rows (`approvals.requirement`)."""
    return f"rollout {sum(map(len, rows.values()))}"


def counts(rows: dict[str, tuple[str, ...]]) -> list[int]:
    """Each part's rows, for its deadline (`every_workshop.within`)."""
    return [len(slugs) for slugs in rows.values()]


def talks(tester: Any, tester2: Any, rigged: Any, topic: str) -> tuple[Talk, Talk, Talk]:
    """zab-admin-e2e's bot as zab-tester, zab-admin-e2e2's as zab-tester2 (its organizer, as in
    A18), and the server's bot as zab-tester, a global admin, each in A37's topic."""
    return (talk(tester, rigged, E2E.name, topic), talk(tester2, rigged, E2E2.name, topic),
            talk(tester, rigged, "global", topic))  # fmt: skip


def first_workshop_gone(aws: Any) -> str:
    """Why A37 can't run, or "": zab-admin-e2e's VMs gone, which A9 terminates before A18 (its
    `torn_down`). Gone without A9 is a failure (Codex round 4): A4 launched them."""
    missing = [slug for slug in (A, B) if slug not in vm_states(aws)]
    if not missing:
        return ""
    if "torn_down" not in DONE:
        pytest.fail(f"{', '.join(missing)} gone from EC2, and no A9 tore them down this run")
    return (f"A37 needs {E2E.name}'s VMs beside {SLUG}, and {', '.join(missing)} are gone (A9 "
            f"ends them before A18): run it without A9, `--scenarios {RUN}`")  # fmt: skip


def state_of(aws: Any, slug: str) -> str | None:
    """A VM's state in EC2 now: one of zab-admin-e2e's, or zab-test-c (`state`)."""
    return state(aws) if slug == SLUG else vm_state(aws, slug)


async def until_state(aws: Any, slug: str, wanted: str) -> None:
    await (in_state(aws, wanted) if slug == SLUG else wait_state(aws, slug, wanted))


async def every_room(
    t: Talk, t2: Talk, aws: Any, server: Any, *, running: tuple[str, ...] = ()
) -> None:
    """A part's start (§7): zab-test-c stopped, then zab-admin-e2e's VMs stopped but `running`,
    which is started (`room_for`, which skips naming any other VM of the rig that runs); then
    zab-test-b marked excluded, once stopped (a change verb naming it is refused after)."""
    if state(aws) in ("pending", "running"):
        await in_state(aws, "running")  # a start ends first
        await t2.run(f"!stop {SLUG}")
    await in_state(aws, "stopped")
    rest = tuple(slug for slug in (A, B) if slug not in running)
    await room_for(t, aws, running=running, stopped=rest)
    marked = admin_json(server, EXCLUDE, B, "yes")
    assert marked == {B: "yes"}, f"{B}'s mark: {marked}"


async def every_stopped(
    t: Talk, t2: Talk, aws: Any, server: Any, notes: list[str], problems: list[str] | None = None
) -> None:
    """A part's clean-up, whatever happened: zab-test-b's mark cleared (once more, if it was
    never set), and read back empty, in `notes` (#1342); then each of the three VMs stopped,
    through its own workshop's bot, each tried whatever the others did, also when an interrupt
    cancels one's wait (#1430); what is left, with the `problems` of the part's earlier clean-up
    steps (its job's), is a `Leftover`, and the part's own failure stays its row's
    (`cleanup.left`, #1171; Codex round 6 on #1316). A plan still applying holds every workshop's
    lock, and its stops are answered `busy:`: the run's teardown ends them then, and the next
    run's setup empties the roster."""
    problems = list(problems or ())
    try:
        back = admin_json(server, EXCLUDE, B, "")
        cell = back.get(B) if isinstance(back, dict) else None
        notes.append(f"{B}'s `excluded` cell, read back: {'empty' if cell == '' else repr(cell)}")
        if cell != "":
            problems.append(f"{B}'s mark read back: {back!r}")
    except (Exception, pytest.fail.Exception) as exc:
        problems.append(f"{B}'s mark: {failed_with(exc)}")

    async def stopped(vms: list[tuple[str, Talk]]) -> None:
        if not vms:
            left(EVERY_LEFT, problems, stops=interrupted())
            return
        slug, mine = vms[0]
        try:
            if state_of(aws, slug) in ("pending", "running"):
                await until_state(aws, slug, "running")  # a start ends first
                await mine.run(f"!stop {slug}")
                await until_state(aws, slug, "stopped")
        except (Exception, pytest.fail.Exception) as exc:
            problems.append(f"{slug}: {failed_with(exc)}")
        finally:
            await stopped(vms[1:])

    await stopped([(A, t), (B, t), (SLUG, t2)])


def regions_of(admin_rig: Any) -> dict[str, str]:
    """Each workshop's region: the rig's, both (`harness/admin_toml.py`)."""
    return dict.fromkeys(EVERY, admin_rig.region)


def wheel_of(release: str) -> str:
    """The wheel of `release` (`v0.2.27rc46`), by name, as A20 checks a rollout's step's."""
    return f"zulip_agent_bridge-{release[1:]}-py3-none-any.whl"


def ec2_now(aws: Any) -> str:
    """The test workshops' VMs as EC2 shows them now, each `<participant> <state>`, and how many
    of them run or start beside the server (§7: three instances at most, the server's
    included): a note of a part's start (#1342)."""
    fleet = aws.fleet()
    shown = sorted(f"{tags_of(i).get('participant') or i['InstanceId']} {i['State']['Name']}"
                   for i in fleet)  # fmt: skip
    up = sum(i["State"]["Name"] in ("pending", "running") for i in fleet)
    return f"{', '.join(shown) or 'none'}; {up} running or pending beside the server"


async def applied_in(
    scenario: Any, admins: Talk, plan: Plan, what: str, *, verb: str, timing: str,
    rows: dict[str, tuple[str, ...]] | None = None,
) -> every.Applied:  # fmt: skip
    """`plan` approved and applied (`every.approve`), its last line posted within its bound
    (`every.within`, by `rows`, `EVERY` by default): `timing`'s time, which must be within
    that bound too (Codex round 4: the rig may read the approval's answer late, and its wait
    start late with it), and a note, whatever happened, of the plan's id and how long its
    apply took against that bound (#1342) (`apply_note`)."""
    bound = every.within(verb, counts(EVERY if rows is None else rows))
    marks: list[float] = []
    try:
        done = await every.approve(admins, plan, within=bound, marks=marks)
    except BaseException as exc:
        scenario.notes.append(apply_note(what, plan.id, marks, bound, exc))
        raise
    scenario.notes.append(apply_note(what, plan.id, marks, bound))
    scenario.timing(timing, marks[1] - marks[0], high=bound)
    return done


def apply_note(
    what: str, plan_id: str, marks: list[float], bound: float, exc: BaseException | None = None
) -> str:
    """How long an apply took against its bound: from the approval's answer, where the bound
    starts, to the post of its end, by Zulip's own times (`every.approve`'s `marks`), before the
    results are read, whenever the rig saw them (Codex rounds 1 to 3); or what kept it from
    being told: an approval refused, one whose answer the rig never read (its outcome unknown:
    the plan may be applying; Codex round 4), no end within the bound, an end the rig couldn't
    look for (`RigTimeout`), or another failure, by its first line."""
    if len(marks) > 1:
        said = f"its end posted {marks[1] - marks[0]:.0f} s after the approval's answer"
    elif isinstance(exc, Refused) and not marks:
        said = f"its approval refused ({failed_with(exc)})"
    elif not marks:
        said = f"its approval's outcome unknown, its answer unread ({failed_with(exc)})"
    elif isinstance(exc, RigTimeout):
        said = f"its end unseen, the rig couldn't look ({failed_with(exc)})"
    elif isinstance(exc, TimeoutError):
        said = "no end posted within its bound of the approval's answer"
    else:
        said = f"its end unread ({failed_with(exc)})"
    return masked(f"{what}: {plan_id}, {said}, its bound {bound:.0f} s")


def planned(
    plan: Plan, script: str, *, at_once: str, regions: dict[str, str],
    rows: dict[str, tuple[str, ...]] | None = None, wheel: str = "",
) -> dict[str, list[str]]:  # fmt: skip
    """A plan of every workshop as the server's bot posts it (`fleetwide.build_fleetwide`): the
    server's, its targets the workshops of `rows` (`EVERY` by default), in admin.toml's order,
    none left out; a `script` step for each workshop's own rows (`--only`), which starts its
    stopped VMs (`--start-stopped`, its region, its own scope tag), and, given a `wheel`,
    installs that one (#1316's review, N1: the release's, not another's); the notes on every
    workshop's lock and on the breaker across them (#1031); a dry run that passed; a status
    table a workshop, under its name. Each workshop's step, by name."""
    rows = EVERY if rows is None else rows
    assert plan.workshop == "server", f"{plan.id} is {plan.workshop}'s"
    assert plan.targets == list(rows), f"{plan.id}'s targets: {plan.targets}"
    steps = every.by_workshop(plan.commands, script)
    assert list(steps) == list(rows), f"{plan.id}'s {script} steps: {plan.commands}"
    for ws, argv in steps.items():
        assert values(argv, "--only") == list(rows[ws]), argv
        assert values(argv, "--start-stopped") == [at_once], argv
        assert values(argv, "--region") == [regions[ws]], argv
        if wheel:
            named = [path.rpartition("/")[2] for path in values(argv, "--wheel")]
            assert named == [wheel], f"{ws}'s step installs {values(argv, '--wheel')}, not {wheel}"
    assert LOCKS in plan.text and HALTS in plan.text, "the notes of a plan of every workshop"
    assert "Left out, with no row" not in plan.text, plan.text[-1500:]
    assert f"\n── {script} exited 0" in plan.text, plan.text[-1500:]
    for ws in rows:  # `planning.status_view`: each workshop's name, then its table
        assert re.search(rf"^{re.escape(ws)}:\nVM ", plan.text, re.M), f"{ws}'s status table"
    return steps


def stopped_vms(plan: Plan, slugs: tuple[str, ...]) -> None:
    """The plan's status tables read `slugs` stopped, each to be started and stopped again."""
    shown = status_rows(plan.text)
    for slug in slugs:
        cells = shown.get(slug, {})
        assert (cells.get("state"), cells.get("power")) == ("stopped", "start, then stop"), cells


def results(text: str) -> dict[str, dict[str, str]]:
    """push_config.py's table in a part's result, by participant."""
    return {r["participant"]: r for r in plan_table(text, "participant")}


def reached_only(rows: dict[str, dict[str, str]], ws: str, slugs: tuple[str, ...]) -> None:
    """A part's table has its workshop's rows, as the plan named them, and no other (Codex
    round 5): an apply that reached the excluded zab-test-b, or missed a row, fails."""
    assert set(rows) == set(slugs), f"{ws}'s part reached {sorted(rows)}, not {sorted(slugs)}"


def ran_as(part: every.Part, ws: str, command: str) -> None:
    """A part's result as ADMIN §7's A37 row has it, in every plan (#1316's review, N3): named
    by its workshop's own `command`, and saying that a command its output names goes to that
    workshop's own bot (`runner._result`, #1030's review, N4)."""
    assert part.command == command, f"{ws}'s part ran `{part.command}`, not `{command}`"
    assert f"goes to {ws}'s own bot" in part.text, f"{ws}'s part: no line on where commands go"


def none_gained(ledger: Any, records: list[dict[str, Any]], plan_id: str, ws: str,
                left: str) -> str:  # fmt: skip
    """A bare rollout of `all` that left `left` out gives its workshop no value of its rows'
    own (#1559): its records name `left`, a row still in the workshop, as left out, and
    `ledger`, of the plan's records alone (`every.applied`), in which no rollout asked for a
    value, has none for the workshop. Returns a note of the values its rows were given by name:
    with none, nothing was tried."""
    mine = [r for r in records if r.get("plan") == plan_id and r.get("workshop") == ws
            and r.get("event") in every.EVENTS]  # fmt: skip
    assert mine and all(left in (r.get("left_out") or ()) for r in mine), (
        f"{ws}'s records leave out {[r.get('left_out') for r in mine]}, not {left}")  # fmt: skip
    state = ledger.workshop(ws)
    assert state is not None and state.rollout == (), (
        f"{ws}'s settings gained {state and state.rollout}, which no `all` named")  # fmt: skip
    own = [f"{row} {key}={value}" for row, named in mine[-1]["settings"]["rows"].items()
           for key, value in named.items()]  # fmt: skip
    return (f"{ws}'s own settings gained none of its rows' (#1559): "
            f"{', '.join(own) or 'no row had one named, so nothing was tried'}")  # fmt: skip


def said_so(text: str, before: list[dict[str, Any]], ws: str, left: str, named: dict[str, str],
            command: str) -> str:  # fmt: skip
    """The plan `text` of every workshop says it before the approval (#1559,
    `kept.not_passed_on`): under `ws`'s name, one line that `all` leaves out `left`, and each of
    its one row's `named` values that the workshop's record hasn't and no `all` asked for last,
    by the log until the plan, `before`, with the `command` that would pass it on. Returns a note
    of those values: with none, nothing was tried."""
    ledger = Ledger()
    for record in before:
        ledger.observe(record)
    state = ledger.workshop(ws)
    has = {*(state.rollout or ()), *(f"{k}={v}" for k, v in state.asked.items())} if state else ()
    want = [word for word in (f"{k}={v}" for k, v in named.items()) if word not in has]
    if not want:
        return f"{ws}'s row had no value named that isn't the workshop's: its plan's line not tried"
    head = f"**{ws}:** {NOT_PASSED_ON}`all` leaves out "
    # the last: the attachment's, whole, where the message is cut to fit
    line = next((x for x in reversed(text.splitlines()) if x.startswith(head)), "")
    assert line, f"{ws}'s plan has no line on {want}, which it doesn't pass on"
    assert left in line.removeprefix(head).partition(", so ")[0].split(", "), line
    for word in want:
        assert f"`{word}` (such a VM gets " in line and f"`{command} {word}`" in line, line
    return f"{ws}'s plan says that it doesn't pass on {', '.join(want)} (#1559)"


def trust_head(ok: bool) -> str:
    """How a trust fix part's result begins after its workshop (`runner._result`): `done in …`,
    or its one step's `exited 1.`, as the runner goes on `. Nothing after it ran`; without the
    `.`, `exited 137` would begin so too (Codex round 6 on #1316)."""
    return "done in " if ok else f"failed at step 1 of 1: {trust.SCRIPT} exited 1."


def apt_source(text: str, slug: str) -> str:
    """The `apt source` step's line that trust_fix.py prints under its table for `slug`, the
    expired source's repair before step 1 (`trust_fix.details`, #947), or "" without one."""
    head = re.escape(f"{slug}: the apt source, before ca-certificates' apt-get update:")
    found = re.search(rf"^{head}\n {{2}}(.*)$", text, re.M)
    return found.group(1) if found else ""


def check_lines(text: str, slug: str) -> list[str]:
    """The lines of `slug`'s failed check that trust_fix.py prints under its table, after a line
    of the slug alone (`trust_fix.summary`): those that name a store, or all; [] without."""
    found = re.search(rf"^{re.escape(slug)}:\n((?: {{2}}.*(?:\n|$))+)", text, re.M)
    return [line.strip() for line in found.group(1).splitlines()] if found else []


def on_apt_lock(row: dict[str, str], apt: str = "", checks: list[str] | None = None) -> bool:
    """A trust fix's row stopped on apt's lock alone (Codex rounds 1, 3 and 4): its
    `ca-certificates` step names the lock, and so does every other step that failed, the `apt
    source` step under the table (`apt`, `apt_source`) included; the rest did their work or
    are `blocked` behind it (`trust_fix_remote`: uv's and conda's downloads go through the
    system store, certifi's through uv's roots). Its check's lines under the table (`checks`,
    `check_lines`) may name stores that still hold the root, `DISTRUSTED`, which those steps
    leave so, but nothing `FAILED` or a store with `NO BUNDLE`: Claude Code's CA list, which
    no download blocks, or conda's own answers, are none of the lock's."""
    steps = trust.steps_of(row)
    if trust.APT_LOCK not in steps.get("ca-certificates", ""):
        return False
    if any(line.startswith(("FAILED", "NO BUNDLE")) for line in checks or []):
        return False
    return all(trust.APT_LOCK in cell for cell in (*steps.values(), apt) if "FAILED" in cell)


#: What may keep a VM that `if-idle` has just started from being rolled out (ORGANIZERS §3.5),
#: each a whole reason as the product words it: its boot's load (`idle_stop.not_idle`, a number:
#: never `load unknown`), its bridge still starting (`push_config.gate_check`: never `failed`),
#: a login or zab's activity at its start (`idle_stop.in_use`).
BOOT_REASONS = re.compile(
    r"load \d+\.\d\d|its bridge is activating, not active|logged in: .+|zab active \d+ min ago"
)


def boot_skip(cell: str) -> bool:
    """An `if-idle` row's `failures` cell, `skipped: not idle (…)`, before or under its gate,
    whose every reason a VM just started may have (`BOOT_REASONS`; Codex rounds 2 and 3): never
    a gate that is missing (`no admission gate …`), whose bridge has none, or that didn't close,
    a Codex that the release would move, a bridge that failed or a probe that read nothing. The
    release A37's rollout installed has the gate and the Codex."""
    skipped = cell.split("; note: ", 1)[0]  # `push_config.render`'s notes come last (round 4)
    found = re.fullmatch(r"skipped: not idle(?: once the gate closed)? \((.+)\)", skipped)
    reasons = found.group(1).split("; ") if found else []
    return bool(reasons) and all(BOOT_REASONS.fullmatch(r) for r in reasons)


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A37")
@requires("launched", "provisioned", "kept_rolled_out")
async def test_a37_one_rollout_of_every_workshop(
    scenario, tester, tester2, rigged, admin_rig, server, aws, nonce
):
    """`!rollout <rc> every-workshop`, every VM stopped: one plan, its phrase every part's
    rows; each workshop's part posts its own result, every row installed, started and stopped
    again; then the line for both, `2 of 2 workshops done`; in the audit log each part's
    `apply_start` and `apply_end` as its workshop's own `!rollout <rc> all`, then `plan_end`,
    so that the bots record the release for each workshop and each of its rows; the last
    message says that nothing is left to do, and each part attaches its output under its
    workshop's name (`every.left_to_do`, #1938); and
    zab-admin-e2e, whose zab-test-b is left out, gains no setting of zab-test-a's own
    (`none_gained`, #1559), as its part of the plan said before the approval (`said_so`)."""
    if why := first_workshop_gone(aws):
        pytest.skip(why)
    t, t2, admins = talks(tester, tester2, rigged, f"e2e-A37-{nonce}")
    version = rigged.release
    try:
        await every_room(t, t2, aws, server)
        scenario.notes.append(f"the rollout, EC2 at its start: {ec2_now(aws)}")
        plan = await admins.request(f"!rollout {version} every-workshop")
        planned(plan, PUSH, at_once=AT_ONCE, regions=regions_of(admin_rig),
                wheel=wheel_of(version))  # fmt: skip
        assert plan.phrase == phrase_of(EVERY), f"the phrase: {plan.phrase!r}"
        assert "**Stopped VMs**" in plan.text, "the note of each part (#995)"
        for ws in EVERY:  # each part's lines on the five settings, its own (#1147)
            assert f"**{ws}:** {SETTINGS}" in plan.text, f"no settings line of {ws}"
        stopped_vms(plan, (A, SLUG))
        seq = last_seq(server)
        done = await applied_in(scenario, admins, plan, "the rollout", verb="rollout",
                                timing="rollout of every workshop, a VM started and stopped "
                                "again a part")  # fmt: skip
        assert [p.workshop for p in done.parts] == list(EVERY), [p.said for p in done.parts]
        for ws, slugs in EVERY.items():
            part = done.part(ws)
            ran_as(part, ws, f"!rollout {version} all")
            assert part.mark == "✅", part.said
            rows = results(part.text)
            reached_only(rows, ws, slugs)
            for slug in slugs:  # nothing on the rig uses them: "left running" is A25's finding
                assert rows[slug]["install"] == "ok", rows[slug]
                assert rows[slug]["power"] == "started, stopped again", rows[slug]
            assert AGAIN.format(n=len(slugs)) in part.text, part.text[-1500:]
        summary = done.summary
        assert summary and (summary.mark, summary.done, summary.total, summary.others) == (
            "✅", 2, 2, ""), done.last.split("\n")[0]  # fmt: skip
        every.left_to_do(done, plan.id, EVERY, {})
        ledger = every.applied(records(server, seq), plan.id, EVERY, verb="rollout",
                               words=(version, "all"))  # fmt: skip
        for ws, slugs in EVERY.items():  # what the bots read of it: each row's release (#1221)
            mine = ledger.workshop(ws)
            assert mine is not None and mine.release == version, f"{ws}: {mine}"
            assert mine.releases == dict.fromkeys(slugs, version), f"{ws}: {mine.releases}"
        # zab-test-b, excluded, has a VM: zab-test-a's `steer=on`, A6's, stays its own (#1559)
        found = records(server)
        since = [r for r in found if int(r.get("seq", 0)) > seq]
        scenario.notes.append(none_gained(ledger, since, plan.id, E2E.name, B))
        (began,) = [r for r in since if (r.get("plan"), r.get("event"), r.get("workshop"))
                    == (plan.id, "apply_start", E2E.name)]  # fmt: skip
        own = began["settings"]["rows"][A]
        before = [r for r in found if int(r.get("seq", 0)) <= seq]
        scenario.notes.append(
            said_so(plan.text, before, E2E.name, B, own, f"!rollout {version} all"))  # fmt: skip
        for slug in (A, SLUG):
            await until_state(aws, slug, "stopped")
        DONE["every_workshop"] = True
    finally:
        await every_stopped(t, t2, aws, server, scenario.notes)


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A37")
@requires("every_workshop")
async def test_a37_if_idle_skips_the_busy_vm_and_goes_on(
    scenario, tester, tester2, rigged, admin_rig, server, aws, nonce
):
    """`!rollout <rc> every-workshop if-idle` (#996), as from v0.2.28 on, zab-test-a started
    and held busy by a background job, as A30 holds it, and zab-test-c stopped:
    zab-admin-e2e's part skips zab-test-a, said so in its row, starts nothing, and ends `✅`;
    zab-admin-e2e2's runs on after it. zab-test-c is started for its row, and stopped again
    whether its boot's load let it be rolled out or not (ORGANIZERS §3.5), its cells noted; a
    skip of another kind, such as a gate that is missing or didn't close, fails (`boot_skip`).
    Each part reaches its own row alone, and its result is named by its workshop's own `!rollout
    <rc> all if-idle` and says where its commands go (#1316's review, N3; Codex round 6). The
    last message lists zab-test-a, and zab-test-c if it was skipped, each with the command to
    send to its workshop's own bot (#1938). Then zab-test-a's bridge is the same, its job still
    runs, and no gate, hold or timer is left."""
    t, t2, admins = talks(tester, tester2, rigged, f"e2e-A37-if-idle-{nonce}")
    version, rows_of = rigged.release, EVERY
    job, ip = "", ""
    try:
        await every_room(t, t2, aws, server, running=(A,))
        ip = ip_of(server, A)
        await trust.ssh_answers(server, ip)  # EC2's `running` comes before sshd
        began = on_vm(server, ip, *JOB_START)
        assert began.ok, f"the job: exit {began.returncode}: {began.stderr.strip()[-300:]}"
        job = job_unit(began.stdout)
        before = read(server, ip)
        assert job in (before["jobs"] or ()), f"{job} doesn't run on {A}: {before['jobs']}"
        scenario.notes.append(f"if-idle, EC2 at its start: {ec2_now(aws)}")
        plan = await admins.request(f"!rollout {version} every-workshop if-idle")
        steps = planned(plan, PUSH, at_once=AT_ONCE, regions=regions_of(admin_rig), rows=rows_of,
                        wheel=wheel_of(version))  # fmt: skip
        assert plan.phrase == phrase_of(rows_of), f"the phrase: {plan.phrase!r}"
        assert all(values(argv, "--if-idle") == [IF_IDLE] for argv in steps.values()), steps
        assert "**Only idle VMs**" in plan.text, "the plan's note (#996)"
        shown = status_rows(plan.text).get(A, {})  # its release, the first part's, on the VM
        assert (shown.get("zab"), shown.get("power")) == (version[1:], "left running"), shown
        stopped_vms(plan, (SLUG,))
        seq = last_seq(server)
        done = await applied_in(scenario, admins, plan, "if-idle", verb="rollout", rows=rows_of,
                                timing="rollout of every workshop with if-idle, 1 VM busy, 1 "
                                "started")  # fmt: skip
        assert [p.workshop for p in done.parts] == list(rows_of), [p.said for p in done.parts]
        tables = {}
        for ws, slugs in rows_of.items():
            part = done.part(ws)
            ran_as(part, ws, f"!rollout {version} all if-idle")
            assert part.mark == "✅", part.said
            rows = results(part.text)
            reached_only(rows, ws, slugs)  # the second part's too (Codex round 6 on #1316)
            tables[ws] = rows
        first, then = done.part(E2E.name), done.part(E2E2.name)
        rows = tables[E2E.name]
        assert rows[A]["install"] == "skipped" and rows[A]["power"] == "running", rows[A]
        assert skipped_busy(rows[A]["failures"]), rows[A]["failures"]
        assert re.search(r"^1 VM\(s\) skipped: nothing was installed there;", first.text, re.M)
        cells = tables[E2E2.name][SLUG]  # rolled out, or skipped on its boot's load: either
        scenario.notes.append(masked(f"{SLUG}, started for if-idle: {cells['install']} "
                                     f"{cells['failures']}".rstrip()))  # fmt: skip
        assert cells["install"] == "ok" or boot_skip(cells["failures"]), cells
        assert cells["install"] in ("ok", "skipped"), cells
        assert cells["power"] == "started, stopped again", cells
        assert AGAIN.format(n=1) in then.text, then.text[-1500:]  # #1316's review, N3
        summary = done.summary
        assert summary and (summary.mark, summary.done, summary.total, summary.others) == (
            "✅", 2, 2, ""), done.last.split("\n")[0]  # fmt: skip
        left = {E2E.name: (A,)} | ({E2E2.name: (SLUG,)} if cells["install"] == "skipped" else {})
        every.left_to_do(done, plan.id, rows_of, left, f"!rollout {version} {{}} if-idle")
        every.applied(records(server, seq), plan.id, rows_of, verb="rollout",
                      words=(version, "all", "if-idle"))  # fmt: skip
        after = read(server, ip)
        assert pid_of(after, A) == pid_of(before, A), "the bridge of a busy VM was restarted"
        assert job in (after["jobs"] or ()), f"{job} ended during the rollout: {after['jobs']}"
        after_run(after, A)
        await until_state(aws, SLUG, "stopped")
    finally:  # the job stopped and checked gone, then the VMs, each step tried whatever the
        # others did; the part's own failure stays its row's (Codex round 6 on #1316, #1171)
        problems: list[str] = []
        try:
            if job:
                await job_gone(server, ip, A, job, JOB_STOP, problems)
        finally:
            await every_stopped(t, t2, aws, server, scenario.notes, problems)


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A37")
@requires("launched", "kept_joined")
async def test_a37_one_trust_fix_of_every_workshop(
    scenario, tester, tester2, rigged, admin_rig, server, aws, nonce
):
    """`!trust-fix every-workshop`, every VM stopped: one plan, no phrase; one approval; each
    workshop's part posts its own result, its VMs started for their fix and stopped again;
    then the line for both, and the audit log's records as for the rollout. A row stopped on
    apt's lock alone (`on_apt_lock`), unattended upgrades just after its start, fails its part,
    which is said so, and the next part runs all the same: A24 sends such a row again until it
    is fixed, A37 only notes it. Each part's outcome is the one its rows call for (Codex round
    1): `✅` when every row's check passes, `❌` otherwise; the last line and `plan_end` count
    those. A note says each part's outcome (#1342). When every part stopped on the lock, the
    run shows no fix in the every-workshop form, only the plan's own work: its parts in turn
    after one approval, a part that failed and the next one run, the counts and the records.
    A note says so, and the scenario passes all the same: what it claims is that plan's work,
    which either outcome shows; the fix itself is A24's, which waits the lock out; and a VM's
    unattended upgrades just after its start, which zab doesn't control, would decide a
    failure."""
    if why := first_workshop_gone(aws):
        pytest.skip(why)
    t, t2, admins = talks(tester, tester2, rigged, f"e2e-A37-trust-{nonce}")
    try:
        await every_room(t, t2, aws, server)
        scenario.notes.append(f"the trust fix, EC2 at its start: {ec2_now(aws)}")
        plan = await admins.request("!trust-fix every-workshop")
        steps = planned(plan, trust.SCRIPT, at_once=TRUST_AT_ONCE, regions=regions_of(admin_rig))
        assert not plan.phrase, f"{plan.id} asks for the phrase {plan.phrase!r}"
        assert all(argv[-1] == "--apply" and "--admin-bot" in argv for argv in steps.values())
        stopped_vms(plan, (A, SLUG))
        seq = last_seq(server)
        timing = "trust fix of every workshop, a VM started a part"
        done = await applied_in(scenario, admins, plan, "the trust fix", verb="trust-fix",
                                timing=timing)  # fmt: skip
        assert [p.workshop for p in done.parts] == list(EVERY), [p.said for p in done.parts]
        outcomes = {}
        for ws, slugs in EVERY.items():
            part = done.part(ws)
            ran_as(part, ws, "!trust-fix all")
            rows = trust.rows(part.text)
            reached_only(rows, ws, slugs)
            fixed = {slug: bool(trust.DONE.fullmatch(rows[slug]["check"])) for slug in slugs}
            for slug in slugs:  # stopped again whatever its fix did (Codex round 2): apt's lock
                # waited out, never killed, leaves no fix running (`FixResult.held`)
                assert rows[slug]["power"] == "started, stopped again", rows[slug]
                if not fixed[slug]:  # its part fails for it: apt's lock alone, which A24 waits out
                    apt, checks = apt_source(part.text, slug), check_lines(part.text, slug)
                    # the row as it is, before it is judged (Codex round 1 on #1342)
                    scenario.notes.append(masked(f"{slug}'s check failed: {rows[slug]}"))
                    assert on_apt_lock(rows[slug], apt, checks), (rows[slug], apt, checks)
            ok = all(fixed.values())
            assert part.mark == ("✅" if ok else "❌"), part.said
            assert part.said.startswith(trust_head(ok)), part.said
            locked = ", ".join(slug for slug in slugs if not fixed[slug])
            said = "✅, every row's check passed" if ok else f"❌, on apt's lock alone: {locked}"
            scenario.notes.append(f"the trust fix, {ws}'s part: {said}")
            outcomes[ws] = "done" if ok else "failed"
        n = sum(outcome == "done" for outcome in outcomes.values())
        summary = done.summary
        assert summary and (summary.mark, summary.done, summary.total) == (
            "✅" if n == len(EVERY) else "❌", n, len(EVERY)), done.last.split("\n")[0]  # fmt: skip
        failing = [ws for ws, outcome in outcomes.items() if outcome != "done"]
        assert summary.others == "; ".join(f"{ws}: failed" for ws in failing), summary.others
        every.applied(records(server, seq), plan.id, EVERY, verb="trust-fix", words=("all",),
                      outcomes=outcomes)  # fmt: skip
        for slug in (A, SLUG):  # stopped again in EC2, not only by its cell (Codex round 3)
            await until_state(aws, slug, "stopped")
        if not n:  # said once all that it says was shown is checked (Codex round 1 on #1342)
            scenario.notes.append(
                "the trust fix: NO FIX SHOWN in the every-workshop form, every part stopped on "
                "apt's lock; shown: one approval, the parts in turn, a part that failed and the "
                "next one run, the counts and the records (A24 waits the lock out)"
            )
    finally:
        await every_stopped(t, t2, aws, server, scenario.notes)


@pytest.fixture(scope="module")
def releaser(admin_rig):
    """A36's one change to AWS that no script of the release makes yet (#917 PR 4's
    `!release-addresses`): the rig's view of AWS through a gate that writes (`gate.Aws`), each
    change logged in the list returned beside it, and allowed only on a test workshop's Elastic
    IP (`gate._check_change`)."""
    import boto3

    from e2e.admin.harness.aws_rig import AwsRig
    from e2e.admin.harness.gate import Aws, Gate

    log: list[str] = []
    ec2 = boto3.client("ec2", region_name=admin_rig.region)
    gate = Gate(dry_run=False, out=log.append)
    return AwsRig(Aws(gate, ec2, boto3.client("iam")), admin_rig), log


def a36_row(server) -> dict[str, str]:
    """zab-test-c's row in the server's roster of the second workshop."""
    text = server.read(rekey.ROSTER)
    rows = [r for r in csv.DictReader(io.StringIO(text)) if r.get("slug") == SLUG]
    assert len(rows) == 1, f"{len(rows)} rows of {SLUG} on the server"
    return rows[0]


async def at_an_address(aws) -> dict[str, Any]:
    """zab-test-c once EC2 shows it running at a public address (read after the start)."""
    return await until(lambda: vm_of(aws), lambda v: bool(v and v.get("PublicIpAddress")),
                       what=f"{SLUG}'s address", within=TRANSITION_S, every=10)  # fmt: skip


@pytest.fixture(scope="module")
def committed(laptop, rigged) -> Path:
    """The commit under test's `workshop/`, unpacked once in the laptop's directory: what
    A36's last two parts run, not the working tree's (#1411, item 7)."""
    return rekey.workshop_of(laptop.dir / "committed", rigged.commit)


def a36_launch(rigged, aws, laptop, root: Path, **kw: Any):
    """`root`'s launch.py from the laptop, for zab-test-c, as A18 runs it (`Laptop.launch`)."""
    sources = [f"{rigged.ip}/32", *aws.ssh_sources(aws.vpc())]
    return laptop.launch(ami=rigged.ami, group=rigged.groups[E2E2.name], ssh_from=sources,
                         root=root, **kw)  # fmt: skip


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A36")
@requires("kept_joined")
async def test_a36_a_kept_vm_named_by_its_elastic_ip(
    scenario, admin_rig, rigged, server, aws, tester2, laptop, nonce
):
    """The precondition (`harness/rekey`): zab-test-c as the kept fleets are, launched before
    #917. `launch.py` of `rekey.BEFORE_917`, from the laptop, gives the running VM its tagged
    Elastic IP, as a rerun after a launch cut short did; the server's row is named by that
    address, no `instance`, its key pinned there alone by the server's own scan, checked against
    the console's fingerprints; `!status` reaches it there."""
    t2 = talk(tester2, rigged, E2E2.name, f"e2e-A36-{nonce}")
    if state(aws) != "running":
        await t2.run(f"!start {SLUG}")
        await in_state(aws, "running")
    old = rekey.old_workshop(laptop.dir / rekey.BEFORE_917)
    done = a36_launch(rigged, aws, laptop, old)
    assert done.ok and "not launching" in done.stdout, kept.tail(done)
    iid = vm_of(aws)["InstanceId"]
    # EC2 may show the association a moment after the launcher had the address (Codex round 1)
    mine = await until(lambda: [a for a in aws.addresses() if a.get("InstanceId") == iid],
                       lambda found: len(found) == 1, what=f"{SLUG}'s Elastic IP associated",
                       within=TRANSITION_S, every=10)  # fmt: skip
    address = rekey.elastic_ip(mine, iid)
    ip, allocation = str(address["PublicIp"]), str(address["AllocationId"])
    await until(lambda: vm_of(aws), lambda v: bool(v and v.get("PublicIpAddress") == ip),
                what=f"{SLUG} at its Elastic IP {ip}", within=TRANSITION_S, every=10)  # fmt: skip
    done = server.as_admin("/usr/bin/python3", "-I", "-c", rekey.AS_BEFORE_917, ip, iid)
    assert done.ok, kept.tail(done)
    assert not {ip, iid} & set(rekey.pins(server.read(rekey.KNOWN_HOSTS))), "pins left"
    scan, done = await rekey.scanned(server, admin_rig.region)
    assert done.ok and (scan["key"], scan["console"]) == ("added", "verified"), scan
    await statuses(t2, [SLUG])  # read over SSH: retried while sshd comes up (Codex)
    scenario.notes.append(f"{SLUG} named by its Elastic IP, as by {rekey.BEFORE_917}'s launch.py")
    DONE["a36_kept"] = {"ip": ip, "instance": iid, "allocation": allocation}


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A36")
@requires("a36_kept")
def test_a36_rekey_copies_the_pin_under_the_instance(scenario, admin_rig, server):
    """`scan_hosts.py --rekey` names the row by its instance, and copies the key pinned at its
    Elastic IP under the instance, byte for byte but its name (`its key at …, now under …`: no
    new trust); a second run says `unchanged`, and changes nothing. Neither scans anything: the
    `ssh-keyscan` first on their PATH, which records its calls, is never called
    (`rekey.rekeyed`; #1411, item 6)."""
    ip, iid = DONE["a36_kept"]["ip"], DONE["a36_kept"]["instance"]
    before = server.read(rekey.KNOWN_HOSTS)
    done, scans = rekey.rekeyed(server, admin_rig.region)
    row = row_of(done, "participant")
    assert not scans, f"--rekey ran ssh-keyscan: {scans}"
    assert done.ok and (row["key"], row["detail"]) == (
        "rekeyed",
        f"its key at {ip}, now under {iid}",
    )
    # the whole file: its lines as before, and the copy, under the instance, alone; SSH trusts
    # every line under the alias, of any key type (review round 1, B1)
    after = server.read(rekey.KNOWN_HOSTS)
    assert rekey.copied_alone(before, after, ip, iid), f"before:\n{before}\nafter:\n{after}"
    assert (a36_row(server).get("instance") or "").strip() == iid, "the row's instance"
    roster = server.read(rekey.ROSTER)  # `unchanged` writes nothing (review round 1, N7)
    done, scans = rekey.rekeyed(server, admin_rig.region)
    row = row_of(done, "participant")
    assert not scans, f"the second --rekey ran ssh-keyscan: {scans}"
    assert done.ok and (row["key"], row["detail"]) == ("unchanged", f"named by its instance {iid}")
    assert server.read(rekey.KNOWN_HOSTS) == after, "a second --rekey changed known_hosts"
    assert server.read(rekey.ROSTER) == roster, "a second --rekey changed the roster"
    DONE["a36_rekeyed"] = True


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A36")
@requires("a36_kept", "a36_rekeyed")
async def test_a36_status_and_a_rollout_reach_it_by_its_instance(
    scenario, rigged, server, tester2, nonce
):
    """With the pin at its Elastic IP deleted, only the one under its instance is left:
    `!status` and a rollout reach the VM all the same, so each pins it by its instance
    (`HostKeyAlias`)."""
    ip = DONE["a36_kept"]["ip"]
    done = server.as_admin("/usr/bin/python3", "-I", "-c", rekey.UNPIN, ip)
    assert done.ok and done.stdout.strip() == "1", kept.tail(done)
    assert ip not in rekey.pins(server.read(rekey.KNOWN_HOSTS)), "the pin at its Elastic IP"
    t2 = talk(tester2, rigged, E2E2.name, f"e2e-A36-{nonce}")
    await statuses(t2, [SLUG])  # read over SSH: retried while sshd comes up (Codex)
    _, text = await t2.run(f"!rollout {rigged.release} {SLUG}")
    assert re.search(rf"{SLUG}\b[^\n]*ok \(sign-in pending\)", text), text[-500:]
    DONE["a36_by_instance"] = True


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A36")
@requires("a36_kept", "a36_by_instance")
async def test_a36_a_rekeyed_vm_keeps_its_elastic_ip(scenario, rigged, aws, tester2, nonce):
    """A stop and a start: a rekeyed VM keeps its Elastic IP until it is released, and
    `!status` reaches it."""
    ip = DONE["a36_kept"]["ip"]
    t2 = talk(tester2, rigged, E2E2.name, f"e2e-A36-{nonce}")
    await t2.run(f"!stop {SLUG}")
    await in_state(aws, "stopped")
    await t2.run(f"!start {SLUG}")
    await in_state(aws, "running")
    vm = await at_an_address(aws)
    assert vm["PublicIpAddress"] == ip, f"after a stop and a start: {vm['PublicIpAddress']}"
    await statuses(t2, [SLUG])  # read over SSH: retried while sshd comes up (Codex)


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A36")
@requires("a36_kept", "a36_by_instance")
async def test_a36_its_elastic_ip_released_while_stopped(
    scenario, rigged, server, aws, tester2, releaser, nonce
):
    """The Elastic IP released while the VM is stopped (#917 PR 4's step, by the rig: no
    script of the release makes it yet); at its start, AWS gives it another address, which
    `!status` reaches with no new line in `known_hosts`."""
    writer, log = releaser
    ip, iid, allocation = (DONE["a36_kept"][k] for k in ("ip", "instance", "allocation"))
    t2 = talk(tester2, rigged, E2E2.name, f"e2e-A36-{nonce}")
    await t2.run(f"!stop {SLUG}")
    await in_state(aws, "stopped")
    pinned = server.read(rekey.KNOWN_HOSTS)
    rekey.release(writer, allocation, iid)  # only that allocation, still on that VM (#1411)
    scenario.notes.append(f"released {allocation} while {SLUG} was stopped: " + "; ".join(
        line.strip() for line in log if "WRITE" in line))  # fmt: skip
    await until(lambda: [a for a in aws.addresses() if a.get("PublicIp") == ip], lambda f: not f,
                what=f"{ip} released", within=TRANSITION_S, every=10)  # fmt: skip
    await t2.run(f"!start {SLUG}")
    await in_state(aws, "running")
    vm = await at_an_address(aws)
    assert vm["PublicIpAddress"] != ip, f"still at {ip} after its release"
    owner = ((vm.get("NetworkInterfaces") or [{}])[0].get("Association") or {}).get("IpOwnerId")
    assert owner == "amazon", f"its address's owner: {owner} (an Elastic IP shows the account)"
    await statuses(t2, [SLUG])  # read over SSH: retried while sshd comes up (Codex)
    assert server.read(rekey.KNOWN_HOSTS) == pinned, "known_hosts changed: a pin at the address?"
    DONE["a36_released"] = True


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A36")
@requires("a36_kept", "a36_released")
def test_a36_launch_leaves_the_rekeyed_row_alone(scenario, rigged, server, aws, laptop, committed):
    """launch.py of the commit under test, on a copy of the server's roster: the VM exists,
    named by the row's instance, so nothing is launched, and the row keeps its instance."""
    iid = DONE["a36_kept"]["instance"]
    copy = laptop.dir / "a36-roster.csv"
    copy.write_text(server.read(rekey.ROSTER), encoding="utf-8")
    fleet = sorted(i["InstanceId"] for i in aws.fleet())
    done = a36_launch(rigged, aws, laptop, committed, roster=copy)
    assert done.ok and f"exists: {iid}" in done.stdout, kept.tail(done)
    assert "launched 0, " in done.stdout and sorted(i["InstanceId"] for i in aws.fleet()) == fleet
    row = next(r for r in kept.read_csv(copy) if r["slug"] == SLUG)
    assert row["instance"] == iid and vm_of(aws)["InstanceId"] == iid, (row, vm_of(aws))


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A36")
@requires("a36_kept", "a36_released")
def test_a36_a_row_whose_elastic_ip_went_without_rekey_fails_launch(
    scenario, rigged, server, aws, laptop, committed
):
    """A row still named by the Elastic IP its VM lost, never rekeyed: launch.py, as `!launch`
    runs it, fails that row (exit 1), naming the address and the instance to put in the row,
    launches nothing, and leaves the row as it was."""
    ip, iid = DONE["a36_kept"]["ip"], DONE["a36_kept"]["instance"]
    copy = laptop.dir / "a36-roster.csv"
    rows = list(csv.DictReader(io.StringIO(server.read(rekey.ROSTER))))
    for row in rows:
        if row.get("slug") == SLUG:
            row["instance"], row["ip"] = "", ip
    kept.write_csv(copy, rows)
    before = next(r for r in kept.read_csv(copy) if r["slug"] == SLUG)
    fleet = sorted(i["InstanceId"] for i in aws.fleet())
    done = a36_launch(rigged, aws, laptop, committed, roster=copy)
    said = done.stdout + done.stderr
    assert "launched 0, " in done.stdout and sorted(i["InstanceId"] for i in aws.fleet()) == fleet
    assert done.returncode == 1, kept.tail(done)
    assert f"its Elastic IP {ip} is no longer on its VM {iid}" in said, kept.tail(done)
    row = next(r for r in kept.read_csv(copy) if r["slug"] == SLUG)
    assert row == before and (row["instance"], row["ip"]) == ("", ip), (before, row)  # whole
    assert vm_of(aws)["InstanceId"] == iid


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A18")
@requires("kept_rolled_out", "kept_bots")
async def test_a18_the_waker_wakes_it(scenario, tester2, rigged, server, aws, nonce):
    """C3, rehearsed: the plan shows this workshop's waker only (§2.1), as push_waker.py prints
    it since #1088: zab-test-c's line, its instance and its two bots, and the workshop's totals,
    never the entry nor an address (`kept.waker_run`)."""
    t2 = talk(tester2, rigged, E2E2.name, f"e2e-A18-waker-{nonce}")
    vm = vm_of(aws)
    assert vm is not None, f"no instance of {SLUG} in EC2 before `!waker on`"
    answer = await t2.ask(f"!waker on {SLUG}", ANSWER, within=PLAN_S)
    # No address (#1088), counted before any helper takes the text, the message's and then its
    # attachment's, and raised, not asserted: pytest shows a failing frame's arguments and an
    # assert's operands, an address with them (Codex rounds 1 to 4 on #1236)
    found = kept.addresses(answer["content"])
    said = "" if found else await whole(tester2, answer)
    found = found or kept.addresses(said)
    if found:
        raise AssertionError(f"the plan shows {found} e-mail address(es) (#1088)")
    plan = parse_plan(said, answer["id"])
    assert plan is not None, said[:300]
    run = kept.waker_run(plan.text)
    lines = [v.line for v in run.vms.values()]
    assert set(run.vms) == {SLUG}, f"the plan's VM lines: {lines}; its end: {plan.text[-800:]}"
    mine = run.vms[SLUG]
    assert (mine.instances, mine.bots) == ((vm["InstanceId"],), 2), (
        f"{SLUG}'s line: {mine.line!r}; EC2's instance: {vm['InstanceId']}"
    )
    assert run.totals == {(E2E2.name, 1, 2)}, f"the plan's totals: {sorted(run.totals)}"
    assert not run.entry, f"the plan shows the waker's entry (#1088): {run.entry}"
    assert not re.search(r"\bzab-test-[ab]\b", plan.text), "the plan names the other workshop's"
    scenario.notes.append(f"the waker plan's dry run: {mine.line}")
    await t2.reply(answer["id"], rf"^{plan.id} `[^`]*`: approve ")  # pending only then
    _, text = await t2.approve(plan)
    assert text.startswith(f"✅ **{plan.id}**"), text.split("\n")[0]
    async with waker_on(t2, SLUG):  # `!waker off zab-test-c` after it, whatever happens
        assert opted_in(server), f"after `!waker on`, {WAKER} does not list {SLUG}"
        if state(aws) != "stopped":
            await t2.run(f"!stop {SLUG}")
            await in_state(aws, "stopped")
        email = DONE["kept_bots"]["codex"]
        codex = int((await bots_now(tester2, {"codex": email}))["codex"]["user_id"])
        tester2.restrict(channels=tester2.channels, bots=[*tester2.bots, codex])
        after = last_seq(server)
        sent = await tester2.send_dm(codex, "!status")
        await in_state(aws, "running")
        # the bridge answers it (§7: `Bridge running`). Not `!login`: its hint needs the
        # backend's doctor within 2 s, which a VM just booted often misses
        await tester2.wait_reply(dm_narrow(codex), after_id=sent, senders=[codex],
                                 pattern=DM_STATUS_RE, within=600)  # fmt: skip
        # the starter logged the wake (a start it can't log, it doesn't make), and the wake
        # monitor checked it (#359): the row is bound to zab-tester2 (`--hold` binds it, and
        # §8.4 requires it of every kept row before `!waker on`), so it finds the DM that
        # asked for it, with the bots' keys that came with the stage (VERIFY V16)
        instance = vm_of(aws)["InstanceId"]
        record = await wake_check(server, instance, after, "zab-waker")
        assert bound(server), f"the server's row of {SLUG} has no zulip_user_id: V16 untested"
        assert (record["outcome"], record.get("message")) == ("matched", sent), record
    assert not opted_in(server), f"after `!waker off`, {WAKER} still lists {SLUG}"


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A18")
@requires("kept_joined")
async def test_a18_the_servers_key_comes_off(scenario, tester2, rigged, aws, laptop, nonce):
    """The fallback's step 5 (ADMIN §8.4 at v0.2.15): a stopped VM is started first, through
    the bot."""
    t2 = talk(tester2, rigged, E2E2.name, f"e2e-A18-{nonce}")
    if state(aws) != "running":
        await t2.run(f"!start {SLUG}")
        await in_state(aws, "running")
    dry = await until(lambda: joined(laptop, dry_run=True, remove=True),
                      lambda r: not r.startswith("FAILED"), what="SSH to the VM",
                      within=TRANSITION_S, every=10)  # fmt: skip
    results = [dry, joined(laptop, remove=True), joined(laptop, remove=True)]
    assert results == ["would remove 1", "ok: removed 1", "ok: not there"], results
    after = await status(t2)
    assert after.get("state") == "unreachable", f"after the removal: {after}"


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A18")
@requires("kept_bots")
async def test_a18_its_bots_are_deactivated(scenario, admin_rig, rigged, tester2, laptop):
    """With their owner's key, zab-tester's, who reactivates them at the next run's start
    (`kept.restore_bots`); the VM goes with the run's teardown."""
    ids = rigged.ids()
    owners = {u.get("bot_owner_id") for u in (await bots_now(tester2, DONE["kept_bots"])).values()}
    assert owners == {ids.tester}, f"the bots' owners: {owners}"
    done = laptop.provision(admin_rig.tester_zuliprc, "--deactivate")
    assert row_of(done, "participant")["bots"] == "codex: deactivated, claude: deactivated"
    gone = await bots_now(tester2, DONE["kept_bots"])
    assert all(u.get("is_active") is False for u in gone.values()), "a bot is still active"
