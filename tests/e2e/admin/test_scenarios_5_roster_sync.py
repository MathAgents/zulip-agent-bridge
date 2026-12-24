"""A22, the roster from the workshop's channel on the rig (docs/ADMIN.md §3.1a, §7; #627), on
`Workshop admin · e2e2`, whose participants' channel is `#zab-dev-participants-2` (`channel` in the
test admin.toml), with `zab-tester` and `zab-tester2` subscribed (the setup's `ZulipRig`).
`zab-tester2`, e2e2's organizer, sends every command, as ORGANIZERS §3.1 has an organizer send
it, and approves its own change plans.

- **The roster set aside.** e2e2's roster may hold `zab-test-c` (A18): A22 moves it aside, as root
  on the server, so that the sync starts from an empty roster, and puts it back in its `finally`,
  whatever happened (`SET_ASIDE`).
- **`!roster sync` adds a row** for `zab-tester2`, linked by its Zulip ID, and none for
  `zab-tester`: on the rig, the provisioner's key is `zab-tester`'s, and the sync leaves out the
  account it reads the channel with (a Moderator user, as `zab-provisioner` is). The plan names
  the row's slug, made from `zab-tester2`'s full name, which the rest of A22 takes from it.
- **Or `zab-tester2` is left out, then added** (#1534): when e2e's roster, read as root first,
  has a row with `zab-tester2`'s ID that is not excluded and records a VM (`zab-test-b`, launched
  by A4 and bound by A5, until A9 ends it), the first sync gives it no row: answered `☑`, its dry
  run with that row's `o` line, `1 with a VM elsewhere` and the nothing line of #1534. Then
  `!roster add zab-test-b`, approved, gives it the row the sync gave before, whose slug the
  plan's `roster add:` line names, and A22 goes on with it. Its note says which path ran: the
  rig's gate wants the second, so A4 and A5 run before it.
- **Repeatable:** a second sync has nothing to change: answered `☑`, a success, with no plan
  and no approval asked, and `!plan` reads it `unchanged` (#708).
- **A second row** (#1433): `EXTRA`, appended as zab-admin (`APPEND`), with no Zulip ID and an
  `example.invalid` address, so that no new Zulip user is needed for two rows.
- **`!roster remove`** of both rows in one plan (#1428), a line each in its dry run and in its
  result, one write; then a sync that doesn't add either back (nothing to change again, `☑`,
  its dry run listing both excluded); then **`!roster restore`** of both, in one plan.
- **`!roster rename`** to `RENAMED`; `!roster show RENAMED` shows it, with the same Zulip ID.
- **Someone who leaves:** `zab-tester2` unsubscribes itself; the next sync removes its row and
  `EXTRA`, which no subscriber matches, nothing being provisioned for either. `zab-tester`
  subscribes it again in the `finally`.

Nothing is provisioned for the rows, so no VM, bot, sandbox or repository is made, and nothing
is left but the roster's `.bak` (put back too, with the roster, `EXTRA` with it).
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from e2e.admin.harness import ending
from e2e.admin.harness.rig import E2E, E2E2
from e2e.admin.test_scenarios_2_bot import PROVISIONER_Q9, nothing_to_change, talk
from e2e.admin.test_scenarios_8_the_end import admin_json
from e2e.admin.test_scenarios_8_the_end_of_month import roster_text

#: The row's slug after `!roster rename`: never provisioned, so free again at each run.
RENAMED = "zab-test-sync"
HOME = f"/var/lib/zab-admin/ws/{E2E2.name}"
#: As root: e2e2's roster and its `.bak` set aside (`away`) and put back (`back`), A22's alone.
#: `away` refuses when an earlier set-aside is there (a run cut short before its `finally`),
#: rather than overwrite e2e2's own roster with that run's (review of #641, 6).
SET_ASIDE = r"""set -eu
d=/var/lib/zab-admin/ws/zab-admin-e2e2
case $1 in
  away) for f in roster.csv roster.csv.bak; do
          if [ -e "$d/$f.a22" ]; then
            echo "$d/$f.a22 exists: an earlier A22 was cut short; put it back by hand" >&2
            exit 3
          fi
        done
        for f in roster.csv roster.csv.bak; do
          if [ -e "$d/$f" ]; then mv -- "$d/$f" "$d/$f.a22"; fi
        done ;;
  back) for f in roster.csv roster.csv.bak; do
          rm -f -- "$d/$f"
          if [ -e "$d/$f.a22" ]; then mv -f -- "$d/$f.a22" "$d/$f"; fi
        done ;;
  *) exit 2 ;;
esac
"""
#: roster_sync.py's own line, under the bot's `☑` (#708).
NOTHING = "nothing to change: every subscriber has a row, and every row is theirs"
#: Its line when the only news is someone with a VM in another workshop (#1534).
NOTHING_LEFT_OUT = (
    "nothing to change: every subscriber has a row here or a VM in another workshop, and every "
    "row is theirs"
)
#: A22's second row (#1433), for `!roster remove` and `!roster restore` of two rows in one plan
#: each (#1428): never provisioned, so free again at each run, as `RENAMED` is.
EXTRA = "zab-test-sync2"
#: As zab-admin: `EXTRA` appended to e2e2's roster, after A22's second sync, the file replaced
#: whole, its mode kept, as A37's `EXCLUDE` edits zab-admin-e2e's. No `zulip_user_id`
#: and an `example.invalid` address, so no subscriber matches it and no Zulip user is needed:
#: the next sync not excluding it removes it, nothing being provisioned for it. It prints the
#: roster's slugs, in order.
APPEND = r"""
import contextlib, csv, json, os, sys, tempfile
(slug,) = sys.argv[1:]
if slug != "zab-test-sync2":
    sys.exit(2)
path = "/var/lib/zab-admin/ws/zab-admin-e2e2/roster.csv"
with open(path, newline="", encoding="utf-8-sig") as f:
    reader = csv.DictReader(f)
    fields, rows = list(reader.fieldnames), list(reader)
if "slug" not in fields or "email" not in fields:
    sys.exit("the roster has no slug or email column")
if any((r.get("slug") or "").strip() == slug for r in rows):
    sys.exit(f"{slug}: a row already")
row = dict.fromkeys(fields, "")
row.update(slug=slug, email=f"{slug}@example.invalid")
row["name" if "name" in fields else "first_name"] = "A22 second row"
rows.append(row)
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
print(json.dumps([r["slug"] for r in rows]))
"""


def edited(text: str, verb: str) -> list[str]:
    """The rows a `!roster remove` or `restore` plan or result names, in its order: each line
    `roster <verb>: <slug> (…` (`roster_sync.edit_row`)."""
    return re.findall(rf"^roster {verb}: ([a-z0-9-]+) \(", text, re.M)


def rows_of(server: Any) -> dict[str, dict[str, str]]:
    """e2e2's roster on the server, by slug. No file is an error too: it is read only after a
    sync or a `!roster add` wrote it, and one that loses its last row keeps its header (#1430)."""
    return ending.rows_by_slug(server.read(f"{HOME}/roster.csv"))


def vm_elsewhere(rows: Any, user_id: int) -> str:
    """The slug of the first of another workshop's `rows` that leaves `user_id` out of e2e2's
    sync (#1534, `roster_sync.vms_elsewhere`): with that Zulip ID, not excluded, and with an
    `ip` or an `instance`; "" for none."""
    for row in rows:
        cell = {
            k: (row.get(k) or "").strip() for k in ("zulip_user_id", "excluded", "ip", "instance")
        }
        if row.get("slug") and cell["zulip_user_id"] == str(user_id) and not cell["excluded"]:
            if cell["ip"] or cell["instance"]:
                return str(row["slug"])
    return ""


def left_out_line(slug: str, user_id: int) -> str:
    """The start of the sync's `o` line for `user_id`, left out by its row `slug` of e2e
    (`roster_sync.left_out_line`): the rest names the user and whether that row has an end."""
    return f"o {slug}  (Zulip user {user_id})  "


def added_by(plan_text: str, user_id: int, there: str) -> str:
    """The slug of the row `!roster add <there>`'s plan adds for `user_id`
    (`roster_sync.plan_add`), whose line says that its VM in e2e stays its own."""
    stays = re.escape(f"; their VM in {E2E.name} ({there}) stays theirs")
    found = re.search(rf"^roster add: \+ ([a-z0-9-]+)  \(Zulip user {user_id}\).*{stays}$",
                      plan_text, re.M)  # fmt: skip
    assert found, f"the plan adds no row for user {user_id}: {plan_text[:600]}"
    return found.group(1)


def added(plan_text: str, user_id: int) -> str:
    """The slug of the row the sync's plan adds for `user_id` (`roster_sync.render_sync`)."""
    found = re.search(rf"^\+ ([a-z0-9-]+)  \(Zulip user {user_id}\)", plan_text, re.M)
    assert found, f"the plan adds no row for user {user_id}: {plan_text[:600]}"
    return found.group(1)


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A22")
async def test_a22_the_roster_from_the_channel(scenario, tester, tester2, rigged, server, nonce):
    if not rigged.provisioner:
        pytest.skip(PROVISIONER_Q9)
    ids = rigged.ids()
    channel = E2E2.participants
    sid = ids.channels[channel]
    mine = talk(tester2, rigged, E2E2.name, f"e2e-A22-{nonce}")
    members = await tester.client.request("GET", f"streams/{sid}/members")
    if ids.tester2 not in members["subscribers"]:  # a run cut short left it out
        await tester.client.request("POST", "users/me/subscriptions",
                                    subscriptions=[{"name": channel}],
                                    principals=[ids.tester2])  # fmt: skip
    # e2e's roster (A2's; truly none when A22 runs alone): `zab-test-b`, `zab-tester2`'s once
    # A5 binds it, has a VM from A4 on (#1534)
    there = vm_elsewhere(ending.rows_by_slug(roster_text(server)).values(), ids.tester2)
    server.script(SET_ASIDE, "away", sudo=True)
    try:
        if there:  # its VM in e2e: left out, with an `o` line, and nothing to change; then added
            said = await nothing_to_change(mine, "!roster sync")
            assert left_out_line(there, ids.tester2) in said, said[:800]
            assert "0 unchanged, 1 with a VM elsewhere" in said and NOTHING_LEFT_OUT in said
            assert f"(user {ids.tester}), whose key reads it, gets no row" in said
            assert f"(Zulip user {ids.tester})" not in said, said[:800]
            plan = await mine.request(f"!roster add {there}")
            slug = added_by(plan.text, ids.tester2, there)
            path = f"{E2E.name}'s {there} has a VM: left out, then !roster add {there}: {slug}"
        else:  # the sync: a row for zab-tester2, by Zulip ID; none for zab-tester, the provisioner
            plan = await mine.request("!roster sync")
            slug = added(plan.text, ids.tester2)
            assert f"(user {ids.tester}), whose key reads it, gets no row" in plan.text
            assert f"(Zulip user {ids.tester})" not in plan.text
            assert "roster sync: 1 added, 0 renamed, 0 removed" in plan.text
            path = f"no VM of zab-tester2's elsewhere: {slug} added by the sync"
        scenario.notes.append(f"{plan.id}: {path}")
        _, text = await mine.approve(plan)
        assert text.startswith(f"✅ **{plan.id}**") and "written: " in text, text[:400]
        row = rows_of(server)[slug]
        name = (await tester2.me())["full_name"]
        assert (row["zulip_user_id"], row["name"]) == (str(ids.tester2), name)
        shown = await mine.ask(f"!roster show {slug}", r"zulip_user_id")
        assert f"zulip_user_id: {ids.tester2}" in shown["content"]
        # repeatable: nothing to change, a success with no plan (#708)
        said = await nothing_to_change(mine, "!roster sync")
        assert NOTHING in said and "❌" not in said, said[:600]
        # a second row, never provisioned (#1433), for the list form of #1428
        appended = admin_json(server, APPEND, EXTRA)
        assert appended == [slug, EXTRA], f"e2e2's roster after the append: {appended}"
        both = [slug, EXTRA]  # in roster order, as the plans name them
        # excluded, both in one plan: a later sync never adds either again
        plan = await mine.request(f"!roster remove {EXTRA} {slug}")
        assert plan.command == f"!roster remove {slug} {EXTRA}", plan.command
        assert edited(plan.text, "remove") == both and "dry run: nothing written" in plan.text, (
            plan.text[-600:]
        )
        _, text = await mine.approve(plan)
        assert text.startswith("✅ ") and edited(text, "remove") == both, text[:600]
        assert text.count("written: ") == 1, text[:600]  # one write of the roster, both rows
        assert [rows_of(server)[s]["excluded"] for s in both] == ["yes", "yes"]
        scenario.notes.append(f"{plan.id}: " + " | ".join(
            x for x in plan.text.splitlines() if x.startswith("roster remove: ")
        ))  # fmt: skip
        said = await nothing_to_change(mine, "!roster sync")
        assert NOTHING in said and "2 excluded" in said, said[:600]
        for s in both:
            assert f"x {s}: excluded (!roster remove)" in said, said[:600]
        assert list(rows_of(server)) == both
        listing = await mine.ask("!roster show", rf"^```|{slug}")
        cells = [x.split() for x in listing["content"].splitlines() if x.split()]
        marks = {words[0]: words[1:2] for words in cells}  # each line's slug: its next column
        for s in both:  # beside each slug (#1081), both rows (Codex round 2 on #1434)
            assert marks.get(s) == ["excluded"], listing["content"][:600]
        plan = await mine.request(f"!roster restore {slug} {EXTRA}")
        assert edited(plan.text, "restore") == both, plan.text[-600:]
        _, text = await mine.approve(plan)
        assert text.startswith("✅ ") and edited(text, "restore") == both, text[:600]
        assert text.count("written: ") == 1, text[:600]  # one write, as the remove's
        assert not any(rows_of(server)[s].get("excluded") for s in both), text[:400]
        scenario.notes.append(f"{plan.id}: " + " | ".join(
            x for x in plan.text.splitlines() if x.startswith("roster restore: ")
        ))  # fmt: skip
        # renamed: the same row, the same Zulip ID
        _, text = await mine.approve(await mine.request(f"!roster rename {slug} {RENAMED}"))
        assert text.startswith("✅ "), text[:400]
        renamed = rows_of(server)
        assert list(renamed) == [RENAMED, EXTRA], list(renamed)
        assert renamed[RENAMED]["zulip_user_id"] == str(ids.tester2)
        # gone from the channel, nothing provisioned: both rows go, EXTRA never matched
        await tester2.client.request("DELETE", "users/me/subscriptions", subscriptions=[channel])
        plan = await mine.request("!roster sync")
        for s in (RENAMED, EXTRA):
            gone = f"- {s}: not in the channel, and nothing is provisioned for it: removed"
            assert gone in plan.text, plan.text[-600:]
        assert "0 added, 0 renamed, 2 removed" in plan.text, plan.text[-600:]
        _, text = await mine.approve(plan)
        assert text.startswith("✅ ") and rows_of(server) == {}, text[:400]
        scenario.notes.append(
            f"{slug} added; {EXTRA} appended; both excluded and restored, one plan each; "
            f"{slug} renamed {RENAMED}; both removed"
        )
    finally:
        problems = []
        try:
            await tester.client.request("POST", "users/me/subscriptions",
                                        subscriptions=[{"name": channel}],
                                        principals=[ids.tester2])  # fmt: skip
        except Exception as exc:
            problems.append(f"zab-tester2 not subscribed again: {exc}")
        try:
            server.script(SET_ASIDE, "back", sudo=True)
        except Exception as exc:
            problems.append(f"e2e2's roster not put back: {exc}")
        assert not problems, "; ".join(problems)
