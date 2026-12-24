"""A28's harness (`harness/files_host.py`), offline: the test files host's settings, the README's
bootstrap block with the test values, admin.toml's `files_host_url`, and its fixed scripts."""

import os
import re
import subprocess
import tempfile
import textwrap
import time
import tomllib
from pathlib import Path

import pytest

from e2e.admin.harness import files_host as fh
from e2e.admin.harness import rig as rigs
from e2e.admin.harness import upgrade
from e2e.admin.test_scenarios_8_files_host import taken_already

REQUEST = "http://198.51.100.7/_zab/files-host/request.json"
ENV = dict(zip(fh.ENVS, ("203-0-113-5.sslip.io", "203.0.113.5", "/rig/files_known_hosts", REQUEST),
               strict=True))  # fmt: skip
VALUES = {"FILES_HOST": "203-0-113-5.sslip.io", "SCRATCH": "zab-test-scratch",
          "REQUEST_URL": REQUEST,
          "DEDICATED_FP": "SHA256:" + "A" * 43, "RELEASE_KIND": "rc", "RELEASE": "v0.2.9rc2",
          "PUBLIC_REPO": "https://github.com/MathAgents/zab-test-release-a.git"}  # fmt: skip
TEST_SIGNER = 'zab-admin-e2e@example.org namespaces="git" ssh-ed25519 AAAAC3Nz'
TEST_FP = "SHA256:" + "B" * 43


def bash_parses(script: str) -> bool:
    return subprocess.run(["bash", "-n"], input=script, text=True, check=False).returncode == 0  # noqa: S607


def test_the_settings_need_all_four_and_an_sslip_name():
    found = fh.settings(ENV)
    assert found.url == "https://203-0-113-5.sslip.io" and found.ip == "203.0.113.5"
    assert fh.settings({**ENV, fh.ENVS[3]: ""}) is None
    with pytest.raises(ValueError, match=r"sslip\.io"):
        fh.settings({**ENV, fh.ENVS[0]: "files.example.org"})


def test_the_block_differs_from_the_readmes_in_its_values_alone():
    made = fh.bootstrap_block(VALUES, TEST_SIGNER, TEST_FP)
    original = fh.block()
    for name, value in VALUES.items():
        assert f"\n{name}={value}\n" in f"\n{made}"
    assert f"ALLOWED='{TEST_SIGNER}'" in made and fh.MAINTAINER_FP not in made
    assert made.count(TEST_FP) == 1
    changed = [(a, b) for a, b in zip(original.splitlines(), made.splitlines(), strict=True)
               if a != b]  # fmt: skip
    assert len(changed) == len(VALUES) + 2  # the values, ALLOWED, the fingerprint's check
    assert bash_parses(made)


@pytest.mark.parametrize(
    ("name", "value"),
    [("SCRATCH", "a'b"), ("SCRATCH", ".."), ("REQUEST_URL", "http://198.51.100.7/x touch /tmp/p"),
     ("FILES_HOST", "a.sslip.io;id"), ("PUBLIC_REPO", 'https://github.com/a/b.git"'),
     ("DEDICATED_FP", "SHA256:$(id)"), ("RELEASE_KIND", "rc final"),
     ("RELEASE", "v0.2.9rc2;id")],
)  # fmt: skip
def test_a_value_the_block_cant_take_is_refused(name, value):
    """#1128's review, B1: each value by the block's own pattern, before it is set: an unquoted
    assignment would run what follows a space."""
    with pytest.raises(ValueError, match=name):
        fh.bootstrap_block({**VALUES, name: value}, TEST_SIGNER, TEST_FP)


def test_allowed_and_the_fingerprint_are_checked_too():
    with pytest.raises(ValueError, match="ALLOWED"):
        fh.bootstrap_block(VALUES, TEST_SIGNER + "' ; id ; '", TEST_FP)
    with pytest.raises(ValueError, match="fingerprint"):
        fh.bootstrap_block(VALUES, TEST_SIGNER, "SHA256:x")
    with pytest.raises(ValueError, match="exactly"):
        fh.bootstrap_block({**VALUES, "EXTRA": "x"}, TEST_SIGNER, TEST_FP)


@pytest.mark.parametrize(
    ("index", "value", "said"),
    [(1, "203.0.113.6", "dashed"), (1, "files.example.org", "IPv4"),
     (2, '/rig/"known', "absolute path"), (3, "http://198.51.100.7/x y", "REQUEST_URL")],
)  # fmt: skip
def test_the_settings_tie_the_name_to_the_address_and_check_each_value(index, value, said):
    """#1128's review, B2 and the nits: the name the bot reaches is the address SSH acts on."""
    with pytest.raises(ValueError, match=said):
        fh.settings({**ENV, fh.ENVS[index]: value})


def test_admin_toml_gets_files_host_url_once():
    toml = 'provider = "aws"\nrelease = "rc"\n\n[global]\nscope = "x"\n'
    once = fh.with_files_host(toml, "https://203-0-113-5.sslip.io")
    assert tomllib.loads(once)["files_host_url"] == "https://203-0-113-5.sslip.io"
    assert "scope" in tomllib.loads(once)["global"]
    assert fh.with_files_host(once, "https://203-0-113-6.sslip.io").count("files_host_url") == 1


@pytest.mark.parametrize(
    "script", [fh.KILL_AT_THE_SWITCH, fh.SIGNERS_ASIDE, fh.SIGNERS_BACK, fh.REQUEST_PROBE]
)
def test_the_scripts_parse(script):
    assert bash_parses(script)


def test_the_status_read_on_the_host():
    assert fh.phase('{"plan": "P-3", "phase": "done"}') == ("P-3", "done")
    assert fh.phase("") == ("", "") and fh.phase("[]") == ("", "")


def test_the_rigs_signing_key_and_public_repository_take_the_blocks_forms():
    """#1128's Codex review, round 2: the rig's key file has a comment, and its repository is
    OWNER/NAME; the block takes an allowed_signers line of the key alone and an HTTPS address."""
    key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFn751Mjzz953"
    line = fh.allowed_line(f"{key} zab-admin-e2e-signing\n")
    assert line == f'zab-admin-e2e@example.org namespaces="git" {key}'
    repo = fh.public_repo({"ZAB_ADMIN_E2E_PUBLIC_RELEASE_REPO": "MathAgents/zab-test-release-a"})
    assert repo == "https://github.com/MathAgents/zab-test-release-a.git"
    made = fh.bootstrap_block({**VALUES, "PUBLIC_REPO": repo}, line, TEST_FP)  # both taken
    assert f"PUBLIC_REPO={repo}" in made
    with pytest.raises(ValueError, match="PUBLIC_RELEASE_REPO"):
        fh.public_repo({})


def run_killer(tmp_path, stop_after: float | None, mark_after: float | None):
    """KILL_AT_THE_SWITCH run here, with a `systemctl` that logs, its stop file and its marker
    in `tmp_path`, either made after the given seconds."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "systemctl").write_text(f'#!/bin/sh\necho "$*" >> {tmp_path}/systemctl\n')
    (bin_dir / "systemctl").chmod(0o755)
    # the script takes /run/zab-a28-stop-… alone: run here with that prefix mapped to tmp_path
    stop, marker = tmp_path / "stop", tmp_path / "switch-pending"
    script = fh.KILL_AT_THE_SWITCH.replace("/run/zab-a28-stop-", f"{tmp_path}/zab-a28-stop-")
    stop = tmp_path / "zab-a28-stop-0a1b"
    if stop_after == 0.0:
        stop.touch()
    if mark_after == 0.0:
        marker.touch()
    stop_after = None if stop_after == 0.0 else stop_after
    mark_after = None if mark_after == 0.0 else mark_after
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
    proc = subprocess.Popen(["bash", "-c", script, "bash", "30", str(stop), str(marker)],  # noqa: S603, S607
                            env=env, stdout=subprocess.PIPE, text=True)  # fmt: skip
    for after, path in ((stop_after, stop), (mark_after, marker)):
        if after is not None:
            time.sleep(after)
            path.touch()
    out, _ = proc.communicate(timeout=10)
    return proc.returncode, out, (tmp_path / "systemctl")


@pytest.mark.parametrize(
    ("stop_after", "mark_after"),
    [(0.2, None),  # the stop file alone: the loop's own check
     (0.0, 0.0)],  # both there at once: the check after the loop (#1128's review 3, n1)
)  # fmt: skip
def test_the_killer_stops_at_its_stop_file_unarmed(tmp_path, stop_after, mark_after):
    """#1128's Codex review 7088305135: a failed step 3 makes the stop file; the killer ends
    within one poll, killing nothing."""
    code, out, log = run_killer(tmp_path, stop_after=stop_after, mark_after=mark_after)
    assert (code, out.strip()) == (4, "stopped") and not log.exists()


def test_the_killer_stops_on_the_common_stop_file_and_stop_earlier_waits_for_it(tmp_path):
    """#1128's review 4: STOP_EARLIER stops a killer an earlier A28 left armed, and returns
    once that killer has ended (its `.armed` file gone), not after a fixed sleep."""
    prefix = f"{tmp_path}/zab-a28-stop-"
    killer = fh.KILL_AT_THE_SWITCH.replace("/run/zab-a28-stop-", prefix)
    argv = ["bash", "-c", killer, "bash", "30", f"{prefix}0a1b", str(tmp_path / "switch-pending")]
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, text=True)  # noqa: S603
    for _ in range(100):
        if (tmp_path / "zab-a28-stop-0a1b.armed").exists():
            break
        time.sleep(0.02)
    stop = fh.STOP_EARLIER.replace("/run/zab-a28-stop-", prefix)
    assert subprocess.run(["bash", "-c", stop], check=False).returncode == 0  # noqa: S603, S607
    assert proc.poll() is not None or proc.wait(timeout=1) is not None  # ended already
    out, _ = proc.communicate(timeout=5)
    assert (proc.returncode, out.strip()) == (4, "stopped")
    assert not list(tmp_path.glob("zab-a28-stop-*"))  # its .armed, and stop-all, gone


def test_the_killer_kills_the_run_once_its_marker_appears(tmp_path):
    code, out, log = run_killer(tmp_path, stop_after=None, mark_after=0.2)
    assert (code, out.strip()) == (0, "killed")
    assert log.read_text() == "kill -s KILL zab-files-update.service\n"


@pytest.mark.parametrize(
    "path",
    ["/etc/passwd", "/run/zab-a28-stop-../../etc/x", "/run/zab-a28-stop-ab/cd",
     "/run/zab-a28-stop-", "/run/zab-a28-stop-AB", "/run/zab-a28-stop-ab\n"],
)  # fmt: skip
def test_the_stop_scripts_take_a_stop_file_by_its_full_name_alone(path):
    """#1128's review 3, n2: /run/zab-a28-stop- and hex or dashes alone, nothing after."""
    for script in (fh.STOP_KILLER, fh.CLEAN_KILLER, fh.KILL_AT_THE_SWITCH):
        args = ["1", path, "/nonexistent"] if script is fh.KILL_AT_THE_SWITCH else [path]
        refused = subprocess.run(["bash", "-c", script, "bash", *args], check=False)  # noqa: S603, S607
        assert refused.returncode == 2, (path, script[:40])


@pytest.mark.parametrize("script", [fh.INSTALL_HTTP_SITE, fh.RESTORE_CADDYFILE, fh.STOP_EARLIER])
def test_the_rig_scripts_parse(script):
    assert bash_parses(script)


def test_the_plans_last_record_and_the_signatures_reason():
    """#1132: step 2 reads the host's last record of its plan, and takes the signature's words
    alone; a fetch that failed ends `refused` too. The helper's own records of both are pinned
    against these by test_adminserver_files_update.py (`test_a28_tells_…`)."""
    why = "v0.2.9rc2: not signed by a key in /etc/zab-files/allowed_signers: no principal"
    records = "\n".join([
        '{"plan": "P-4", "phase": "refused", "message": "' + why + '"}', "not json", "[]",
        '{"plan": "P-5", "phase": "refused", "message": "the fetch of v0.2.9rc2 from x failed"}',
    ])  # fmt: skip
    assert fh.signature_refused(fh.plan_record(records, "P-4"), "v0.2.9rc2")
    assert not fh.signature_refused(fh.plan_record(records, "P-5"), "v0.2.9rc2")
    assert not fh.signature_refused(fh.plan_record(records, "P-4"), "v0.2.9rc3")
    assert fh.plan_record(records, "P-6") == {}
    later = records + '\n{"plan": "P-4", "phase": "done", "message": "' + why + '"}'
    assert not fh.signature_refused(fh.plan_record(later, "P-4"), "v0.2.9rc2")  # its last


def git(repo: Path, *args: str) -> str:
    """git in `repo`, as `t`, signing nothing whatever the caller's configuration says
    (#1134's Codex round 1: `tag.gpgSign` would make a lightweight tag a signed annotated one),
    with no GIT_* variable of the caller's, which could send it to another repository, work tree
    or index (round 2), and no global or system configuration."""
    argv = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.org", "-c",
            "commit.gpgSign=false", "-c", "tag.gpgSign=false", *args]  # fmt: skip
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(argv, capture_output=True, text=True, check=True,  # noqa: S603
                          env=env).stdout.strip()  # fmt: skip


def tagged(repo: Path) -> str:
    """A repository at `repo` with an annotated tag, v0.2.9rc2, and a lightweight one, v0.2.9rc3,
    of one commit: that commit."""
    git(repo.parent, "init", "-q", str(repo))
    git(repo, "commit", "-q", "--allow-empty", "-m", "a")
    git(repo, "tag", "-a", "-m", "t", "v0.2.9rc2")
    git(repo, "tag", "v0.2.9rc3")
    assert git(repo, "cat-file", "-t", "v0.2.9rc3") == "commit"  # lightweight
    return git(repo, "rev-parse", "HEAD")


def test_the_fixture_writes_its_own_repository_alone(tmp_path, monkeypatch):
    """#1134's Codex round 2: the fixture's git, `init` included, takes no GIT_DIR, work tree or
    index from the caller's environment, so it never commits or tags in the caller's repository;
    nor does this test's own setup (round 3)."""
    caller = tmp_path / "caller"
    git(tmp_path, "init", "-q", str(caller))
    for name, value in {"GIT_DIR": caller / ".git", "GIT_WORK_TREE": caller,
                        "GIT_INDEX_FILE": caller / ".git/index"}.items():  # fmt: skip
        monkeypatch.setenv(name, str(value))
    commit = tagged(tmp_path / "public")
    assert git(tmp_path / "public", "rev-parse", "v0.2.9rc3^{commit}") == commit
    assert git(caller, "for-each-ref") == ""


def test_the_public_tag_is_read_as_the_host_fetches_it(tmp_path):
    """#1132: A28 skips unless the public release repository has the server's release, at its
    commit: an annotated tag's peeled commit, a lightweight one's, or "" with none."""
    repo = tmp_path / "public"
    commit = tagged(repo)
    assert fh.public_tag_commit(str(repo), "v0.2.9rc2") == commit
    assert fh.public_tag_commit(str(repo), "v0.2.9rc3") == commit
    assert fh.public_tag_commit(str(repo), "v0.2.9") == ""
    with pytest.raises(RuntimeError, match="ls-remote"):
        fh.public_tag_commit(str(tmp_path / "none"), "v0.2.9rc2")
    with pytest.raises(ValueError, match="release name"):
        fh.public_tag_commit(str(repo), "v0.2.9 --upload-pack=x")


@pytest.mark.parametrize(
    "where", ["checkout", "GIT_DIR", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "above"]
)
def test_no_configuration_of_the_checkout_or_environment_reaches_the_read(
    tmp_path, monkeypatch, where
):
    """#1134's Codex round 1 (and its review's N1; #1137, N5): an `insteadOf` that sends the
    read to a repository it can't otherwise reach, as an `http.extraHeader` would send a
    credential, never reaches it from the directory it runs in, a GIT_DIR, GIT_CONFIG_COUNT,
    GIT_CONFIG_PARAMETERS, or a repository above its temporary directory (where
    GIT_CEILING_DIRECTORIES stops git's search): the read of an absent repository fails."""
    repo, absent = tmp_path / "public", str(tmp_path / "absent.git")
    tagged(repo)
    key = f"url.{repo}.insteadOf"
    if where == "GIT_CONFIG_COUNT":
        for name, value in (("GIT_CONFIG_COUNT", "1"), ("GIT_CONFIG_KEY_0", key),
                            ("GIT_CONFIG_VALUE_0", absent)):  # fmt: skip
            monkeypatch.setenv(name, value)
    elif where == "GIT_CONFIG_PARAMETERS":
        monkeypatch.setenv(where, f"'{key}'='{absent}'")
    else:
        checkout = tmp_path / "checkout"
        git(tmp_path, "init", "-q", str(checkout))
        git(checkout, "config", key, absent)
        if where == "GIT_DIR":
            monkeypatch.setenv("GIT_DIR", str(checkout / ".git"))
        elif where == "above":
            (checkout / "tmp").mkdir()
            monkeypatch.setattr(tempfile, "tempdir", str(checkout / "tmp"))
        else:
            monkeypatch.chdir(checkout)
    with pytest.raises(RuntimeError, match="ls-remote"):
        fh.public_tag_commit(absent, "v0.2.9rc2")


def test_the_public_tag_is_read_with_no_credential(monkeypatch):
    """#1134's review, N2, and its Codex round 1: no credential helper, askpass or prompt; no
    global or system git configuration; an empty HOME (no ~/.netrc), the directory git runs in;
    an environment of PATH and the locale's alone, besides git's settings here."""
    monkeypatch.setenv("GIT_ASKPASS", "/usr/bin/a-pass")
    monkeypatch.setenv("SSH_ASKPASS", "/usr/bin/a-pass")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    seen = {}

    class Done:
        ok, stdout, stderr = True, "", ""

    def run(argv, *, env, timeout):
        seen.update(argv=argv, env=env, home=list(Path(env["HOME"]).iterdir()))
        return Done()

    assert fh.public_tag_commit("https://github.com/MathAgents/x.git", "v0.2.9", run=run) == ""
    argv, env = seen["argv"], seen["env"]
    assert argv[:7] == ["git", "-C", env["HOME"], "-c", "credential.helper=", "-c",
                        "core.askPass="]  # fmt: skip
    assert {name for name in env if not name.startswith("LC_")} <= {
        "PATH", "LANG", "LANGUAGE", "GIT_TERMINAL_PROMPT", "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_NOSYSTEM", "GIT_CEILING_DIRECTORIES", "HOME"}  # fmt: skip
    assert env["LC_ALL"] == "C.UTF-8" and env["PATH"] == os.environ["PATH"]
    assert (env["GIT_TERMINAL_PROMPT"], env["GIT_CONFIG_GLOBAL"], env["GIT_CONFIG_NOSYSTEM"]) == (
        "0", "/dev/null", "1")  # fmt: skip
    assert env["GIT_CEILING_DIRECTORIES"] == os.path.dirname(env["HOME"])
    assert seen["home"] == [] and env["HOME"] != os.environ.get("HOME")


def test_a_public_repository_unset_is_optional_and_a_bad_one_fails():
    """#1134's review, N1: A28 skips when the variable is unset, and fails on a value refused."""
    name = "ZAB_ADMIN_E2E_PUBLIC_RELEASE_REPO"
    assert fh.public_repo({}, optional=True) == ""
    with pytest.raises(ValueError, match=name):
        fh.public_repo({})
    for bad in ("MathAgents/zab-test-scratch", "Other/zab-test-release-a", "not a repo"):
        with pytest.raises(ValueError, match=name):
            fh.public_repo({name: bad}, optional=True)


def test_the_host_runs_tree_read_from_its_status():
    assert fh.running_tree('{"running": {"files_tree": "' + "a" * 64 + '"}}') == "a" * 64
    assert fh.running_tree("") == "" and fh.running_tree('{"running": 1}') == ""


def test_the_rig_servers_http_site_serves_the_request_alone():
    """#1128's Codex review, round 3: the prerequisite's Caddy site is the server's own route
    for the request, and a 404 for anything else."""
    server = (fh.README.parents[2] / "workshop/adminserver/Caddyfile").read_text()
    route = fh.RIG_HTTP_SITE.split("\thandle /_zab/files-host/request.json {", 1)[1].split("\t}")[0]
    assert route in server
    assert fh.RIG_HTTP_SITE.count("handle") == 2 and "respond 404" in fh.RIG_HTTP_SITE


RELEASE = "{\n\tadmin off\n}\n\nadmin-e2e.localhost {\n\treverse_proxy 127.0.0.1:8090\n}\n"
NEWER = RELEASE.replace("8090", "8091")  # what a deploy since writes


class Rig:
    """INSTALL_HTTP_SITE and RESTORE_CADDYFILE run here: the Caddyfile under `tmp_path`, with
    a stand-in `caddy` (validate fails with `fail`) and a `systemctl` that logs."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.cf = tmp_path / "Caddyfile"
        self.saved = tmp_path / "Caddyfile.a28"
        self.cf.write_text(RELEASE)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "systemctl").write_text(f'#!/bin/sh\necho "$*" >> {tmp_path}/systemctl\n')
        (bin_dir / "caddy").write_text(f"#!/bin/sh\n[ ! -e {tmp_path}/fail ]\n")
        for tool in ("systemctl", "caddy"):
            (bin_dir / tool).chmod(0o755)
        self.env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
        self.site = fh.RIG_HTTP_SITE.replace("ADDRESS", "198.51.100.7")

    def run(self, script, *, fail=False):
        (self.tmp / "fail").unlink(missing_ok=True)
        if fail:
            (self.tmp / "fail").touch()
        here = script.replace("/etc/caddy/Caddyfile", str(self.cf))
        done = subprocess.run(["bash", "-c", here], input=self.site, capture_output=True,  # noqa: S603, S607
                              text=True, env=self.env, check=False)  # fmt: skip
        return done.returncode, done.stdout.strip()

    def install(self, **kw):
        return self.run(fh.INSTALL_HTTP_SITE, **kw)

    def restore(self, **kw):
        return self.run(fh.RESTORE_CADDYFILE, **kw)

    @property
    def restarts(self):
        log = self.tmp / "systemctl"
        return log.read_text().count("restart caddy") if log.exists() else 0


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_a_run_adds_its_site_and_puts_the_release_file_back(rig):
    assert rig.install() == (0, "installed")
    assert rig.cf.read_text() == RELEASE + rig.site and rig.saved.read_text() == RELEASE
    assert rig.restore() == (0, "restored")
    assert rig.cf.read_text() == RELEASE and not rig.saved.exists() and rig.restarts == 2


def test_a_run_cut_after_its_save_then_a_deploy_never_brings_the_old_file_back(rig):
    """#1128's review 4, B1': a copy saved by a run cut before it installed, then a deploy
    that rewrote the Caddyfile: the next restore leaves the deploy's file, and the next run
    takes the deploy's file as its base, never the stale copy."""
    rig.saved.write_text(RELEASE)  # the cut run's copy
    rig.cf.write_text(NEWER)  # a deploy since
    assert rig.restore() == (0, f"nothing to restore: {rig.cf} has no A28 site")
    assert rig.cf.read_text() == NEWER and not rig.saved.exists()
    rig.saved.write_text(RELEASE)
    assert rig.install()[0] == 0
    assert rig.cf.read_text() == NEWER + rig.site and rig.saved.read_text() == NEWER


def test_a_run_cut_after_it_installed_then_a_deploy_or_not(rig):
    """Cut after it installed: with a deploy since (no block), nothing is restored and the
    deploy's file stays; with none, the next run's base is the file without the block (one
    block, not two), and its restore gives the release's file."""
    assert rig.install()[0] == 0  # then cut: no restore
    assert rig.install()[0] == 0  # the next run, without a deploy between
    assert rig.cf.read_text() == RELEASE + rig.site and rig.saved.read_text() == RELEASE
    rig.cf.write_text(NEWER)  # a deploy, then the run's restore
    assert rig.restore()[0] == 0 and rig.cf.read_text() == NEWER


def test_a_file_that_doesnt_validate_changes_nothing(rig):
    assert rig.install(fail=True) == (3, "the Caddyfile with A28's site doesn't validate: "
                                         "nothing changed")  # fmt: skip
    assert rig.cf.read_text() == RELEASE and not rig.saved.exists() and rig.restarts == 0
    assert rig.install()[0] == 0
    code, said = rig.restore(fail=True)
    assert code == 3 and said.startswith("refused:") and rig.restarts == 1
    assert rig.cf.read_text() == RELEASE + rig.site


def test_a_restore_that_cant_be_sure_refuses_loudly(rig):
    """The current file without the block isn't the saved copy (edited by hand meanwhile):
    refused, changing nothing."""
    assert rig.install()[0] == 0
    rig.saved.write_text(NEWER)
    code, said = rig.restore()
    assert code == 3 and "is not the copy A28 saved" in said
    assert rig.cf.read_text() == RELEASE + rig.site


def test_the_bootstraps_recipe_can_be_pasted_again_from_the_same_place(tmp_path):
    """#1145: the recipe's `cd tests &&` is in a subshell. Outside one it would leave its
    reader in `tests/`, where a second paste builds no block (`cd tests` fails there) and ssh
    finds none to run. Pasted twice from the repository's root, it builds a block each time,
    and leaves the reader where they were."""
    doc = fh.__doc__
    start = doc.index("    T=$(mktemp -d)\n")
    recipe = textwrap.dedent(doc[start : doc.index("    # ok:", start)])
    recipe = re.sub(r"<[^<>\n]*>", "X", recipe)
    assert bash_parses(recipe) and recipe.count("\n(cd tests && ") == 1
    (tmp_path / "tests").mkdir()
    stubs = ('uv() { echo "a block, built in $PWD"; }\n'
             'ssh() { grep -c "a block, built in" && echo "ran"; }\n')  # fmt: skip
    env = {"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path), "ZAB_ADMIN_E2E_SSH_KEY": "/k",
           "ZAB_ADMIN_E2E_FILES_KNOWN_HOSTS": "/h",
           "ZAB_ADMIN_E2E_FILES_IP": "203.0.113.5"}  # fmt: skip
    script = stubs + recipe + recipe + 'echo "in $PWD"\n'
    done = subprocess.run(["/bin/bash", "-euc", script], cwd=tmp_path, env=env,  # noqa: S603
                          capture_output=True, text=True, check=False)  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines() == ["1", "ran", "1", "ran", f"in {tmp_path}"]
    assert "Then the ssh command alone, again, with the block already built" in " ".join(
        doc.split()
    )


def test_every_rc_of_one_commit_has_one_files_tree_so_a28_takes_a_later_commit():
    """#1145: A28 skips while the host runs the server's `files_tree`, and A10b's older rc, the
    server's release before its upgrade, is a test release of the same commit. What the releases
    A10 and A10b build change, the version's two files and, for A10b's good rc, the files of
    `upgrade.hidden_files`, is all outside a `files_tree`: were one of them to move under a
    files-host path, the rcs would differ and this fails, with the harness's sentence. The
    harness says what does work."""
    root = Path(__file__).resolve().parents[3]
    paths = (root / "workshop/adminserver/files-host-paths").read_text().splitlines()
    listed = [line for line in paths if line and not line.startswith("#")]
    source = (Path(fh.__file__).parent / "release.py").read_text()
    version = ("pyproject.toml", "src/zab/__init__.py")  # what every test release changes
    assert all(f'"{path}": (' in source for path in version)
    hidden = upgrade.hidden_files("v0.3.1rc2")  # and what A10b's good rc adds
    assert len(hidden) == 2 and "CHANGELOG.md" in hidden
    for path in (*version, *hidden):
        assert not any(path == entry or path.startswith(entry + "/") for entry in listed), path
    said = " ".join(fh.__doc__.split())
    assert "No rc that A10 or A10b builds of the same commit gives one." in said
    assert "(`upgrade.hidden_files`): none of them is in a `files_tree`" in said
    assert (
        "So the rcs those two scenarios build of one commit have the same tree, A10b's "
        "`running` and `good` among them" in said
    )
    assert "then run `A10,A10b,A28` at a later commit whose files-host paths differ" in said


def test_a_host_on_the_servers_files_tree_says_what_to_select_instead():
    """#1430: a run that required A28 read FAIL for a skip that told only how to reset the host.
    First the selection without it, which this commit's run can pass; then the one that has it,
    at another commit or on a host reset."""
    said = taken_already("v0.2.27rc3", "ab12")
    assert said.startswith("the test files host runs v0.2.27rc3's files_tree already, ab12, ")
    named = re.findall(r"A10[A-Za-z0-9,]*\b", said)
    assert named == ["A10,A10b", "A10,A10b,A28"]
    without, with_it = (rigs.select(spec) for spec in named)
    assert set(with_it) - set(without) == {28}
