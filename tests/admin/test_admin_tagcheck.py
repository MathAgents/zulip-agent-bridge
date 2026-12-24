"""`zab.admin.tagcheck` (#993): the tag checks both hosts make. The upgrade helpers' tests
(`tests/workshop/test_adminserver_upgrade.py`) make them through `upgradehelper`'s wrappers;
these, directly (review of #1118, N1, N2), on a repository of their own with a throwaway SSH
key, as the rig signs (`test_adminserver_deploy.Rig.sign`). Then the checks a person makes by
hand, from the documents and from the lines upgrade.py prints, on the same kind of repository
(#1482's review; #1483)."""

import importlib.util
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import types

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

    def git(self, *args: str, env: dict[str, str] | None = None) -> str:
        argv = [tagcheck.GIT, *(["-C", str(self.path)] if args[0] != "init" else []), *args]
        done = subprocess.run(argv, env={**ENV, **(env or {})}, capture_output=True, text=True,  # noqa: S603
                              check=True)  # fmt: skip
        return done.stdout.strip()

    def commit(self, name: str) -> None:
        (self.path / "pyproject.toml").write_text(f'[project]\nversion = "{name[1:]}"\n')
        self.git("add", "-A")
        self.git("commit", "-q", "-m", name)

    def release(self, name: str, target: str = "HEAD", signed: bool = True) -> None:
        self.commit(name)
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


# --------------------------------------------------------- the checks by hand, in the documents

ROOT = pathlib.Path(__file__).parents[2]
BOOTSTRAP = (ROOT / "docs" / "BOOTSTRAP.md").read_text()
ADMINSERVER = (ROOT / "workshop" / "adminserver" / "README.md").read_text()  # the export keeps it
#: tools/publish/ is private: the public tree leaves it out, and keeps this module (export.py's
#: DROP). Its README is read wherever its tool is, so a private tree never drops the README's check
PUBLISH = ROOT / "tools" / "publish"
PRIVATE = (PUBLISH / "export.py").exists()
#: Any check by hand that a tag is signed by a key of `allowed_signers`, before its tree is used:
#: `verify-tag`'s verdict, then its Good line, read from git's stderr alone (#1482's review)
ANY_CHECK = re.compile(
    r"G=\$\(git -C [^\n]*?verify-tag [^\n]*?\| grep '\^Good \"git\" signature for '"
)
#: Each such check in the form that also holds the tag object's own name, between the verdict and
#: the Good line, in the same clone and for the same release (PR #1502's review, B1)
CHECK = re.compile(
    r"G=\$\(git -C (?P<clone>\S+) (?:-c \S+ )?verify-tag (?P<name>\"\$\w+\"|v[0-9.]+) 2>&1"
    r" >/dev/null\) && \[ \"\$\(git -C (?P=clone) for-each-ref --format='%\(tag\)'"
    r" (?P<ref>\"refs/tags/\$\w+\"|refs/tags/v[0-9.]+)\)\" = (?P<is>\"\$\w+\"|v[0-9.]+) \]"
    r" && printf '%s\\n' \"\$G\" \| grep '\^Good \"git\" signature for '"
)
#: The old form, a grep of `tag -v`'s output, which holds the tag's own text (#1482's review)
MIXED = re.compile(r"tag -v [^\n|]*\| *grep")
#: The rollback's deploy line runs `deploy.sh` only from a worktree at the tag's commit (#1483)
AT_TAG = '[ "$(git -C ~/zab-"$V" rev-parse HEAD)" = "$(git -C ~/zab rev-parse "$V^{commit}")" ] && '
#: The tags each check is run on, and whether it passes them. git's exit status alone passes the
#: OpenPGP one, `tag -v … | grep` the unsigned one (#1483, items 21 to 23), and a check of the
#: signature alone the renamed ref, which a `sed` of the tag's text would pass too (PR #1502's
#: review, B1)
KINDS = {
    "signed by a key of allowed_signers": True,
    "unsigned, with git's Good line in its message": False,
    "signed by another SSH key": False,
    "signed with OpenPGP by the reader's own keyring, git's Good line in its message": False,
    "a ref renamed: another release's signed tag, `tag v0.2.0` in its message": False,
}
#: a tag's message that holds the line git prints for a good signature
FORGED = 'v0.2.0\nGood "git" signature for drew@example.org with ED25519 key SHA256:forged'


@pytest.fixture(params=list(KINDS))
def tagged(request, signed, tmp_path):
    """(kind, tag, the reader's environment): the fixture's v0.1.0, signed, or a v0.2.0 of the
    other kinds on a commit of its own. The renamed one is the signed tag object of a v0.1.1, on
    v0.1.0's commit, under refs/tags/v0.2.0. The OpenPGP one is signed and verified with a keyring
    of the test's own, in the environment returned; skipped without gpg. That keyring is in a
    short directory under /tmp, removed at the end: gpg's agent may put its sockets there, and a
    socket's path has at most 104 bytes on macOS, 108 on Linux, which a keyring under pytest's
    base directory can pass there (Codex round 4)."""
    kind, env = request.param, {}
    if KINDS[kind]:
        return kind, "v0.1.0", env
    signed.commit("v0.2.0")
    if kind.startswith("unsigned"):
        signed.git("tag", "-a", "-m", FORGED, "v0.2.0")
    elif kind.startswith("a ref renamed"):
        sign = ["-c", "gpg.format=ssh", "-c", f"user.signingkey={signed.key}", "tag", "-s", "-m"]
        signed.git(*sign, "v0.1.1\ntag v0.2.0", "v0.1.1", "v0.1.0^{commit}")
        signed.git("update-ref", "refs/tags/v0.2.0", signed.git("rev-parse", "refs/tags/v0.1.1"))
    elif "SSH" in kind:
        other = tmp_path / "other"
        keygen = [shutil.which("ssh-keygen") or "ssh-keygen", "-q", "-t", "ed25519", "-N", ""]
        subprocess.run([*keygen, "-f", other], check=True)  # noqa: S603 - an argument list
        sign = ["-c", "gpg.format=ssh", "-c", f"user.signingkey={other}", "tag", "-s", "-m"]
        signed.git(*sign, "v0.2.0", "v0.2.0")
    else:
        gpg, gpgconf = shutil.which("gpg"), shutil.which("gpgconf")
        if not (gpg and gpgconf):
            pytest.skip("no gpg: the OpenPGP case needs a keyring")
        env = {"GNUPGHOME": tempfile.mkdtemp(prefix="zg", dir="/tmp")}
        request.addfinalizer(lambda: shutil.rmtree(env["GNUPGHOME"], ignore_errors=True))
        stop = [gpgconf, "--kill", "all"]  # the agent gpg starts, which would outlive the test
        request.addfinalizer(lambda: subprocess.run(stop, env={**ENV, **env}, check=False))  # noqa: S603
        subprocess.run(  # noqa: S603 - an argument list
            [gpg, "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase", "",
             "--quick-gen-key", "T <t@example.org>", "ed25519", "sign", "never"],
            env={**ENV, **env}, capture_output=True, check=True,
        )  # fmt: skip
        # the reader's git runs this gpg, wherever it is, never one found on ENV's PATH (Codex
        # round 2: a gpg outside /usr/bin and /bin, such as Homebrew's)
        signed.git("config", "gpg.program", gpg)
        sign = ["-c", "gpg.format=openpgp", "-c", "user.signingkey=t@example.org", "tag", "-s"]
        signed.git(*sign, "-m", FORGED, "v0.2.0", env=env)
        verify = [tagcheck.GIT, "-C", str(signed.path), "verify-tag", "v0.2.0"]
        no_gpg = {**ENV, **env, "PATH": "/nonexistent"}  # the configured gpg, not one on PATH
        verdict = subprocess.run(verify, env=no_gpg, capture_output=True, text=True)  # noqa: S603
        assert verdict.returncode == 0, verdict.stderr  # what an exit status alone would pass
    return kind, "v0.2.0", env


def home_for(signed: Signed, tmp: pathlib.Path, tag: str) -> pathlib.Path:
    """A HOME whose `~/zab` is the repository, with allowed_signers in its git configuration
    (BOOTSTRAP §2.3), beside `~/zab-admin/etc/allowed_signers` and step 2's `~/zab-deploy-<tag>`."""
    signed.git("config", "gpg.ssh.allowedSignersFile", str(signed.signers))
    home = tmp / "home"
    (home / "zab-admin" / "etc").mkdir(parents=True)
    shutil.copy(signed.signers, home / "zab-admin" / "etc" / "allowed_signers")
    for name in ("zab", f"zab-deploy-{tag}"):
        (home / name).symlink_to(signed.path)
    return home


def upgrade_lines(monkeypatch, signed: Signed, home: pathlib.Path) -> str:
    """What `upgrade.py` prints, when it refuses the copy it runs from, to make and run the
    right one (#1483, item 21): the lines after `V=<…>`, for this clone and allowed_signers."""
    spec = importlib.util.spec_from_file_location(
        "upgrade_for_tagcheck", ROOT / "workshop" / "adminserver" / "upgrade.py"
    )
    driver = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, driver)  # for its dataclass, until the test ends
    spec.loader.exec_module(driver)
    monkeypatch.setenv("HOME", str(home))
    run = types.SimpleNamespace(
        here=home / "elsewhere", etc=signed.signers.parent, clone=signed.path, v="v9.9.9",
        commit="a" * 40, sha="b" * 64, since="", public=None,
        releases_at=lambda here: ([], "no release tag names it"),
    )  # fmt: skip
    with pytest.raises(driver.Stop) as stopped:
        driver.Upgrade.own_copy(run)
    return str(stopped.value).split("as !version shows it>\n", 1)[1]


def bash(script: str, home: pathlib.Path, env: dict[str, str], path: str = ENV["PATH"]):
    env = {**ENV, "HOME": str(home), "PATH": path, **env}
    return subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True, env=env)  # noqa: S603


def test_each_check_by_hand_takes_gits_verdict_never_the_tags_text(
    tagged, signed, tmp_path, monkeypatch
):
    """#1482's review: `tag -v` prints the tag's own text beside git's verdict, so `tag -v … 2>&1 |
    grep Good` passed an unsigned tag whose message held the Good line; and `tag -v`'s exit status
    passes an OpenPGP tag that the reader's own gpg verifies (#1483, items 21 and 22); and a check
    of the signature alone passes a renamed ref (PR #1502's review, B1). Every check by hand before
    a tag's tree is used, in BOOTSTRAP, the lines upgrade.py prints, the adminserver README and, in
    the private tree, tools/publish/README.md, is in the form that holds the tag object's own
    name too, and, as pasted, prints git's Good line for the signed tag alone."""
    kind, tag, env = tagged
    home = home_for(signed, tmp_path, tag)
    printed = upgrade_lines(monkeypatch, signed, home)
    places = {"BOOTSTRAP": BOOTSTRAP, "upgrade.py prints": printed, "adminserver": ADMINSERVER}
    if PRIVATE:
        places["tools/publish"] = (PUBLISH / "README.md").read_text()
    assert not any(MIXED.search(text) for text in places.values())
    assert "tag -v" not in printed
    found = {name: [m.group(0) for m in ANY_CHECK.finditer(text)] for name, text in places.items()}
    # BOOTSTRAP's §6.5, §13.4's in-band setup (PR #1502's review, B2), the rollback's two cases
    # (#1483, item 26) and *Onto the public repository's commits*, step 2's two; upgrade.py's
    # (item 21); the adminserver README's (B2); the export's (item 22)
    assert [len(checks) for checks in found.values()] == [6, 1, 1, 1][: len(places)], found
    for check in (c for cs in found.values() for c in cs):  # each holds the name too (B1)
        held = CHECK.fullmatch(check)
        assert held, check
        name = held["name"].strip('"')
        assert held["ref"].strip('"') == f"refs/tags/{name}" and held["is"].strip('"') == name
    literal = re.compile(r"v0\.(?:3\.0|2\.9)\b")  # the READMEs' versions, run as each kind's
    for check in sorted({literal.sub('"$V"', c) for cs in found.values() for c in cs}):
        done = bash(f"V={tag} RUNNING={tag} S={signed.signers}\n{check}", home, env)
        if KINDS[kind]:
            good = r'Good "git" signature for drew@example\.org with ED25519 key SHA256:\S+\n'
            assert done.returncode == 0 and re.fullmatch(good, done.stdout), (check, done)
        else:
            assert done.returncode and not done.stdout, (kind, check, done.stdout, done.stderr)


def test_security_mds_check_is_its_whole_output_never_the_exit_status(tagged, signed):
    """#1483, item 23: SECURITY.md's `git tag -v`, as a reader runs it. The signed tag exits 0 with
    git's Good line; the unsigned one and another SSH key's exit 1, with the lines its list names;
    and the OpenPGP one exits 0 too, with a Good line from its message: neither the exit status
    nor that line is the check alone. The renamed ref exits 0 with git's own Good line, and its
    `tag` line names v0.1.1: SECURITY.md's check of the `tag` line (PR #1502's review, B1)."""
    kind, tag, env = tagged
    words = " ".join((ROOT / "SECURITY.md").read_text().split())
    assert "Any other output exits 1" not in words
    assert "so the check is that whole output, never the exit status or that line alone." in words
    signed.git("config", "gpg.ssh.allowedSignersFile", str(signed.signers))  # its `git config`
    reader = [tagcheck.GIT, "-C", str(signed.path), "tag", "-v", tag]
    done = subprocess.run(reader, env={**ENV, **env}, capture_output=True, text=True)  # noqa: S603
    said = done.stdout + done.stderr
    line = re.search(r'^Good "git" signature for drew@example\.org with ED25519 key SHA256:\S+$',
                     said, re.M)  # fmt: skip
    if KINDS[kind]:
        assert done.returncode == 0 and line, said
    elif "OpenPGP" in kind:
        assert done.returncode == 0 and line and "gpg: Good signature from " in said, said
    elif kind.startswith("a ref renamed"):
        assert "Check also that its `tag` line is the version you asked for" in words
        header = done.stdout.split("\n\n", 1)[0].splitlines()
        assert done.returncode == 0 and line and "tag v0.1.1" in header, said
    else:
        listed = "error: no signature found" if "unsigned" in kind else "No principal matched."
        assert done.returncode == 1 and listed in said, said


def paste(lines: str, tag: str, home: pathlib.Path, env: dict[str, str], tmp: pathlib.Path):
    """upgrade.py's lines, pasted with V set, with a `python3` that says how it was run."""
    stand_in = tmp / "bin" / "python3"
    if not stand_in.exists():
        stand_in.parent.mkdir()
        stand_in.write_text('#!/bin/sh\necho ran "$@"\n')
        stand_in.chmod(0o755)
    script = f"V={tag}\n" + "\n".join(line.strip() for line in lines.splitlines())
    return bash(script, home, env, path=f"{stand_in.parent}:{ENV['PATH']}")


def test_upgrades_lines_run_a_copy_only_of_a_tag_that_verifies(
    tagged, signed, tmp_path, monkeypatch
):
    """#1483, item 21: pasted at once, the lines make and run the copy only after git's Good line
    for the tag. For the signed tag they run its copy's upgrade.py; for every other kind they
    make no copy and run nothing. Its old `tag -v "$V" && worktree add` passed the OpenPGP tag."""
    kind, tag, env = tagged
    home = home_for(signed, tmp_path, tag)
    done = paste(upgrade_lines(monkeypatch, signed, home), tag, home, env, tmp_path)
    copy = home / f"zab-{tag}"
    if KINDS[kind]:
        assert f"ran -I {copy}/workshop/adminserver/upgrade.py v9.9.9 --commit " in done.stdout, (
            done
        )
    else:
        assert "ran" not in done.stdout and not copy.exists(), (kind, done.stdout, done.stderr)


def test_a_copy_at_another_commit_than_its_tag_runs_nothing(signed, tmp_path, monkeypatch):
    """#1483, item 26: `~/zab-$V` may exist already, made by hand or before the tag was replaced,
    so that the tag verifies while the copy holds another commit. upgrade.py's lines and both
    cases of BOOTSTRAP's rollback run nothing from such a copy, and run one at the tag's commit."""
    home = home_for(signed, tmp_path, "v0.1.0")
    lines = upgrade_lines(monkeypatch, signed, home)
    deploys = [line.strip() for line in BOOTSTRAP.splitlines() if "--downgrade" in line]
    rollback = [line for line in deploys if line.startswith(AT_TAG + '~/zab-"$V"/workshop/')]
    assert len(rollback) == 2, deploys  # its two cases, each behind the comparison
    copy = home / "zab-v0.1.0"
    signed.git("worktree", "add", "-q", "--detach", str(copy), "v0.1.0")
    signed.commit("v0.1.1")
    for at_tag in (True, False):
        if not at_tag:  # the copy moved off the tag's commit, and the tag still verifies
            subprocess.run([tagcheck.GIT, "-C", str(copy), "checkout", "-q", "--detach", "main"],  # noqa: S603
                           env=ENV, check=True)  # fmt: skip
        done = paste(lines, "v0.1.0", home, {}, tmp_path)
        assert ("ran -I " in done.stdout) == at_tag, (at_tag, done.stdout, done.stderr)
        done = bash(f"V=v0.1.0\n{AT_TAG}echo ran", home, {})  # the rollback's, before deploy.sh
        assert (done.stdout == "ran\n") == at_tag, (at_tag, done.stdout, done.stderr)
