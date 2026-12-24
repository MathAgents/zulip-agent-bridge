"""The files host's update helper, Helpers I and II (`workshop/adminserver/files-host/`; #993,
the design's §2 and §4 steps 2 and 3), offline.

Each test makes a release repository with deploy.sh's test rig (`test_adminserver_deploy.Rig`:
throwaway SSH keys that sign its tags), and a files host's directories under a prefix: v0.3.0
runs, as its `src/zab/__init__.py` says, and `allowed_signers` holds drew's key. The helper
fetches from the rig's repository over git's `file` transport (`Paths.fetch_url`, the tests'
seam), in place of the public repository over HTTPS, and runs unprivileged. The host itself
(systemd, its journal, the staged server and GitHub's scratch repository) is `FakeHost`, in place
of `host.System`: a local bare repository takes the probes' pushes, and the fake staged server
serves from it. The venv is faked but in one test, which builds a real one from a directory of
wheels standing for PyPI.
"""

import contextlib
import datetime
import fcntl
import http.server
import importlib.util
import json
import os
import pathlib
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest

from workshop.test_adminserver_deploy import ROOT, Rig, _tools_missing, files_tree_of
from workshop.test_adminserver_deploy import index as index  # the fixture

pytestmark = [
    pytest.mark.skipif(bool(_tools_missing()), reason=_tools_missing() or "ok"),
    pytest.mark.deploy_rig,  # root's code on the files host, under its Python 3.12 (#988)
]
_SPEC = importlib.util.spec_from_file_location(
    "files_host_update", ROOT / "workshop/adminserver/files-host/update.py"
)
upd = importlib.util.module_from_spec(_SPEC)
sys.modules["files_host_update"] = upd
_SPEC.loader.exec_module(upd)

NOW = datetime.datetime(2026, 11, 22, 20, 0, tzinfo=datetime.UTC)
NONCE = "0123456789abcdef0123456789abcdef"
HOST = "files.example.org"
SETTINGS = upd.Settings(HOST, "final", "https://github.com/Example/zab.git",
                        "https://admin.example.org/_zab/files-host/request.json",
                        "zab-scratch")  # fmt: skip
ORG = "Example"
staged = sys.modules["staged"]  # the helper's own modules, as update.py imported them
hostmod = sys.modules["host"]
switch = sys.modules["switch"]
#: The release's stand-ins for the files host's server, whose RENDER the import check renders
#: with, and its selftest, which `FakeHost` stands in for.
FAKE_SERVER = """class _Render:
    def render(self, name, data, base):
        return b'<p><span class="math inline">x</span></p>'


RENDER = _Render()
"""


def files_host_release(repo: pathlib.Path) -> None:
    """What the files host's code holds in the rig's releases (its unit comes with
    workshop/adminserver, which the rig's releases copy whole)."""
    files = repo / "workshop" / "files"
    (files / "server.py").write_text(FAKE_SERVER)
    (files / "selftest.sh").write_text("#!/bin/sh\nexit 0\n")
    (files / "requirements.txt").write_text("")


def hostmod_git() -> str:
    return upd.tagcheck.GIT


class FakeHost:
    """`host.System` for the tests: real commands but the venv's, pip's and the selftest's;
    systemctl, the journal and HTTP answered by a fake staged server and a fake service. The
    staged server serves the probe's share from `bare`, the scratch repository, until a recheck
    finds its ref gone. `fail` breaks a part: of the staged server, `start`, `serve`, `css`,
    `days` (stops for its number of days), `inactive`, `selftest`, `gone`, `gone-kept` (says it
    removed the probe, and leaves it),
    `listing`, `recheck`, `served` (serves a revoked share); of the service after the switch,
    `restart`, `inactive-new`, `css-new`, `rendering`, `selftest-new`, `unknown`; and
    `rollback`, its restart after a rollback. The selftest runs `after_selftest(work)` when it
    is set: the release's code, in its directory."""

    def __init__(self, paths, bare: pathlib.Path) -> None:
        self.paths, self.real, self.bare = paths, hostmod.System(paths), bare
        self.calls: list[tuple] = []
        self.units: list[tuple[str, ...]] = []
        self.lines: list[tuple[float, str, str]] = []
        self.invoked: dict[str, int] = {}  # each unit's current invocation: its first line
        self.lagged = 0  # the journal reads `lag` left empty
        self.clock, self.real_venv = 1_000_000.0, False
        self.active = {staged.STAGED: False, "zab-files": True}
        self.restarts = 0  # of the service
        self.fail: set[str] = set()
        self.revoked: set[str] = set()
        self.after_selftest = None

    def run(self, argv, what, *, user="", env=None, cwd="/", timeout=300, umask=-1):
        self.calls.append((what, list(argv), user, dict(env or {}), umask))
        if argv[1:3] == ["-m", "venv"] and not self.real_venv:
            for path in (argv[3], f"{argv[3]}/bin"):  # as python -m venv, under that umask
                os.mkdir(path)
                os.chmod(path, 0o777 & ~(umask if umask >= 0 else os.umask(os.umask(0))))
            os.symlink(sys.executable, f"{argv[3]}/bin/python")
            return ""
        if argv[1:3] == ["-m", "pip"] and not self.real_venv:
            return ""
        if argv[0] == "/bin/sh":  # the selftest: it fetches the scratch repository, a mirror
            after = "https://" in " ".join(argv)
            if ("selftest-new" if after else "selftest") in self.fail:
                argv = ["/bin/sh", "-c", "echo 'FAIL: snapshot content unavailable'; exit 1"]
            else:
                argv = ["/bin/sh", "-c", "echo PASS"]
            os.makedirs(f"{self.paths.staged_cache}/zab-scratch.git", exist_ok=True)
            if self.after_selftest:
                self.after_selftest(pathlib.Path(cwd))
        return self.real.run(argv, what, user=user, env=env, cwd=cwd, timeout=timeout, umask=umask)

    def log(self, unit: str, line: str) -> None:
        self.lines.append((self.clock, unit, line))

    def systemctl(self, *args: str) -> bool:
        self.units.append(args)
        if args[:1] == ("restart",):
            self.invoked[args[1]] = len(self.lines)  # a new invocation
        if args == ("restart", staged.STAGED):
            return self.restart_staged()
        if args == ("restart", "zab-files"):
            self.restarts += 1
            broken = "restart" if self.restarts == 1 else "rollback"
            if broken in self.fail:
                self.active["zab-files"] = False
                return False
            self.active["zab-files"] = "inactive-new" not in self.fail or self.restarts > 1
            if "rendering" in self.fail and self.restarts == 1:
                self.log("zab-files", "rendering off: no module named markdown_it")
            self.log("zab-files", f"serving the repositories of {ORG}")
            unknown = 1 if "unknown" in self.fail else 0
            self.log("zab-files", f"gone check: 3 mirrors, 3 exist, 0 not found, {unknown} "
                                  "unknown; removed none")  # fmt: skip
            self.log("zab-files", "share check: 1 repositories with shares; revoked 0")
            return True
        if args[:1] == ("is-active",):
            staged_off = args[1] == staged.STAGED and "inactive" in self.fail
            return self.active.get(args[1], False) and not staged_off
        if args == ("start", "zab-files"):  # a no-op on a running one, as systemd's
            if "start" in self.fail:
                return False
            self.active["zab-files"] = True
            return True
        if args[:1] == ("stop",):
            self.active[args[1]] = False
        return True

    def restart_staged(self) -> bool:
        if "start" in self.fail:
            return False
        if "days" in self.fail:  # as the server does, status 78
            said = "not a number of days: ZAB_FILES_SNAPSHOT_DAYS='0': give 1 " + "x" * 700
            self.log(staged.STAGED, said)
            return True
        self.active[staged.STAGED] = True
        if "serve" not in self.fail:
            self.log(staged.STAGED, f"serving the repositories of {ORG}")
        for probe in pathlib.Path(self.paths.staged_cache).glob("zab-gone-probe-*.git"):
            if probe.is_symlink():  # the server checks mirrors, not links
                continue
            if "gone" in self.fail:
                said = "gone check: 2 mirrors, 1 exist, 0 not found, 1 unknown; removed none"
            else:
                if "gone-kept" not in self.fail:
                    shutil.rmtree(probe)
                said = (
                    f"gone check: 2 mirrors, 1 exist, 1 not found, 0 unknown; removed {probe.stem}"
                )
            self.log(staged.STAGED, said)
        return True

    def journal(self, unit: str) -> list[str]:
        """The unit's current invocation's lines alone, as `host.System.journal` reads them;
        with `lag` in `fail`, none at the first two reads of the service's."""
        if "lag" in self.fail and unit == "zab-files" and self.lagged < 2:
            self.lagged += 1
            return []
        start = self.invoked.get(unit, len(self.lines))
        return [line for _when, who, line in self.lines[start:] if who == unit]

    def git(self, *args: str) -> str:
        argv = [hostmod_git(), "-C", self.bare, *args]
        done = subprocess.run(argv, capture_output=True, text=True, check=False)  # noqa: S603
        return done.stdout.strip() if done.returncode == 0 else ""

    def shared(self) -> set[str]:
        return set(self.git("for-each-ref", "refs/zab/shares", "--format=%(objectname)").split())

    def http(self, url, *, method="GET", headers=None):
        if url.startswith(switch.LOOPBACK):  # the service
            if not self.active["zab-files"] or ("css-new" in self.fail and self.restarts == 1):
                return 0, b""
            return 200, b".hl {}"
        if not self.active[staged.STAGED]:
            return 0, b""
        path = url.removeprefix(staged.LOOPBACK)
        if path == "/_zab/static/files.css":
            return (503, b"") if "css" in self.fail else (200, b".hl {}")
        if found := re.fullmatch(r"/_zab/recheck/zab-scratch/([0-9a-f]{40})", path):
            if method != "POST" or "recheck" in self.fail:
                return 200, b"kept"
            if found.group(1) not in self.shared():
                self.revoked.add(found.group(1))
                return 200, b"revoked"
            return 200, b"kept"
        if found := re.fullmatch(r"/zab-scratch/([0-9a-f]{40})/probe.txt", path):
            sha = found.group(1)
            parentless = self.git("rev-list", "--parents", "-n", "1", sha) == sha
            served = sha not in self.revoked or "served" in self.fail
            if (sha in self.shared() or sha in self.revoked) and served and parentless:
                return 200, self.git("cat-file", "blob", f"{sha}:probe.txt").encode() + b"\n"
        if found := re.fullmatch(r"/zab-scratch/([0-9a-f]{40})/", path):
            links = [f"{path}probe.txt", *([f"{path}other"] if "listing" in self.fail else [])]
            return 200, "".join(f'<a href="{link}">x</a>' for link in links).encode()
        return 404, b""

    def now(self) -> float:
        self.clock += 1
        return self.clock

    def sleep(self, seconds: float) -> None:
        self.clock += seconds


class FilesHost:
    """A files host's view: /etc/zab-files (drew's allowed_signers), /opt/zab-files running
    v0.3.0, its state; the rig's repository standing for the public one."""

    def __init__(self, tmp: pathlib.Path, rig: Rig) -> None:
        self.rig, self.root = rig, tmp / "root"
        bare = tmp / "scratch.git"
        rig.run("git", "init", "-q", "--bare", bare, check=True)
        self.paths = upd.Paths(prefix=str(self.root), fetch_url=str(rig.repo), push_url=str(bare))
        self.system = FakeHost(self.paths, bare)
        etc = self.root / "etc" / "zab-files"
        (etc / "selftest").mkdir(parents=True)
        (etc / "allowed_signers").write_text(rig.signers_line("drew"))
        (etc / "zab-files.env").write_text(f"ZAB_FILES_ORG={ORG}\n")
        (etc / "selftest" / "id_ed25519").write_text("a stand-in: nothing here uses ssh\n")
        units = self.root / "etc" / "systemd" / "system"
        units.mkdir(parents=True)  # the running release's unit, as the hand install made it
        (units / "zab-files.service").write_text("[Service]\nExecStart=/the/running/one\n")
        self.running = self.root / "opt" / "zab-files"
        (self.running / "src" / "zab").mkdir(parents=True)
        (self.running / "src" / "zab" / "__init__.py").write_text('__version__ = "0.3.0"\n')
        (self.root / "var" / "lib" / "zab-files-update").mkdir(parents=True, mode=0o700)
        self.staged = self.root / "opt" / "zab-files.new"

    def request(self, **fields) -> bytes:
        release = fields.get("release", "v0.3.1")
        tag = self.rig.git("rev-parse", "--verify", "--quiet", f"{release}^{{commit}}", check=False)
        tree = files_tree_of(self.rig, release) if tag else "0" * 64
        body = {
            "version": 1, "host": HOST, "plan": "P-7", "nonce": NONCE, "release": release,
            "commit": tag or "0" * 40, "files_tree": tree,
            "expires": f"{NOW + datetime.timedelta(minutes=10):%Y-%m-%dT%H:%M:%SZ}",
        }  # fmt: skip
        return json.dumps({**body, **fields}).encode()

    #: True: the run stops before Helper III's switch, for the tests of what it staged
    stage_only = False

    def run(self, data: bytes | None = None, settings=SETTINGS, now=NOW, **fields) -> dict:
        data = data or self.request(**fields)
        if not self.stage_only:
            return upd.run(self.paths, settings, data, now, self.system)
        real = switch.update
        said = "staged and tested; nothing switched"
        switch.update = lambda *args: {"ok": True, "phase": "staged", "message": said}
        try:
            return upd.run(self.paths, settings, data, now, self.system)
        finally:
            switch.update = real


def release(rig: Rig, version: str, *, edit=None, **kw) -> None:
    """`rig.release`, its src/zab/__init__.py naming the version as a real release's does (the
    staging checks it, review of #1119, N7)."""

    def edited(repo: pathlib.Path) -> None:
        (repo / "src/zab/__init__.py").write_text(f'__version__ = "{version[1:]}"\n')
        files_host_release(repo)
        if edit:
            edit(repo)

    rig.release(version, edit=edited, **kw)


@pytest.fixture
def host(tmp_path, index):
    (tmp_path / "rig").mkdir()
    rig = Rig(tmp_path / "rig", index)
    release(rig, "v0.3.0")
    release(rig, "v0.3.1")
    return FilesHost(tmp_path, rig)


def refused(found: dict, text: str) -> None:
    assert found["ok"] is False, found
    assert text in found["message"], found["message"]


def archived(rig: Rig, version: str, paths: list[str]) -> dict[str, tuple[int, bytes]]:
    """The release's files under `paths`, by path: their mode's permission bits and bytes."""
    commit = rig.git("rev-parse", f"{version}^{{commit}}")
    names = rig.git("ls-tree", "-r", "--name-only", "--full-tree", commit, "--", *paths).split()
    out = {}
    for name in names:
        mode = rig.git("ls-tree", commit, "--", name).split()[0]
        show = ["git", "-C", rig.repo, "show", f"{commit}:{name}"]
        blob = rig.run(*show, text=False, errors=None, check=True).stdout
        out[name] = (0o755 if mode == "100755" else 0o644, blob)
    return out


# --- a good request ---------------------------------------------------------------------------


def test_a_signed_newer_release_is_staged_beside_the_running_one(host):
    """The release's files-host-paths and its version file, as the hand update stages them,
    with their modes, and REVISION; the running release untouched; the request taken. Under
    the unit's UMask=0077, every directory is still 0755, for zab-files (#1119's review)."""
    host.stage_only = True
    release(host.rig, "v0.3.2", edit=lambda repo: (repo / "workshop/files/new.css").write_text(
        "/* new */\n"))  # fmt: skip
    umask = os.umask(0o077)
    try:
        found = host.run(release="v0.3.2")
    finally:
        os.umask(umask)
    assert found["ok"] is True, found["message"]
    dirs = [host.staged, *(p for p in host.staged.rglob("*") if p.is_dir())]
    assert {p.stat().st_mode & 0o7777 for p in dirs} == {0o755} and len(dirs) > 5
    assert (host.staged / "REVISION").stat().st_mode & 0o7777 == 0o644
    commit = host.rig.git("rev-parse", "v0.3.2^{commit}")
    assert (found["release"], found["commit"], found["from"]) == ("v0.3.2", commit, "v0.3.0")
    assert (found["plan"], found["nonce"], found["signer"]) == ("P-7", NONCE, "drew@example.org")
    assert found["files_tree"] == files_tree_of(host.rig, "v0.3.2")
    listed = (host.rig.repo / "workshop/adminserver/files-host-paths").read_text().splitlines()
    paths = [line for line in listed if line and not line.startswith("#")]
    want = archived(host.rig, "v0.3.2", [*paths, "src/zab/__init__.py"])
    got = {
        str(p.relative_to(host.staged)): (p.stat().st_mode & 0o7777, p.read_bytes())
        for p in host.staged.rglob("*") if p.is_file() and p.name not in ("REVISION", "FILES_TREE")
        and p.relative_to(host.staged).parts[0] != "venv"  # Helper II's, faked here
    }  # fmt: skip
    assert got == want and "workshop/files/new.css" in got
    assert (host.staged / "REVISION").read_text() == commit + "\n"
    assert (host.staged / "FILES_TREE").read_text() == found["files_tree"] + "\n"
    assert host.staged.stat().st_mode & 0o7777 == 0o755
    assert not any(p.is_symlink() for p in host.staged.rglob("*") if "venv" not in p.parts)
    assert sorted(p.name for p in host.running.iterdir()) == ["src"]  # untouched
    taken = (host.root / "var/lib/zab-files-update/taken.jsonl").read_text().splitlines()
    assert [json.loads(line)["plan"] for line in taken] == ["P-7"]


def test_a_leftover_staging_is_replaced(host):
    host.stage_only = True
    host.staged.mkdir(parents=True)
    (host.staged / "stale").write_text("from an earlier attempt\n")
    found = host.run()
    assert found["ok"] is True, found["message"]
    assert not (host.staged / "stale").exists() and (host.staged / "REVISION").exists()


# --- refusals (the design's §7) ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "text"),
    [
        ({"release": "v0.3.1rc1"}, 'a release candidate, and update.toml has release = "final"'),
        ({"release": "v0.3.0"}, "v0.3.0 is not newer than v0.3.0, which runs"),
        ({"expires": "2026-11-22T19:59:59Z"}, "the request expired at 2026-11-22T19:59:59Z"),
        ({"expires": "2026-11-22T20:30:01Z"}, "more than 30 minutes ahead"),
        ({"commit": "1" * 40}, f"not the request's {'1' * 40}"),
        ({"files_tree": "2" * 64}, f"not the request's {'2' * 64}"),
        ({"host": "other.example.org"}, "the request is for other.example.org, not this host"),
        ({"release": "v0.3.9"}, "the fetch of v0.3.9 from"),
        ({"version": True}, "the request is not version 1"),
        ({"plan": "P-0"}, "the request's plan is not one"),
        ({"expires": "2026-02-30T00:00:00Z"}, "the request's expires is not one"),
        ({"extra": 1}, "the request's keys are not commit, expires, files_tree, host, nonce"),
    ],
)
def test_a_request_that_doesnt_hold_is_refused_and_nothing_is_staged(host, fields, text):
    refused(host.run(**fields), text)
    assert not host.staged.exists()


@pytest.mark.parametrize(
    ("signer", "text"),
    [
        (None, "v0.3.2: not signed with an SSH key"),
        ("light", "v0.3.2: a lightweight tag, which has no signature"),
        ("mallory", "v0.3.2: not signed by a key in"),
    ],
)
def test_a_tag_not_signed_by_this_hosts_signers_is_refused(host, signer, text):
    """The host's own allowed_signers, whatever the admin server's: an unsigned tag, a
    lightweight one, or one signed by a key it doesn't list."""
    release(host.rig, "v0.3.2", signer=signer)
    refused(host.run(release="v0.3.2"), text)
    assert not host.staged.exists()


def test_a28_tells_the_signatures_refusal_from_a_failed_fetchs(host):
    """#1132: both end `refused`, which is all the admin server reads; A28's step 2 asserts the
    signature's reason, by the words the helper records for it (`files_host.signature_refused`,
    reading `files_host.RECORDS` on the host), never a failed fetch's."""
    from e2e.admin.harness import files_host as fh

    real = upd.Paths()
    assert (fh.RECORDS, fh.SIGNERS) == (f"{real.state}/deploys.jsonl",
                                        f"{real.etc}/allowed_signers")  # fmt: skip
    signers, records = f"{host.paths.etc}/allowed_signers", f"{host.paths.state}/deploys.jsonl"
    release(host.rig, "v0.3.2", signer="mallory")
    refused(host.run(release="v0.3.2"), "v0.3.2: not signed by a key in")
    signed = fh.plan_record(pathlib.Path(records).read_text(), "P-7")
    assert fh.signature_refused(signed, "v0.3.2", signers), signed
    refused(host.run(release="v0.3.9", nonce="1" * 32), "the fetch of v0.3.9 from")
    fetched = fh.plan_record(pathlib.Path(records).read_text(), "P-7")
    assert fetched["phase"] == "refused", fetched
    assert not fh.signature_refused(fetched, "v0.3.9", signers), fetched


def test_a_ref_named_otherwise_than_its_tag_object_is_refused(host):
    """v0.3.1's signed tag object, under the ref refs/tags/v0.3.2: a renamed ref."""
    obj = host.rig.git("rev-parse", "refs/tags/v0.3.1")
    host.rig.git("update-ref", "refs/tags/v0.3.2", obj)
    data = host.request(release="v0.3.2", commit=host.rig.git("rev-parse", "v0.3.1^{commit}"))
    refused(host.run(data), "refs/tags/v0.3.2 holds a tag object named otherwise")


def test_a_release_candidate_is_taken_by_an_rc_host(host):
    release(host.rig, "v0.3.2rc1")
    rc = upd.Settings(HOST, "rc", SETTINGS.repo, SETTINGS.request, SETTINGS.scratch)
    found = host.run(settings=rc, release="v0.3.2rc1")
    assert found["ok"] is True and found["release"] == "v0.3.2rc1", found["message"]


def test_a_request_acts_once(host):
    """Taken before anything is acted on: the same plan and nonce again is a replay, refused
    and marked, even when the first was refused; another nonce is a request of its own."""
    first = host.run(expires="2026-11-22T19:00:00Z")
    refused(first, "expired")
    again = host.run()
    refused(again, "P-7 with that nonce was taken before")
    assert again["replayed"] is True and not host.staged.exists()
    assert host.run(nonce="f" * 32)["ok"] is True


# --- update.toml and the request's URL --------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ('host = "a"\nrelease = "final"\nrepo = "x"\n', "its keys are not host, release, repo"),
        ('scratch = "s"\n'
         'host = "a b"\nrelease = "final"\nrepo = "https://github.com/O/r.git"\nrequest = '
         '"https://a/x"\n', "its host is not one"),
        ('scratch = "s"\n'
         'host = "a"\nrelease = "final"\nrepo = "https://gitlab.com/O/r.git"\nrequest = '
         '"https://a/x"\n', "its repo is not one"),
        # review of #1119, N6: https, but on a test host that says so
        ('scratch = "s"\n'
         'host = "a"\nrelease = "rc"\nrepo = "https://github.com/O/r.git"\nrequest = '
         '"http://10.0.0.1/x"\n', "its request is not https"),
        ('scratch = "s"\n'
         'host = "a"\nrelease = "rc"\nrepo = "https://github.com/O/r.git"\nrequest = '
         '"http://10.0.0.1/x"\nallow_http_request = 1\n', "is not true or false"),
        # review 2, N3: a test host's key, with release = "rc" alone
        ('scratch = "s"\n'
         'host = "a"\nrelease = "final"\nrepo = "https://github.com/O/r.git"\nrequest = '
         '"http://10.0.0.1/x"\nallow_http_request = true\n', 'goes with release = "rc" alone'),
    ],
)  # fmt: skip
def test_update_toml_is_read_strictly(tmp_path, text, error):
    paths = upd.Paths(prefix=str(tmp_path))
    (tmp_path / "etc/zab-files").mkdir(parents=True)
    (tmp_path / "etc/zab-files/update.toml").write_text(text)
    with pytest.raises(upd.Refused, match=error):
        upd.settings(paths)


def test_a_test_host_takes_a_plain_http_request_url(tmp_path):
    paths = upd.Paths(prefix=str(tmp_path))
    (tmp_path / "etc/zab-files").mkdir(parents=True)
    (tmp_path / "etc/zab-files/update.toml").write_text(
        'scratch = "s"\nhost = "a"\nrelease = "rc"\nrepo = "https://github.com/O/r.git"\n'
        'request = "http://10.0.0.1/x"\nallow_http_request = true\n'
    )
    assert upd.settings(paths).request == "http://10.0.0.1/x"


class _Admin(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        answers = {"/request.json": (200, b'{"x": 1}'), "/big": (200, b"x" * 5000),
                   "/moved": (302, b"")}  # fmt: skip
        code, body = answers.get(self.path, (404, b""))
        self.send_response(code)
        if code == 302:
            self.send_header("Location", "/request.json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_the_request_is_read_from_that_url_alone(monkeypatch):
    """200: its bytes; 404: no request; a redirect is not followed; more than 4096 bytes is
    refused. A proxy in the environment is never used (review of #1119, N3)."""
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Admin)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert upd.read_request(f"{base}/request.json") == b'{"x": 1}'
        assert upd.read_request(f"{base}/none") is None
        with pytest.raises(upd.Refused, match="answered 302"):
            upd.read_request(f"{base}/moved")
        with pytest.raises(upd.Refused, match="over 4096 bytes"):
            upd.read_request(f"{base}/big")
    finally:
        server.shutdown()
        server.server_close()


def test_the_helper_runs_on_the_system_python_with_the_tag_checks_alone():
    """As its unit will run it: the system python3 -I -B -S on the release's copy, which imports
    the standard library and `zab.admin.tagcheck` from that release's src/ alone (the admin
    server's helpers' rule, tests/admin/test_admin_imports.py)."""
    from admin.test_admin_imports import HELPER_PROBE, TAGCHECK_IMPORTS

    script = ROOT / "workshop/adminserver/files-host/update.py"
    code = f"import runpy; runpy.run_path({str(script)!r}, run_name='__main__')"
    argv = ["/usr/bin/python3", "-I", "-B", "-S", "-c", HELPER_PROBE, code, "--help"]
    done = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=60)  # noqa: S603
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("usage: zab-files-update")
    report = json.loads(done.stdout.splitlines()[-1])
    ours = {name: file for name, file in report["modules"].items() if name.split(".")[0] == "zab"}
    assert set(ours) == TAGCHECK_IMPORTS
    assert all(pathlib.Path(file).is_relative_to(ROOT / "src") for file in ours.values())
    siblings = {"host", "staged", "switch"}  # the helper's own modules, from its directory
    here = ROOT / "workshop/adminserver/files-host"
    assert all(pathlib.Path(report["modules"][name]).parent == here for name in siblings)
    others = {name.split(".")[0] for name in report["modules"]} - {"zab", "__main__", *siblings}
    assert others <= set(report["names"]), others - set(report["names"])


def _raw_server(answer) -> tuple[str, socket.socket]:
    """A server that answers each connection with `answer(conn)`, on a thread of its own."""
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        with contextlib.suppress(OSError):
            while True:
                conn, _ = listener.accept()
                with conn, contextlib.suppress(OSError):
                    answer(conn)

    threading.Thread(target=serve, daemon=True).start()
    return f"http://127.0.0.1:{listener.getsockname()[1]}/request.json", listener


def _drip(conn: socket.socket) -> None:
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 4000\r\n\r\n")
    for _ in range(40):
        conn.sendall(b"x")
        time.sleep(0.1)


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        (lambda conn: conn.sendall(b"GARBAGE remote words\r\n\r\n"), "malformed HTTP"),
        (_drip, "took over 0.5 s"),
    ],
)
def test_a_malformed_or_slow_answer_is_refused_in_fixed_words(monkeypatch, answer, text):
    """Review of #1119, N5: a malformed status line is a refusal that quotes nothing of the
    server's; a server that sends a byte at a time is cut off by the deadline on the whole
    read, not on each socket read. The drip is 4 s long; the deadline, 0.5 s."""
    monkeypatch.setattr(upd, "REQUEST_SECONDS", 0.5)
    url, listener = _raw_server(answer)
    try:
        with pytest.raises(upd.Refused) as caught:
            upd.read_request(url)
        assert text in str(caught.value) and "remote" not in str(caught.value)
    finally:
        listener.close()


def test_the_fetch_takes_https_alone_with_no_credential_proxy_or_redirect(host, monkeypatch):
    """Review of #1119, N3: production's fetch (no test seam), as git is asked to run it."""
    paths = upd.Paths(prefix=host.paths.prefix)
    repo = upd.repository(paths, f"{paths.state}/work")
    asked = []
    monkeypatch.setattr(upd.tagcheck, "git", lambda repo, *args, **kw: asked.append(args))
    upd.fetch(paths, SETTINGS, repo, "v0.3.1")
    (args,) = asked
    for setting in ("protocol.allow=never", "protocol.https.allow=always", "credential.helper=",
                    "http.followRedirects=false", "http.sslVerify=true",
                    "fetch.fsckObjects=true"):  # fmt: skip
        assert setting in args, setting
    assert args[-2:] == (SETTINGS.repo, "+refs/tags/v0.3.1:refs/fetched/v0.3.1")
    assert not [k for k in repo.env if "proxy" in k.lower() or k.startswith("GIT_ASK")]
    assert repo.env["GIT_CONFIG_GLOBAL"] == os.devnull and repo.env["GIT_CONFIG_NOSYSTEM"] == "1"


def test_a_signed_release_with_a_link_out_is_refused_and_nothing_is_staged(host):
    """Review of #1119, N4: the data filter's refusal, of signed content: a link out of
    /opt/zab-files.new."""
    release(host.rig, "v0.3.2", edit=lambda repo: (repo / "workshop/files/out").symlink_to(
        "../../../../etc"))  # fmt: skip
    refused(host.run(release="v0.3.2"), "v0.3.2 holds what the data filter refuses")
    assert not host.staged.exists()
    assert sorted(p.name for p in host.running.iterdir()) == ["src"]


def test_a_release_whose_version_file_names_another_is_refused(host):
    """Review of #1119, N7: the staged src/zab/__init__.py is the next run's baseline."""
    host.rig.release("v0.3.2", edit=lambda repo: (repo / "src/zab/__init__.py").write_text(
        '__version__ = "9.9.9"\n'))  # fmt: skip
    refused(host.run(release="v0.3.2"), "src/zab/__init__.py names v9.9.9, not v0.3.2")
    assert not host.staged.exists()


def test_one_run_at_a_time(host):
    """Review of #1119, N1: a run that finds the lock held takes nothing and stages nothing."""
    state = host.root / "var/lib/zab-files-update"
    with open(state / "lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        refused(host.run(), "another run of the helper holds its lock")
    assert not (state / "taken.jsonl").exists() and not host.staged.exists()
    assert host.run()["ok"] is True


def test_a_torn_record_never_joins_the_next_and_still_counts(host):
    """Review of #1119, N2: a crash's half line is closed before the next record; a half line
    that names this request's nonce counts as taken."""
    taken = host.root / "var/lib/zab-files-update/taken.jsonl"
    taken.write_text('{"ts": "2026-11-22T19:00:00Z", "plan": "P-3", "non')
    assert host.run()["ok"] is True
    lines = taken.read_text().splitlines()
    assert json.loads(lines[-1])["nonce"] == NONCE and len(lines) == 2
    taken.write_text(f'{{"ts": "2026-11-22T19:00:00Z", "plan": "P-9", "nonce": "{"e" * 32}')
    refused(host.run(plan="P-9", nonce="e" * 32), "was taken before")


@pytest.mark.parametrize("kind", ["final", "rc"])
def test_the_helper_always_verifies_with_its_own_release_pattern(host, monkeypatch, kind):
    """Review of #1118, N2: never a base's None, nor the request's word: update.toml's."""
    asked = []
    real = upd.tagcheck.verify

    def spy(*args, **kw):
        asked.append(kw["release"])
        return real(*args, **kw)

    monkeypatch.setattr(upd.tagcheck, "verify", spy)
    settings = upd.Settings(HOST, kind, SETTINGS.repo, SETTINGS.request, SETTINGS.scratch)
    assert host.run(settings=settings)["ok"] is True
    assert asked == [kind]


@pytest.mark.parametrize("case", ["no state directory", "the lock a link"])
def test_run_never_raises_whatever_the_lock_meets(host, case):
    """#1119's review 2, B1: the lock's OSError is an outcome, as every other is."""
    state = host.root / "var/lib/zab-files-update"
    if case == "no state directory":
        shutil.rmtree(state)
    else:
        (state / "lock").symlink_to(host.root / "elsewhere")
    found = host.run()
    assert found["ok"] is False and "lock" in found["message"], found
    assert not host.staged.exists()


def test_a_shared_lock_held_elsewhere_refuses_too(host):
    """The lock is exclusive: a reader's shared lock is enough to refuse a run."""
    state = host.root / "var/lib/zab-files-update"
    with open(state / "lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_SH)
        refused(host.run(), "another run of the helper holds its lock")


def _noop(signum, frame):
    pass


@pytest.mark.parametrize("armed", [False, True])
def test_reading_the_request_leaves_the_alarm_as_it_found_it(monkeypatch, armed):
    """#1119's review 2, N2: after read_request, returned or refused, no alarm of its own is
    left armed, an alarm set before (a test runner's) runs on, less the time spent, and the
    SIGALRM handler is the one before."""
    url, listener = _raw_server(lambda conn: conn.sendall(b"GARBAGE\\r\\n\\r\\n"))
    previous = signal.signal(signal.SIGALRM, _noop)
    old = signal.setitimer(signal.ITIMER_REAL, 100 if armed else 0)
    try:
        with pytest.raises(upd.Refused):  # malformed, or reset: what matters is the alarm
            upd.read_request(url)
        left, _ = signal.getitimer(signal.ITIMER_REAL)
        assert (0 < left <= 100) if armed else left == 0
        assert signal.getsignal(signal.SIGALRM) is _noop
    finally:
        signal.setitimer(signal.ITIMER_REAL, *old)
        signal.signal(signal.SIGALRM, previous)
        listener.close()


def test_an_unreachable_request_url_is_said_in_this_hosts_own_words():
    """#1119's review 2, N4: a URLError says its strerror (or type), never remote text."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]  # closed once the block ends: nothing listens there
    with pytest.raises(upd.Refused, match=r"^the request's URL can't be read: Connection refused$"):
        upd.read_request(f"http://127.0.0.1:{port}/request.json")
