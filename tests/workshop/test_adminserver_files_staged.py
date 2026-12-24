"""The files host's update helper, Helper II: the staged checks (`files-host/staged.py`; #993, the
design's §4 steps 2 and 3; README *Updating a running server*, steps 4 and 5), offline, through
`test_adminserver_files_update`'s `FilesHost` and `FakeHost` (its module doc says what they
stand for)."""

import hashlib
import os
import pathlib
import re
import shutil
import sys

import pytest

from workshop.test_adminserver_deploy import ROOT, _tools_missing, make_wheel
from workshop.test_adminserver_deploy import index as index  # the fixtures
from workshop.test_adminserver_files_update import host as host
from workshop.test_adminserver_files_update import hostmod, refused, release, staged

pytestmark = [
    pytest.mark.skipif(bool(_tools_missing()), reason=_tools_missing() or "ok"),
    pytest.mark.deploy_rig,  # root's code on the files host, under its Python 3.12 (#988)
]
LIFECYCLE = [("daemon-reload",), ("restart", staged.STAGED), ("is-active", staged.STAGED),
             ("restart", staged.STAGED), ("stop", staged.STAGED),
             ("reset-failed", staged.STAGED), ("daemon-reload",)]  # fmt: skip
STOPPED = [("stop", staged.STAGED), ("reset-failed", staged.STAGED), ("daemon-reload",)]


def calls(host, what: str) -> list[tuple]:
    return [call for call in host.system.calls if call[0] == what]


def cleaned_up(host) -> None:
    """The staged server stopped and removed, with its cache and store; the running release
    untouched."""
    paths = host.paths
    assert host.system.units[-3:] == STOPPED
    assert not os.path.exists(f"{paths.runtime_units}/{staged.STAGED}.service")
    for directory in (paths.staged_cache, paths.staged_shares):  # emptied, as zab-files
        assert not os.path.exists(directory) or os.listdir(directory) == []
    assert sorted(p.name for p in host.running.iterdir()) == ["src"]


def test_a_release_that_passes_every_staged_check(host):
    host.stage_only = True
    found = host.run()
    assert found["ok"] is True and found["message"] == "staged and tested; nothing switched", found
    assert host.system.units == LIFECYCLE
    cleaned_up(host)
    (venv,) = calls(host, "the venv")
    assert venv[1] == [host.paths.python, "-m", "venv", f"{host.paths.staged}/venv"]
    assert venv[4] == 0o022  # zab-files runs it: never the unit's 0077
    (pip,) = calls(host, "pip's install of requirements.txt")
    assert {"--require-hashes", "--no-deps", ":all:"} <= set(pip[1]) and pip[4] == 0o022
    assert pip[1][-2:] == ["-r", f"{host.paths.staged}/workshop/files/requirements.txt"]
    (render,) = calls(host, "the import check")
    assert render[2] == staged.FILES_USER and render[3] == {
        "PYTHONPATH": f"{host.paths.staged}/src"
    }
    (selftest,) = calls(host, "the selftest")
    assert selftest[1] == [
        "/bin/sh", f"{host.paths.staged}/workshop/files/selftest.sh", "zab-scratch",
        "--org", "Example", "--url", "http://127.0.0.1:8081", "--push-url", host.paths.push_url,
    ]  # fmt: skip
    ssh = selftest[3]["GIT_SSH_COMMAND"]
    assert selftest[2] == staged.SELFTEST_USER
    assert ssh.startswith(f"/usr/bin/ssh -F /dev/null -i {host.paths.etc}/selftest/id_ed25519 ")
    for option in ("IdentitiesOnly=yes", "IdentityAgent=none", "StrictHostKeyChecking=yes",
                   f"UserKnownHostsFile={ROOT}/workshop/adminserver/github-known-hosts",
                   "GlobalKnownHostsFile=/dev/null", "BatchMode=yes"):  # fmt: skip
        assert f"-o {option}" in ssh
    pushes = [c for c in host.system.calls if c[0] == "the share probe's git push"]
    assert [c[2] for c in pushes] == [staged.SELFTEST_USER] * 2  # the share, then its deletion
    assert host.system.shared() == set() and len(host.system.revoked) == 1
    assert not os.path.exists(selftest[3]["HOME"])  # the probe's directory went with them


def test_the_staged_unit_is_readmes_sed():
    """README step 5's sed of the shipped unit, and its diff, line for line."""
    readme = (ROOT / "workshop/files/README.md").read_text()
    shipped = (ROOT / "workshop/adminserver/files-host/zab-files.service").read_text()
    unit = staged.staged_unit(shipped)
    gone = re.findall(r"^# < (.*)$", readme, re.M)
    added = re.findall(r"^# > (.*)$", readme, re.M)
    assert len(gone) == len(added) == 4
    assert [line for line in shipped.splitlines() if line not in unit.splitlines()] == gone
    assert [line for line in unit.splitlines() if line not in shipped.splitlines()] == added
    with pytest.raises(hostmod.Refused, match="not one the staged server is made from"):
        staged.staged_unit(shipped.replace("CacheDirectory=zab-files\n", ""))


@pytest.mark.parametrize(
    ("part", "text"),
    [
        ("start", "the staged server didn't start"),
        ("css", "the staged server doesn't answer files.css"),
        # #1599 item 2: its own line, which only its journal had
        (
            "days",
            "the staged server doesn't answer files.css: it says \"not a number of days: "
            "ZAB_FILES_SNAPSHOT_DAYS='0': give 1 " + "x" * 542 + '"',  # quoted, 600 at most
        ),
        ("inactive", "the staged server isn't active"),  # #1120's review, N3
        ("serve", "the staged server doesn't say it serves Example"),
        ("selftest", 'the selftest failed (exit 1): "FAIL: snapshot content unavailable"'),
        ("gone", "the gone check didn't remove its probe"),
        ("recheck", "the share probe: its recheck answered 200 b'kept'"),
        # #1120's review, N1, N3: each condition of the gone check and the share's, alone
        ("gone-kept", "the gone check didn't remove its probe"),
        ("listing", "the share probe: its root doesn't list its file alone"),
        ("served", "the share probe: its file is still served after the recheck"),
    ],
)
def test_a_staged_check_that_fails_refuses_and_cleans_up(host, part, text):
    """Each check of the staged server, failed: the request is refused, the staged server goes,
    and the running release and service are never touched."""
    host.system.fail.add(part)
    refused(host.run(), text)
    cleaned_up(host)
    assert not any(c[0] == "restart" and c[1] == "zab-files" for c in host.system.units)


def test_a_share_probe_left_on_github_is_deleted_whatever_happens(host):
    """The probe's ref is deleted even when its file never opened."""
    host.system.fail.add("css")
    real = host.system.http
    host.system.http = lambda url, **kw: (
        (200, b".hl {}") if url.endswith("files.css") else (404, b"") if "probe" in url
        else real(url, **kw))  # fmt: skip
    refused(host.run(), "the share probe: its file answered 404")
    assert host.system.shared() == set()


@pytest.mark.parametrize(
    ("setup", "text"),
    [
        (lambda host: release(host.rig, "v0.3.2", edit=lambda repo: (
            repo / "workshop/files/server.py").write_text("RENDER = None\n")),
         "the import check: RENDERING OFF"),
        (lambda host: (host.root / "etc/zab-files/selftest/id_ed25519").unlink(),
         "no selftest key at"),
        (lambda host: (host.root / "etc/zab-files/zab-files.env").write_text("X=1\n"),
         "zab-files.env names no organization"),
    ],
)  # fmt: skip
def test_what_fails_before_the_staged_server_starts_starts_nothing(host, setup, text):
    setup(host)
    refused(host.run(release="v0.3.2" if "RENDERING" in text else "v0.3.1"), text)
    assert host.system.units == [] and sorted(p.name for p in host.running.iterdir()) == ["src"]


def test_the_venv_takes_the_pinned_wheels_alone_from_the_index(host, tmp_path):
    """A real venv and pip (README step 4), from a directory of wheels standing for PyPI: the
    one wheel requirements.txt pins by hash installs and imports; one pinned by another hash is
    refused. About 2.5 s: python -m venv runs ensurepip, which nothing faster stands for."""
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    wheel = make_wheel(wheels, "zabprobe", {"zabprobe.py": b"PROBE = 1\n"})
    sha = hashlib.sha256(wheel.read_bytes()).hexdigest()
    paths = hostmod.Paths(prefix=host.paths.prefix, python=sys.executable,
                          pip_args=("--no-index", "--find-links", str(wheels)))  # fmt: skip
    system = hostmod.System(paths)
    files = host.staged / "workshop" / "files"
    files.mkdir(parents=True)
    os.makedirs(f"{paths.state}/work/home", exist_ok=True)
    (files / "requirements.txt").write_text(f"zabprobe==1.0 --hash=sha256:{'0' * 64}\n")
    with pytest.raises(hostmod.Refused, match=r"pip's install of requirements\.txt failed"):
        staged.venv(paths, system)
    (files / "requirements.txt").write_text(f"zabprobe==1.0 --hash=sha256:{sha}\n")
    staged.venv(paths, system)
    probe = [f"{host.staged}/venv/bin/python", "-c", "import zabprobe; print(zabprobe.PROBE)"]
    assert system.run(probe, "the probe").strip() == "1"


def test_root_makes_the_probes_files_before_any_release_code_runs(host):
    """#1120's review, B1: the share probe's directory and file are made by root before the
    release's selftest runs in their directory; a link the selftest leaves in their place is
    never followed by root: the share probe fails, as that user, and nothing is written there."""
    elsewhere = host.root / "elsewhere"
    elsewhere.mkdir()
    seen = []

    def selftest(work):
        seen.append((work / "probe" / "probe.txt").read_text())
        shutil.rmtree(work / "probe")
        (work / "probe").symlink_to(elsewhere)

    host.system.after_selftest = selftest
    host.stage_only = True
    refused(host.run(), "the share probe's git add failed")
    assert seen == ["probe\n"]
    assert not (elsewhere / "probe.txt").exists()  # root wrote nothing through the link
    pushes = [c for c in host.system.calls if c[0].startswith("the share probe's git")]
    assert {c[2] for c in pushes} == {staged.SELFTEST_USER}
    cleaned_up(host)


def test_the_gone_checks_copy_never_goes_through_a_planted_link(host, monkeypatch):
    """#1120's review, B1: the copy is zab-files', with `cp -T`, to a name no one guesses, and
    is refused when that name is there: a link planted there to elsewhere is never followed."""
    elsewhere = host.root / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setattr(staged.secrets, "token_hex", lambda n=32: "f" * (2 * n))
    cache = pathlib.Path(host.paths.staged_cache)
    cache.mkdir(parents=True)
    (cache / f"zab-gone-probe-{'f' * 16}.git").symlink_to(elsewhere)
    host.stage_only = True
    refused(host.run(), "the gone check: its probe's name is taken")
    assert list(elsewhere.iterdir()) == []


def test_the_gone_checks_copy_is_zab_files_own(host):
    host.stage_only = True
    assert host.run()["ok"] is True
    (copy,) = calls(host, "the gone check's copy")
    emptied = calls(host, "emptying the staged server's files")
    assert emptied and {c[2] for c in emptied} == {staged.FILES_USER}  # #1123's review, N5
    assert copy[2] == staged.FILES_USER and copy[1][:3] == ["/usr/bin/cp", "-a", "-T"]


@pytest.mark.parametrize(
    ("path", "ok"),
    [("/var/claude-1000/-home-x/repo/key", True), ("/opt/.hidden/key", True),
     ("/opt/a b/key", False), ("/opt/a;b/key", False), ("relative/key", False)],
)  # fmt: skip
def test_a_plain_path_is_any_checkout_s_and_no_shell_word(path, ok):
    """#1120's review, N2: a segment may start with a hyphen or a dot (a checkout under
    Claude Code's scratchpad, or `.claude/worktrees`), never hold a space or a shell character."""
    assert bool(staged._PLAIN_PATH.fullmatch(path)) is ok
