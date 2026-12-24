"""A28, the files host updated from Zulip (#993's design §7; docs/ADMIN.md §1.6, §7):
`!upgrade-files` on `Workshop admin · test`, as `zab-tester` (a global admin and a deployer),
against the rig's test files host (`harness/files_host.py`), which runs a release older than the
server's, bootstrapped with the README's own block.

It installs the server's admin.toml with `files_host_url`, restarts the bots, and puts both back
in its `finally`; the test host's `allowed_signers` too.

1. **Not the server's release:** the plan is refused, `is not the release this server runs`.
2. **An unknown signer:** the host's `allowed_signers` holds the rig's `unknown` key alone; the
   apply ends `refused`, the host still running its release; `allowed_signers` put back. The
   host's own record of the plan (`files_host.RECORDS`) gives the signature's reason
   (`files_host.signature_refused`), since a fetch that fails ends `refused` too (#1132).
3. **A run killed at its switch:** the helper's run is killed once its switch marker appears
   (`KILL_AT_THE_SWITCH`); the apply ends with the recovery's `rolled back: cut`, and the host
   runs its release, its status saying so. In practice the kill lands after both renames (they
   take microseconds; the watcher polls every 50 ms), so this is recovery's both-renames path;
   a kill between them is covered offline only (`test_adminserver_files_switch.py`).
4. **A good rc:** the apply ends `done: the files host runs <release>`; `!version` says `· up
   to date`; the audit chain has its `files_upgrade` record, with the server's `files_tree`.

**Its preconditions**, checked before it changes anything, or A28 skips, saying so:
- the public release repository (`ZAB_ADMIN_E2E_PUBLIC_RELEASE_REPO`), which the host fetches
  from, has a tag of the server's release, naming the commit its deploy record names
  (`files_host.public_tag_commit`). A10b's good rc alone puts it there (A10 deploys from the
  private repository), so A28 runs after a passing A10b: `A10,A10b,A28` (#1132);
- the test host runs an older files_tree than the server's release. One that runs it already
  (after a passing A28) has nothing to take at this commit: the skip says what to select
  instead (`taken_already`, #1430).

It runs before A12's secret sweep (`test_scenarios_9_checks.py`, by file name), which reads
where its plans' outputs land: the audit chain, `runs/` and the channels' messages (#1128's
review, B3). The request it serves, withdrawn at each apply's end, names no secret.
It uses the global bot and the server alone, so no other `test_scenarios_8_*` scenario depends
on it, nor it on them.

**Not here yet:** an rc that fails its selftest after the switch, rolled back. It needs a signed
release whose selftest fails on the switched host only, which the rig can't make yet; the
offline suite covers that path (`tests/workshop/test_adminserver_files_switch.py`).
"""

from __future__ import annotations

import asyncio
import json
from urllib.parse import urlsplit

import pytest

from e2e.admin.harness import files_host as fh
from e2e.admin.harness.chat import Refused, whole
from e2e.admin.harness.server import Server
from e2e.admin.test_scenarios_2_bot import records, restart, talk
from e2e.harness.vm import Vm

ETC = "/etc/zab-admin/admin.toml"
DEPLOYS = "/opt/zab-admin/deploys.jsonl"
#: Root's answer whether each file is there, `there` or `none`, as the bootstrap's block asks:
#: a connection or a sudo that fails gives neither, and is no answer (#1149).
THERE = 'for f; do if test -e "$f"; then echo there; else echo none; fi; done'
#: The helper's units, which the bootstrap's step 5 installs: a host with none of them, nor a
#: status, was never bootstrapped.
UPDATE_UNITS = ("/etc/systemd/system/zab-files-update.service",
                "/etc/systemd/system/zab-files-update.timer")  # fmt: skip
#: How a candidate rc says that its first install runs in a unit of its own, which the
#: bootstrap's block asks before it installs: an rc from before #1148 (v0.2.24rc22, for one)
#: has no `--unit`, and the block refuses it (#1155's Codex review, P3).
FIRST_UNIT = (
    "`python3 workshop/adminserver/files-host/first.py --unit` in its checkout, which must "
    "print zab-files-first-install"
)


def taken_already(release: str, tree: str) -> str:
    """Why A28 can't run against a test host on the server's own files_tree, what a run that
    was to have it selects instead (#1430), and how it can run (#1128's re-review, a: its step 2
    would be `☑ nothing to change`)."""
    return (
        f"the test files host runs {release}'s files_tree already, {tree}, and every rc of one "
        "commit has the same, so no selection runs A28 at this commit: run A10,A10b without "
        "it, and say on the pull request that it didn't run (AGENTS.md §4.3, item 4). It runs, "
        "with A10,A10b,A28, at a commit whose files-host paths differ from the host's "
        "(tests/e2e/admin/harness/files_host.py, its module doc: A28 after it); or on a host "
        "reset to one without the helper and first-installed on, with the bootstrap's block, an "
        "rc of an earlier commit whose files-host paths differ and whose first install runs in "
        f"its unit, as {FIRST_UNIT} says: check both before the reset"
    )


def server_release(server) -> tuple[str, str, str]:
    """The release the server runs, its files_tree and its commit, from its deploy record."""
    version = server.running()
    assert version, "the server runs no release"
    tree = commit = ""
    for line in server.read(DEPLOYS).splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if record.get("version") == version and record.get("event") in ("bootstrap", "upgrade"):
            tree, commit = record.get("files_tree", ""), record.get("commit", "")
    return version, tree, commit


def host_status(host: Server) -> tuple[str, str]:
    return fh.phase(host.run(["sudo", "cat", fh.STATUS], check=False).stdout)


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A28")
async def test_a28_upgrade_files(scenario, tester, rigged, server, admin_rig, nonce):
    found = fh.settings()
    if found is None:
        pytest.skip(f"no test files host: set {', '.join(fh.ENVS)} (harness/files_host.py)")
    host = Server(found.ip, admin_rig)
    host.vm = Vm(found.ip, key=admin_rig.ssh_key, known_hosts=found.known_hosts)  # its own key
    admins = talk(tester, rigged, "global", f"e2e-A28-{nonce}")
    release, tree, commit = server_release(server)
    assert tree, "the server's deploy record names no files_tree: a release from #993 first"
    assert commit, f"the server's deploy record of {release} names no commit"
    if urlsplit(found.request_url).hostname != rigged.ip:
        pytest.skip(f"{fh.ENVS[3]} names another host than the rig's server, {rigged.ip}")
    # the host fetches the server's release from the public test repository, which A10b's
    # good rc alone reaches (A10 deploys from the private one): checked before any change
    public = fh.public_repo(optional=True)  # a value it refuses fails A28 (review, N1)
    if not public:
        pytest.skip("no public release repository for the test host to fetch from: set "
                    "ZAB_ADMIN_E2E_PUBLIC_RELEASE_REPO")  # fmt: skip
    tagged = fh.public_tag_commit(public, release)
    if tagged != commit:
        pytest.skip(
            f"{public} has {'another commit for ' if tagged else 'no tag '}{release}, the "
            f"server's release (commit {commit}): A10b's good rc publishes it there; run "
            "A10,A10b,A28"
        )
    if server.run(["sudo", "test", "-e", fh.REQUEST_SERVED], check=False).ok:  # review 3, n4
        pytest.skip(
            f"a request is served already ({fh.REQUEST_SERVED}): another plan's, or one a "
            "killed apply left, which the test host would read; wait for it to expire, or "
            "remove it, then run A28"
        )
    host.script(fh.STOP_EARLIER, sudo=True, check=False)  # an earlier A28's killer (n3)
    # #1149: a host only reset, never bootstrapped (neither the helper's units nor its status),
    # is a skip; a host that can't be asked (ssh, sudo) fails here with its own words, and so
    # does one with some of them and not all, a broken install, which names what is missing
    # (Codex's reviews of #1155, rounds 1, 2 and 4)
    paths = (*UPDATE_UNITS, fh.STATUS)
    there = host.script(THERE, *paths, sudo=True, check=False)
    answers = there.stdout.split()
    assert len(answers) == len(paths) and set(answers) <= {"there", "none"}, (
        f"the test files host can't be asked: {there}")  # fmt: skip
    if set(answers) == {"none"}:
        pytest.skip(
            "no update helper on the test files host (neither its units nor its status): "
            f"bootstrap it first, with an rc whose files_tree isn't {tree}, this run's: one of "
            "an earlier commit whose files-host paths differ, since every rc of one commit has "
            f"the same; and one whose first install runs in its unit, as {FIRST_UNIT} says. "
            "Check both before the paste (tests/e2e/admin/harness/files_host.py, its module "
            "doc: A test host without the helper, A28 after it), then run A10,A10b,A28"
        )
    missing = [path for path, said in zip(paths, answers, strict=True) if said == "none"]
    # a first install's status and none of the helper's units: a paste of the bootstrap's block
    # that didn't reach its step 5, which installs them; unfinished, not broken (#1155's
    # review, N5)
    unfinished = answers[-1] == "there" and set(answers[:-1]) == {"none"}
    assert not missing, (
        "the test files host's bootstrap is unfinished: its first install wrote a status, and "
        "no paste of the block has reached its step 5, which installs the helper's units: paste "
        "it again (harness/files_host.py), then run A28"
        if unfinished
        else f"the test files host's update helper isn't whole: no {', '.join(missing)}"
    )
    shown = host.run(["sudo", "cat", fh.STATUS])
    if fh.running_tree(shown.stdout) == tree:
        pytest.skip(taken_already(release, tree))
    rig_toml = server.read(ETC)
    unknown = (admin_rig.keys / "unknown.pub").read_text()
    try:
        # the plain-http site, for this run alone: every deploy rewrites the Caddyfile (B1)
        site = fh.RIG_HTTP_SITE.replace("ADDRESS", rigged.ip)
        installed = server.script(fh.INSTALL_HTTP_SITE, sudo=True, input=site, check=False)
        assert installed.ok, installed.stdout + installed.stderr
        asked = host.script(fh.REQUEST_PROBE, found.request_url, check=False).stdout.strip()
        if asked != "404":
            pytest.skip(
                f"the test files host reads {found.request_url} as {asked or 'nothing'}, not "
                "404: the rig server's security group must admit TCP 80 from it"
            )
        server.install_etc("admin.toml", fh.with_files_host(rig_toml, found.url))
        await restart(server, admins)
        # 1. not the server's release
        with pytest.raises(Refused) as refused:
            await admins.request("!upgrade-files v0.0.1rc1")
        said = await whole(tester, refused.value.message)
        assert "is not the release this server runs" in said, said[:400]
        # 2. an unknown signer: refused by the host, which runs its release still
        line = f'zab-admin-e2e@example.org namespaces="git" {unknown.strip()}\n'
        host.script(fh.SIGNERS_ASIDE, sudo=True, input=line)
        try:
            plan = await admins.request(f"!upgrade-files {release}")
            _, text = await admins.approve(plan)
            assert text.startswith(f"❌ **{plan.id}**") and "refused" in text, text[:600]
            assert host_status(host) == (plan.id, "refused")
            # the signature's refusal, not one before it (a failed fetch ends `refused` too):
            # its words are in the host's record, which the admin server never reads (#1132)
            said = fh.plan_record(host.run(["sudo", "cat", fh.RECORDS]).stdout, plan.id)
            assert fh.signature_refused(said, release), f"refused for another reason: {said}"
        finally:
            host.script(fh.SIGNERS_BACK, sudo=True)
        # 3. a run killed at its switch: the next run's recovery puts it right
        plan = await admins.request(f"!upgrade-files {release}")
        stop = f"/run/zab-a28-stop-{nonce}"
        kill = asyncio.to_thread(host.script, fh.KILL_AT_THE_SWITCH, "1500", stop, fh.MARKER,
                                 sudo=True, timeout=1600, check=False)  # fmt: skip
        killer = asyncio.create_task(kill)
        try:
            _, text = await admins.approve(plan)
        finally:  # whatever happened: nothing left armed on the host, nor a thread (Codex)
            await asyncio.to_thread(host.script, fh.STOP_KILLER, stop, sudo=True, check=False)
            killed = await killer  # ends within one of its 50 ms polls
            host.script(fh.CLEAN_KILLER, stop, sudo=True, check=False)
        assert "killed" in killed.stdout, killed.stdout + killed.stderr
        assert text.startswith(f"❌ **{plan.id}**"), text[:600]
        assert "rolled back: cut" in text, text[:600]  # the marker was there (N1)
        assert host_status(host)[1] == "rolled back: cut"
        # 4. a good rc
        plan = await admins.request(f"!upgrade-files {release}")
        assert release in plan.text and tree in plan.text
        _, text = await admins.approve(plan)
        assert text.startswith(f"✅ **{plan.id}**"), text[:600]
        assert f"done: the files host runs {release}" in text
        answer = await admins.ask("!version", r"^zab ", within=30)
        assert "· up to date" in answer["content"], answer["content"][:400]
        copies = [r for r in records(server) if r.get("event") == "files_upgrade"]
        assert any(r["status"]["plan"] == plan.id and r["status"]["files_tree"] == tree
                   for r in copies), copies[-3:]  # fmt: skip
    finally:
        restored = server.script(fh.RESTORE_CADDYFILE, sudo=True, check=False)
        server.install_etc("admin.toml", rig_toml)
        await restart(server, admins)
        assert restored.ok, restored.stdout + restored.stderr
    scenario.notes.append(f"the test files host {found.name} took {release} (files_tree {tree})")
