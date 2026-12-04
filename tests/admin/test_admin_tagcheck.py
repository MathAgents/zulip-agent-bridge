"""`zab.admin.tagcheck` (#993): the tag checks both hosts make. The upgrade helpers' tests
(`tests/workshop/test_adminserver_upgrade.py`) make them through `upgradehelper`'s wrappers;
these, directly (review of #1118, N1, N2), on a repository of their own with a throwaway SSH
key, as the rig signs (`test_adminserver_deploy.Rig.sign`)."""

import os
import pathlib
import shutil
import subprocess

import pytest

from zab.admin import config, tagcheck

pytestmark = pytest.mark.skipif(
    not (shutil.which("ssh-keygen") and os.path.exists(tagcheck.GIT)), reason="no git or ssh-keygen"
)
ENV = {
    "PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.org",
    "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.org",
}  # fmt: skip


class Signed:
    """A repository with v0.1.0 committed and tagged, and a signer's allowed_signers."""

    def __init__(self, tmp: pathlib.Path) -> None:
        self.path, self.key = tmp / "repo", tmp / "key"
        keygen = [shutil.which("ssh-keygen") or "ssh-keygen", "-q", "-t", "ed25519", "-N", ""]
        subprocess.run([*keygen, "-f", self.key], check=True)  # noqa: S603 - an argument list
        pub = self.key.with_suffix(".pub").read_text().strip()
        self.signers = tmp / "allowed_signers"
        self.signers.write_text(f'drew@example.org namespaces="git" {pub}\n')
        self.git("init", "-q", "-b", "main", str(self.path))
        self.repo = tagcheck.Repo(str(self.path), ENV)

    def git(self, *args: str) -> str:
        argv = [tagcheck.GIT, *(["-C", str(self.path)] if args[0] != "init" else []), *args]
        done = subprocess.run(argv, env=ENV, capture_output=True, text=True, check=True)  # noqa: S603
        return done.stdout.strip()

    def release(self, name: str, target: str = "HEAD", signed: bool = True) -> None:
        (self.path / "pyproject.toml").write_text(f'[project]\nversion = "{name[1:]}"\n')
        self.git("add", "-A")
        self.git("commit", "-q", "-m", name)
        sign = ["-c", "gpg.format=ssh", "-c", f"user.signingkey={self.key}", "tag", "-s"]
        self.git(*(sign if signed else ["tag", "-a"]), "-m", name, name, target)

    def verify(self, name: str, **kw) -> tagcheck.Tag:
        kw = {"release": "final", "where": "refs/tags", **kw}
        return tagcheck.verify(self.repo, name, str(self.signers), **kw)


@pytest.fixture
def signed(tmp_path):
    repo = Signed(tmp_path)
    repo.release("v0.1.0")
    return repo


def refused(call, text: str) -> None:
    with pytest.raises(tagcheck.TagRefused) as caught:
        call()
    assert text in str(caught.value), str(caught.value)


def test_the_release_patterns_are_admin_tomls():
    """The files host doesn't import `zab.admin.config`: its copy of the patterns is the same."""
    assert tagcheck.RELEASE_PATTERNS == config.RELEASE_PATTERNS


def test_a_signed_tag_verifies(signed):
    tag = signed.verify("v0.1.0")
    assert (tag.name, tag.commit, tag.signer) == ("v0.1.0", signed.git("rev-parse", "HEAD"),
                                                  "drew@example.org")  # fmt: skip


@pytest.mark.parametrize("contents", [None, ""])
def test_no_allowed_signers_is_refused(signed, contents):
    """tagcheck.py's empty or missing allowed_signers check."""
    if contents is None:
        signed.signers.unlink()
    else:
        signed.signers.write_text(contents)
    refused(lambda: signed.verify("v0.1.0"), "no allowed signers")


def test_a_signed_tag_of_a_tree_is_refused(signed):
    """The `type commit` check: a signed tag object of the commit's tree, not of a commit."""
    signed.release("v0.2.0", target="HEAD^{tree}")
    refused(lambda: signed.verify("v0.2.0"), "v0.2.0: not a tag of a commit")


@pytest.mark.parametrize(
    ("code", "output"),
    [(0, "a verify-tag that printed no good line\n"),
     (1, 'Good "git" signature for drew@example.org with ED25519 key SHA256:abc\n')],
)  # fmt: skip
def test_verify_tag_must_both_succeed_and_say_good(signed, monkeypatch, code, output):
    """Review of #1118, N1: `exit != 0 or no Good line` refuses; with `and`, either one alone
    would pass. verify-tag's answer is forged; every other git call runs."""
    real = subprocess.run

    def forged(argv, **kw):
        if "verify-tag" in argv:
            return subprocess.CompletedProcess(argv, code, output, "")
        return real(argv, **kw)

    monkeypatch.setattr(tagcheck.subprocess, "run", forged)
    refused(lambda: signed.verify("v0.1.0"), "v0.1.0: not signed by a key in")


@pytest.mark.parametrize(
    ("where", "held", "text"),
    [("refs/tags", "release_repo", "v0.9.0: no such tag in release_repo"),
     ("refs/fetched", "the server's copy", "v0.9.0: no such tag in the server's copy")],
)  # fmt: skip
def test_a_missing_tag_is_named_where_it_was_looked_for(signed, where, held, text):
    refused(lambda: signed.verify("v0.9.0", where=where, held=held), text)


@pytest.mark.parametrize(
    ("release", "text"),
    [("", "admin.toml's release is not one of final, rc"),
     ("beta", "admin.toml's release is not one of final, rc")],
)  # fmt: skip
def test_a_release_pattern_that_isnt_one_is_refused_never_a_base(signed, release, text):
    """Review of #1118, N2: only None, said outright, verifies a base without a pattern; an
    empty or unknown `release` is refused, never a KeyError."""
    refused(lambda: signed.verify("v0.1.0", release=release), text)


def test_a_base_takes_no_pattern_and_a_final_host_no_candidate(signed):
    signed.release("v0.2.0rc1")
    assert signed.verify("v0.2.0rc1", release=None).name == "v0.2.0rc1"
    assert signed.verify("v0.2.0rc1", release="rc").name == "v0.2.0rc1"
    refused(lambda: signed.verify("v0.2.0rc1"), "a release candidate, and admin.toml has release")


def test_vkey_orders_candidates_before_their_release():
    """Review of #1118, N1: the newer-than checks rest on this order."""
    names = ["v0.9.9", "v1.2.3rc1", "v1.2.3rc2", "v1.2.3rc10", "v1.2.3", "v1.2.4rc0", "v1.10.0"]
    assert sorted(reversed(names), key=tagcheck.vkey) == names
    refused(lambda: tagcheck.vkey("1.2.3"), "1.2.3: not a release name")
