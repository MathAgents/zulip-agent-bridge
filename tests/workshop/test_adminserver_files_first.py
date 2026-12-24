"""The files host's first install (`files-host/first.py`; #1139): a host whose running release
has no update helper, taken to a release by that release's own helper, with no request. Offline,
through `test_adminserver_files_update`'s `FilesHost` and `FakeHost` (its module doc says what
they stand for), on a host of v0.2.19's layout, as that release's README installs and updates
it: `REVISION`, `src`, `venv` and `workshop/files`, no `workshop/adminserver`; its unit; and
`.old`, the release before, which its own hand update left."""

import argparse
import dataclasses
import errno
import fcntl
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

import pytest
import upgrade_files

from workshop.test_adminserver_deploy import ROOT, _tools_missing, files_tree_of
from workshop.test_adminserver_deploy import index as index  # the fixtures
from workshop.test_adminserver_files_switch import (
    OLD_UNIT,
    _kill_switch_at,
    names,
    records,
    status,
    unit,
)
from workshop.test_adminserver_files_update import (
    NOW,
    SETTINGS,
    hostmod,
    refused,
    release,
    staged,
    switch,
    upd,
)
from workshop.test_adminserver_files_update import host as host
from zab.admin import fileshost

pytestmark = [
    pytest.mark.skipif(bool(_tools_missing()), reason=_tools_missing() or "ok"),
    pytest.mark.deploy_rig,  # root's code on the files host, under its Python 3.12 (#988)
]
SCRIPT = ROOT / "workshop/adminserver/files-host/first.py"
sys.modules.setdefault("update", upd)  # first.py's `import update`: the helper, loaded once
_SPEC = importlib.util.spec_from_file_location("files_host_first", SCRIPT)
first = importlib.util.module_from_spec(_SPEC)
sys.modules["files_host_first"] = first
_SPEC.loader.exec_module(first)

OLD_REVISION = "5" * 40
#: What the dry-run push said in the live trial, of a key GitHub doesn't know (git's exit 128).
REFUSED_KEY = ("git@github.com: Permission denied (publickey).\n"
               "fatal: Could not read from remote repository.")  # fmt: skip


def refuse_the_key(monkeypatch, said: str = REFUSED_KEY) -> None:
    """The push check's dry run fails, GitHub's or ssh's words being `said`: no local
    repository can say them, so the probe's git is stood in for, for that one command."""
    real = staged.probe_git

    def probe_git(system, probe, *args):
        if args[:2] == ("push", "--dry-run"):
            raise first.Refused(f"the share probe's git push failed (exit 128): {said}")
        return real(system, probe, *args)

    monkeypatch.setattr(first.staged, "probe_git", probe_git)


README = (ROOT / "workshop/files/README.md").read_text()
#: The README's `broken`: what a paste again mends, and the two states repaired by hand.
BROKEN_README = " ".join(README[README.index("\n**`broken`.** The helper couldn't") :
                                README.index("\n**Before you log out of A")].split())  # fmt: skip
OUT_OF_TRIES = f"the rollback failed {switch.ATTEMPTS} times: left for break-glass SSH"
LAYOUT = ["REVISION", "src", "venv", "workshop"]
BEFORE = "[Service]\nthe release before's\n"  # .old's saved unit, of the hand update before


def keypair(path, passphrase: str = "") -> None:
    """An ed25519 key at `path`, made here: one the selftest's user can load, or can't."""
    argv = ["ssh-keygen", "-q", "-t", "ed25519", "-N", passphrase, "-C", "t", "-f", str(path)]
    subprocess.run(argv, check=True)  # noqa: S603


@pytest.fixture(scope="module")
def selftest_key(tmp_path_factory) -> bytes:
    """The selftest's key, as the bootstrap's block makes one, once for the module."""
    key = tmp_path_factory.mktemp("selftest") / "id_ed25519"
    keypair(key)
    return key.read_bytes()


@pytest.fixture
def old(host, selftest_key):
    """`host` in v0.2.19's layout (module doc): v0.3.0 runs there, with no helper, and with no
    state directory of the helper's, which the update unit makes at its first start (#1144's
    Codex review: `FilesHost` makes one). What is left of `FilesHost`'s that such a host lacks
    is what the bootstrap's block makes before it runs first.py: the selftest's key, and
    `allowed_signers`."""
    shutil.rmtree(host.root / "var")
    key = host.root / "etc/zab-files/selftest/id_ed25519"  # a key, where `FilesHost` has a stand-in
    key.write_bytes(selftest_key)
    key.chmod(0o600)
    (host.running / "REVISION").write_text(OLD_REVISION + "\n")
    (host.running / "venv/bin").mkdir(parents=True)
    (host.running / "workshop/files").mkdir(parents=True)
    (host.running / "workshop/files/server.py").write_text("# v0.3.0's\n")
    # `.old` as production's is (#1146): the code of the release before, here
    # 0.2.17's, older than first.py's floor, which the last update by hand kept for its
    # rollback, with the unit it saved there. The switch removes it; the floor never reads it.
    before = host.root / "opt/zab-files.old"
    (before / "src/zab").mkdir(parents=True)
    (before / "src/zab/__init__.py").write_text('__version__ = "0.2.17"\n')
    (before / "REVISION").write_text("4" * 40 + "\n")
    (before / "venv/bin").mkdir(parents=True)
    (before / "workshop/files").mkdir(parents=True)
    (before / "zab-files.service.installed").write_text(BEFORE)
    return host


def tag_id(host, name: str) -> str:
    return host.rig.git("rev-parse", f"refs/tags/{name}")


def install(host, name: str = "v0.3.1", *, tag: str = "", settings=SETTINGS, paths=None) -> dict:
    """The first install of `name`, as the block asks for it: with the tag object it verified."""
    return first.first(
        paths or host.paths, host.system, settings, name, tag or tag_id(host, name), NOW
    )


def serves_the_old_release(host) -> None:
    """What ran before, as it was, with its unit (and that unit's copy, once a switch saved
    it there)."""
    assert [n for n in names(host.running) if n != "zab-files.service.installed"] == LAYOUT
    assert (host.running / "REVISION").read_text() == OLD_REVISION + "\n"
    assert (host.running / "src/zab/__init__.py").read_text() == '__version__ = "0.3.0"\n'
    assert unit(host) == OLD_UNIT and host.system.active["zab-files"]


def nothing_changed(host) -> None:
    """A refusal before the staging: no `.new`, the release before's `.old` still there, no
    unit of the staged server, nothing restarted."""
    serves_the_old_release(host)
    assert not host.staged.exists() and host.system.units == []
    assert (host.root / "opt/zab-files.old/zab-files.service.installed").read_text() == BEFORE


def test_a_host_without_the_helper_is_taken_to_the_release(old, tmp_path, monkeypatch, capsys):
    """Staged, checked and switched by the release's own helper, as an in-band update: every
    staged check, the switch, the checks after it, the first checks. What it records is what
    the admin server reads after: the release, its commit and its files_tree, so that `!version`
    says `up to date` and `!upgrade-files` of that release has nothing to change."""
    found = install(old)
    assert (found["ok"], found["phase"], found["message"]) == (True, "done", "switched and checked")
    commit, tree = old.rig.git("rev-parse", "v0.3.1^{commit}"), files_tree_of(old.rig, "v0.3.1")
    assert (found["release"], found["from"], found["commit"]) == ("v0.3.1", "v0.3.0", commit)
    helper = old.running / "workshop/adminserver/files-host"
    assert (helper / "update.py").is_file() and (helper / "first.py").is_file()
    assert (old.running / "REVISION").read_text() == commit + "\n"
    assert (old.running / "FILES_TREE").read_text() == tree + "\n"
    before = old.root / "opt/zab-files.old"  # what ran, kept for a rollback, with its unit
    assert names(before) == [*LAYOUT, "zab-files.service.installed"]
    assert (before / "zab-files.service.installed").read_text() == OLD_UNIT
    # and no longer production's `.old` of before, 0.2.17's code, which the switch removed
    assert (before / "src/zab/__init__.py").read_text() == '__version__ = "0.3.0"\n'
    assert (before / "REVISION").read_text() == OLD_REVISION + "\n"
    assert unit(old) == (ROOT / staged.UNIT_FILE).read_text()
    ran = [call[0] for call in old.system.calls]
    for check in ("the venv", "pip's install of requirements.txt", "the import check",
                  "the gone check's copy"):  # fmt: skip
        assert ran.count(check) == 1, check
    assert ran.count("the selftest") == 2  # the staged server's, then the switched one's
    assert ran.count("the share probe's git push") == 3  # the push check; the share, deleted
    assert len(found["first_checks"]) == 2
    said = status(old)
    runs = {"release": "v0.3.1", "commit": commit, "files_tree": tree}
    assert said == {"version": 1, "plan": "", "phase": "done", "updated": said["updated"],
                    "running": runs}  # fmt: skip
    (line,) = records(old)
    assert (line["plan"], line["phase"], line["release"], line["from"], line["files_tree"]) == (
        "", "done", "v0.3.1", "v0.3.0", tree)  # fmt: skip
    phases = [line.removeprefix(first.SAID + " ") for line in capsys.readouterr().err.splitlines()]
    assert phases == ["staging", "testing the staged release", "switching", upd.switch.CHECKED]
    # what the admin server reads of it (#1139): !version, and !upgrade-files' plan
    body = (old.root / "var/lib/zab-files-update/status/status.json").read_bytes()
    assert fileshost.line(fileshost.parse(body), tree) == (
        f"files host: zab v0.3.1+{commit[:12]} · up to date")  # fmt: skip
    opt = tmp_path / "admin"
    (opt / "releases/v0.3.1").mkdir(parents=True)
    (opt / "current").symlink_to(opt / "releases/v0.3.1")
    record = {"event": "upgrade", "version": "v0.3.1", "commit": commit, "files_tree": tree}
    (opt / "deploys.jsonl").write_text(json.dumps(record) + "\n")
    monkeypatch.setattr(upgrade_files, "_get", lambda url: (200, body))
    args = argparse.Namespace(release="v0.3.1", opt=str(opt), files_url="https://files.example.org")
    assert upgrade_files.plan(args) == upgrade_files.NOTHING


def renamed(host) -> None:
    host.rig.git("update-ref", "refs/tags/v0.3.2", tag_id(host, "v0.3.1"))


@pytest.mark.parametrize(
    ("make", "name", "text"),
    [
        (lambda h: release(h.rig, "v0.3.2", signer="light"), "v0.3.2", "a lightweight tag"),
        (lambda h: release(h.rig, "v0.3.2", signer=None), "v0.3.2", "not signed with an SSH key"),
        (lambda h: release(h.rig, "v0.3.2", signer="mallory"), "v0.3.2", "not signed by a key in"),
        (renamed, "v0.3.2", "refs/tags/v0.3.2 holds a tag object named otherwise"),
        (lambda h: release(h.rig, "v0.3.2rc1"), "v0.3.2rc1",
         'a release candidate, and update.toml has release = "final"'),
        (lambda h: release(h.rig, "v0.3.2", edit=lambda repo: h.rig.write_pyproject("9.9.9")),
         "v0.3.2", "pyproject.toml has another version"),
        (lambda h: None, "v0.3.9", "the fetch of v0.3.9 from"),
    ],
)  # fmt: skip
def test_a_tag_that_doesnt_verify_is_refused_with_nothing_changed(old, make, name, text):
    """Checks 6 and 7, the helper's own (`tagcheck.verify`), whatever the block verified
    before it: a lightweight tag, an unsigned one, another signer's, a ref renamed, another
    kind, a pyproject.toml of another version, a tag the repository lacks."""
    make(old)
    found = install(old, name, tag="1" * 40)
    refused(found, text)
    assert found["phase"] == "refused"
    nothing_changed(old)
    assert (status(old)["plan"], status(old)["phase"]) == ("", "refused")
    assert text in records(old)[-1]["message"]


def test_a_tag_other_than_the_one_the_block_verified_is_refused(old):
    """Check 8: the helper that installs is of the tag it installs. v0.3.1 verifies, signed and
    named; the block verified another object."""
    refused(install(old, tag="1" * 40), f"v0.3.1 is tag {tag_id(old, 'v0.3.1')}, not {'1' * 40}")
    nothing_changed(old)


@pytest.mark.parametrize("runs", ["0.2.17", "0.2.18rc1"])
def test_a_release_before_the_floor_is_refused(old, runs):
    """A rollback to a release whose server doesn't name its organization would end broken.
    A candidate of the floor's release comes before it."""
    (old.running / "src/zab/__init__.py").write_text(f'__version__ = "{runs}"\n')
    with pytest.raises(
        first.Refused, match=rf"v{re.escape(runs)} runs, a release before v0\.2\.18"
    ):
        install(old)
    assert not old.staged.exists() and old.system.units == [] and records(old) == []


def test_a_host_at_the_floor_itself_is_taken(old):
    """The fresh review of #1144, N5: the floor is the first release a first install takes, and
    a host that runs exactly it is installed (`<`, which `<=` would have refused)."""
    (old.running / "src/zab/__init__.py").write_text(f'__version__ = "{first.FLOOR[1:]}"\n')
    found = install(old)
    assert (found["ok"], found["phase"], found["from"]) == (True, "done", first.FLOOR), found


#: What a dry-run push that fails says, and whether it is a refusal of the key (`NoPush`, the
#: block's exit 3, "add the key"). The first as the live trial saw it. A deploy key without
#: write access was not tried, and GitHub documents no words for it: the ones commonly
#: reported are an ordinary refusal here, as any failure that says nothing of a key to add.
PUSHES = [
    (REFUSED_KEY, True),
    ("ERROR: The key you are authenticating with has been marked as read only.", False),
    ("ssh: Could not resolve hostname github.com: Temporary failure in name resolution", False),
    ("ssh: connect to host github.com port 22: Connection timed out", False),
    ("Host key verification failed.", False),
]


@pytest.mark.parametrize(("said", "the_key"), PUSHES)
def test_only_a_refusal_of_the_key_asks_for_the_key(old, monkeypatch, capfd, said, the_key):
    """#1144's Codex review, round 6: every failure of the dry-run push was `NoPush`, exit 3,
    at which the block prints the key and says to add it; also a name that didn't resolve, a
    timeout or a host key that wasn't GitHub's, where the key may be the right one already.
    Exit 3 is for ssh's words of a refused key alone; anything else is a refusal as any
    other, exit 1, with what failed. Nothing is tried either way."""
    refuse_the_key(monkeypatch, said + "\nfatal: Could not read from remote repository.")
    assert run_main(old, monkeypatch) == (first.NO_PUSH if the_key else 1)
    line = capfd.readouterr().err
    assert said in line  # git's own words, whole
    yet = "the selftest's key can't push to Example/zab-scratch yet: "
    tried = "the selftest's key couldn't be tried on Example/zab-scratch: "
    assert line.startswith(f"{first.SAID} {yet if the_key else tried}")
    nothing_changed(old)
    assert not (old.root / "var/lib/zab-files-update/status").exists() and records(old) == []


@pytest.mark.parametrize(
    ("how", "said"),
    [
        pytest.param(
            "unreadable",
            "Permission denied",
            marks=pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 0000 file"),
        ),
        ("a passphrase", "incorrect passphrase supplied to decrypt private key"),
        ("too open", "bad permissions"),
        ("no key", "error in libcrypto"),
    ],
)
def test_a_key_its_own_user_cant_load_is_no_key_to_add(old, monkeypatch, capfd, how, said):
    """#1144's Codex review, round 7: an ssh that can't load the selftest's key offers none,
    and ends with the same `Permission denied (publickey)` as for a key GitHub doesn't know.
    That was exit 3, "add the key", for a key GitHub may hold already. Before `NoPush`, the
    key's own user loads it with no prompt (`ssh-keygen -y -P ''`): when it can't, exit 1,
    with ssh-keygen's words, and nothing printed of the key."""
    key = old.root / "etc/zab-files/selftest/id_ed25519"
    if how == "unreadable":
        key.chmod(0o000)
    elif how == "a passphrase":
        key.unlink()
        keypair(key, "a passphrase")
    elif how == "too open":
        key.chmod(0o644)
    else:
        key.write_text("a stand-in: no key\n")
    refuse_the_key(monkeypatch)  # ssh's last words, whatever it couldn't load
    try:
        assert run_main(old, monkeypatch) == 1
    finally:
        key.chmod(0o600)
    line = capfd.readouterr().err
    start = f"{first.SAID} zab-files-selftest can't load its own key, {key}, without a prompt: "
    assert line.startswith(start) and said in line, line
    assert "can't push to" not in line  # and nothing of the key, either half
    assert "ssh-ed25519 " not in line and "BEGIN OPENSSH PRIVATE KEY" not in line
    nothing_changed(old)
    (load,) = [call for call in old.system.calls if call[0] == "loading the selftest's key"]
    assert load[1] == ["/usr/bin/ssh-keygen", "-y", "-P", "", "-f", str(key)]
    assert load[2] == staged.SELFTEST_USER


def test_the_keys_load_is_of_the_file_ssh_is_given_within_30_seconds(old, monkeypatch):
    """#1144: the key's path is written once, in `staged`, for
    the ssh that offers it and for the load that asks whether it can: were they two, a load of
    another file would answer for the key ssh offers. And the load has a deadline of its own,
    where `System.run`'s is 300 s."""
    asked, real = [], old.system.run

    def run(argv, what, **more):
        asked.append((what, argv, more.get("timeout")))
        return real(argv, what, **more)

    monkeypatch.setattr(old.system, "run", run)
    refuse_the_key(monkeypatch)
    assert run_main(old, monkeypatch) == first.NO_PUSH
    key = staged.selftest_key(old.paths)
    assert key == f"{old.root}/etc/zab-files/selftest/id_ed25519"
    (load,) = [a for a in asked if a[0] == "loading the selftest's key"]
    assert load[1][-2:] == ["-f", key] and load[2] == 30
    for source in (SCRIPT, SCRIPT.with_name("staged.py")):
        assert source.read_text().count('selftest/id_ed25519"') == (source.name == "staged.py")


@pytest.mark.parametrize(
    ("runs", "code"),
    [("0.2.17", 1), ("0.2.18rc1", 1), ("0.2.18", 0), ("0.3.0", 0), ("", 1), ("0.2.x", 1),
     ("unreadable", 1), ("no tree", 0)],
)  # fmt: skip
def test_the_floor_alone_is_asked_of_the_installs_own_code(old, capfd, runs, code):
    """#1146: `--floor TREE` is the install's own check (`floor_check`, by `tagcheck.vkey`),
    for the block to ask before it changes anything, where a comparison of its own in shell
    would have to keep a candidate's suffix (0.2.18rc1 is before 0.2.18). It reads the tree's
    version file, and makes nothing. A tree whose release it can't tell (no version file, one
    that names none, one it can't read) is no release a first install takes: refused, with
    why. No tree at all, which a first install cut between its switch's renames leaves, is
    left to root's first install, which puts the release back before it asks again."""
    version = old.running / "src/zab/__init__.py"
    tree = old.running
    if runs == "unreadable":  # as a file this user can't open: a directory in its place
        version.unlink()
        version.mkdir()
    elif runs == "no tree":
        tree = old.root / "opt/zab-files.cut"
    elif runs:
        version.write_text(f'__version__ = "{runs}"\n')
    else:
        version.unlink()
    before = sorted(str(path) for path in old.root.rglob("*"))
    assert first.main(["--floor", str(tree)]) == code
    said = capfd.readouterr().err
    if runs in ("0.2.17", "0.2.18rc1"):  # releases, before the floor
        refusal = f"{first.SAID} v{runs} runs, a release before v0.2.18, whose rollback the"
        assert said.startswith(refusal) and said.count("\n") == 1, said
    elif code:
        assert said == f"{first.SAID} {version} names no release\n", said
    else:
        assert said == "", said
    assert sorted(str(path) for path in old.root.rglob("*")) == before  # no state, no lock


def test_a_push_that_fails_otherwise_stops_before_anything_is_tried(old, tmp_path):
    """The push check, as zab-files-selftest, with the ssh command of the selftest's own
    pushes: a scratch repository that isn't there is a refusal, with nothing fetched, staged
    or said, and no `NoPush`, since it says nothing of the key; one the key can push to gets
    no ref from the check."""
    nowhere = dataclasses.replace(old.paths, push_url=str(tmp_path / "none.git"))
    with pytest.raises(first.Refused, match="couldn't be tried on Example/zab-scratch: the") as e:
        install(old, paths=nowhere)
    assert not isinstance(e.value, first.NoPush)
    nothing_changed(old)
    assert not (old.root / "var/lib/zab-files-update/status").exists() and records(old) == []
    (push,) = [call for call in old.system.calls if call[0] == "the share probe's git push"]
    assert push[1][-4:-1] == ["--dry-run", "-q", nowhere.push_url]
    assert push[2] == staged.SELFTEST_USER and "IdentitiesOnly=yes" in push[3]["GIT_SSH_COMMAND"]
    first.push_check(old.paths, old.system, SETTINGS.scratch)
    assert old.system.git("for-each-ref") == ""  # it sent nothing


@pytest.mark.parametrize(
    ("part", "phase"),
    [
        ("start", "refused"), ("selftest", "refused"), ("gone", "refused"),
        ("recheck", "refused"),
        ("restart", "rolled back: the unit"), ("css-new", "rolled back: files.css"),
        ("rendering", "rolled back: the journal"),
        ("selftest-new", "rolled back: the selftest failed (exit 1)"),
    ],
)  # fmt: skip
def test_a_failure_leaves_the_old_release_serving_and_a_second_run_installs(old, part, phase):
    """A staged check that fails refuses, with the service untouched; a check after the switch
    that fails rolls back to the release before, which has no helper, with its unit. Either
    way the next run, once the cause is gone, installs the release."""
    old.system.fail.add(part)
    found = install(old)
    assert (found["ok"], found["phase"]) == (False, phase), found
    serves_the_old_release(old)
    assert status(old)["phase"] == phase and status(old)["running"]["release"] == "v0.3.0"
    assert (old.root / "opt/zab-files.failed").exists() is phase.startswith("rolled back")
    old.system.fail.clear()
    again = install(old)
    assert (again["ok"], again["phase"]) == (True, "done"), again
    assert status(old)["running"]["release"] == "v0.3.1"
    assert names(old.root / "opt/zab-files.old") == [*LAYOUT, "zab-files.service.installed"]
    assert not (old.root / "opt/zab-files.failed").exists()


def by_hand(host, said: list[str], commit: str) -> str:
    """The README's `broken`, as its reader applies it to first.py's last lines and to the
    host: the one of its two repairs by hand that the state is for, or `stop`. Only after the
    rollback's own last line, with its marker as shown, the two directories named and no
    other, the saved unit where it says, and, before a rename by hand, the attempted
    release's commit in `/opt/zab-files`."""
    opt, saved = host.root / "opt", "zab-files.service.installed"
    try:
        with open(switch._marker(host.paths), encoding="utf-8") as f:
            marker = json.load(f)
    except (OSError, ValueError):
        marker = {}
    shown = {"version": 1, "check": marker.get("check"), "attempts": switch.ATTEMPTS}
    if said[-2] != f"{first.SAID} {OUT_OF_TRIES}" or marker != shown:
        return "stop"
    if names(opt) == ["zab-files", "zab-files.failed"] and (opt / "zab-files" / saved).is_file():
        return "The release's own unit"
    before = (
        names(opt) == ["zab-files", "zab-files.old"] and (opt / "zab-files.old" / saved).is_file()
    )
    if before and (opt / "zab-files/REVISION").read_text() == commit + "\n":
        return "Rollback's first chain"
    return "stop"


def test_the_readmes_broken_names_what_a_paste_mends_and_the_states_repaired_by_hand():
    """#1146: what the next run mends is a paste again and no more;
    a repair by hand names its exact state (the line, the marker, the directories), and
    anything else is left alone. Each line of the helper's that the README quotes is one the
    helper says."""
    for words in (
        "**Paste again first.**",
        "three tries in all, the first in the run that began it. The paste after the third "
        f"changes nothing, and says `{OUT_OF_TRIES}`.",
        f"**By hand, after `the rollback failed {switch.ATTEMPTS} times` alone,** and only in "
        "one of the two states below.",
        f'# {{"version": {switch.MARKER_VERSION}, "check": "…", "attempts": {switch.ATTEMPTS}}}',
        "**`/opt/zab-files` and `/opt/zab-files.failed`, and no other,**",
        "**`/opt/zab-files` and `/opt/zab-files.old`, and no other;**",
        "**Anything else: stop, and change nothing.**",
        "move and delete nothing, remove no marker",
        # #1260 (#1243's Codex round 8): a try whose count isn't written (P2a), and the commit
        # of the release that failed, a first install's or an approved update's (P2b)
        "- a try counts only once the helper has written its count, before it moves anything: "
        '`sudo cat /var/lib/zab-files-update/rollback-pending; echo` shows it, `"attempts": '
        "n`. Where `/var` is on a full or read-only disk, that write fails, so the tries never "
        "reach the third",
        # #1295 (#1243's Codex, P2b): the count written, then /opt's or /etc's write refused
        "Where `/opt` or `/etc` is on another filesystem than `/var`, and that one is full or "
        "read-only, the count is written, and then the rollback's rename in `/opt` or its unit "
        "in `/etc/systemd/system` fails (#1295): at each paste whose run of the helper reaches "
        "the rollback, the same `the rollback failed: …` with the disk's error, but `attempts` "
        "one more each time, until `the rollback failed 3 times`. Each such paste spends a try.",
        # a paste that stops at its own write to /etc, before its run (#1305's Codex, round 3)
        "A paste that stops before that run, at a step of its own that writes to `/etc` "
        "(`/etc/zab-files`, at its steps 3 and 4), shows the disk's error there with the count "
        "unchanged, as above",
        "The sign is the disk's own error, `No space left on device` or `Read-only file system`, "
        "with the same `attempts` after each paste, wherever the error shows",
        "- in two pastes' same `the rollback failed: …`;",
        "with or without a `stopped:` after the error;",  # Codex round 2 on #1265, under set -e
        "`stopped: zab-files-update.service failed, and not for its request's URL`: `sudo "
        "journalctl -u zab-files-update -n 30 --no-pager` shows the error, in `the rollback "
        "failed: …` or in another line, such as one naming the helper's lock "
        "(`/var/lib/zab-files-update/lock`)",  # round 3: a read-only disk refuses the lock first
        "Then paste no more.",
        # the reviewer's N1 on #1265: no marker at all where the rollback couldn't start
        "Where that `sudo cat` says `No such file or directory`, there is no count: the rollback "
        "couldn't start at all (`the rollback couldn't start: OSError`), and the disk's error "
        "shows at the next paste",
        "The same line with the marker there is a cleanup that failed after it",  # Codex on #1265
        "`df -i /var/lib/zab-files-update /opt /etc/systemd/system` one out of inodes (`IUse%` "
        "at 100%",
        "`for d in /var/lib/zab-files-update /opt /etc/systemd/system; do findmnt -no "
        'TARGET,OPTIONS -T "$d"; done` a read-only one (`ro,…`)',
        # Codex round 1 on #1265: an update's failure, put right by hand, isn't tried again
        'At `"plan": "P-n"` there is no first install',
        "That update is not tried again, since the helper acts on a request once (`taken.jsonl`)",
        "a new `!upgrade-files` is a new try of the same release, whose checks must pass, so it "
        "fails the same way until that cause is put right",  # Codex round 4 on #1265
        "`sudo cat /opt/zab-files/REVISION` prints the commit of the release that failed: the "
        "rollback never made its first rename. Which release failed, the status says (`sudo "
        'grep -o \'"plan": "[^"]*"\' /var/lib/zab-files-update/status/status.json`)',
        'at `"plan": ""`, a first install, whose commit is this paste\'s line `ok: v… is tag … '
        'of commit …`; at `"plan": "P-n"`, the update that `!upgrade-files` plan approved',
        "whose commit is in that plan's line `the admin server runs v…: commit …`, in its plan",
    ):
        assert words in BROKEN_README, words
    assert '{"plan": "", "nonce": ""}' in SCRIPT.read_text()  # a first install's plan
    # the block's own stop at step 7, which the bullet quotes (Codex round 2 on #1265)
    assert "stop \"zab-files-update.service failed, and not for its request's URL" in README
    update = (SCRIPT.parent / "update.py").read_text()  # a request acts once, taken before
    assert "taken.jsonl" in update and "a request acts once" in update
    # the lock, opened read-write before any recovery, and an OSError said by its file name
    assert 'os.open(f"{paths.state}/lock", flags, 0o600)' in update
    assert "{exc.filename or 'a file'}: {exc.strerror}" in update
    request = argparse.Namespace(release="v0.3.1", files_url="https://files.example.test")
    host = {"plan": "", "phase": "ready", "release": "", "commit": "", "files_tree": ""}
    said = upgrade_files.describe(request, "c0" * 20, "f" * 64, host).split("\n")[1]
    assert said == f"the admin server runs v0.3.1: commit {'c0' * 20}, files_tree {'f' * 64}"
    helper = "".join((SCRIPT.parent / name).read_text() for name in ("switch.py", "update.py"))
    helper = re.sub(r'"\s*\n\s*f?"', "", helper)  # a message in two literals, as one
    for said in (
        "the next run puts it back", "the rollback couldn't start: ", "the rollback failed: ",
        "the release put back didn't restart", "is of version ",
        "don't say which of its steps it made", "has no saved unit: nothing to roll back to",
        "is missing, and no cut switch or rollback explains it",
        "the release before is back in place, but zab-files doesn't start",
        "the unit: not active", "files.css: no answer",
        "the directories are whole, and zab-files passed its checks",
    ):  # fmt: skip
        assert said in helper and said.strip() in BROKEN_README, said
    assert first.BROKEN.endswith("`broken`") and "Paste again: " in first.BROKEN
    assert "stop the same way" not in first.BROKEN and "three" not in first.BROKEN


@pytest.mark.parametrize("marker", ["switch-pending", "rollback-pending"])
def test_a_marker_this_release_doesnt_read_is_left_alone_as_the_readme_says(
    old, monkeypatch, capfd, marker
):
    """#1146: a marker of another version is broken at every
    paste, with nothing moved: a healthy release runs, and `.old` holds an older one, here
    0.2.17's, from the update by hand before. Both directories being there proves no rollback
    of the release attempted: the README's repair by hand is not for this state, which never
    reaches `failed 3 times`, and a rename there would put 0.2.17 over the release that runs."""
    state = old.root / "var/lib/zab-files-update"
    state.mkdir(parents=True)
    (state / marker).write_text('{"version": 2, "check": "x", "attempts": 3}')
    for _ in range(switch.ATTEMPTS + 1):
        assert run_main(old, monkeypatch) == 1
        said = capfd.readouterr().err.splitlines()
        assert f"{marker} is of version 2, not 1" in said[-2]
        assert said[-1] == f"{first.SAID} {first.BROKEN}"
        assert by_hand(old, said, old.rig.git("rev-parse", "v0.3.1^{commit}")) == "stop"
    nothing_changed(old)
    assert names(old.root / "opt") == ["zab-files", "zab-files.old"]
    assert (old.root / "opt/zab-files.old/src/zab/__init__.py").read_text() == (
        '__version__ = "0.2.17"\n')  # fmt: skip


def test_a_switch_broken_at_its_first_rename_is_put_back_by_a_paste_again(old, monkeypatch, capfd):
    """#1146: some broken ends are the next run's to mend, and the
    helper's own line says so. The first rename moved, and its directory couldn't be synced:
    `broken`, with `/opt/zab-files` gone. The line after it says to paste again, and the
    paste again undoes the switch, then installs."""
    real, failed = switch._sync, []

    def sync(directory):
        if not failed and not old.running.exists():  # just after the first rename
            failed.append(directory)
            raise OSError(errno.EIO, "Input/output error")
        real(directory)

    monkeypatch.setattr(switch, "_sync", sync)
    assert run_main(old, monkeypatch) == 1
    said = capfd.readouterr().err.splitlines()
    assert said[-2] == (f"{first.SAID} the switch's first rename moved, then failed "
                        "(Input/output error): the next run puts it back")  # fmt: skip
    assert said[-1] == f"{first.SAID} {first.BROKEN}"
    assert status(old)["phase"] == "broken" and not old.running.exists() and len(failed) == 1
    assert run_main(old, monkeypatch) == 0
    assert "no plan: a switch cut between its renames was undone" in capfd.readouterr().err
    assert status(old)["phase"] == "done" and status(old)["running"]["release"] == "v0.3.1"


def test_a_rollback_that_fails_is_broken(old):
    old.system.fail |= {"selftest-new", "rollback"}
    found = install(old)
    assert (found["ok"], found["phase"]) == (False, "broken"), found
    with pytest.raises(first.Refused, match="the release put back didn't restart"):
        install(old)  # the next run's recovery, still broken: nothing more is tried


def test_a_rollback_out_of_tries_is_repaired_as_the_readme_says(old, monkeypatch, capfd):
    """#1146: a rollback that restored the release before and couldn't restart
    it leaves `.failed` and no `.old`, and after its three tries its marker stops every paste.
    first.py says where the repair is, after the broken end and at each stop after it; the
    README's repair for that state (the service made to run and checked, then the two markers
    removed, by the names the helper gives them) moves nothing, and lets the next paste check
    the service itself, and install."""
    commit = old.rig.git("rev-parse", "v0.3.1^{commit}")
    old.system.fail |= {"selftest-new", "rollback"}
    assert run_main(old, monkeypatch, old.system.fail) == 1  # broken, in this run
    said = capfd.readouterr().err.splitlines()
    assert said[-1] == f"{first.SAID} {first.BROKEN}" and by_hand(old, said, commit) == "stop"
    for _ in range(switch.ATTEMPTS - 1):
        with pytest.raises(first.Refused, match="the release put back didn't restart"):
            install(old)
    assert run_main(old, monkeypatch, old.system.fail) == 1  # and out of tries
    said = capfd.readouterr().err.splitlines()
    assert said[-2:] == [f"{first.SAID} {OUT_OF_TRIES}", f"{first.SAID} {first.BROKEN}"]
    assert names(old.root / "opt") == ["zab-files", "zab-files.failed"]
    assert (old.running / "REVISION").read_text() == OLD_REVISION + "\n"  # the one before
    assert by_hand(old, said, commit) == "The release's own unit"
    assert "go on with *The release's own unit*, below." in BROKEN_README
    # the README's repair: its service, its checks, then the markers, in a block apart
    real = hostmod.Paths()
    blocks = re.findall(r"^```bash\n(.*?)^```$", README, re.S | re.M)
    (apart,) = [block for block in blocks if block.startswith(f"sudo rm -f {real.state}/")]
    assert "curl" not in apart and "journalctl" not in apart  # never pasted with the checks
    current = '"_SYSTEMD_INVOCATION_ID=$(systemctl show -p InvocationID --value zab-files)"'
    assert current in README  # with the checks: the service's current start alone
    # the markers in the README's order, as finish_rollback removes them: the switch's first,
    # and the rollback's only once the switch's is gone
    ours = {switch._switching(real): switch._switching(old.paths),
            switch._marker(real): switch._marker(old.paths)}  # fmt: skip
    line = apart.splitlines()[0]
    removed = re.findall(r"sudo rm -f (\S+)", line)
    assert removed == list(ours)  # both are there: the switch's it never ended, the rollback's
    assert line == f"sudo rm -f {removed[0]} && sudo rm -f {removed[1]}"
    # the first removal failing: the second isn't made, and the README's state is still there
    fails = 'sudo() { case "$*" in *switch-pending*) return 1 ;; esac; "$@"; }\n'
    body = fails + line.replace(removed[0], ours[removed[0]]).replace(removed[1], ours[removed[1]])
    done = subprocess.run(["/bin/bash", "-c", body], capture_output=True, check=False)  # noqa: S603
    assert done.returncode != 0 and all(os.path.exists(path) for path in ours.values())
    old.system.fail.clear()
    assert old.system.systemctl("restart", "zab-files")  # put right, and restarted, by hand
    os.unlink(ours[removed[0]])  # cut after the first: a state the README knows, again
    assert run_main(old, monkeypatch) == 1
    said = capfd.readouterr().err.splitlines()
    assert said[-2:] == [f"{first.SAID} {OUT_OF_TRIES}", f"{first.SAID} {first.BROKEN}"]
    assert by_hand(old, said, commit) == "The release's own unit"
    os.unlink(ours[removed[1]])
    assert run_main(old, monkeypatch) == 0
    said = capfd.readouterr().err
    assert "no plan: the directories are whole, and zab-files passed its checks" in said
    assert status(old)["phase"] == "done" and status(old)["running"]["release"] == "v0.3.1"


@pytest.mark.parametrize("marker", ["none", "switch-pending", "rollback-pending", "out of tries"])
def test_a_hand_update_on_a_marker_left_is_what_the_helpers_recovery_takes_back(old, marker):
    """#1146: why the route by hand on a bootstrapped host stops at a marker. A hand update as
    its steps 1, 3 and 6 make one (`.old` removed, the new tree staged in `.new`, the running
    unit saved beside the running code, the two renames), then the helper's next run, the
    timer's (`update.recover`). A `switch-pending`, or a `rollback-pending` with tries left, is
    taken for the helper's own switch or rollback, and the hand release goes to `.failed`; out
    of tries, the run is broken, and every run after it. With no marker, the hand release
    stays."""
    assert install(old)["phase"] == "done"  # a host whose helper installed what runs
    paths, opt = old.paths, old.root / "opt"
    if marker == "switch-pending":
        switch._mark(switch._switching(paths), {"step": "renames"})
    elif marker != "none":
        tries = switch.ATTEMPTS if marker == "out of tries" else 1
        switch._mark(switch._marker(paths), {"check": "the selftest failed", "attempts": tries})
    shutil.rmtree(opt / "zab-files.old")  # step 1
    hand = opt / "zab-files.new"  # step 3
    shutil.copytree(old.running, hand)
    (hand / "REVISION").write_text("7" * 40 + "\n")
    shutil.copy(old.root / "etc/systemd/system/zab-files.service",
                old.running / "zab-files.service.installed")  # step 6  # fmt: skip
    os.rename(old.running, opt / "zab-files.old")
    os.rename(hand, old.running)
    if marker == "out of tries":
        for _ in range(2):  # at every run
            with pytest.raises(switch.Broken, match="the rollback failed 3 times"):
                upd.recover(paths, old.system)
        assert (old.running / "REVISION").read_text() == "7" * 40 + "\n"
        return
    said = upd.recover(paths, old.system)
    if marker == "none":
        assert said == "" and (old.running / "REVISION").read_text() == "7" * 40 + "\n"
    else:
        assert said.startswith(
            (
                "a switch cut before its checks passed was rolled back",
                "a rollback cut before it was done was finished",
            )
        ), said
        assert (opt / "zab-files.failed/REVISION").read_text() == "7" * 40 + "\n"
        assert (old.running / "REVISION").read_text() != "7" * 40 + "\n"


@pytest.mark.parametrize("served", [False, True])
def test_after_a_change_by_hand_the_status_moved_aside_says_what_runs(
    old, monkeypatch, tmp_path, served
):
    """#1149 (the status after a hand route): the helper writes its status only when a run
    reports, so after a hand update on a host it installed, a run with no request leaves the
    status naming what it last installed, which `!version` shows and `!upgrade-files` compares
    with. The README's step 8 (its own block, run here on this root) moves it aside after a
    change by hand, and the helper's next run, in its own unit, writes `ready` with what runs:
    the hand release and its REVISION, and no files_tree, which the admin server reads as
    `· unknown`, with a plan of its own for the next release. But a run that finds a replayed
    request served ends before `ready`, which would leave the status missing, and a status
    kept would name the release before the change for good (#1159's Codex reviews): with the
    request's URL answering 200, or no answer, or any but 404, the block stops, nothing moved
    (the timer stays off), and once the request is withdrawn, the same block moves it aside.
    That holds where the helper took a request before, which alone can be replayed. Where it
    took none (`taken.jsonl` empty; #1164, item 2), any answer but 200 moves the status aside,
    an admin server down (000) included, and the next run, reading no request, writes `ready`
    all the same."""
    assert install(old)["phase"] == "done"  # a host whose helper installed what runs
    paths, opt = old.paths, old.root / "opt"
    shutil.rmtree(opt / "zab-files.old")  # the hand update's steps 1, 3 and 6
    hand = opt / "zab-files.new"
    shutil.copytree(old.running, hand)
    (hand / "FILES_TREE").unlink()
    (hand / "REVISION").write_text("7" * 40 + "\n")
    (hand / "src/zab/__init__.py").write_text('__version__ = "0.3.2"\n')
    os.rename(old.running, opt / "zab-files.old")
    os.rename(hand, old.running)
    (old.root / "etc/zab-files/update.toml").write_text(
        f'host = "{SETTINGS.host}"\nrelease = "final"\nrepo = "{SETTINGS.repo}"\n'
        f'request = "{SETTINGS.request}"\nscratch = "{SETTINGS.scratch}"\n'
    )
    status_file = old.root / "var/lib/zab-files-update/status/status.json"
    step8 = README[README.index("### 8. Close port 22 (B)") : README.index("### Rollback")]
    block = re.findall(r"^```bash\n(.*?)^```$", step8, re.S | re.M)[0].split("\n# ")[0]
    for path in ("/etc/zab-files", "/var/lib/zab-files-update"):
        block = block.replace(path, f"{old.root}{path}")
    # asked within the helper's own deadline, so that an answer the helper would get in time is
    # one the block gets too (Codex's review of #1252, round 3)
    assert f"--max-time {upd.REQUEST_SECONDS} " in block

    def paste(code: str, rc: int = 0) -> subprocess.CompletedProcess:  # the URL answering `code`
        body = f'sudo() {{ "$@"; }}\ncurl() {{ printf {code}; return {rc}; }}\n{block}'
        return subprocess.run(["/bin/bash", "-c", body], capture_output=True, text=True,  # noqa: S603
                              check=False, env={"PATH": "/usr/bin:/bin"})  # fmt: skip

    monkeypatch.setattr(upd, "Paths", lambda: paths)
    monkeypatch.setattr(upd, "System", lambda paths: old.system)
    monkeypatch.setattr(upd, "settings", lambda paths: SETTINGS)
    taken = old.root / "var/lib/zab-files-update/taken.jsonl"
    done = paste("200")  # a request served: nothing moved, whatever the helper took before
    assert done.stdout == f"stopped: a request is served at {SETTINGS.request}\n", done.stderr
    if served:  # a replayed request: nothing moved, and a run says nothing of what runs
        data = old.request()
        upd.take(paths, upd.parse(data), NOW)
        assert taken.stat().st_size > 0  # requests taken
        monkeypatch.setattr(upd, "read_request", lambda url: data)
        assert upd.main([]) == 0
        said = json.loads(status_file.read_text())
        assert (said["running"]["release"], said["phase"]) == ("v0.3.1", "done")
        for code in ("000", "502"):  # no answer, or neither: nothing moved (fourth Codex review)
            done = paste(code)
            assert done.stdout == (f"stopped: {SETTINGS.request} answered {code}, neither a "
                                   "request nor none (000: no answer)\n")  # fmt: skip
            assert status_file.exists()
        done = paste("404")  # (again, once the request is withdrawn)
        assert done.stdout == "moved aside\n" and not status_file.exists(), done.stderr
        monkeypatch.setattr(upd, "read_request", lambda url: None)
        assert upd.main([]) == 0  # the timer's next run, in the update unit: no request served
    else:  # none taken: no replay can be, and an admin server down moves the status all the same
        assert not taken.exists() or taken.stat().st_size == 0
        # a 2xx but 200 is a body the helper reads as a request (read_request returns it):
        # nothing moved (Codex's review of #1252)
        # a 200 whose body was cut (curl's 18 after its code): a request all the same, moved
        # nothing (Codex's review of #1252, round 2), where any failure was taken for 000
        done = paste("200", 18)
        assert done.stdout == f"stopped: a request is served at {SETTINGS.request}\n", done.stderr
        done = paste("204")
        assert done.stdout == (f"stopped: {SETTINGS.request} answered 204, neither a request nor "
                               "none (000: no answer)\n") and status_file.exists()  # fmt: skip
        done = paste("000")
        assert done.stdout == "moved aside\n" and not status_file.exists(), done.stderr

        def unread(url: str) -> bytes | None:
            raise upd.Refused("the request's URL can't be read: Name or service not known")

        monkeypatch.setattr(upd, "read_request", unread)
        assert upd.main([]) == 1  # the run that couldn't read its request still writes ready
    body = status_file.read_bytes()
    said = json.loads(body)
    assert said["running"] == {"release": "v0.3.2", "commit": "7" * 40, "files_tree": ""}
    assert (said["plan"], said["phase"]) == ("", "ready")
    assert fileshost.line(fileshost.parse(body), "a" * 64) == (
        f"files host: zab v0.3.2+{'7' * 12} · unknown")  # fmt: skip
    admin = tmp_path / "admin"
    (admin / "releases/v0.3.3").mkdir(parents=True)
    (admin / "current").symlink_to(admin / "releases/v0.3.3")
    record = {"event": "upgrade", "version": "v0.3.3", "commit": "8" * 40, "files_tree": "a" * 64}
    (admin / "deploys.jsonl").write_text(json.dumps(record) + "\n")
    monkeypatch.setattr(upgrade_files, "_get", lambda url: (200, body))
    args = argparse.Namespace(
        release="v0.3.3", opt=str(admin), files_url="https://files.example.org"
    )
    assert upgrade_files.plan(args) == 0  # a plan, not `nothing to change`


def test_the_readmes_repair_restarts_only_under_the_releases_own_unit(tmp_path):
    """#1146: the repair's restart is chained on its `cmp`: pasted whole, it restarts the
    release put back only under that release's saved unit, never under the failed release's,
    and a unit that differs stops the chain before `daemon-reload`."""
    blocks = re.findall(r"^```bash\n(.*?)^```$", README, re.S | re.M)
    saved, unit = (
        "/opt/zab-files/zab-files.service.installed",
        "/etc/systemd/system/zab-files.service",
    )
    (chain,) = [block for block in blocks if block.startswith(f"sudo cmp {saved} {unit} ")]
    for same in (True, False):
        mine, theirs, log = tmp_path / "saved", tmp_path / "unit", tmp_path / "log"
        mine.write_text("[Service]\nthe release before's\n")
        theirs.write_text(mine.read_text() if same else "[Service]\nthe failed release's\n")
        log.write_text("")
        stubs = (
            'sudo() { "$@"; }\nsleep() { :; }\n'
            f'systemctl() {{ echo "$*" >> {log}; [ "$1" != is-active ] || echo active; }}\n'
        )
        body = stubs + chain.replace(saved, str(mine)).replace(unit, str(theirs))
        done = subprocess.run(["/bin/bash", "-c", body], capture_output=True, text=True,  # noqa: S603
                              check=False, env={"PATH": "/usr/bin:/bin"})  # fmt: skip
        ran = log.read_text().splitlines()
        if same:
            assert done.stdout == "its own unit\nactive\n", done.stdout + done.stderr
            assert ran == ["daemon-reload", "restart zab-files", "is-active zab-files"]
        else:
            assert done.returncode != 0 and "its own unit" not in done.stdout and ran == []


def test_a_rollback_that_never_renamed_is_repaired_as_the_readme_says(old, monkeypatch, capfd):
    """#1146: a rollback whose first rename fails gets its
    three tries as any other does (`finish_rollback` counts a rename that failed too), then
    stops every paste, with `/opt/zab-files` still the release that failed and `.old` the one
    before. That state alone, confirmed by the helper's last line, its marker and the attempted
    release's commit, is the one the README's rename by hand is for: *Rollback*'s first chain,
    the checks, the markers; then the next paste installs."""
    commit = old.rig.git("rev-parse", "v0.3.1^{commit}")
    opt, real = old.root / "opt", switch._rename

    def rename(source, target):
        if str(target).endswith("zab-files.failed"):
            raise OSError(errno.EROFS, "Read-only file system")
        real(source, target)

    monkeypatch.setattr(switch, "_rename", rename)
    old.system.fail.add("selftest-new")
    said = []
    for _ in range(switch.ATTEMPTS + 1):
        assert run_main(old, monkeypatch) == 1
        said.append(capfd.readouterr().err.splitlines())
        assert said[-1][-1] == f"{first.SAID} {first.BROKEN}"
        assert names(opt) == ["zab-files", "zab-files.old"]
    tried = f"{first.SAID} the rollback failed: [Errno 30] Read-only file system"
    assert [lines[-2] for lines in said] == [tried] * switch.ATTEMPTS + [
        f"{first.SAID} {OUT_OF_TRIES}"]  # fmt: skip
    assert [by_hand(old, lines, commit) for lines in said[:-1]] == ["stop"] * switch.ATTEMPTS
    assert by_hand(old, said[-1], commit) == "Rollback's first chain"
    assert by_hand(old, said[-1], OLD_REVISION) == "stop"  # another release there: left alone
    shown = {"version": 1, "check": "the selftest failed (exit 1)", "attempts": switch.ATTEMPTS}
    with open(switch._marker(old.paths), encoding="utf-8") as f:
        assert f.read() == json.dumps(shown)  # as the README shows it, key for key
    assert (opt / "zab-files.old/REVISION").read_text() == OLD_REVISION + "\n"
    # the README's repair: what stopped the rename put right, then *Rollback*'s first chain
    chain = ("sudo mv -T /opt/zab-files /opt/zab-files.failed &&\n"
             "  sudo mv -T /opt/zab-files.old /opt/zab-files &&\n")  # fmt: skip
    assert chain in README and "then *Rollback*'s first chain (above)" in BROKEN_README
    monkeypatch.setattr(switch, "_rename", real)
    os.rename(opt / "zab-files", opt / "zab-files.failed")
    os.rename(opt / "zab-files.old", opt / "zab-files")
    shutil.copy(opt / "zab-files/zab-files.service.installed",
                old.root / "etc/systemd/system/zab-files.service")  # fmt: skip
    old.system.fail.clear()
    assert old.system.systemctl("restart", "zab-files") and unit(old) == OLD_UNIT
    for marker in (switch._marker(old.paths), switch._switching(old.paths)):
        os.unlink(marker)
    assert run_main(old, monkeypatch) == 0
    assert "no plan: the directories are whole, and zab-files passed its checks" in (
        capfd.readouterr().err)  # fmt: skip
    assert status(old)["phase"] == "done" and status(old)["running"]["release"] == "v0.3.1"


def test_a_try_whose_count_isnt_written_counts_nothing_as_the_readme_says(old, monkeypatch, capfd):
    """#1260 (#1243's Codex round 8, P2a): `finish_rollback` writes a try's count before it moves
    anything, and a write that fails (a full disk) is the try's failure: the same `the rollback
    failed: …` at every paste, with the marker's `attempts` the same, never reaching the third.
    The README's bullet says to paste no more until the disk is put right; then the next paste
    counts its try, the rollback ends, and the paste installs."""
    real, opt = switch._mark, old.root / "opt"

    def mark(path, data):
        if path == switch._marker(old.paths) and data.get("attempts"):  # a try's count
            raise OSError(errno.ENOSPC, "No space left on device", f"{path}.new")
        real(path, data)

    monkeypatch.setattr(switch, "_mark", mark)
    old.system.fail.add("selftest-new")
    tried = (f"{first.SAID} the rollback failed: [Errno 28] No space left on device: "
             f"'{switch._marker(old.paths)}.new'")  # fmt: skip
    for _ in range(switch.ATTEMPTS + 1):
        assert run_main(old, monkeypatch) == 1
        said = capfd.readouterr().err.splitlines()
        assert said[-2:] == [tried, f"{first.SAID} {first.BROKEN}"]
        with open(switch._marker(old.paths), encoding="utf-8") as f:
            assert json.load(f)["attempts"] == 0
        assert names(opt) == ["zab-files", "zab-files.old"]
    assert "a try counts only once the helper has written its count" in BROKEN_README
    old.system.fail.clear()
    monkeypatch.setattr(switch, "_mark", real)  # the disk put right
    assert run_main(old, monkeypatch) == 0
    assert "a rollback cut before it was done was finished" in capfd.readouterr().err
    assert not os.path.lexists(switch._marker(old.paths))
    assert status(old)["phase"] == "done" and status(old)["running"]["release"] == "v0.3.1"


@pytest.mark.parametrize(
    ("cut", "said"),
    [
        ("marker", "a switch cut before its renames changed nothing"),
        ("first rename", "a switch cut between its renames was undone"),
        ("second rename", "a switch cut before its checks passed was rolled back"),
        ("restart", "a switch cut before its checks passed was rolled back"),
        ("checked", "a switch cut before its checks passed was rolled back"),
    ],
)
def test_a_first_install_cut_at_its_switch_is_put_right_by_the_next(
    old, monkeypatch, capsys, cut, said
):
    """The helper killed at each step of its switch: the release put back has no helper, so
    the next first install recovers, from its own copy, under the lock, before anything else;
    then it installs."""
    _kill_switch_at(cut, old, monkeypatch)
    with pytest.raises(SystemExit):
        install(old)
    monkeypatch.undo()
    real = first.push_check

    def recovered_first(*args):  # what the recovery left, before anything else is tried
        serves_the_old_release(old)
        assert status(old)["phase"] == "rolled back: cut"
        real(*args)

    monkeypatch.setattr(first, "push_check", recovered_first)
    capsys.readouterr()
    again = install(old)
    assert f"zab-files-update: no plan: {said}" in capsys.readouterr().err
    assert (again["ok"], again["phase"]) == (True, "done"), again
    assert [line["phase"] for line in records(old)] == ["rolled back: cut", "done"]
    assert status(old)["running"]["release"] == "v0.3.1"
    state = old.root / "var/lib/zab-files-update"
    assert not (state / "switch-pending").exists() and not (state / "rollback-pending").exists()


def test_a_first_install_cut_in_its_first_checks_wait_runs_already(old, monkeypatch):
    """Switched and checked, then killed in the 5½ minutes' wait: the next run says so, and
    changes nothing."""

    def sleep(seconds):
        raise SystemExit("killed in the wait")

    monkeypatch.setattr(old.system, "sleep", sleep)
    with pytest.raises(SystemExit):
        install(old)
    monkeypatch.undo()
    restarts = old.system.restarts
    assert install(old) == {"ok": True, "message": "v0.3.1 runs already"}
    assert status(old)["phase"] == "done" and old.system.restarts == restarts


@pytest.mark.parametrize("how", ["no helper", "another commit", "no FILES_TREE", "its helper gone"])
def test_the_releases_version_run_otherwise_than_as_installed_is_refused(old, how):
    """#1144's Codex review: `runs already` is said of the release as its helper installs it
    alone: the helper there, `REVISION` and `FILES_TREE` the verified tag's. Its version
    staged by hand, without the helper or from another commit, is refused, with nothing
    changed: never taken for installed."""
    if how == "no helper":  # the release's files alone, staged over a host of the old layout
        (old.running / "src/zab/__init__.py").write_text('__version__ = "0.3.1"\n')
    else:
        assert install(old)["phase"] == "done"
        if how == "another commit":
            (old.running / "REVISION").write_text("6" * 40 + "\n")
        elif how == "no FILES_TREE":
            (old.running / "FILES_TREE").unlink()
        else:
            (old.running / first.HELPER).unlink()
    units, restarts = list(old.system.units), old.system.restarts
    with pytest.raises(first.Refused, match=r"v0\.3\.1 runs here, but not as its helper installs"):
        install(old)
    assert (old.system.units, old.system.restarts) == (units, restarts) and not old.staged.exists()


@pytest.mark.parametrize("how", ["another commit", "no FILES_TREE"])
def test_a_release_this_helper_didnt_install_is_refused_as_any_other(old, monkeypatch, capfd, how):
    """#1145: no exit says "installed by hand". The release's version
    with its helper's files there and a REVISION of another commit, or with the tag's and no
    FILES_TREE, as an update by hand leaves one: exit 1, the refusal's one line, nothing
    changed, and nothing for the block to read as "go on without the tag's checks"."""
    assert install(old)["phase"] == "done"
    if how == "another commit":
        (old.running / "REVISION").write_text("6" * 40 + "\n")
    else:
        (old.running / "FILES_TREE").unlink()
    assert (old.running / first.HELPER).is_file()
    units, restarts = list(old.system.units), old.system.restarts
    capfd.readouterr()
    assert run_main(old, monkeypatch) == 1
    said = capfd.readouterr().err
    assert said.startswith(f"{first.SAID} v0.3.1 runs here, but not as its helper installs it")
    assert said.count("\n") == 1 and "Nothing was changed. After an update by hand: " in said
    assert (old.system.units, old.system.restarts) == (units, restarts) and not old.staged.exists()
    assert not hasattr(first, "ByHand") and not hasattr(first, "BY_HAND")
    assert {0, 1, first.NO_PUSH} == {0, 1, 3}  # every exit the block reads


@pytest.mark.parametrize("aside", [False, True])
def test_a_paste_before_the_state_is_moved_aside_rolls_an_update_by_hand_back(
    old, monkeypatch, capfd, aside
):
    """#1145: a first install cut after its switch leaves
    `switch-pending`. An update by hand after it leaves `/opt/zab-files` and `.old`, no
    `.new`: the layout the recovery reads as a switch cut before its checks. A paste runs the
    recovery before it looks at what is installed, and rolls the update by hand back. So the
    README has the maintainer move the helper's state aside before any paste: then no marker
    is there, the recovery has nothing to act on, and the release he checked stays, refused
    as "not as its helper installs it" with nothing changed."""
    _kill_switch_at("restart", old, monkeypatch)
    with pytest.raises(SystemExit):
        install(old)
    monkeypatch.undo()
    state = old.root / "var/lib/zab-files-update"
    assert (state / "switch-pending").exists()
    assert names(old.root / "opt") == ["zab-files", "zab-files.old"]
    (old.running / "FILES_TREE").unlink()  # as an update by hand leaves that release
    by_hand = (old.running / "REVISION").read_text()
    if aside:
        state.rename(state.with_name("zab-files-update.aside-20261129T000000Z"))
    capfd.readouterr()
    code = run_main(old, monkeypatch, {"nopush"})  # so that nothing is installed after it
    said = capfd.readouterr().err
    if aside:
        assert code == 1 and "runs here, but not as its helper installs it" in said
        assert "rolled back" not in said and (old.running / "REVISION").read_text() == by_hand
        assert names(old.root / "opt") == ["zab-files", "zab-files.old"]
        assert not (state / "switch-pending").exists()
    else:  # the hazard the README's order is for: the release he checked, put aside as failed
        assert code == first.NO_PUSH
        assert "no plan: a switch cut before its checks passed was rolled back" in said
        assert (old.root / "opt/zab-files.failed/REVISION").read_text() == by_hand
        assert (old.running / "REVISION").read_text() == OLD_REVISION + "\n"
    readme = " ".join((ROOT / "workshop/files/README.md").read_text().split())
    assert "**Then, in this order, with no paste of the block in between:**" in readme
    assert "would roll the update by hand back" in readme


def test_the_release_as_installed_is_held_to_the_blocks_tag_too(old):
    """`runs already` after the same checks as an install: the tag fetched and verified, and
    the object the block verified (check 8)."""
    assert install(old)["phase"] == "done"
    assert install(old) == {"ok": True, "message": "v0.3.1 runs already"}
    with pytest.raises(first.Refused, match=f"v0.3.1 is tag .*, not {'1' * 40}"):
        install(old, tag="1" * 40)


def test_a_healthy_service_whose_start_the_journal_dropped_runs_already(old):
    """#1144's Codex review, round 5: a switch reads the journal's line of the service's start
    just after it restarted it. A paste long after finds a service that is active and answers
    `files.css`, and whose start journald has dropped: it is asked as it is now, and never
    told to restart a healthy files host."""
    assert install(old)["phase"] == "done"
    old.system.invoked["zab-files"] = len(old.system.lines)  # its start, gone from the journal
    assert old.system.journal("zab-files") == [] and old.system.active["zab-files"]
    restarts = old.system.restarts
    assert install(old) == {"ok": True, "message": "v0.3.1 runs already"}
    assert old.system.restarts == restarts


def test_the_release_in_place_whose_service_is_down_doesnt_run_already(old, tmp_path):
    """#1144's Codex review, round 4: the records on disk are no proof that the release works.
    After a boot at which zab-files failed to start, `REVISION`, `FILES_TREE` and the helper
    are as an install left them: `runs already` would send the bootstrap on with the host
    down. The service is asked, by the first two of a switch's own checks (its unit, and
    `files.css`: `switch.answering`), and so is the key, by the push check, each time."""
    assert install(old)["phase"] == "done"
    old.system.active["zab-files"] = False  # a boot since, at which it didn't start
    restarts = old.system.restarts
    said = r"v0\.3\.1 is installed here, but zab-files doesn't pass its checks \(the unit: not"
    with pytest.raises(first.Refused, match=said) as caught:
        install(old)
    assert "sudo systemctl restart zab-files" in str(caught.value)  # what to do, then paste
    assert old.system.restarts == restarts and not old.staged.exists()  # nothing changed
    old.system.active["zab-files"] = True
    with pytest.MonkeyPatch.context() as patch:  # its key, off the scratch repository since
        refuse_the_key(patch)
        with pytest.raises(first.NoPush):
            install(old)
    assert install(old) == {"ok": True, "message": "v0.3.1 runs already"}


def test_no_ref_the_repository_holds_fails_the_push_check(old):
    """#1144's Codex review: the dry run's ref is named by the probe commit, new each time. A
    ref of a fixed name, there at another commit, would have git refuse the push as no
    fast-forward, whatever the key: `NoPush`, at every paste."""
    bare = old.paths.push_url
    empty = old.rig.run("git", "-C", bare, "hash-object", "-t", "tree", "-w", "/dev/null")
    there = old.rig.run("git", "-C", bare, "commit-tree", empty.stdout.strip(), "-m", "another")
    for name in ("probe-0", "probe-1"):
        ref = f"refs/zab/shares/{name}"
        old.rig.run("git", "-C", bare, "update-ref", ref, there.stdout.strip(), check=True)
    first.push_check(old.paths, old.system, SETTINGS.scratch)
    (push,) = [call for call in old.system.calls if call[0] == "the share probe's git push"]
    sha, _, ref = push[1][-1].partition(":")
    assert ref == f"refs/zab/shares/probe-{sha}" and len(sha) == 40


def test_one_run_at_a_time(old):
    """Under the helper's own lock: a run of the timer's, or another paste, is never joined."""
    (old.root / "var/lib/zab-files-update").mkdir(parents=True)
    with open(old.root / "var/lib/zab-files-update/lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        with pytest.raises(first.Refused, match="another run of the helper holds its lock"):
            install(old)
    nothing_changed(old)


def run_main(old, monkeypatch, fail=frozenset(), *, name="v0.3.1", gone=False) -> int:
    """`first.main` as its unit runs it (`--in-unit`), on `old`. `nopush` in `fail`: a key
    GitHub refuses at the push check. `gone`: a stream that went away (the journal's, as when
    journald restarts), every write to it an error."""
    paths = old.paths
    monkeypatch.setattr(first, "confined", lambda: True)  # in the unit (test_the_install_runs…)
    if "nopush" in fail:
        refuse_the_key(monkeypatch)
    old.system.fail |= set(fail) - {"nopush"}
    (old.root / "etc/zab-files/update.toml").write_text(
        'host = "files.example.org"\nrelease = "final"\nrepo = "https://github.com/Example/zab.git"'
        '\nrequest = "https://admin.example.org/_zab/files-host/request.json"\n'
        'scratch = "zab-scratch"\n'
    )
    monkeypatch.setattr(first, "Paths", lambda: paths)
    monkeypatch.setattr(first, "System", lambda paths: old.system)
    real = os.write

    def write(fd, data):
        if gone and fd == getattr(sys.stderr, "fd", None):  # the stream's own copy of 2
            raise OSError(5, "Input/output error")
        return real(fd, data)

    monkeypatch.setattr(first.os, "write", write)
    umask = os.umask(0o022)
    try:
        code = first.main(["--in-unit", name, tag_id(old, name)])
        assert os.umask(umask) == 0o077  # the update unit's, for what it writes
    finally:
        os.umask(umask)
    return code


#: What breaks, `main`'s exit, its last line's start, and the phase the status then says.
EXITS = [
    (set(), 0, "switched and checked", "done"),
    ({"selftest"}, 1, "the selftest failed (exit 1)", "refused"),
    ({"selftest-new"}, 1, "rolled back: the selftest", "rolled back: the selftest failed (exit 1)"),
    ({"nopush"}, first.NO_PUSH, "the selftest's key can't push to Example/zab-scratch yet", ""),
]


@pytest.mark.parametrize(("fail", "code", "said", "phase"), EXITS)
@pytest.mark.parametrize("gone", [False, True])
def test_the_exit_says_what_the_block_does_next(
    old, monkeypatch, capfd, fail, code, said, phase, gone
):
    """0: the release runs; NO_PUSH: the block prints the key and stops; 1: it stops (the
    launcher passes it on: test_the_launchers_exit_is_the_installs). With the stream gone
    (#1144's Codex review), every line being best effort (a phase's, the last one, the first
    checks', the helper's own), the exit is the same, and so are what is installed and what
    the status says."""
    assert run_main(old, monkeypatch, fail, gone=gone) == code
    lines = capfd.readouterr().err.splitlines()
    if gone:
        assert lines == []
    else:  # first.py's own lines: git's words of a refused key run over a second one
        ours = [line for line in lines if line.startswith(first.SAID)]
        assert ours[-1 if code else -3].startswith(f"{first.SAID} {said}")
    assert not isinstance(sys.stderr, first._Stderr)  # the one before, put back too
    state = old.root / "var/lib/zab-files-update"  # made by first.py, under the unit's umask
    assert state.stat().st_mode & 0o7777 == 0o711
    if phase:
        assert status(old)["phase"] == phase
        assert status(old)["running"]["release"] == ("v0.3.0" if code else "v0.3.1")
    else:
        assert not (old.root / "var/lib/zab-files-update/status").exists()


CHILD = """import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("first", sys.argv[1])
first = importlib.util.module_from_spec(spec)
spec.loader.exec_module(first)
case = sys.argv[2]
def stub(*args):
    if case == "nopush":
        raise first.NoPush("the selftest's key can't push yet")
    if case == "refused":
        raise first.Refused("refused before anything was tried")
    if case == "closed":  # the next file the run opens, as its lock: it takes the number 2
        held = os.open(sys.argv[3], os.O_WRONLY | os.O_CREAT, 0o600)
        assert held == 2, held
        print("a phase", file=sys.stderr, flush=True)
        os.close(held)
    ok = case in ("done", "closed")
    return {"ok": ok, "message": case, "first_checks": ["gone check", "share check"]}
first.first, first.update.settings, first.confined = stub, lambda paths: None, lambda: True
if case == "closed":  # no stderr at all, from here: whatever this interpreter opened at its start
    os.close(2)
sys.exit(first.main(["--in-unit", "v0.3.1", "1" * 40]))
"""


@pytest.mark.parametrize(
    ("case", "code"), [("done", 0), ("rolled back", 1), ("refused", 1), ("nopush", first.NO_PUSH)]
)
def test_the_process_exits_as_main_says_whatever_became_of_stderr(case, code):
    """#1144's Codex review, as the launcher reads it (`systemd-run --wait`, which passes the
    unit's exit on): the process's own exit status, with stderr a pipe that nobody reads any
    more, as a journal stream after journald restarted. A stream that kept a line it couldn't
    write would fail Python's flush at exit, which ends 120. With one that works, the same
    status."""
    argv = [sys.executable, "-I", "-B", "-c", CHILD, str(SCRIPT), case]
    read, write = os.pipe()
    os.close(read)
    try:
        gone = subprocess.run(argv, stderr=write, check=False, timeout=60)  # noqa: S603
    finally:
        os.close(write)
    there = subprocess.run(argv, stderr=subprocess.PIPE, text=True, check=False, timeout=60)  # noqa: S603
    assert (gone.returncode, there.returncode) == (code, code)
    assert there.stderr.splitlines()[0].startswith(f"{first.SAID} ")


@pytest.mark.parametrize("python", sorted({sys.executable, "/usr/bin/python3"}))
def test_started_with_no_stderr_it_writes_into_no_file_of_its_own(tmp_path, python):
    """The fresh review of #1144, N6: with no descriptor 2 (`2>&-`), the next file the run
    opens takes that number: the helper's lock. `_Stderr` wrote to 2 by its number, so the
    phases went into that file. It writes to its own copy of the terminal's descriptor, and to
    nothing when there was none.

    The re-review's N1: closed by the child itself, just before `main`, and the file's number
    asserted. Closed at the interpreter's start, another file of the interpreter's own may
    take the number first (uv's 3.14 keeps /dev/urandom open), and the case never happens.
    Under the system's Python too, which is the one the unit runs."""
    held = tmp_path / "lock"
    argv = [python, "-I", "-B", "-c", CHILD, str(SCRIPT), "closed", str(held)]
    done = subprocess.run(argv, check=False, stdin=subprocess.DEVNULL,  # noqa: S603
                          capture_output=True, timeout=60)  # fmt: skip
    assert done.returncode == 0, done
    assert held.read_bytes() == b""


# --- the install in its own unit (#1148) --------------------------------------------------------

UPDATE_UNIT = ROOT / "workshop/adminserver/files-host/zab-files-update.service"
TAG = "1" * 40


def service_section(text: str) -> list[str]:
    """The `[Service]` lines of a unit file, as written: no comment, no blank."""
    found, inside = [], False
    for line in text.splitlines():
        if line.startswith("["):
            inside = line == "[Service]"
        elif inside and line and not line.startswith("#"):
            found.append(line)
    return found


class Units:
    """`host.System` as the launcher (`first.launch`) meets it: the tmpfiles.d it runs, the
    journal it reads, the `systemd-run --wait` it starts, which stands in for the unit, and
    the unit's record after its end. At each of the launcher's polls, the unit writes the next
    of `lines`' batches to the journal; when none is left, the install ends with `code`, and
    systemd-run as it does for a oneshot (Codex's review of #1148, round 2): 0 for 0, else 1,
    whatever the code, which the unit's record keeps (`end`, read by `systemctl show`, which a
    test may change; `loaded=False`: a unit that never started). `ran`: systemd-run's own exit,
    in place of that one. `late`: lines the journal shows only from the second read after the
    end, as journald takes in what a unit wrote just before it. `said`: systemd-run's own
    words. `fail`: `tmpfiles`, `tail` (the journal has no entry), `reads` (every read of the
    unit's lines fails)."""

    def __init__(self, lines=(), code=0, *, late=(), said=b"", fail=(), end=None, ran=None,
                 loaded=True, before=None, fail_after=0, show_fails=0) -> None:  # fmt: skip
        #: the first `fail_after` reads of the unit's lines after its end fail, and so do the
        #: first `show_fails` reads of its record after it (Codex's review of #1148, round 4)
        self.fail_after, self.show_fails = fail_after, show_fails
        #: the unit before the start, which the launcher asks after: gone, unless a test says
        self.before = before or {"LoadState": "not-found", "ActiveState": "inactive"}
        self.lines, self.code, self.late, self.said = [list(b) for b in lines], code, late, said
        self.fail, self.calls, self.argv = set(fail), [], None
        self.journal = [("c0", "other.service", "a line of another unit's, before the start")]
        self.ran = ran if ran is not None else (0 if code == 0 else 1)
        self.end = {"LoadState": "loaded" if loaded else "not-found",
                    "ActiveState": "failed" if loaded else "inactive",
                    "Result": "exit-code" if loaded else "success", "ExecMainCode": "1",
                    "ExecMainStatus": str(code), **(end or {})}  # fmt: skip
        self.returncode = None
        self.after_end = 0  # reads of the unit's lines since it ended

    def write(self, *messages: str, unit: str = f"{first.UNIT}.service") -> None:
        for message in messages:
            self.journal.append((f"c{len(self.journal)}", unit, message))

    def run(self, argv, what, *, user="", env=None, cwd="/", timeout=300, umask=-1):
        if argv[0] == first.SYSTEMCTL:  # the unit's record, after its end
            assert argv[1] == "show" and argv[-1] == f"{first.UNIT}.service", argv
            self.calls.append("systemctl show")
            if self.argv is not None and self.show_fails:
                self.show_fails -= 1
                raise first.Refused(f'{what} failed (exit 1): "Failed to connect to bus"')
            asked = [a.removeprefix("--property=") for a in argv[2:-1]]
            record = self.before if self.argv is None else self.end
            return "".join(f"{k}={record[k]}\n" for k in record if k in asked)
        self.calls.append(argv[0] if argv[0] != first.JOURNALCTL else f"journalctl {argv[1]}")
        if argv[0] == first.TMPFILES:
            if "tmpfiles" in self.fail:
                raise first.Refused(f'{what} failed (exit 1): "no user zab-files"')
            return ""
        if argv[1:3] == ["-n", "1"]:  # the journal's last entry, before the start
            return "" if "tail" in self.fail else json.dumps({"__CURSOR": self.journal[-1][0]})
        if argv[1] == "--sync":
            return ""
        if "reads" in self.fail:
            raise first.Refused(f'{what} failed (exit 1): ""')
        unit = argv[1].removeprefix("_SYSTEMD_UNIT=")
        assert unit == f"{first.UNIT}.service", argv
        after = argv[2].removeprefix("--after-cursor=")
        if self.returncode is not None:
            self.after_end += 1
            if self.after_end == 2:
                self.write(*self.late)
            if self.after_end <= self.fail_after:
                raise first.Refused(f'{what} failed (exit 1): ""')
        index = [c for c, _u, _m in self.journal].index(after)
        return "".join(json.dumps({"__CURSOR": c, "MESSAGE": m, "_BOOT_ID": "b"}) + "\n"
                       for c, u, m in self.journal[index + 1 :] if u == unit)  # fmt: skip

    def systemctl(self, *args: str) -> bool:
        self.calls.append(f"systemctl {' '.join(args)}")
        return False  # reset-failed of a unit that isn't loaded

    def spawn(self, argv, output):
        self.calls.append("systemd-run")
        self.argv = argv
        output.write(self.said)
        return self

    def poll(self):
        if self.lines:
            self.write(*self.lines.pop(0))
            return None
        self.returncode = self.ran
        return self.ran

    def sleep(self, seconds: float) -> None:
        pass


def launch(units: Units, capfd) -> tuple[int, list[str]]:
    """`first.launch` with `units`: its exit, and the lines it said."""
    code = first.launch(units, "v0.3.1", TAG)
    return code, capfd.readouterr().err.splitlines()


def test_the_first_installs_unit_has_the_update_units_limits(capfd):
    """#1148's criterion 1: the unit a first install runs in is given every `[Service]`
    setting of the update unit the release ships, as written there, but its command, and
    nothing else that would change what it may do; no list of them in first.py. Its command
    is this very first.py, with `--in-unit`, under the update unit's own interpreter and flags.
    That systemd 255 takes each as a transient unit's property is the live trial's (the
    unit file's comment says what one that it doesn't take does: no first install starts)."""
    text = UPDATE_UNIT.read_text()
    (start,) = [line for line in service_section(text) if line.startswith("ExecStart=")]
    settings = [line for line in service_section(text) if not line.startswith("ExecStart=")]
    assert first.limits(text) == settings and len(settings) >= 25
    for limit in ("ProtectSystem=strict", "PrivateTmp=true", "UMask=0077", "NoNewPrivileges=true",
                  "ReadWritePaths=/opt /etc/systemd/system /run/systemd/system",
                  "StateDirectory=zab-files-update", "Type=oneshot"):  # fmt: skip
        assert limit in settings, limit
    assert any(s.startswith("InaccessiblePaths=") and "-/var/lib/zab-files " in s for s in settings)
    assert any(s.startswith("CapabilityBoundingSet=CAP_SETUID ") for s in settings)
    units = Units([["zab-files-update: first install: staging"]])
    assert launch(units, capfd) == (0, ["zab-files-update: first install: staging"])
    split = units.argv.index("--")
    options, command = units.argv[1:split], units.argv[split + 1 :]
    assert units.argv[0] == first.SYSTEMD_RUN == "/usr/bin/systemd-run"
    assert [o for o in options if o.startswith("--property=")] == [
        f"--property={s}" for s in settings]  # fmt: skip
    others = [o for o in options if not o.startswith("--property=")]
    assert others == [f"--unit={first.UNIT}", "--description=zab files host first install (#1148)",
                      "--wait", "--quiet"]  # fmt: skip
    assert command[:4] == shlex.split(start.removeprefix("ExecStart="))[:4]  # python3 -I -B -S
    assert command[4:] == [str(SCRIPT), "--in-unit", "v0.3.1", TAG]


@pytest.mark.parametrize(
    "text",
    ["[Service]\nType=oneshot\n", "[Service]\nExecStart=/a\nExecStart=/b\n",
     "[Service]\nExecStart=/a\nReadWritePaths=/opt \\\n  /srv\n", "[Service]\nExecStart=/a\nno\n",
     "[Service]\nExecStart=/a\nReadWritePaths=%t/zab\n"],
)  # fmt: skip
def test_a_unit_file_a_first_install_doesnt_take_starts_nothing(tmp_path, monkeypatch, capfd, text):
    """No command, two, a continued line, a line that is no setting, a specifier (which a
    transient property never expands; the review of #1148, N4): refused, before the
    tmpfiles.d, and no unit is started. The shipped unit has none of them
    (test_the_first_installs_unit_has_the_update_units_limits)."""
    (tmp_path / first.UPDATE_UNIT).write_text(text)
    monkeypatch.setattr(first, "HERE", str(tmp_path))
    units = Units()
    code, said = launch(units, capfd)
    assert code == 1 and said[-1].endswith(": nothing was started"), said
    assert units.calls == [] and units.argv is None


def test_the_staged_servers_directories_are_made_before_the_unit_starts(capfd):
    """By the release's own tmpfiles.d, as the bootstrap makes them before the update unit's
    first run: under ProtectSystem=strict, one made after the unit started would be read-only
    to it (zab-files-update.conf's comment). A failure starts nothing."""
    units = Units()
    assert launch(units, capfd)[0] == 0
    assert units.calls[:4] == [f"systemctl reset-failed {first.UNIT}.service", "systemctl show",
                               first.TMPFILES, "journalctl -n"]  # fmt: skip
    assert units.calls.index(first.TMPFILES) < units.calls.index("systemd-run")
    assert first.TMPFILES_CONF == "zab-files-update.conf"
    assert first.TMPFILES == "/usr/bin/systemd-tmpfiles"
    units = Units(fail={"tmpfiles"})
    code, said = launch(units, capfd)
    assert code == 1 and said == [
        f"{first.SAID} the staged server's directories (tmpfiles.d) "
        'failed (exit 1): "no user zab-files": nothing was started'
    ]
    assert units.argv is None
    code, said = launch(Units(fail={"tail"}), capfd)  # nothing to start the lines after
    assert code == 1 and said[-1].endswith("nothing was started")


LINES = [["zab-files-update: first install: staging"],
         ["zab-files-update: first install: testing the staged release",
          "zab-files-update: first install: switching"], []]  # fmt: skip


@pytest.mark.parametrize("code", [0, 1, first.NO_PUSH])
def test_the_launchers_exit_is_the_installs(capfd, code):
    """The install's lines, as it wrote them, in order and once each, and the lines of no other
    unit; then the install's own exit, for the block to read as before (#1148's criterion 2).
    For a oneshot that failed, `systemd-run --wait` ends 1 whatever the install's exit, 3
    included (Codex's review, round 2; the verification log's 2026-12-01 row): the exit is
    the unit's record's, read once systemd-run has returned, and the failed unit then goes
    (`reset-failed`)."""
    units = Units(LINES, code)
    assert launch(units, capfd) == (code, [line for batch in LINES for line in batch])
    after = units.calls[units.calls.index("systemd-run") + 1 :]
    if code:
        assert after[-2:] == ["systemctl show", f"systemctl reset-failed {first.UNIT}.service"]
    else:  # systemd-run's 0 is the unit's success: nothing to read
        assert "systemctl show" not in after and not any("reset-failed" in c for c in after)


def test_lines_the_journal_takes_in_after_the_end_are_said_too(capfd):
    """The last lines (the outcome's, the first checks') may reach the journal just after
    systemd-run has returned: the launcher reads on until two reads bring nothing."""
    late = ["zab-files-update: first install: switched and checked",
            "zab-files-update: first install: first check: gone check: …"]  # fmt: skip
    units = Units(LINES, 0, late=late)
    code, said = launch(units, capfd)
    assert code == 0 and said[-2:] == late
    assert units.calls.count("journalctl --sync") == 1


@pytest.mark.parametrize("left", ["failed", "activating", "unread"])
def test_a_unit_left_loaded_starts_nothing_and_its_record_is_never_this_runs(capfd, left):
    """Codex's review of #1148, round 3: a lost session's run that ended 3 stays loaded,
    failed, until a launch unloads it. Should that `reset-failed` fail, systemd-run would
    refuse the name, and the old record's 3 would be read as this run's: the deploy key asked
    for, of a run that never tried it. The launcher asks that the name is gone before it
    starts anything, and stops otherwise: 1, nothing started. A systemctl that can't say is no
    answer either, in its own words (the re-review of #1148, N2)."""
    record = {"LoadState": "loaded", "ActiveState": left, "Result": "exit-code",
              "ExecMainCode": "1", "ExecMainStatus": "3"}  # fmt: skip
    units = Units(LINES, 0, before=record if left != "unread" else {"Other": "x"})
    code, said = launch(units, capfd)
    assert code == 1 and units.argv is None, said
    state = ("systemctl couldn't say whether zab-files-first-install.service is gone"
             if left == "unread" else f"{first.UNIT}.service is loaded, not gone")  # fmt: skip
    assert said == [f"{first.SAID} {state}: sudo systemctl reset-failed {first.UNIT}, then paste "
                    f"again (sudo journalctl -u {first.UNIT} says what ran): nothing was "
                    "started"]  # fmt: skip
    assert first.TMPFILES not in units.calls  # before anything else is done


def test_no_systemd_run_is_one_line_and_nothing_started(capfd, monkeypatch):
    """The review of #1148, N6: a systemd-run that can't be started (none there) is one line
    and 1, never a traceback."""
    units = Units()

    def missing(argv, output):
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setattr(units, "spawn", missing)
    assert launch(units, capfd) == (1, [f"{first.SAID} {first.SYSTEMD_RUN} didn't start: No such "
                                        "file or directory: nothing was started"])  # fmt: skip


def test_a_read_that_fails_after_the_end_counts_for_no_empty_one(capfd):
    """Codex's review of #1148, round 4: two reads that failed after the end ended the drain
    as two that brought nothing, before the last lines, which may be a `broken` one. A read
    that failed counts for none; out of reads, the launcher says where the rest is, and its
    exit is still the install's."""
    late = ["zab-files-update: first install: broken: zab-files may not be serving. …"]
    code, said = launch(Units(LINES, 1, late=late, fail_after=2), capfd)
    assert code == 1 and said[-1] == late[0], said
    code, said = launch(Units(LINES, first.NO_PUSH, late=late, fail_after=99), capfd)
    assert code == first.NO_PUSH and late[0] not in said
    assert said[-1] == (f"{first.SAID} the journal couldn't be read to the install's end: sudo "
                        f"journalctl -u {first.UNIT} -o cat says all it wrote")  # fmt: skip


def test_a_record_that_cant_be_read_is_asked_again_and_never_unloaded(capfd):
    """Codex's review of #1148, round 4: a `systemctl show` that failed after an install's 3
    gave no record, and the unit was unloaded with it: the 3 lost, 1 returned, no key printed.
    The record is asked again; one read at last gives the 3; one that stays unreadable leaves
    the unit loaded, for the next paste, with a line that says so, and 1."""
    units = Units(LINES, first.NO_PUSH, show_fails=2)
    assert launch(units, capfd)[0] == first.NO_PUSH
    assert units.calls[-1] == f"systemctl reset-failed {first.UNIT}.service"
    units = Units(LINES, first.NO_PUSH, show_fails=99)
    code, said = launch(units, capfd)
    assert code == 1 and said[-1] == (
        f"{first.SAID} its unit's record can't be read: the install may have run, or be at work "
        f"still, and its unit is left as it is (sudo systemctl status {first.UNIT} says which). "
        "Paste again: its step 1 says whether it is at work")  # fmt: skip
    assert "`its unit's record can't be read …`" in " ".join(README.split())  # may have run
    after = units.calls[units.calls.index("systemd-run") :]
    assert not any("reset-failed" in call for call in after)


def test_a_unit_that_didnt_start_says_systemd_runs_words(capfd):
    """systemd-run's own words, of a unit it couldn't start (a setting it doesn't take, a
    unit of that name already there): said, and its exit, 1."""
    said = (b"Failed to start transient service unit: Unit zab-files-first-install.service was "
            b"already loaded or has a fragment file.\n")  # fmt: skip
    code, lines = launch(Units(code=1, said=said, loaded=False), capfd)
    assert code == 1 and lines == [f"{first.SAID} systemd-run: {said.decode().strip()}"]


ENDS = [
    ({"Result": "signal", "ExecMainCode": "2", "ExecMainStatus": "9"}, "signal, signal 9"),
    ({"Result": "exit-code", "ExecMainStatus": "226"}, "exit-code, exit 226"),  # its namespace
    ({"Result": "timeout", "ExecMainCode": "2", "ExecMainStatus": "15"}, "timeout, signal 15"),
    ({"Result": "exit-code", "ExecMainStatus": "2"}, "exit-code, exit 2"),
    # a timeout whose process then exits 3: the result decides, never the code (re-review, N3)
    ({"Result": "timeout", "ExecMainStatus": "3"}, "timeout, exit 3"),
]


@pytest.mark.parametrize(("end", "how"), ENDS)
def test_a_unit_ended_otherwise_says_how_and_that_a_paste_again_puts_it_right(capfd, end, how):
    """A unit killed, stopped, timed out, or whose command didn't start (an exit of systemd's
    own, as 226 for its namespace), or another exit than the install's: 1, never 3, with a line
    that says how, from the unit's record, and what it may have cut."""
    code, said = launch(Units(LINES[:1], 1, end=end), capfd)
    assert code == 1 and said[0] == LINES[0][0]
    assert said[-1] == (f"{first.SAID} its unit ended otherwise than by the install's own exit "
                        f"({how}; sudo journalctl -u {first.UNIT} -n 20 says how: a kill, a "
                        "stop, a command it couldn't start). A paste again puts right a switch "
                        "it may have cut")  # fmt: skip


@pytest.mark.parametrize(
    ("ran", "state"),
    [(-1, "activating"), *((1, s) for s in ("activating", "active", "deactivating", "reloading"))],
)
def test_a_systemd_run_that_ends_before_the_unit_says_it_may_be_at_work(capfd, ran, state):
    """systemd-run ended by a signal, or ended with its unit still at work, in any of the
    states of one (the re-review of #1148, N3): the install may be at work still, which the
    next paste's step 1 says; 1, and the unit left as it is."""
    units = Units(LINES[:1], 3, ran=ran, end={"ActiveState": state})
    code, said = launch(units, capfd)
    how = "by signal 1" if ran < 0 else "with 1, its unit still at work"
    assert code == 1 and said[-1] == (f"{first.SAID} systemd-run ended {how}, and the install "
                                      "may be at work still, in its unit: the next paste says "
                                      "(its step 1)")  # fmt: skip
    assert units.calls[-1] != f"systemctl reset-failed {first.UNIT}.service"


@pytest.mark.parametrize("when", ["running", "returned"])
def test_ctrl_c_ends_the_relay_and_says_to_paste_again(capfd, monkeypatch, when):
    """Ctrl-C reaches the launcher and systemd-run, never the unit (systemd's, outside the
    session): one line, no traceback, and 130, which the block stops at. The line says the
    printing was cut, not the install, which may be at work still, and to paste again, whose
    step 1 asks systemd; never that the install goes on, nor `journalctl -f`. Codex's reviews
    of #1154 (P3) and of #1162: at a Ctrl-C after systemd-run returned, the install had ended,
    and systemd-run may return between a poll and the sleep after it, or for this very Ctrl-C,
    so the launcher can't tell the two cases apart: one line for both. Nothing of the unit's
    record is read, nor the unit unloaded, after the start."""
    units = Units(LINES, 0)

    def interrupted(seconds):
        if when == "running" or units.returncode is not None:
            raise KeyboardInterrupt

    monkeypatch.setattr(units, "sleep", interrupted)
    code, said = launch(units, capfd)
    relayed = [LINES[0][0]] if when == "running" else [line for b in LINES for line in b]
    assert code == 130 and said == [*relayed, (
        f"{first.SAID} interrupted: the printing of the install's lines, not the install, which "
        "may be at work still in its unit. Paste again: its step 1 says whether it is (sudo "
        f"journalctl -u {first.UNIT} -o cat says all it wrote)")]  # fmt: skip
    after = units.calls[units.calls.index("systemd-run") :]
    assert not any(c.startswith(("systemctl show", "systemctl reset-failed")) for c in after)
    assert "`interrupted: …` (Ctrl-C): the install's unit may have run" in " ".join(README.split())


def test_a_journal_that_cant_be_read_changes_no_exit(capfd):
    """A read of the unit's lines that fails says nothing, and the exit is still the
    install's: the block never reads a relay's trouble as the install's end. Out of reads
    after the end, one line says where the install's lines are."""
    code, said = launch(Units(LINES, first.NO_PUSH, fail={"reads"}), capfd)
    assert code == first.NO_PUSH and said == [
        f"{first.SAID} the journal couldn't be read to the install's end: sudo journalctl -u "
        f"{first.UNIT} -o cat says all it wrote"]  # fmt: skip


def test_a_line_is_said_as_printable_text_alone(capfd, monkeypatch):
    """What the unit's processes write reaches the deployer's terminal as text: a control
    character as `?`, a line journald keeps as bytes decoded, a tab kept."""
    units = Units([["a\x1b[2Jb\tc"]])
    assert launch(units, capfd) == (0, ["a?[2Jb\tc"])
    units = Units([["bytes"]])
    real = units.run

    def as_bytes(argv, what, **kw):
        return real(argv, what, **kw).replace('"MESSAGE": "bytes"', '"MESSAGE": [98, 255, 7, 101]')

    monkeypatch.setattr(units, "run", as_bytes)
    assert launch(units, capfd) == (0, ["b�?e"])


def test_the_install_runs_in_its_unit_alone(old, monkeypatch, tmp_path, capfd):
    """`--in-unit` installs only in the first install's unit, by its own cgroup: anywhere else
    it would run outside the update unit's limits. One line, exit 1, and nothing done: no
    state directory made, nothing fetched."""
    cgroup = tmp_path / "cgroup"
    monkeypatch.setattr(first, "CGROUP", str(cgroup))
    user_unit = f"0::/user.slice/user-0.slice/user@0.service/app.slice/{first.UNIT}.service"
    for line, inside in [(f"0::/system.slice/{first.UNIT}.service", True),
                         ("0::/user.slice/user-1000.slice/session-3.scope", False),
                         (user_unit, False),  # a user manager's of that name (Codex, round 2)
                         (f"0::/system.slice/{first.UNIT}.service/x", False),
                         (f"1:name=systemd:/system.slice/{first.UNIT}.service", False),
                         (f"0::/system.slice/other-{first.UNIT}.service", False)]:  # fmt: skip
        cgroup.write_text(line + "\n")
        assert first.confined() is inside, line
    cgroup.unlink()
    assert first.confined() is False
    monkeypatch.setattr(first, "Paths", lambda: old.paths)
    assert first.main(["--in-unit", "v0.3.1", tag_id(old, "v0.3.1")]) == 1
    assert capfd.readouterr().err == (f"{first.SAID} --in-unit installs in {first.UNIT}.service "
                                      "alone, which this file starts without it: nothing was "
                                      "done\n")  # fmt: skip
    assert not (old.root / "var").exists()
    nothing_changed(old)


def test_the_blocks_command_starts_the_unit_and_installs_nothing_itself(old, monkeypatch, capfd):
    """`first.py vX.Y.Z <tag>`, the block's command: the launcher, which installs nothing
    itself, whatever its unit then does."""
    units = Units(LINES, 0)
    monkeypatch.setattr(first, "System", lambda paths: units)
    monkeypatch.setattr(first, "Paths", lambda: old.paths)
    assert first.main(["v0.3.1", tag_id(old, "v0.3.1")]) == 0
    assert units.argv[-3:] == ["--in-unit", "v0.3.1", tag_id(old, "v0.3.1")]
    assert not (old.root / "var").exists()
    nothing_changed(old)


def test_unit_says_the_installs_unit_alone_and_does_nothing(old, monkeypatch, capfd):
    """`--unit`, which the block asks of the verified copy as `ubuntu` before its first change
    (Codex's review of #1148, round 1): the unit's name on stdout, exit 0, and nothing else:
    no path read, no unit started."""
    monkeypatch.setattr(first, "Paths", lambda: old.paths)
    monkeypatch.setattr(first, "System", lambda paths: pytest.fail("a System at --unit"))
    assert first.main(["--unit"]) == 0
    assert capfd.readouterr() == (f"{first.UNIT}\n", "")
    assert first.UNIT == "zab-files-first-install" and not (old.root / "var").exists()
    nothing_changed(old)


def test_spawn_starts_and_never_waits(tmp_path):
    """`host.System.spawn`, the real one: started with a fixed PATH and no stdin, its output
    into the file, and its own exit once it ends."""
    with open(tmp_path / "out", "w+b") as out:
        run = hostmod.System(hostmod.Paths()).spawn(
            ["/bin/sh", "-c", 'echo "$PATH"; read x || echo no-stdin; exit 3'], out
        )
        assert run.wait(timeout=30) == 3
        out.seek(0)
        assert out.read() == b"/usr/bin:/bin\nno-stdin\n"


def test_a_state_path_that_is_no_directory_is_one_line_and_exit_1(old, monkeypatch, capfd):
    """The fresh review of #1144, N5: `_main`'s arm for an OSError outside an install (the
    state directory, the lock). A file where the state directory goes: its name and why, on
    one line, and exit 1, with nothing written."""
    state = old.root / "var/lib/zab-files-update"
    state.parent.mkdir(parents=True)
    state.write_text("no directory\n")
    assert run_main(old, monkeypatch) == 1
    assert capfd.readouterr().err == f"{first.SAID} {state}: File exists\n"
    assert state.read_text() == "no directory\n"
    nothing_changed(old)


def test_anything_unexpected_is_one_line_and_exit_1(old, monkeypatch, capfd):
    """The fresh review of #1144, N4: what no arm names ended in a traceback, where the
    helper's own run ends in one line (`update.outcome_of`). As when `zab-files-selftest`
    doesn't exist, which the push check's probe meets as a KeyError."""

    def no_such_user(*args):
        raise KeyError("getpwnam(): name not found: 'zab-files-selftest'")

    monkeypatch.setattr(first, "push_check", no_such_user)
    assert run_main(old, monkeypatch) == 1
    said = capfd.readouterr().err
    assert said.startswith(f"{first.SAID} internal error: KeyError: it stopped there")
    assert said.count("\n") == 1 and "Traceback" not in said
    nothing_changed(old)


def test_a_same_version_whose_tag_doesnt_verify_exits_1(old, monkeypatch, capfd):
    """A tag refusal before anything is tried (`as_installed`'s) is said, and exits 1."""
    release(old.rig, "v0.3.2", signer="light")
    (old.running / "src/zab/__init__.py").write_text('__version__ = "0.3.2"\n')
    assert run_main(old, monkeypatch, name="v0.3.2") == 1
    assert (
        capfd.readouterr().err
        == f"{first.SAID} v0.3.2: a lightweight tag, which has no signature\n"
    )


@pytest.mark.parametrize(
    "argv",
    [[], ["v0.3.1"], ["0.3.1", "1" * 40], ["v0.3.1", "refs/tags/x"],
     ["--floor", "/opt/zab-files", "v0.3.1", "1" * 40], ["--floor", "/opt/zab-files", "v0.3.1"],
     ["--in-unit"], ["--in-unit", "v0.3.1"], ["--in-unit", "--floor", "/opt/zab-files"],
     ["--unit", "v0.3.1", "1" * 40], ["--unit", "--floor", "/opt/zab-files"],
     ["--unit", "--in-unit"]],
)  # fmt: skip
def test_the_arguments_are_a_release_and_a_tag_objects_id_or_the_floor_alone(argv):
    with pytest.raises(SystemExit) as caught:
        first.main(argv)
    assert caught.value.code == 2


def test_it_runs_on_the_system_python_with_the_tag_checks_alone():
    """As the block runs it: the system python3 -I -B -S on a copy of the release's helper,
    which imports the standard library, its siblings and `zab.admin.tagcheck` alone."""
    from admin.test_admin_imports import HELPER_PROBE, TAGCHECK_IMPORTS

    code = f"import runpy; runpy.run_path({str(SCRIPT)!r}, run_name='__main__')"
    argv = ["/usr/bin/python3", "-I", "-B", "-S", "-c", HELPER_PROBE, code, "--help"]
    done = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=60)  # noqa: S603
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("usage: zab-files-first-install")
    report = json.loads(done.stdout.splitlines()[-1])
    ours = {name: file for name, file in report["modules"].items() if name.split(".")[0] == "zab"}
    assert set(ours) == TAGCHECK_IMPORTS
    siblings = {"host", "staged", "switch", "update"}
    assert all(report["modules"][name].startswith(str(SCRIPT.parent)) for name in siblings)
    others = {name.split(".")[0] for name in report["modules"]} - {"zab", "__main__", *siblings}
    assert others <= set(report["names"]), others - set(report["names"])
