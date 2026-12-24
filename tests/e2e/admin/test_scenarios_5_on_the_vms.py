"""A34, the five rollout settings as the VMs have them, beside the bot's record (#1163;
docs/ADMIN.md §7), through `Workshop admin · e2e`, on A4's VMs, which A6 rolled out to the rig's
release candidate. After A30, which leaves `zab-test-a` stopped and `zab-test-b` running; it
leaves them so.

- **Agreeing:** `!status zab-test-b` says that the VM has what the record says.
- **Edited, not in effect:** over the fleet's SSH from the server, `multi_party = false` in
  `zab-test-b`'s `config.toml`, as `agent` (`EDIT`: that one line, the file's mode kept). `!status`
  says that the VM still has what the record says, and that its config has `multi-party=off`, not
  in effect yet.
- **Differing:** its bridge restarted, `!status` says `multi-party=off` (recorded `on`).
- **The plan:** `!rollout <rc> zab-test-b` says, right under its Settings line, which finds no
  change from the record, that it also overwrites `multi-party` off → on on `zab-test-b`, with
  the command that keeps it. Applied, `!status` says again that the VM has what the record says.
- **Not read:** `!status zab-test-a`, stopped: not compared, never said to match.

A part cut after the edit ends with that rollout, which writes the config anew (`cleanup.left`
names what fails). At most three instances run (§7): the server and these two.
"""

from __future__ import annotations

import pytest

from e2e.admin.conftest import requires
from e2e.admin.harness import settle
from e2e.admin.harness.chat import (
    ON_THE_VMS,
    PLAN_S,
    SETTINGS,
    STATUS_ANSWER,
    Talk,
    vm_notes,
    whole,
)
from e2e.admin.harness.rig import E2E
from e2e.admin.test_scenarios_2_bot import ip_of, on_vm, talk, vm_state
from e2e.admin.test_scenarios_3_late_joiner import room_for
from e2e.admin.test_scenarios_4_trust_fix import ssh_answers
from e2e.admin.test_scenarios_4_without_interrupting import as_found
from e2e.harness.cleanup import failed_with

A, B = "zab-test-a", "zab-test-b"
#: The kill switch thrown by hand on the VM, as agent: `[bridge]`'s one `multi_party = true`
#: line, as push_config.py writes it, made false; the file replaced whole, its mode kept.
#: Nothing of the file is printed. A fixed literal.
EDIT = r"""
import os, sys
path = os.path.expanduser("~/.config/zab/config.toml")
with open(path, encoding="utf-8") as f:
    text = f.read()
old, new = "\nmulti_party = true\n", "\nmulti_party = false\n"
if text.count(old) != 1:
    sys.exit("not one line `multi_party = true`")
fd = os.open(path + ".a34", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
os.fchmod(fd, os.stat(path).st_mode & 0o777)
with os.fdopen(fd, "w", encoding="utf-8") as f:
    f.write(text.replace(old, new))
os.replace(path + ".a34", path)
"""
AS_AGENT = ("sudo", "-u", "agent", "-H", "/usr/bin/python3", "-I", "-c", EDIT)
RESTART = ("sudo", "systemctl", "--user", "--machine=agent@", "restart", "zab.service")
#: `!status`'s line where the row read agrees, and where its kill switch was thrown by hand; the
#: plan's; the line on a config not in effect yet, and on a VM not read (`kept.compared`,
#: `kept.overwritten`, which the offline tests hold to these).
AGREES = f"{ON_THE_VMS}(read now, #1163): {B} has what the record says."
DIFFERS = (
    f"{ON_THE_VMS}(read now, #1163): the row read differs from the record: "
    f"`multi-party=off` (recorded `on`) on {B}."
)
WAITING = (
    f"**In the config, not in effect yet:** `multi-party=off` on {B} (its bridge runs with `on`)."
)
UNREAD = f"**Not compared** (each may differ): {A} (not read, stopped)."
#: How long the bridge has, from its restart, to be ready and in `!status`.
READY_S = 300.0
#: What a clean-up of A34's that failed left (`cleanup.left`).
A34_LEFT = f"multi_party = false in {B}'s config.toml, or {B} running that it found stopped"


def overwrites(release: str) -> str:
    """The plan's line on what it overwrites on `B`."""
    return (
        f"{ON_THE_VMS}(read for this plan, not hashed, #1163): this rollout also overwrites, on "
        f"the row read: `multi-party` off → on on {B} (recorded `on`). To keep a VM's own value, "
        f"name it for its row after this rollout: `!rollout {release} {B} multi-party=off`."
    )


async def said(t: Talk, slug: str) -> list[str]:
    """`!status slug`'s lines on what the VM runs with."""
    return vm_notes(await whole(t.user, await t.ask(f"!status {slug}", STATUS_ANSWER,
                                                    within=PLAN_S)))  # fmt: skip


async def says(t: Talk, slug: str, line: str) -> list[str]:
    """`said`, once its first line is `line`: a bridge that starts isn't active at once, and is
    not compared until it is."""
    deadline = settle.clock() + READY_S
    while True:
        last = await said(t, slug)
        if last[:1] == [line]:
            return last
        assert settle.clock() < deadline, f"!status {slug} never said {line!r}: {last}"
        await settle.sleep(10)


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A34")
@requires("launched", "provisioned", "rolled_out")
async def test_a34_a_setting_changed_on_a_vm_is_said(scenario, tester, rigged, server, aws, nonce):
    t = talk(tester, rigged, E2E.name, f"e2e-A34-{nonce}")
    was, edited = vm_state(aws, B), False
    try:
        await room_for(t, aws, running=(B,), stopped=(A,))
        ip = ip_of(server, B)
        await ssh_answers(server, ip)
        assert await says(t, B, AGREES) == [AGREES]
        edited = True
        done = on_vm(server, ip, *AS_AGENT)
        assert done.ok, f"the edit: exit {done.returncode}: {done.stderr.strip()[-200:]}"
        lines = await said(t, B)
        assert lines[0] == AGREES and lines[1].startswith(WAITING), lines
        done = on_vm(server, ip, *RESTART)
        assert done.ok, f"the restart: exit {done.returncode}: {done.stderr.strip()[-200:]}"
        started = settle.clock()
        assert await says(t, B, DIFFERS) == [DIFFERS]
        scenario.timing("a restarted bridge's settings in !status", settle.clock() - started)
        plan, _ = await t.run(f"!rollout {rigged.release} {B}", phrase=False)
        notes = plan.text.splitlines()
        at = next(n for n, line in enumerate(notes) if line.startswith(SETTINGS))
        assert "no change on any row from the record" in notes[at], notes[at]
        assert notes[at + 1] == overwrites(rigged.release), notes[at + 1]
        assert await says(t, B, AGREES) == [AGREES]
        edited = False
        assert await said(t, A) == [UNREAD]
    finally:
        problems: list[str] = []
        try:
            if edited:  # its config written anew, and its bridge restarted on it
                await t.run(f"!rollout {rigged.release} {B}", phrase=False)
        except (Exception, pytest.fail.Exception) as exc:
            problems.append(f"{B}'s config: {failed_with(exc)}")
        finally:
            await as_found(t, aws, B, was, problems, A34_LEFT)
