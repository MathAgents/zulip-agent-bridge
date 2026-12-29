"""`push_config.py`'s install of a release (#1934): the old one set aside around `uv tool install
--force` (`INSTALL_SH`) and put back when it fails, the second try, and uv's error in the row."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import zipfile

import admin_common as ac
import push_config as pc
import pytest
import trust_fix
import trust_fix_remote

from .test_admin_push import ALICE, ALICE_ROW, KH, FakeRunner, _release_is_this_checkout, out_dir

__all__ = ["_release_is_this_checkout", "out_dir"]  # the fixtures, used by name

LIB = "/home/agent/.local/share/uv/tools/zulip-agent-bridge/lib"
#: What uv 0.13.6 printed when a `zab` started during the install, and on a full disk (#1934)
MET = (
    "Resolved 9 packages in 111ms\n"
    f"error: failed to remove directory `{LIB}`: Directory not empty (os error 39)\n"
)
WHEEL = "/tmp/zab-push.AbC123/zulip_agent_bridge-0.2.28-py3-none-any.whl"  # noqa: S108
FULL = (
    "Resolved 9 packages in 1ms\n"
    f"error: Failed to read `zulip-agent-bridge @ file://{WHEEL}`\n"
    f"  cause: Failed to extract archive: {WHEEL}\n"
    "  cause: I/O operation failed during extraction\n"
    "  cause: failed to write to file `/home/agent/.cache/uv/.tmpAxs8VZ/zab/tools/share.py`: "
    "No space left on device (os error 28)\n"
)

# --------------------------------------------------------------------------- uv's error (1)


def test_a_row_quotes_uvs_error_and_its_causes():
    """Not uv's progress, its first line; and in one line that keeps the last cause, bounded so
    that `--auto-result`'s reason isn't cut either. A tool's error in trust_fix.py likewise."""
    met = f"error: failed to remove directory `{LIB}`: Directory not empty (os error 39)"
    assert pc.uv_error(ac.RunResult(2, "", MET)) == met
    full = pc.uv_error(ac.RunResult(1, "", FULL))
    assert full.startswith("error: Failed to read `zulip-agent-bridge @ file:///tmp/zab-push.")
    assert full.endswith("zab/tools/share.py`: No space left on device (os error 28)")
    assert "…" in full and len(full) == 280
    row = pc.VmResult("alice", ALICE, failures=[f"uv tool install: {full}"])
    assert "(os error 28)" in pc.auto_line(row)
    for err, said in ((MET, met), (FULL, full)):
        res = subprocess.CompletedProcess([], 2, "", err)
        cell = f"ruff no certifi; zulip-agent-bridge FAILED: {trust_fix_remote.tail(res)}"
        assert trust_fix.scrub(cell) == f"ruff no certifi; zulip-agent-bridge FAILED: {said}"
    # what the VM prints is redacted and stripped of control characters, before any cut
    token = "ghp_" + "a1B2" * 9
    err = f"error: Git operation failed\x1b[0m\n  cause: \u202ehttps://x:{token}@github.com/\n"
    said = pc.uv_error(ac.RunResult(2, "", err))
    assert said.startswith("error: Git operation failed[0m; cause: https://")
    assert token not in said and "[redacted]" in said
    key = "-----BEGIN PRIVATE KEY-----\n" + "b3Blbn\n" * 60 + "-----END PRIVATE KEY-----"
    assert pc.uv_error(ac.RunResult(2, "", f"error: x\n{key}\n")) == "error: x; [redacted]"
    # no such line: as any other step's
    assert pc.uv_error(ac.RunResult(255, "", "ssh: lost\nmore")) == "ssh: lost"
    assert pc.uv_error(ac.RunResult(3, "", "")) == "exit 3"


STEP = trust_fix.STEPS.index("venv")


def shown(err: str) -> tuple[str, str]:
    """uv's error as a rollout's row and a trust fix's cell show it."""
    said = trust_fix_remote.tail(subprocess.CompletedProcess([], 2, "", err))
    report = trust_fix.parse_report(json.dumps({"steps": {"venv": said}}))
    cell = trust_fix.FixResult("alice", "-", report=report).row()[2 + STEP]
    return pc.uv_error(ac.RunResult(2, "", err)), cell


def test_a_hint_after_uvs_causes_is_left_out():
    """uv 0.13.7 may end with one: it took the place of the last cause, which names the reason."""
    hinted = shown(f"{FULL}\nhint: Free some space, or set `UV_CACHE_DIR` to another disk\n")
    assert hinted == shown(FULL) and hinted[0].endswith("No space left on device (os error 28)")


def test_a_label_and_its_value_on_two_lines_are_redacted_before_the_lines_are_joined():
    """Codex on #1935: `redact` masks them in the text as uv wrote it, not across a `; `."""
    said = "error: x; cause: key=; [redacted]; cause: y"
    assert shown(f"error: x\n  cause: key=\n    {'a1B2' * 8}\n  cause: y\n") == (said, said)


@pytest.mark.parametrize("label", ["token=", "Bearer ", "Authorization: Basic "])
def test_a_token_beside_the_cut_is_redacted_before_it(label):
    for pad in range(120, 200):  # the end that is kept begins before, in and after the token
        err = f"error: x\n  cause: {'x' * 200}\n  cause: {label}{'A1b2C3d4' * 5} {'y' * pad}\n"
        assert not [text for text in shown(err) if "C3d4" in text or "yyy" not in text]


@pytest.mark.parametrize("c", "\r\v\f\x1c\x1d\x1e\x85\u2028\u2029", ids=ascii)
def test_no_character_but_a_newline_parts_a_token_or_its_label(c):
    """`str.splitlines` ends a line at each of these: the token then met neither its label nor
    its other half (Codex on #1935). `redact` strips them, so that the text shown is one line."""
    token = "ghp_" + "a1B2" * 9
    for text, want in ((f"token={c}{token[4:]}", "token="), (token[:30] + c + token[30:], "")):
        said = f"error: x; cause: {want}[redacted] y"
        assert shown(f"error: x\n  cause: {text} y\n") == (said, said)
        assert ac.first_line(f"\n{text} y\nmore") == f"{want}[redacted] y"  # any other step's


# ------------------------------------------------- the old release set aside, on a VM (2, 3)


@pytest.fixture
def vm(tmp_path):
    """Agent's home, and `install(uv…)`: `INSTALL_SH` run there with that command."""
    home = tmp_path / "home"
    (home / ".local/bin").mkdir(parents=True)
    env = {"HOME": str(home), "PATH": f"{home}/.local/bin:/usr/bin:/bin"}
    env |= {"UV_OFFLINE": "1", "UV_PYTHON_DOWNLOADS": "never", "UV_NO_CONFIG": "1"}
    env["UV_PYTHON"] = sys.executable

    def install(*uv: str | os.PathLike[str]) -> ac.RunResult:
        argv = ["bash", "-c", pc.INSTALL_SH, "zab-install", *map(str, uv)]
        done = subprocess.run(  # noqa: S603
            argv, env=env, cwd="/", capture_output=True, text=True, timeout=60, check=False
        )
        return ac.RunResult(done.returncode, done.stdout, done.stderr)

    install.home, install.env = home, env
    install.tool = home / ".local/share/uv/tools/zulip-agent-bridge"
    install.aside = home / ".local/share/uv/zab-before"
    return install


def zab(vm) -> str | None:
    """What the VM's `zab` answers; None when none runs."""
    try:
        argv = [vm.home / ".local/bin/zab", "--version"]
        done = subprocess.run(argv, capture_output=True, text=True, check=False)  # noqa: S603
    except OSError:
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def wheel(tmp_path: pathlib.Path, version: str, *, broken: bool = False) -> pathlib.Path:
    """A zulip-agent-bridge with no dependency, whose `zab` prints its version; `broken`, with
    a member uv can't unpack, which it finds once it has removed the old environment."""
    path = tmp_path / f"zulip_agent_bridge-{version}-py3-none-any.whl"
    info = f"zulip_agent_bridge-{version}.dist-info"
    files = {
        "zab.py": f"def main():\n    print({version!r})\n",
        f"{info}/METADATA": "Metadata-Version: 2.1\nName: zulip-agent-bridge\n"
        f"Version: {version}\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{info}/entry_points.txt": "[console_scripts]\nzab = zab:main\n",
    }
    files[f"{info}/RECORD"] = "".join(f"{name},,\n" for name in [*files, f"{info}/RECORD"])
    with zipfile.ZipFile(path, "w") as whl:
        for name, text in files.items():
            whl.writestr(name, text)
    if broken:
        path.write_bytes(path.read_bytes().replace(b"def main", b"DEF main", 1))  # its CRC
    return path


def test_with_a_real_uv_a_failed_install_leaves_the_old_release(vm, tmp_path):
    """uv removes the old environment, then fails on the wheel: without `INSTALL_SH` no `zab` is
    left (what a full disk and a lost network do as well). Then an install that goes in."""
    uv = (shutil.which("uv"), "tool", "install", "--force")
    assert vm(*uv, wheel(tmp_path, "1.0")).ok and zab(vm) == "1.0"
    res = vm(*uv, wheel(tmp_path, "2.0", broken=True))
    assert not res.ok and pc.uv_error(res).startswith("error: ")
    assert zab(vm) == "1.0" and res.stdout.split() == [pc.ZAB_RUNS]
    res = vm(*uv, wheel(tmp_path, "2.0"))
    assert res.ok and zab(vm) == "2.0" and pc.ZAB_RUNS not in res.stdout
    left = {p.name for p in vm.tool.parent.parent.iterdir()}
    assert left == {"tools", "zab-before.lock"}


#: uv as #1934 met it: with an environment to remove, it removes a part and stops, as a program
#: that started meanwhile wrote its byte code there; with none it installs 2.0, or with `late`
#: stops halfway on a full disk, with a status of its own
UV = f"""\
t="$HOME/.local/share/uv/tools/zulip-agent-bridge"
if [ -e "$t" ]; then rm -f "$t/uv-receipt.toml" "$t/bin/zab"; printf %s '{MET}' >&2; exit 2; fi
mkdir -p "$t/bin" "$t/lib/__pycache__"
if [ "$1" = late ]; then printf %s '{FULL}' >&2; exit 3; fi
printf '#!/bin/sh\\necho 2.0\\n' > "$t/bin/zab"; chmod +x "$t/bin/zab"
ln -sf "$t/bin/zab" "$HOME/.local/bin/zab"
touch "$t/uv-receipt.toml"
"""


def old_release(vm, at: pathlib.Path) -> None:
    (at / "bin").mkdir(parents=True)
    (at / "bin/zab").write_text("#!/bin/sh\necho 1.0\n")
    (at / "bin/zab").chmod(0o755)
    (at / "uv-receipt.toml").touch()
    if not (link := vm.home / ".local/bin/zab").is_symlink():
        link.symlink_to(vm.tool / "bin/zab")


def test_uv_finds_no_environment_that_a_starting_zab_can_write_into(vm):
    old_release(vm, vm.tool)
    assert vm("sh", "-c", UV).ok and zab(vm) == "2.0" and not vm.aside.exists()


@pytest.mark.parametrize("cut", ["no", "installing", "dropping"])
def test_an_install_that_fails_halfway_is_undone(vm, cut):
    """Also after a run that was killed: `installing`, its half made environment in place and the
    whole one aside, which is the one to put back; `dropping`, the new one whole."""
    old_release(vm, vm.aside if cut == "installing" else vm.tool)
    if cut == "installing":
        (vm.tool / "lib").mkdir(parents=True)
    if cut == "dropping":
        (vm.aside / "lib").mkdir(parents=True)
    res = vm("sh", "-c", UV, "uv", "late")
    assert res.exit_code == 3 and res.stderr == FULL and res.stdout.split() == [pc.ZAB_RUNS]
    assert zab(vm) == "1.0" and not vm.aside.exists() and not (vm.tool / "lib").exists()


def test_without_a_release_before_it_a_failed_install_leaves_none(vm):
    res = vm("sh", "-c", UV, "uv", "late")
    assert res.exit_code == 3 and res.stdout.split() == [pc.ZAB_NONE] and zab(vm) is None


def test_two_runs_never_install_at_once(vm):
    """A run whose `ssh` was cut goes on, here with the release aside: the next waits two minutes
    for it (here none), then fails, touches nothing, and says nothing of the VM's `zab`."""
    old_release(vm, vm.aside)
    lock = vm.aside.with_name("zab-before.lock")
    held = ["flock", str(lock), "bash", "-c", pc.INSTALL_SH.replace("-w 120", "-w 0"), "x", "true"]
    done = subprocess.run(  # noqa: S603
        held, env={"HOME": str(vm.home), "PATH": "/usr/bin:/bin"}, capture_output=True, text=True
    )
    assert done.stderr == "error: another install of zab is running on this VM\n"
    assert done.returncode == 1 and not done.stdout
    assert (vm.aside / "uv-receipt.toml").exists() and not vm.tool.exists()


def test_an_install_whose_script_is_terminated_goes_on_to_its_end(vm):
    """So the script's end doesn't put the old release back: uv, which SIGTERM didn't reach, still
    writes there (Codex on #1935). The next install drops the one left aside."""
    old_release(vm, vm.tool)
    argv = ["bash", "-c", pc.INSTALL_SH, "zab-install", "sh", "-c", f"echo begun; read -r go\n{UV}"]
    pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "text": True}
    with subprocess.Popen(argv, env=vm.env, **pipes) as run:  # noqa: S603
        assert run.stdout.readline() == "begun\n"
        run.terminate()
        assert run.wait(timeout=10) and zab(vm) is None and vm.aside.exists()
        run.stdin.write("\n")
    lock = vm.aside.with_name("zab-before.lock")  # held by the install until its end
    subprocess.run(["flock", lock, "true"], check=True, timeout=10)  # noqa: S603, S607
    assert zab(vm) == "2.0" and vm.aside.exists()
    assert vm("sh", "-c", UV).ok and zab(vm) == "2.0" and not vm.aside.exists()


# --------------------------------------------------------------- the second try, the row (3)


class Installs(FakeRunner):
    """Answers each install in turn from `results`."""

    def __init__(self, *results: ac.RunResult, then=lambda: None):
        super().__init__()
        self.results, self.then = list(results), then

    def __call__(self, argv, **kw):
        res = super().__call__(argv, **kw)
        if " tool install --force " in argv[-1]:
            res = self.results.pop(0)
            self.then()
        return res


OK, CUT = ac.RunResult(0, "", ""), ac.RunResult(255, "", "Connection to host closed\n")
RUNS, NONE = (ac.RunResult(2, f"{out}\n", MET) for out in (pc.ZAB_RUNS, pc.ZAB_NONE))
DENIED = ac.RunResult(1, "", "chmod: Permission denied\n")  # before the script: it says nothing
WHY = pc.uv_error(NONE)
KEPT, LEFT_NONE, UNSEEN = (
    text.format(again="`!rollout v0.2.28 alice`", slug="alice")
    for text in (pc.INSTALL_KEPT, pc.INSTALL_LEFT_NONE, pc.INSTALL_UNSEEN)
)
TWICE = f"uv tool install: tried twice; the first: {WHY}"


@pytest.mark.parametrize(
    ("results", "failure", "notes"),
    [
        ([RUNS, OK], None, [f"uv tool install: went in at the second try; the first: {WHY}"]),
        ([RUNS, RUNS], WHY, [TWICE, KEPT]),
        ([NONE, NONE], WHY, [TWICE, LEFT_NONE]),
        ([DENIED, DENIED], "chmod: Permission denied",
         ["uv tool install: tried twice; the first: chmod: Permission denied", UNSEEN]),
        # `ssh` cut off or timed out: the install may still run there, so none beside it
        ([CUT], "Connection to host closed", [UNSEEN]),
        ([ac.RunResult(-1, "", "timed out after 900 s: ssh")], "timed out after 900 s: ssh",
         [UNSEEN]),
    ],
)  # fmt: skip
def test_a_failed_install_is_tried_once_more_and_the_row_says_what_runs(
    out_dir, tmp_path, results, failure, notes
):
    release = tmp_path / "zulip_agent_bridge-0.2.28-py3-none-any.whl"
    release.touch()
    runner = Installs(*results)
    opts = pc.Options(wheel=str(release), out_dir=out_dir, known_hosts=KH)
    result = pc.rollout_vm(ALICE_ROW, opts, runner)
    assert not runner.results  # as many tries as answers
    assert result.failures == ([] if failure is None else [f"uv tool install: {failure}"])
    assert result.notes == notes and result.ok is (failure is None)


@pytest.mark.parametrize(
    ("res", "note", "idle"),
    [(RUNS, pc.INSTALL_KEPT, " if-idle"), (CUT, pc.INSTALL_UNSEEN, " if-idle"),
     (NONE, pc.INSTALL_LEFT_NONE, "")],
)  # fmt: skip
def test_under_if_idle_the_command_to_send_has_it_too(res, note, idle):
    """Else the command that a row names would cut the turns that the run went around; but with
    no `zab` that runs, `if-idle` would skip the row."""
    result = pc.VmResult("alice", ALICE)
    opts = pc.Options(tag="v0.2.28", if_idle=10)
    assert not pc.install_release(result, opts, lambda *_, **__: res, lambda cmd: [cmd], "x")
    assert result.notes[-1] == note.format(again=f"`!rollout v0.2.28 alice{idle}`", slug="alice")


def test_no_second_try_after_sigterm(out_dir):
    runner = Installs(RUNS, then=pc.TERMINATED.set)
    try:
        opts = pc.Options(tag="v0.2.28", out_dir=out_dir, known_hosts=KH)
        result = pc.rollout_vm(ALICE_ROW, opts, runner)
    finally:
        pc.TERMINATED.clear()
    assert result.failures == [f"uv tool install: {WHY}"] and result.notes == [KEPT]


def test_an_install_that_sigterm_kept_from_being_sent_says_nothing_of_the_vm(monkeypatch):
    monkeypatch.setattr(pc.TERMINATED, "is_set", lambda: True)
    sent, result = [], pc.VmResult("alice", ALICE)
    runner = pc.terminable(lambda argv, **_: sent.append(argv))
    ssh = lambda cmd: ["ssh", cmd]  # noqa: E731
    assert not pc.install_release(result, pc.Options(tag="v0.2.28"), runner, ssh, "x")
    assert not sent and not result.notes
    assert result.failures == ["uv tool install: stopped: push_config.py got SIGTERM"]
