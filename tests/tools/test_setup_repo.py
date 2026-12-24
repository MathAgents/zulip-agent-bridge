"""`zab setup-repo` (SPEC §13.1): the six deploy-key steps against a fake runner and a temp HOME."""

from __future__ import annotations

import io
import os
import stat
import subprocess
import time
from pathlib import Path

import pytest

from zab.tools import setup_repo as sr
from zab.tools.common import RunResult, subprocess_runner

from .fakes import FakeRunner, contains, fail, ok


def keygen_side_effect(argv: list[str]) -> None:
    path = argv[argv.index("-f") + 1]
    with open(path, "w") as f:
        f.write("PRIVATE")
    with open(path + ".pub", "w") as f:
        f.write("ssh-ed25519 AAAAC3fake zab-box-repo\n")


@pytest.mark.parametrize(
    ("spec", "expected"),
    [("alice/thesis", ("alice", "thesis")), (" bob-1/my.repo_2 ", ("bob-1", "my.repo_2"))],
)
def test_parse_repo(spec, expected):
    assert sr.parse_repo(spec) == expected


@pytest.mark.parametrize("bad", ["thesis", "a/b/c", "alice/thesis.git", "al ice/x", "/x", "a/"])
def test_parse_repo_rejects(bad):
    with pytest.raises(ValueError):
        sr.parse_repo(bad)


def test_remote_url_uses_alias_host():
    assert sr.remote_url("alice", "thesis") == "git@github.com-thesis:alice/thesis.git"


def test_ensure_key_generates_once(tmp_path):
    home = str(tmp_path)
    run = FakeRunner(ok(["ssh-keygen"], side_effect=keygen_side_effect))
    pub = sr.ensure_key(run, home, "thesis", "box")
    assert pub.startswith("ssh-ed25519 ")
    argv = run.argvs()[0]
    assert argv[:2] == ["ssh-keygen", "-q"] and "-N" in argv and argv[argv.index("-N") + 1] == ""
    assert argv[argv.index("-t") + 1] == "ed25519"
    assert argv[argv.index("-C") + 1] == "zab-box-thesis"
    assert argv[argv.index("-f") + 1] == os.path.join(home, ".ssh", "zab_thesis")
    assert stat.S_IMODE(os.stat(tmp_path / ".ssh").st_mode) == 0o700
    # second call: the key exists, nothing is run
    assert sr.ensure_key(run, home, "thesis", "box") == pub
    assert len(run.calls) == 1


def test_ensure_key_reports_failure(tmp_path):
    run = FakeRunner(fail(["ssh-keygen"], "ssh-keygen: not found"))
    with pytest.raises(RuntimeError, match="ssh-keygen"):
        sr.ensure_key(run, str(tmp_path), "thesis", "box")


def test_ensure_ssh_config_is_idempotent_and_private(tmp_path):
    home = str(tmp_path)
    os.makedirs(tmp_path / ".ssh")
    assert sr.ensure_ssh_config(home, "alice", "thesis") is True
    cfg = tmp_path / ".ssh" / "config"
    text = cfg.read_text()
    assert "Host github.com-thesis\n" in text
    assert f"IdentityFile {home}/.ssh/zab_thesis" in text
    assert "IdentitiesOnly yes" in text and "StrictHostKeyChecking accept-new" in text
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o600
    assert sr.ensure_ssh_config(home, "alice", "thesis") is False
    assert cfg.read_text().count("Host github.com-thesis") == 1
    # another repo gets its own block; an existing file without a trailing newline is fine
    cfg.write_text(cfg.read_text().rstrip("\n"))
    assert sr.ensure_ssh_config(home, "alice", "other") is True
    assert cfg.read_text().count("\nHost github.com-other\n") == 1


def test_instructions_name_the_settings_page_and_write_access():
    text = sr.instructions("ssh-ed25519 KEY", "alice", "thesis")
    assert "https://github.com/alice/thesis/settings/keys/new" in text
    assert "Allow write access" in text and "ssh-ed25519 KEY" in text


def test_clone_when_missing(tmp_path):
    path = str(tmp_path / "work" / "thesis")
    run = FakeRunner(ok(["git", "clone"]))
    assert sr.clone_or_set_remote(run, "git@github.com-thesis:alice/thesis.git", path) == "cloned"
    assert run.argvs() == [["git", "clone", "--", "git@github.com-thesis:alice/thesis.git", path]]
    assert run.calls[0]["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert run.calls[0]["env"]["LC_ALL"] == "C"
    assert os.path.isdir(tmp_path / "work")


def test_set_remote_when_checkout_exists(tmp_path):
    path = tmp_path / "thesis"
    (path / ".git").mkdir(parents=True)
    (path / ".git" / "index").touch()  # as every finished clone has
    run = FakeRunner(ok(["git", "-C", str(path), "remote", "get-url"]), ok(["git", "-C"]))
    assert sr.clone_or_set_remote(run, "URL", str(path)) == "remote set"
    assert run.argvs()[-1] == ["git", "-C", str(path), "remote", "set-url", "origin", "URL"]
    run2 = FakeRunner(fail(["git", "-C", str(path), "remote", "get-url"]), ok(["git", "-C"]))
    sr.clone_or_set_remote(run2, "URL", str(path))
    assert run2.argvs()[-1] == ["git", "-C", str(path), "remote", "add", "origin", "URL"]


CLONING = "Cloning into '/home/agent/work/thesis'...\n"
KNOWN = "Warning: Permanently added 'github.com' (ED25519) to the list of known hosts.\r\n"
UNREAD = (
    "fatal: Could not read from remote repository.\n\n"
    "Please make sure you have the correct access rights\nand the repository exists.\n"
)
DENIED = "git@github.com: Permission denied (publickey)."
NOT_FOUND = "ERROR: Repository not found."
CHANGED = (
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\r\n"
    "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\r\n"
    "Offending ED25519 key in /home/agent/.ssh/known_hosts:1\r\n"
    "Host key verification failed.\r\n"
)
FAILED_REFS = "error: failed to push some refs to 'github.com-thesis:alice/thesis.git'\n"


@pytest.mark.parametrize(
    ("stderr", "reason"),
    [
        # ssh's reason, unmarked, just above git's closing words
        (CLONING + KNOWN + DENIED + "\r\n" + UNREAD, DENIED),
        (CLONING + CHANGED + UNREAD, "Host key verification failed."),
        (KNOWN + DENIED + "\r\n" + UNREAD, DENIED),  # a push: no `Cloning into`
        # ... and marked: the key file, after which the login is refused
        (
            CLONING
            + 'Load key "/home/agent/.ssh/zab_thesis": error in libcrypto\r\n'
            + f"{DENIED}\r\n{UNREAD}",
            'Load key "/home/agent/.ssh/zab_thesis": error in libcrypto',
        ),
        (
            CLONING
            + "no such identity: /home/agent/.ssh/mine: No such file or directory\r\n"
            + f"{DENIED}\r\n{UNREAD}",
            DENIED,  # another block's key: ssh went on, and the repository's was refused
        ),
        # GitHub's, whatever ssh said of another key first
        (
            CLONING + f'Load key "/home/agent/.ssh/mine": bad permissions\r\n{NOT_FOUND}\n{UNREAD}',
            NOT_FOUND,
        ),
        (CLONING + f"{NOT_FOUND}\n" + UNREAD, NOT_FOUND),
        # git's own: the first says why, and the next ones follow from it
        (
            CLONING
            + "fatal: write error: No space left on device\n"
            + "fatal: fetch-pack: invalid index-pack output\n",
            "fatal: write error: No space left on device",
        ),
        (
            CLONING
            + "error: unable to write file big\nfatal: unable to checkout working tree\n"
            + "warning: Clone succeeded, but checkout failed.\n",
            "error: unable to write file big",
        ),
        (
            CLONING
            + "fetch-pack: unexpected disconnect while reading sideband packet\n"
            + "fatal: early EOF\nfatal: fetch-pack: invalid index-pack output\n",
            "fetch-pack: unexpected disconnect while reading sideband packet",
        ),
        ("a hook's word\nfatal: fetch-pack: invalid index-pack output\n", "a hook's word"),
        # a push that the server's rules, or its settings, reject
        (
            "remote: error: GH013: Repository rule violations found for refs/heads/zab-x.        \n"
            "remote: \nremote: - Cannot create ref due to creations being restricted.        \n"
            "To github.com-thesis:alice/thesis.git\n"
            " ! [remote rejected] HEAD -> zab-x (pre-receive hook declined)\n" + FAILED_REFS,
            "remote: error: GH013: Repository rule violations found for refs/heads/zab-x.",
        ),
        (
            "To github.com-thesis:alice/thesis.git\n"
            " ! [remote rejected] zab-x (deletion prohibited)\n" + FAILED_REFS,
            "! [remote rejected] zab-x (deletion prohibited)",
        ),
        # a push that the repository's own `pre-push` hook stops, and one whose connection ends
        (f"no pushes on Fridays\n{FAILED_REFS}", "no pushes on Fridays"),
        (
            "Connection to github.com closed by remote host.\r\n"
            "fatal: the remote end hung up unexpectedly\n",
            "Connection to github.com closed by remote host.",
        ),
        # nothing but git's closing words, the runner's own words, and nothing at all
        (CLONING + KNOWN + UNREAD, "fatal: Could not read from remote repository."),
        ("timed out after 600 s: git", "timed out after 600 s: git"),
        (CLONING, ""),
    ],
)
def test_git_reason_is_the_line_that_names_the_cause(stderr, reason):
    """The texts are git 2.43.0's and OpenSSH 9.6p1's, from local runs against an sshd and
    stand-ins of it on this machine (#1718), shortened, with GitHub's names put in; GitHub's own
    (`NOT_FOUND`, `GH013`) are from memory."""
    assert sr.git_reason(stderr) == reason


def test_git_reason_is_redacted_before_a_line_is_chosen_and_then_cut():
    key = "-----BEGIN OPENSSH PRIVATE KEY-----\nc2VjcmV0\n-----END OPENSSH PRIVATE KEY-----"
    assert sr.git_reason(f"{key}\n{UNREAD}") == "[redacted]"
    token = "ghp_" + "a" * 36
    reason = sr.git_reason(f"{CLONING}fatal: {token} {'x' * 300}")
    assert reason.startswith("fatal: [redacted] xxx") and len(reason) == 200


class Clock:
    """`time` for the module: `sleep` moves it on, and so does each try, by `per_try`."""

    def __init__(self) -> None:
        self.now, self.slept = 100.0, []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(sr, "time", clock)
    return clock


def refusing(clock: Clock, answers: list[str], per_try: float = 1.0, what: str = "clone"):
    """A clone, or a push, that fails with each of `answers` in turn, each after `per_try`
    seconds; then the next rule's."""
    left = list(answers)

    def rule(argv: list[str]) -> RunResult | None:
        if what not in argv or not left:
            return None
        clock.now += per_try
        return RunResult(128, "", CLONING + left.pop(0) + "\n" + UNREAD)

    return rule


@pytest.mark.parametrize("refusal", [DENIED, NOT_FOUND])
def test_a_refused_clone_is_tried_again_with_yes(tmp_path, clock, refusal):
    """The key was registered a moment ago, and GitHub doesn't know it yet."""
    home, out = str(tmp_path), io.StringIO()
    run = FakeRunner(
        ok(["ssh-keygen"], side_effect=keygen_side_effect),
        refusing(clock, [refusal] * 2),
        ok(["git"]),
    )
    assert sr.setup_repo("alice/thesis", yes=True, run=run, home=home, host="box", out=out) == 0
    clones = [c for c in run.calls if c["argv"][:2] == ["git", "clone"]]
    assert len(clones) == 3 and clock.slept == [5.0, 5.0]
    # the tries share one limit, so that the whole stays within its caller's
    assert [c["timeout_s"] for c in clones] == [600.0, 594.0, 588.0]
    assert out.getvalue().count(f"clone refused: {refusal} Trying again in 5 s\n") == 2


@pytest.mark.parametrize(("per_try", "tries", "spent"), [(1.0, 6, 31), (20.0, 2, 45)])
def test_the_tries_of_a_refused_clone_are_bounded(tmp_path, clock, per_try, tries, spent):
    run = FakeRunner(refusing(clock, [DENIED] * 20, per_try))
    with pytest.raises(RuntimeError) as failed:
        sr.clone_or_set_remote(run, "URL", str(tmp_path / "x"), retry=True, out=io.StringIO())
    first, hint = str(failed.value).split("\n")
    assert first == f"git clone failed ({tries} tries in {spent} s): {DENIED}"
    assert len(run.calls) == tries
    assert "add the key" in hint and "Allow write access" in hint


def test_by_hand_a_refused_clone_ends_at_once_and_says_to_add_the_key(tmp_path, clock):
    run = FakeRunner(
        ok(["ssh-keygen"], side_effect=keygen_side_effect), refusing(clock, [DENIED]), ok(["git"])
    )
    with pytest.raises(RuntimeError, match="add the key") as failed:
        sr.setup_repo(
            "alice/thesis", run=run, home=str(tmp_path), host="box", out=io.StringIO(),
            wait=lambda: None,
        )  # fmt: skip
    assert str(failed.value).startswith(f"git clone failed: {DENIED}\n") and clock.slept == []


@pytest.mark.parametrize(
    "other",
    [
        "ssh: connect to host github.com port 22: Connection refused",
        'Load key "/home/agent/.ssh/zab_thesis": Permission denied\n' + DENIED,
        "fatal: could not create work tree dir 'x': Permission denied",
        f"fatal: the proxy said {NOT_FOUND}",
    ],
)
def test_any_other_failure_of_the_clone_ends_at_once(tmp_path, clock, other):
    run = FakeRunner(refusing(clock, [other] * 2))
    with pytest.raises(RuntimeError) as failed:
        sr.clone_or_set_remote(run, "URL", str(tmp_path / "x"), retry=True, out=io.StringIO())
    assert str(failed.value) == f"git clone failed: {other.splitlines()[0]}"
    assert len(run.calls) == 1 and clock.slept == []


def test_a_wait_that_overruns_begins_no_late_try(tmp_path, clock, monkeypatch):
    run = FakeRunner(refusing(clock, [DENIED] * 2))
    monkeypatch.setattr(clock, "sleep", lambda seconds: setattr(clock, "now", clock.now + 40))
    with pytest.raises(RuntimeError, match=r"git clone failed: git@github\.com: Permission"):
        sr.clone_or_set_remote(run, "URL", str(tmp_path / "x"), retry=True, out=io.StringIO())
    assert len(run.calls) == 1


def checkout(path: Path) -> str:
    """A finished clone, as far as the fake runners' tests need one."""
    (path / ".git").mkdir(parents=True)
    (path / ".git" / "index").touch()
    return str(path)


@pytest.mark.parametrize(("yes", "refusals", "rc"), [(True, 2, 0), (True, 20, 1), (False, 2, 1)])
def test_a_refused_test_push_is_tried_again_with_yes(tmp_path, clock, yes, refusals, rc):
    """Where the checkout exists, the push is the first use of a key registered a moment ago."""
    checkout(tmp_path / "work" / "thesis")
    run = FakeRunner(
        ok(["ssh-keygen"], side_effect=keygen_side_effect),
        refusing(clock, [DENIED] * refusals, what="push"),
        ok(["git"]),
    )
    out = io.StringIO()
    assert rc == sr.setup_repo(
        "alice/thesis", yes=yes, run=run, home=str(tmp_path), host="box", out=out,
        wait=lambda: None,
    )  # fmt: skip
    pushes = [c for c in run.calls if "HEAD:refs/heads/zab-preflight-box" in c["argv"]]
    said = out.getvalue()
    assert said.count(f"push refused: {DENIED} Trying again in 5 s\n") == len(pushes) - 1
    advice = "; re-add the deploy key with “Allow write access”\n"
    if rc == 0:
        assert [c["timeout_s"] for c in pushes] == [120.0, 114.0, 108.0]
        assert said.endswith("write access OK: pushed and deleted zab-preflight-box\n")
    elif yes:
        assert len(pushes) == 6
        assert said.endswith(f"FAILED: push rejected ({DENIED}; 6 tries in 31 s){advice}")
    else:
        assert len(pushes) == 1 and said.endswith(f"FAILED: push rejected ({DENIED}){advice}")


@pytest.mark.parametrize(
    ("why", "advised"),
    [
        (DENIED, True),  # one try, as `zab preflight` has it
        ("ERROR: The key you are authenticating with has been marked as read only.", True),
        ("ERROR: Permission to alice/thesis.git denied to deploy key", True),
        ("ssh: Could not resolve hostname github.com: Name or service not known", False),
    ],
)
def test_only_a_key_without_write_access_is_to_be_added_again(tmp_path, why, advised):
    """GitHub's two sentences as people quote them: discuss.circleci.com/t/31269, and
    github.com/orgs/community/discussions/122833."""
    run = FakeRunner(fail(["git"], f"{why}\n{UNREAD}"))
    done, said = sr.verify_write_access(run, str(tmp_path), "box")
    assert not done and said.startswith(f"push rejected ({why})") and len(run.calls) == 1
    assert ("Allow write access" in said) is advised


def git(*args: str, cwd: Path) -> str:
    argv = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
    done = subprocess.run(argv, cwd=cwd, check=True, capture_output=True, text=True)  # noqa: S603
    return done.stdout


#: ssh's stand-in: refuses the first two logins, then serves `<root>/<owner>/<repo>.git`.
SSH = """#!/bin/sh
root=$(dirname "$0")
echo x >> "$root/logins"
if [ "$(wc -l < "$root/logins")" -le 2 ]; then
  echo "git@github.com: Permission denied (publickey)." >&2; exit 255
fi
for last; do :; done
path=${last#* }; path=${path#\\'}; path=${path%\\'}
exec ${last%% *} "$root/$path"
"""


def test_real_git_is_refused_twice_then_clones_pushes_and_deletes(tmp_path, monkeypatch):
    """The whole command with git itself; only ssh and ssh-keygen are stand-ins. No try finds
    anything of the one before it."""
    root, home = tmp_path / "github", tmp_path / "home"
    (root / "alice").mkdir(parents=True)
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    ssh = root / "ssh"
    ssh.write_text(SSH)
    ssh.chmod(0o755)
    monkeypatch.setenv("GIT_SSH_COMMAND", str(ssh))
    monkeypatch.setenv("GIT_SSH_VARIANT", "ssh")  # else git first runs it with -G, to find out
    monkeypatch.setattr(sr, "REFUSED_WAIT_S", 0.01)
    git("init", "-q", "-b", "main", "src", cwd=tmp_path)
    git("commit", "-q", "--allow-empty", "-m", "first", cwd=tmp_path / "src")
    git("clone", "-q", "--bare", "src", "github/alice/thesis.git", cwd=tmp_path)

    def run(argv, **kwargs):
        if argv[0] == "ssh-keygen":
            keygen_side_effect(argv)
            return RunResult(0, "", "")
        if argv[1] == "clone":
            assert os.listdir(home / "work") == []
        return subprocess_runner(argv, **kwargs)

    out = io.StringIO()
    rc = sr.setup_repo("alice/thesis", yes=True, run=run, home=str(home), host="box", out=out)
    assert rc == 0, out.getvalue()
    assert out.getvalue().count("clone refused: git@github.com: Permission denied") == 2
    assert out.getvalue().endswith("write access OK: pushed and deleted zab-preflight-box\n")
    work = home / "work"
    assert os.listdir(work) == ["thesis"] and git("status", "-s", cwd=work / "thesis") == ""
    assert git("log", "--format=%s", cwd=work / "thesis") == "first\n"


#: ssh's stand-in for a clone that never ends: it says that it started, and ends with git.
HANGING_SSH = """#!/bin/sh
touch "$(dirname "$0")/started"
exec cat
"""


def test_a_killed_clone_is_said_to_be_one_and_is_never_taken_for_a_checkout(tmp_path, monkeypatch):
    """git itself, killed while it fetches, as at the limit: it leaves a `.git` without a commit,
    which the next run took for a checkout. Nothing of it is removed: within ten minutes someone
    may have put a repository of their own there (Codex on #1740)."""
    ssh, path = tmp_path / "ssh", tmp_path / "work" / "thesis"
    ssh.write_text(HANGING_SSH)
    ssh.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_SSH_COMMAND", str(ssh))
    monkeypatch.setenv("GIT_SSH_VARIANT", "ssh")

    def killed(argv, *, timeout_s, env):
        with subprocess.Popen(argv, env=env, stderr=subprocess.DEVNULL) as proc:  # noqa: S603
            while not (tmp_path / "started").exists() and proc.poll() is None:
                time.sleep(0.01)
            proc.kill()
        return RunResult(-1, "", "timed out after 600 s: git")

    with pytest.raises(RuntimeError) as failed:
        sr.clone_or_set_remote(killed, "git@github.com-thesis:alice/thesis.git", str(path))
    assert str(failed.value) == (
        f"git clone failed: timed out after 600 s: git\n{path} is left unfinished: remove it, if "
        "nothing in it is needed, and run this again."
    )
    with pytest.raises(RuntimeError, match=rf"^{path} has no git index \(an unfinished clone, or"):
        sr.clone_or_set_remote(subprocess_runner, "URL", str(path))
    assert (path / ".git" / "HEAD").exists()
    assert git("remote", "get-url", "origin", cwd=path) == "URL\n"  # set, for whoever mends it


def test_a_clone_whose_files_were_not_checked_out_is_never_taken_for_a_checkout(
    tmp_path, monkeypatch
):
    """git itself, whose checkout fails (a filter that fails stands for a full disk): it keeps the
    clone, whose next run passed the test push with files missing."""
    git("init", "-q", "-b", "main", "src", cwd=tmp_path)
    (tmp_path / "src" / "a").write_text("a")
    (tmp_path / "src" / ".gitattributes").write_text("a filter=full\n")
    git("add", ".", cwd=tmp_path / "src")
    git("commit", "-q", "-m", "first", cwd=tmp_path / "src")
    # a file of the test's own: `git config --global` writes to the developer's where
    # GIT_CONFIG_GLOBAL or XDG_CONFIG_HOME is set, whatever HOME is
    config = tmp_path / "gitconfig"
    config.write_text('[filter "full"]\n\tsmudge = false\n\trequired = true\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    url, path = str(tmp_path / "src"), str(tmp_path / "thesis")
    with pytest.raises(RuntimeError, match=r"^git clone failed: error: .*\n.* is left unfinished"):
        sr.clone_or_set_remote(subprocess_runner, url, path)
    assert ".gitattributes" in os.listdir(path)
    with pytest.raises(RuntimeError, match="has no git index "):
        sr.clone_or_set_remote(subprocess_runner, url, path)


def test_an_empty_repositorys_clone_is_told_to_commit_first(tmp_path):
    """#1718: git itself, by hand on a repository just made on GitHub. The first run said only `src
    refspec HEAD does not match any`, and the next ones to remove the clone, which never helps."""
    git("init", "-q", "--bare", "empty.git", cwd=tmp_path)
    url, path = str(tmp_path / "empty.git"), tmp_path / "thesis"
    assert sr.clone_or_set_remote(subprocess_runner, url, str(path)) == "cloned"
    done, said = sr.verify_write_access(subprocess_runner, str(path), "box")
    assert not done and said == (
        "push rejected (error: src refspec HEAD does not match any); nothing is committed in "
        f"{path} yet: commit and push, then run this again"
    )
    git("commit", "-q", "--allow-empty", "-m", "first", cwd=path)
    # before the test branch, which GitHub would make the default (Codex on #1754)
    git("push", "-q", "origin", "HEAD", cwd=path)
    assert sr.clone_or_set_remote(subprocess_runner, url, str(path)) == "remote set"
    assert sr.verify_write_access(subprocess_runner, str(path), "box")[0]


def test_verify_write_access_pushes_then_deletes(tmp_path):
    run = FakeRunner(ok(["git"]))
    ok_, detail = sr.verify_write_access(run, str(tmp_path), "box")
    assert ok_ and "zab-preflight-box" in detail
    a = run.argvs()
    assert a[0][-2:] == ["origin", "HEAD:refs/heads/zab-preflight-box"]
    assert a[1][-3:] == ["origin", "--delete", "zab-preflight-box"]


def test_verify_write_access_rejected_names_the_fix(tmp_path):
    run = FakeRunner(
        contains(
            "HEAD:refs/heads/",
            RunResult(
                128, "", "ERROR: The key you are authenticating with has been marked as read only."
            ),
        )
    )
    ok_, detail = sr.verify_write_access(run, str(tmp_path), "box")
    assert not ok_
    assert "Allow write access" in detail and "read only" in detail
    assert len(run.calls) == 1  # no delete attempted


def test_verify_write_access_delete_failure_is_a_warning_not_an_error(tmp_path):
    run = FakeRunner(contains("--delete", RunResult(1, "", "remote: cannot delete")), ok(["git"]))
    ok_, detail = sr.verify_write_access(run, str(tmp_path), "box")
    assert ok_ and "could not delete" in detail


def test_a_refused_deletion_is_tried_again_with_yes(tmp_path, clock):
    """#1718: a new key's second use may be refused as its first is: the branch stayed there."""
    run = FakeRunner(refusing(clock, [DENIED] * 2, what="--delete"), ok(["git"]))
    said = sr.verify_write_access(run, str(tmp_path), "box", retry=True, out=io.StringIO())
    assert said == (True, "pushed and deleted zab-preflight-box") and len(run.calls) == 4


def test_a_failed_push_and_a_failed_deletion_say_why(tmp_path):
    """The line that names the cause, never the first one, here ssh's warning (#1718)."""
    read_only = "ERROR: The key you are authenticating with has been marked as read only."
    run = FakeRunner(fail(["git"], KNOWN + read_only + "\n" + UNREAD))
    done, said = sr.verify_write_access(run, str(tmp_path), "box")
    assert not done and said.startswith(f"push rejected ({read_only}); ")
    silent = sr.verify_write_access(FakeRunner(fail(["git"], "", 3)), str(tmp_path), "box")
    assert silent == (False, "push rejected (exit 3)")
    why = "! [remote rejected] zab-x (deletion prohibited)"
    refused = RunResult(
        1, "", f"{KNOWN}To github.com-thesis:alice/thesis.git\n {why}\n{FAILED_REFS}"
    )
    run = FakeRunner(contains("--delete", refused), ok(["git"]))
    done, said = sr.verify_write_access(run, str(tmp_path), "box")
    assert done and said.endswith(f"could not delete it: {why}")


def test_setup_repo_end_to_end(tmp_path):
    home = str(tmp_path)
    run = FakeRunner(ok(["ssh-keygen"], side_effect=keygen_side_effect), ok(["git"]))
    out = io.StringIO()
    waited = []
    rc = sr.setup_repo(
        "alice/thesis", run=run, home=home, host="box", out=out, wait=lambda: waited.append(1)
    )
    assert rc == 0 and waited == [1]
    text = out.getvalue()
    assert "settings/keys/new" in text and "write access OK" in text
    assert f"cloned: {home}/work/thesis" in text
    clone = next(a for a in run.argvs() if a[:2] == ["git", "clone"])
    assert clone[-2:] == ["git@github.com-thesis:alice/thesis.git", f"{home}/work/thesis"]
    # --yes skips the wait and a failing push exits 1
    run2 = FakeRunner(
        ok(["ssh-keygen"], side_effect=keygen_side_effect),
        contains("HEAD:refs/heads/", RunResult(128, "", "denied")),
        ok(["git"]),
    )
    rc = sr.setup_repo("alice/thesis", yes=True, run=run2, home=home, host="box", out=io.StringIO())
    assert rc == 1


def test_main_reports_bad_spec(capsys):
    assert sr.main(["not-a-repo"]) == 1
    assert "OWNER/REPO" in capsys.readouterr().err


def test_main_says_what_the_system_refused(tmp_path, monkeypatch, capsys):
    """A disk that is full, or a directory that can't be made: one line, never a traceback, whose
    first line is what a provisioning row would quote."""
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("HOME", str(tmp_path / "file"))
    assert sr.main(["alice/thesis", "--yes"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("zab setup-repo: [Errno 20] Not a directory") and err.count("\n") == 1


def test_no_shell_strings_anywhere(tmp_path):
    """No shell strings (CONTRIBUTING.md, rule 3): every argv element is a plain string, no `sh -c`,
    no joined commands."""
    run = FakeRunner(ok(["ssh-keygen"], side_effect=keygen_side_effect), ok(["git"]))
    home = str(tmp_path)
    sr.setup_repo("alice/thesis", yes=True, run=run, home=home, host="box", out=io.StringIO())
    for argv in run.argvs():
        assert argv[0] in ("ssh-keygen", "git")
        assert "-c" not in argv[:2] and not any(";" in a or "&&" in a for a in argv)


def test_setup_repo_records_the_checkout_for_preflight(tmp_path):
    home = str(tmp_path)
    run = FakeRunner(ok(["ssh-keygen"], side_effect=keygen_side_effect), ok(["git"]))
    path = str(tmp_path / "elsewhere" / "proj")
    sr.setup_repo(
        "alice/thesis", path=path, yes=True, run=run, home=home, host="box", out=io.StringIO()
    )
    with open(sr.record_path(home), encoding="utf-8") as f:
        assert f.read() == path + "\n"
    # `link/../next` is beside what the link points to, where git goes, and so is the record
    (tmp_path / "link").symlink_to(checkout(tmp_path / "else" / "where" / "proj"))
    checkout(tmp_path / "else" / "where" / "next")
    sr.record_checkout(home, str(tmp_path / "link" / ".." / "next"))
    with open(sr.record_path(home), encoding="utf-8") as f:
        assert f.read() == str(tmp_path / "else" / "where" / "next") + "\n"
