"""A release once built on the admin server is never built again (#1464; docs/ADMIN.md §1.6).

`deploy.sh`'s `build` used to remove an existing `releases/V` and build it again in place, owned
by `zab-build` until root took it back, under whatever still ran from it: a unit started before a
cut upgrade's switch, then a downgrade; a bootstrap run again with `current` gone; a cut
bootstrap's key pair import. Root now marks a release finished (`BUILT/V`, outside the tree and
outside `releases/`) once it has taken it back and checked it. `build` uses a finished release
of this commit as it is, and refuses anything else at that path (a marker of another commit,
one that doesn't read as one, a tree with no marker, a marker with no tree), removing nothing:
it removes no tree and no marker, and the clean-up removes only the tree its own run was
building.

The deploy rig's runs (`test_adminserver_deploy`) cover the paths of the issue, each failing on
main, and the laptop's refusals; deploy.sh's own functions, run in bash, cover each way `build`
can find a marker and a tree, and a cut while a finished release is checked. Bash and the rig:
`deploy_rig` (AGENTS.md §4.4)."""

import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import textwrap

import pytest

from workshop.test_adminserver_deploy import (
    DEPLOY,
    UNIT_STEPS,
    _tools_missing,
    finished,
    refused,
    server_half,
    tagged,
)
from workshop.test_adminserver_deploy import bootstrapped as bootstrapped  # the fixtures
from workshop.test_adminserver_deploy import index as index
from workshop.test_adminserver_deploy import rig as rig
from workshop.test_adminserver_deploy import server as server

pytestmark = [
    pytest.mark.skipif(bool(_tools_missing()), reason=_tools_missing() or "ok"),
    pytest.mark.deploy_rig,  # a pull request runs it in CI's rigs (3.12, …) jobs (#988)
]
TEXT = DEPLOY.read_text()
ROOT = DEPLOY.parents[2]
#: A file of the release that no process of these tests imports: its inode says whether the tree
#: was built again (a new file) or used as it is (the same one).
PROBE = "src/zab/admin/config.py"
USING = (
    "Using the finished install of {v}, {c}, as it is: a release once built is never built "
    "again (#1464)."
)
OTHER_COMMIT, OTHER_TREE = "a" * 40, "b" * 64


def inode(rig, version: str) -> int:
    return (rig.opt / "releases" / version / PROBE).stat().st_ino


def mark(rig, version: str, text: str | None, *, tree: bool = True) -> pathlib.Path:
    """A marker `text` for `version` (None: none), with a tree beside it unless `tree` is false."""
    built = rig.opt / "built"
    built.mkdir(exist_ok=True)
    if text is not None:
        (built / version).write_text(text)
    if tree:
        (rig.opt / "releases" / version / "src").mkdir(parents=True)
    return built / version


# --- the paths of the issue, each failing on main ---------------------------------------------


def test_a_downgrade_over_a_finished_release_builds_nothing(server):
    """The comment's R1 and R2 (7605033954): an upgrade from A to B, then A again. On main, A's
    `build` removed `releases/A` and built it again in place, under the units that still ran
    from it; now A, finished at its bootstrap, is used as it is: no removal, the same files.
    Before it, two refusals from the same upgrade (#1446, C3): without --downgrade; and, by
    #1464's review, N9, with a file of A's finished tree changed since its build, which fails the
    reuse's `check_tree built`, nothing removed."""
    before = inode(server, "v0.3.0")
    server.release("v0.3.1")
    assert server.deploy("v0.3.1").returncode == 0
    refused(server.deploy("v0.3.0"), r"older than v0\.3\.1.*--downgrade")
    assert server.current().endswith("v0.3.1")
    changed = server.opt / "releases" / "v0.3.0" / PROBE
    as_built = changed.read_text()
    changed.write_text(as_built + "# changed\n")
    result = server.deploy("v0.3.0", "--downgrade")
    refused(result, r"the built tree differs from v0\.3\.0's blobs")
    assert "Removing" not in result.stderr and changed.read_text().endswith("# changed\n")
    assert finished(server, "v0.3.0") == tagged(server, "v0.3.0")
    assert server.current().endswith("v0.3.1")
    changed.write_text(as_built)
    result = server.deploy("v0.3.0", "--downgrade")
    assert result.returncode == 0, result.stderr
    assert "Removing" not in result.stderr, result.stderr
    assert USING.format(v="v0.3.0", c=tagged(server, "v0.3.0")) in result.stderr
    assert inode(server, "v0.3.0") == before
    assert server.current().endswith("v0.3.0") and server.records()[-1]["downgrade"] is True
    for version in ("v0.3.0", "v0.3.1"):
        assert finished(server, version) == tagged(server, version)
    assert sorted(p.name for p in (server.opt / "built").iterdir()) == ["v0.3.0", "v0.3.1"]


def test_a_bootstrap_again_with_current_gone_builds_nothing(server):
    """The comment's R6: a first bootstrap cut after its switch, `current` taken away by hand,
    the bootstrap again. On main it rebuilt the release in place under the units that the cut
    run had started; now the release is used as it is."""
    before = inode(server, "v0.3.0")
    (server.opt / "current").unlink()
    result = server.deploy("v0.3.0", "--bootstrap")
    assert result.returncode == 0, result.stderr
    assert "Removing" not in result.stderr, result.stderr
    assert USING.format(v="v0.3.0", c=tagged(server, "v0.3.0")) in result.stderr
    assert inode(server, "v0.3.0") == before and server.current().endswith("v0.3.0")


#: ssh-keygen for the next test: the fleet key's (`-C zab-admin@…`, deploy.sh's `fleet_key`, after
#: the build, the marker and the secrets) sends TERM to the server half, found among its
#: ancestors, while `CUT` exists, and then waits on no pipe of the run; any other runs the real one
KEYGEN = """#!/bin/bash
case " $* " in
  *" -C zab-admin@"*)
    if [ -e {cut} ]; then
      p=$PPID
      for _ in 1 2 3 4 5; do
        if tr '\\0' ' ' </proc/$p/cmdline | grep -q -- ' --server '; then
          kill -TERM "$p"
          exec sleep 2 </dev/null >/dev/null 2>&1
        fi
        p=$(awk '{{print $4}}' /proc/$p/stat)
      done
    fi ;;
esac
exec {real} "$@"
"""


def test_a_term_after_the_marker_keeps_the_release_for_the_run_again(rig):
    """The comment's R7: a first bootstrap cut by a TERM in its key pair's import, after the
    build. On main, the clean-up removed the release (BUILDING was set until the switch), and
    the bootstrap again built it afresh at the same path, under a child of the cut run that can
    outlive it (`as_user`'s `setsid`); now the clean-up keeps it, finished, and the bootstrap again
    uses it as it is."""
    cut = rig.tmp / "cut"
    real = shutil.which("ssh-keygen")
    keygen = rig.tmp / "bin" / "ssh-keygen"
    keygen.write_text(KEYGEN.format(cut=cut, real=real))
    keygen.chmod(0o755)
    cut.touch()
    rig.release("v0.3.0")
    first = rig.deploy("v0.3.0", "--bootstrap")
    assert first.returncode != 0 and "current is v0.3.0" not in first.stderr, first.stderr
    assert "(test) skipped: caddy validate" in first.stderr  # install_system: after its build
    assert rig.current() is None
    assert rig.releases() == ["v0.3.0"] and finished(rig, "v0.3.0") == tagged(rig, "v0.3.0")
    before = inode(rig, "v0.3.0")
    cut.unlink()
    again = rig.deploy("v0.3.0", "--bootstrap")
    assert again.returncode == 0, again.stderr
    assert "Removing" not in again.stderr, again.stderr
    assert USING.format(v="v0.3.0", c=tagged(rig, "v0.3.0")) in again.stderr
    assert inode(rig, "v0.3.0") == before and rig.current().endswith("v0.3.0")


#: A stand-in that SIGKILLs the server half, its parent, once, while `CUT` exists: `mv` after the
#: switch's rename of `current.new` (F1: no record yet), or `systemctl` at its first call, the
#: IMDS rule's restart in `restart()` (F4: after the record); `systemctl`'s logs every call, as
#: `systemctl_log`'s does
KILLED = {
    "F1": ("mv", '#!/bin/sh\n{real} "$@" || exit $?\ncase "$*" in *current.new*)\n'
                 '  if [ -e {cut} ]; then rm -f {cut}; kill -KILL "$PPID"; fi ;;\nesac\n'),
    "F4": ("systemctl-log", '#!/bin/sh\necho "$*" >> {log}\n'
                            'if [ -e {cut} ]; then rm -f {cut}; kill -KILL "$PPID"; fi\n'),
}  # fmt: skip


@pytest.mark.parametrize("row", ["F1", "F4"])
def test_a_later_release_ends_a_first_bootstrap_killed_past_its_switch(rig, row):
    """#1462 (phase 1, §3, and its fresh review, 7641925629): a first bootstrap killed outright
    (SIGKILL: no clean-up, no lines) past its switch is stuck for any command but a later
    release's deploy, without `--bootstrap`. That deploy ends it with no other step: its check
    passes, since no bot holds `state.db`; it runs no bootstrap step again; it records the later
    release `from` this one; it enables and restarts every unit, as a bootstrap's own restart
    does; and it rebuilds nothing. F1, killed right after the rename, leaves no record at all,
    which stays missing: W's is the only one. F4, killed at the restart's first call, leaves the
    bootstrap's. A bot that runs (F5), whose hold W's check asks for, can't be built in the rig,
    which runs no bot: that path is an ordinary upgrade's, which `test_deploy_plans` covers. Two
    bootstraps' builds and two upgrades' (about 5 s a case here): the kill must land in a real
    server half past its switch, and W must build."""
    name, script = KILLED[row]
    cut, log = rig.tmp / "cut", rig.tmp / "systemctl.log"
    stand_in = rig.tmp / "bin" / name
    stand_in.write_text(script.format(real=shutil.which("mv"), cut=cut, log=log))
    stand_in.chmod(0o755)
    systemctl = rig.tmp / "bin" / "systemctl-log"
    if row != "F4":
        systemctl.write_text(f'#!/bin/sh\necho "$*" >> {log}\n')
        systemctl.chmod(0o755)
    rig.env["ZAB_DEPLOY_SYSTEMCTL"] = str(systemctl)
    cut.touch()
    rig.release("v0.3.0")
    first = rig.deploy("v0.3.0", "--bootstrap")
    assert first.returncode != 0 and not cut.exists(), first.stderr  # killed, as set
    assert rig.current().endswith("v0.3.0")
    if row == "F1":  # killed in the rename's `mv`: before `current is …` and the record
        assert "current is v0.3.0" not in first.stderr and rig.records() == []
        assert not (rig.opt / "deploys.jsonl").exists()
    else:  # killed at the restart's first call: after the record
        assert [r["event"] for r in rig.records()] == ["bootstrap"]
        assert log.read_text().splitlines() == ["restart zab-admin-imds.service"]
    again = rig.deploy("v0.3.0")  # V again, without --bootstrap: refused on the laptop
    assert again.returncode != 0 and "admin.test already runs v0.3.0" in again.stderr
    before = inode(rig, "v0.3.0")
    log.unlink(missing_ok=True)
    rig.release("v0.3.1")
    later = rig.deploy("v0.3.1")
    assert later.returncode == 0, later.stderr
    assert "No bot holds state.db" in later.stderr  # the check passes: no bot ever ran
    assert "Removing" not in later.stderr and inode(rig, "v0.3.0") == before
    assert rig.current().endswith("v0.3.1")
    steps = ["restart zab-admin-imds.service", "enable caddy.service", "restart caddy.service"]
    assert log.read_text().splitlines() == [*steps, *UNIT_STEPS]  # every unit, as a bootstrap's
    recorded = [(r["event"], r["version"], r["from"]) for r in rig.records()]
    gone = [] if row == "F1" else [("bootstrap", "v0.3.0", "-")]  # F1's record stays missing
    assert recorded == [*gone, ("upgrade", "v0.3.1", "v0.3.0")]
    assert (rig.opt / "deploys.jsonl").stat().st_mode & 0o777 == 0o644


# --- one version at another commit, and what doesn't read as finished --------------------------


def test_the_laptop_refuses_another_commit_before_the_review_and_the_prompt(server):
    """#1464's review, C4: the laptop reads the server's marker for V, as it reads `current`,
    and refuses V at another commit before anything waits on it, naming the server's commit and
    the clone to deploy from. Nothing on the server changes."""
    server.release("v0.3.1")
    marker = mark(server, "v0.3.1", f"{OTHER_COMMIT} {OTHER_TREE}\n")
    result = server.deploy("v0.3.1")
    refused(result, re.escape(
        f"v0.3.1 is built on admin.test from {OTHER_COMMIT}, not {tagged(server, 'v0.3.1')}: a "
        "release once built is never built again"
    ))  # fmt: skip
    assert f"Deploy v0.3.1 from a clone whose tag v0.3.1 names {OTHER_COMMIT}" in result.stderr
    assert "Type v0.3.1" not in result.stderr and "The reviewed diff" not in result.stderr
    assert marker.read_text() == f"{OTHER_COMMIT} {OTHER_TREE}\n"
    assert server.current().endswith("v0.3.0")


@pytest.mark.parametrize("text", ["finished\n", None])
def test_any_other_tree_is_the_server_halfs_to_refuse_after_the_prompt(server, text):
    """The decision on round 3's design question (7607138771): the laptop refuses early one case
    alone, a finished marker naming another commit. A marker that doesn't read as one, or none
    beside a tree, is the server half's to refuse, as it reaches its build: after the review
    and the prompt. Nothing is removed."""
    server.release("v0.3.1")
    marker = mark(server, "v0.3.1", text)
    result = server.deploy("v0.3.1")
    why = "does not read as a commit and a manifest" if text else "has no marker: a build cut"
    refused(result, rf"{why}.*: nothing was deployed\. Stop there, and change nothing")
    assert result.stderr.index("Type v0.3.1 to deploy it") < result.stderr.index(why)
    assert (server.opt / "releases" / "v0.3.1" / "src").is_dir()
    assert (marker.read_text() if text else None) == text


def test_a_marker_without_its_tree_is_refused_and_kept(server):
    """#1464's review, N5: the run's own clean-up never leaves a marker without its tree (the
    marker is renamed in only after BUILDING is cleared), so its tree went by hand, while
    something may still import from that path. A build there would put the build user's files
    under it: refused, after the prompt (neither early reader refuses it), nothing removed."""
    server.release("v0.3.1")
    marker = mark(server, "v0.3.1", f"{OTHER_COMMIT} {OTHER_TREE}\n", tree=False)
    result = server.deploy("v0.3.1")
    refused(result, r"built/v0\.3\.1 names a release that isn't here: removed by hand, while "
                    r"something may still import from that path: nothing was deployed\. Stop "
                    r"there, and change nothing")  # fmt: skip
    assert result.stderr.index("Type v0.3.1 to deploy it") < result.stderr.index("isn't here")
    assert marker.read_text() == f"{OTHER_COMMIT} {OTHER_TREE}\n"
    assert not (server.opt / "releases" / "v0.3.1").exists()


def tree_link(rig, version: str) -> None:
    (rig.opt / "releases").mkdir(exist_ok=True)
    (rig.opt / "releases" / version).symlink_to(rig.opt / "releases" / "v0.3.0")


def tree_file(rig, version: str) -> None:
    (rig.opt / "releases" / version).write_text("")


@pytest.mark.parametrize(
    ("text", "make", "why"),
    [
        (f"{OTHER_COMMIT} {OTHER_TREE}\n", None, "is built here from a{40}, not [0-9a-f]{40}: "
                                                 "a release once built is never built again"),
        ("{commit} " + OTHER_TREE + "\n", None, "names [0-9a-f]{40} with another manifest than"),
        ("garbage\n", None, "does not read as a commit and a manifest"),
        ("{commit} {tree}\n\n", None, "does not read as a marker"),  # a line more
        ("{commit} {tree}\x00\n", None, "does not read as a marker"),
        ("{commit} {tree}", None, "does not read as a marker"),  # cut short
        ("building\n", None, "does not read as a commit and a manifest"),  # no such state now
        ("building\n\n", None, "does not read as a marker"),
        ("building\x00", None, "does not read as a marker"),  # a NUL for its newline (Codex, r2)
        ("{commit} {tree}\x00", None, "does not read as a marker"),
        (None, None, r"releases/v0\.3\.1 has no marker: a build cut before its end, or a tree"),
        ("{commit} {tree}\n", tree_link, r"releases/v0\.3\.1 is not a directory"),
        ("{commit} {tree}\n", tree_file, r"releases/v0\.3\.1 is not a directory"),
    ],
)  # fmt: skip
def test_the_server_half_refuses_what_is_not_this_finished_release(server, text, make, why):
    """#1464's review, C1: the server half, the guard (here run without the laptop's check),
    takes a marker at its word only for the same commit and manifest and a real directory, and
    refuses any other: another commit or tree, or a marker that doesn't read as one, or a tree
    that is a link or no directory. Nothing is removed in any case."""
    server.release("v0.3.1")
    commit = tagged(server, "v0.3.1")
    listed = server.git("show", f"{commit}:workshop/adminserver/release-paths").splitlines()
    paths = [line for line in listed if line and not line.startswith("#")]
    tree = server.run("git", "-C", server.repo, "ls-tree", "-r", "--full-tree", commit, "--",
                      *paths, check=True).stdout  # fmt: skip
    manifest = hashlib.sha256(tree.encode()).hexdigest()
    text = None if text is None else text.format(commit=commit, tree=manifest)
    marker = mark(server, "v0.3.1", text, tree=make is None)
    if make:
        make(server, "v0.3.1")
    before = marker.read_bytes() if text is not None else None
    result = server_half(server, "v0.3.1")
    refused(result, why)
    assert "othing was deployed" in result.stderr
    assert (marker.read_bytes() if text is not None else None) == before
    assert text is not None or not marker.exists()
    assert os.path.lexists(server.opt / "releases" / "v0.3.1")
    assert server.current().endswith("v0.3.0")


# --- deploy.sh's own functions, in bash -------------------------------------------------------


def function(name: str) -> str:
    (body,) = re.findall(rf"^{name}\(\) \{{\n.*?^\}}\n", TEXT, re.S | re.M)
    return body


STUBS = """set -euo pipefail
die() { printf 'deploy.sh: %s\\n' "$*" >&2; exit 1; }
note() { printf '%s\\n' "$*"; }
own() { :; }
end_build_processes() { echo "builds ended"; }
"""


def bash(tmp_path, setup: str, names, call: str):
    script = STUBS + setup + "".join(function(n) for n in names) + call
    return subprocess.run(  # noqa: S603 - a fixed script, its values from this test
        ["/bin/bash", "-c", script], env={"PATH": "/usr/bin:/bin"}, cwd=tmp_path,
        capture_output=True, text=True, check=False, timeout=30,
    )  # fmt: skip


def finished_tree(tmp_path) -> tuple[pathlib.Path, str]:
    """A finished v0.3.1 under OPT: its tree, no file writable by group or others, and its
    marker; the variables `build` reads."""
    opt = tmp_path / "opt"
    rel = opt / "releases" / "v0.3.1"
    (rel / ".venv" / "lib").mkdir(parents=True)
    (rel / ".venv" / "lib" / "site.py").write_text("")
    (opt / "built").mkdir()
    (opt / "built" / "v0.3.1").write_text(f"{OTHER_COMMIT} {OTHER_TREE}\n")
    for path in [rel, *rel.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)
    setup = (f"OPT={opt} BUILT={opt}/built V=v0.3.1 COMMIT={OTHER_COMMIT} "
             f"MANIFEST={OTHER_TREE} PREFIX={tmp_path} UV=uv PYTHON=python3 ETC=/nonexistent "
             "BUILDING='' WHEEL_BUILD='' WORK='' HELD='' KEPT='' REL='' PHASE='' "
             "LEFT=()\n")  # fmt: skip
    return rel, setup


def test_a_cut_while_a_finished_release_is_checked_keeps_it(tmp_path):
    """#1464's review, R5 and C2, C3: the reuse never sets BUILDING, so a cut in its checks
    (as zab-build) leaves the release in place, which units may run from, and the clean-up ends
    zab-build's processes all the same. Here a TERM lands in the checks, under deploy.sh's own
    trap and clean-up."""
    rel, setup = finished_tree(tmp_path)
    checks = 'release_checks() { echo "checks of $1"; kill -TERM $$; sleep 1 >/dev/null 2>&1; }\n'
    done = bash(tmp_path, setup + checks,
                ["release_state", "tree_is_roots", "build", "server_cleanup"],
                f"trap server_cleanup EXIT\nbuild {rel}\necho went on\n")  # fmt: skip
    assert done.returncode in (143, -15), (done.returncode, done.stderr)
    assert done.stdout == (  # `build`'s own first, then the clean-up's
        f"builds ended\nUsing the finished install of v0.3.1, {OTHER_COMMIT}, as it is: a release "
        f"once built is never built again (#1464).\nchecks of {rel}\nbuilds ended\n"
    ), done.stdout
    assert (rel / ".venv" / "lib" / "site.py").exists()
    assert (tmp_path / "opt" / "built" / "v0.3.1").exists()


@pytest.mark.parametrize("loose", [".venv/lib/site.py", ".venv/lib", ""])
def test_a_finished_release_a_group_or_others_can_write_is_refused(tmp_path, loose):
    """#1464's review, C2: before its checks, nothing under the tree, the venv included
    (which check_tree skips), is writable by group or others (or another user's, on a server)."""
    rel, setup = finished_tree(tmp_path)
    (rel / loose).chmod(0o775 if (rel / loose).is_dir() else 0o664)
    done = bash(tmp_path, setup + 'release_checks() { echo "checks"; }\n',
                ["release_state", "tree_is_roots", "build"], f"build {rel}\n")  # fmt: skip
    assert done.returncode == 1, done.stdout
    assert f"{rel / loose if loose else rel} is not root's alone" in done.stderr, done.stderr
    assert "checks" not in done.stdout


def test_the_marker_is_written_once_after_the_checks_and_nothing_rebuilds_over_a_tree():
    """#1464's review, C1, Codex's round 1 and the decision on round 3's design question
    (7607138771): `build` writes one marker, finished, after `release_checks` (whose first step
    is `check_tree built`) and after clearing BUILDING, whole (`.new`, then a rename). It never
    removes an existing tree or marker (#1464's review, N5): its only `rm` is its own cache's,
    and the clean-up removes only the tree the run was building (BUILDING). The reuse sets
    neither BUILDING nor a marker."""
    body = function("build")
    reuse = body[body.index("    finished)") : body.index("      return ;;")]
    assert "BUILDING" not in reuse and "rm " not in reuse and "set_mark" not in reuse
    removals = re.findall(r"\brm -\w+ -- [^\n]*", body)  # the build's own cache alone
    assert removals == ['rm -rf -- "$rel/.uv-cache"']
    after = body[body.index("  esac\n") :]
    assert after.index('mkdir -m 0755 "$rel"') < after.index("BUILDING=$rel")
    tail = after[after.index('  own root:root "$rel"') :]
    assert tail.index('release_checks "$rel"') < tail.index("  BUILDING=\n")
    assert tail.rstrip().endswith('  BUILDING=\n  set_mark "$COMMIT $MANIFEST"\n}')
    assert function("set_mark").split("\n")[1:4] == [
        '  printf \'%s\\n\' "$1" >"$BUILT/$V.new"',
        '  chmod 0644 "$BUILT/$V.new"',
        '  mv -f -T -- "$BUILT/$V.new" "$BUILT/$V"',
    ]
    calls = re.findall(r"^ +set_mark (.*)$", TEXT, re.M)  # finished, once: no other state
    assert calls == ['"$COMMIT $MANIFEST"']
    assert "$mark" not in body and 'rm -f -- "$BUILT' not in TEXT  # no marker is removed
    assert function("release_checks").split("\n")[2].strip() == (
        'check_tree built "$rel" "${PATHS[@]}"'
    )


#: uv for the next test: a `pip install` (deploy.sh's `build`, before its marker) sends KILL to
#: the server half, found among its ancestors, while `CUT` exists; any other runs the real one
UV_CUT = """#!/bin/bash
if [ "$1 $2" = "pip install" ] && [ -e {cut} ]; then
  p=$PPID
  for _ in 1 2 3 4 5; do
    if tr '\\0' ' ' </proc/$p/cmdline | grep -q -- ' --server '; then kill -KILL "$p"; exit 1; fi
    p=$(awk '{{print $4}}' /proc/$p/stat)
  done
fi
exec {real} "$@"
"""


def test_a_build_killed_before_its_marker_is_refused_and_nothing_removed(rig):
    """The decision on round 3's design question: a deploy killed (SIGKILL, no clean-up) inside its
    build leaves a tree with no marker, from which only the build ran; the run again ends the
    build's processes, refuses it, and removes nothing, as it refuses any tree with no marker
    (one an older deploy.sh built, which units may run from, included). The deployer stops
    there and changes nothing (BOOTSTRAP §13.4); that version waits for #1483."""
    cut = rig.tmp / "cut"
    real = shutil.which("uv")
    wrapper = rig.tmp / "bin" / "uv"
    wrapper.write_text(UV_CUT.format(cut=cut, real=real))
    wrapper.chmod(0o755)
    rig.release("v0.3.0")
    cut.touch()
    first = rig.deploy("v0.3.0", "--bootstrap")
    assert first.returncode != 0 and "current is v0.3.0" not in first.stderr, first.stderr
    tree = rig.opt / "releases" / "v0.3.0"
    assert tree.is_dir() and not (rig.opt / "built" / "v0.3.0").exists()
    cut.unlink()
    again = rig.deploy("v0.3.0", "--bootstrap")
    refused(again, r"releases/v0\.3\.0 has no marker: a build cut before its end, or a tree an "
                   r"older deploy\.sh built, which a unit may run from: nothing was deployed\. "
                   r"Stop there, and change nothing")  # fmt: skip
    assert "Removing" not in again.stderr and tree.is_dir() and rig.current() is None


def test_bootstrap_quotes_the_line_of_a_finished_release():
    """BOOTSTRAP §11 gives the line a finished release's deploy prints, as deploy.sh prints it."""
    (note,) = re.findall(r'note "(Using the finished install of [^"]*)"', TEXT)
    quoted = note.replace("$V", "vX.Y.Z").replace("$COMMIT", "<commit>")
    assert f"`{quoted}`" in (ROOT / "docs" / "BOOTSTRAP.md").read_text()


def test_the_rollbacks_read_takes_the_last_whole_record(server):
    """BOOTSTRAP §13.4, *After an applied upgrade*'s rollback (#1482's review): its read, run as
    pasted (`ssh` joining its arguments for the remote shell, as ssh does), takes the commit of
    the last whole record `record_line` wrote for V, skips one an append cut before its commit,
    and says which clone names it."""
    text = (ROOT / "docs" / "BOOTSTRAP.md").read_text()
    text = text[text.index("First read the commit the server built it from") :]
    block = textwrap.dedent(re.search(r"```sh\n(.*?)```", text, re.S).group(1))
    block = block.replace("V=<the earlier release>", "V=v0.3.0")
    (pathlib.Path(server.env["HOME"]) / "zab").symlink_to(server.repo)
    ssh = (
        f"PFX={server.prefix} HOST=admin.test\n"
        'ssh() { shift; local c="$*"; sh -c "${c//\\/opt\\/zab-admin/$PFX/opt/zab-admin}"; }\n'
    )
    records = server.opt / "deploys.jsonl"
    cut = '{"ts":"2026-12-11T00:00:00Z","event":"upgrade","version":"v0.3.0"\n'
    records.write_text(records.read_text() + cut)
    read = server.run("bash", "-c", ssh + block)
    assert read.stdout == f"~/zab's v0.3.0: {tagged(server, 'v0.3.0')}\n", read.stderr
    records.write_text(cut)
    assert server.run("bash", "-c", ssh + block).stdout == "no record of v0.3.0\n"
