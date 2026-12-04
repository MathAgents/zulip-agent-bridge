"""A29, admin.toml's `files_host_url` set from Zulip (docs/ADMIN.md §2.11, §7; #1142):
`!set-server` on `Workshop admin · test`, as `zab-tester`, the rig's global admin and deployer.

It needs no other scenario and no files host: it sets `PLACEHOLDER`, an address under `.invalid`
(RFC 6761), which never answers, so `!version` reads `files host: no answer`, as on a server
before its files host's bootstrap (A28 sets a test files host's, by file). It reads the server's
admin.toml first, and installs it again without a `files_host_url` if it has one (an A28 cut
short) and restarts the bots; either way it waits until the global admin bot, the only one it
talks to, answers before its first command, since the scenario before it may have just
restarted the bots: A16's cleanup did, and a command posted before a bot registers its queue is
never read (#1169). Its `finally` puts the server's admin.toml back and restarts them.

1. **Refused, with nothing to approve:** another key (`console_url=`), named alone; an address
   with a user and a password, never shown; `files_host_url=none` on a file that has none.
2. **`!version`** has no files-host line.
3. **`files_host_url=<PLACEHOLDER>`:** the plan, in the deploy class with no phrase, shows the
   line old and new; approved, its result ends with the config helper's line; the bots restart,
   and `!version` then reads `files host: no answer`. `admin.toml.bak` is the file before, and
   the new file differs from it by that one line; the helper's record and the audit chain's
   `config` record name the plan and the key, old and new.
4. **`files_host_url=none`,** approved: `!version` has no files-host line again, and admin.toml
   is the file before step 3, byte for byte.
"""

from __future__ import annotations

import json
import re

import pytest

from e2e.admin.harness.chat import Refused, Talk, whole
from e2e.admin.test_scenarios_2_bot import ready, records, restart, talk

ETC = "/etc/zab-admin/admin.toml"
#: A files host that never answers: `.invalid` never resolves (RFC 6761).
PLACEHOLDER = "https://files-a29.invalid"
_FILES_LINE = re.compile(r"(?m)^files_host_url = .*\n")


async def refused_at_once(admins: Talk, command: str, why: str) -> str:
    with pytest.raises(Refused) as refused:
        await admins.request(command)
    said = await whole(admins.user, refused.value.message)
    assert said.startswith("❌") and why in said, said[:300]
    return said


async def version(admins: Talk, *, files_line: bool) -> str:
    """`!version`'s answer once the bots, restarted, show a files-host line, or none."""
    content = ""
    for _ in range(24):
        try:
            answer = await admins.ask("!version", r"^zab ", within=10)
        except TimeoutError:
            continue
        content = answer["content"]
        if ("\nfiles host: " in content) == files_line:
            return content
    raise AssertionError(f"!version, files_line={files_line}, never: {content[:400]}")


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A29")
async def test_a29_set_server(scenario, tester, rigged, server, nonce):
    admins = talk(tester, rigged, "global", f"e2e-A29-{nonce}")
    rig_toml = server.read(ETC)
    start = _FILES_LINE.sub("", rig_toml)
    try:
        if start != rig_toml:
            server.install_etc("admin.toml", start)
            await restart(server, admins)
        else:  # perhaps still restarting after the scenario before (module doc, #1169)
            await ready(admins)
        # 1. refused, with nothing to approve
        await refused_at_once(admins, f"!set-server console_url={PLACEHOLDER}",
                              "`console_url` is not a key `!set-server` sets")  # fmt: skip
        said = await refused_at_once(
            admins, "!set-server files_host_url=https://a29:s3cret@files-a29.invalid",
            "`files_host_url=` takes",
        )  # fmt: skip
        assert "s3cret" not in said
        await refused_at_once(admins, "!set-server files_host_url=none", "nothing to remove")
        # 2. no files-host line
        assert "\nfiles host: " not in await version(admins, files_line=False)
        # 3. set
        plan = await admins.request(f"!set-server files_host_url={PLACEHOLDER}")
        assert plan.workshop == "server" and plan.phrase == ""
        for line in ("- files_host_url: none", f'+ files_host_url = "{PLACEHOLDER}"',
                     "affects: !upgrade-files"):  # fmt: skip
            assert line in plan.text, f"the plan lacks {line!r}"
        before = server.read(ETC)
        _, text = await admins.approve(plan)
        assert text.startswith(f"✅ **{plan.id}**"), text.split("\n")[0]
        assert "admin.toml's files_host_url changed; admin.toml.bak kept" in text
        answer = await version(admins, files_line=True)
        assert "\nfiles host: no answer\n" in answer, answer[:400]
        assert server.read("/etc/zab-admin/admin.toml.bak") == before
        now = server.read(ETC)
        added = f'files_host_url = "{PLACEHOLDER}"\n'  # once, and the file else as it was
        assert now.count(added) == 1 and now.replace(added, "", 1) == before, now[:600]
        change = json.loads(server.read("/var/lib/zab-admin-config/changes.jsonl").splitlines()[-1])
        assert (change["event"], change["plan"]) == ("set-server", plan.id)
        assert change["changes"] == {"files_host_url": {"old": None, "new": PLACEHOLDER}}
        copied = [r["change"] for r in records(server)
                  if r["event"] == "config" and r["change"].get("plan") == plan.id]  # fmt: skip
        assert copied and copied[-1].get("changes") == change["changes"], copied[-1:]
        # 4. removed
        plan = await admins.request("!set-server files_host_url=none")
        for line in (f'- files_host_url = "{PLACEHOLDER}"', "+ files_host_url: none"):
            assert line in plan.text, f"the plan lacks {line!r}"
        _, text = await admins.approve(plan)
        assert text.startswith(f"✅ **{plan.id}**"), text.split("\n")[0]
        await version(admins, files_line=False)
        assert server.read(ETC) == before
    finally:
        server.install_etc("admin.toml", rig_toml)
        await restart(server, admins)
    scenario.notes.append(f"files_host_url set to {PLACEHOLDER} and removed, from Zulip")
