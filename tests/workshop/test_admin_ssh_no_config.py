"""No ssh config file reaches the admin scripts' sessions (#1445): `admin_common.ssh_options`
starts with `-F /dev/null`, and every ssh or scp to a VM takes its options there, those that keep
a silent session open among them (`KEEP_ALIVE`)."""

from __future__ import annotations

import ast
import os
import pathlib
import shutil
import subprocess
from collections import Counter

import admin_common as ac
import join_server
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
IP = "192.0.2.1"  # TEST-NET-1: nothing answers there, and nothing here connects
KH = "/p/known_hosts"
NO_CONFIG = ["-F", "/dev/null"]
VM = ac.Host(IP, alias="i-0123456789abcdef0")

#: Every function that builds an ssh or scp command line, with one it builds.
BUILDERS = {
    ("workshop/admin/admin_common.py", "ssh_argv"): lambda: ac.ssh_argv(VM, "true", known_hosts=KH),
    ("workshop/admin/admin_common.py", "scp_argv"): lambda: ac.scp_argv(
        "/dev/null", VM, "/x", known_hosts=KH
    ),
    ("workshop/admin/join_server.py", "join_argv"): lambda: join_server.join_argv(
        VM, os.environ["ZAB_SSH_IDENTITY"], KH, dry_run=True
    ),
}
#: git's ssh to GitHub, not a session to a VM: it has `-F /dev/null` of its own.
GIT_SSH = {("src/zab/admin/upgradehelper.py", "ssh_command")}
#: Where a program's name is a word, not the start of a command line, and how often: a URL's
#: protocol, and a dry run's names for its steps.
WORDS = {
    ("src/zab/admin/upgradehelper.py", "fetch"): 1,
    ("workshop/admin/push_config.py", "_record"): 2,
}
PROGRAMS = ("ssh", "scp", "sftp", "rsync")


def named(source: str) -> list[tuple[str, str]]:
    """Each string of `source` that is one of PROGRAMS or a path to one, wherever it stands: the
    function it is in (`""`: none), and the list, call or statement that holds it.

    Left out, since they start nothing: what an argv is compared with (`argv[0] == "ssh"`,
    `argv[:1] == ["ssh"]`), and the name of a step that failed, the scripts' `why("ssh", …)` and
    `_fail(result, "ssh", …)`.

    Unseen, since it reads the source alone: a command line in one string, a name put together
    from parts or read from outside, a command in a shell script or one a VM runs, and options
    taken away from an argv after its builder made it."""
    found: list[tuple[str, str]] = []

    def plain(node: ast.AST) -> bool:
        parts = node.elts if isinstance(node, ast.List | ast.Tuple) else [node]
        return all(isinstance(part, ast.Constant) for part in parts)

    def walk(node: ast.AST, name: str) -> None:
        step = isinstance(node, ast.Call) and ast.unparse(node.func) in ("why", "_fail")
        for child in ast.iter_child_nodes(node):
            if (step or isinstance(node, ast.Compare)) and plain(child):
                continue
            if isinstance(child, ast.Constant) and isinstance(child.value, str):
                if child.value.rsplit("/", 1)[-1] in PROGRAMS:
                    found.append((name, ast.unparse(node)))
            inner = isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
            walk(child, child.name if inner else name)

    walk(ast.parse(source), "")
    return found


@pytest.mark.parametrize(
    "line",
    [
        'run(["ssh", host])',
        'run(["/usr/bin/scp", a, b])',
        'run(("ssh", host))',
        'argv = ["ssh"]; argv += [host]',  # a list extended later
        'argv = []; argv.append("ssh")',
        'program = "sftp"; run([program, host])',  # a name in a variable
        'run(["timeout", "60", "ssh", host])',  # run by another program
        'run([*sudo, "rsync", a, b])',
        'run([shutil.which("ssh"), host])',
        'if argv[0] == "ssh": run(["ssh", host])',
        'ok = run(["ssh", host]).exit_code == 0',
        '_fail(result, "check", run(["ssh", host]))',
        'def go(program="ssh"): run([program, host])',
    ],
)
def test_the_scan_sees_a_session_however_its_argv_is_built(line):
    assert named(line), line


def test_the_scan_leaves_out_what_starts_nothing():
    for line in (
        *('argv[:1] == ["ssh"]', 'argv[0] in ("ssh", "scp")', 'run(["ssh-keyscan", host])'),
        *('why("ssh", res)', '_fail(result, "scp", res)', 'f"ssh exit {code}"'),
    ):
        assert not named(line), line


def test_every_ssh_command_line_is_built_in_one_of_the_builders():
    """A script that made its own ssh command line, without `-F /dev/null`, would be found here: a
    session to a VM goes through `ssh_argv` or `scp_argv`. Each builder has one."""
    paths = [p for d in ("workshop/admin", "workshop/aws", "src/zab/admin")
             for p in sorted((ROOT / d).glob("*.py"))]  # fmt: skip
    found = [
        ((str(path.relative_to(ROOT)), name), text)
        for path in paths
        for name, text in named(path.read_text(encoding="utf-8"))
    ]
    once = dict.fromkeys([*BUILDERS, *GIT_SSH], 1)
    assert Counter(site for site, _ in found) == once | WORDS
    for site, text in found:
        if site in once:  # a list that starts with the program
            start = "['/usr/bin/ssh', '-F', '/dev/null', " if site in GIT_SSH else "['s"
            assert text.startswith(start), (site, text)


@pytest.mark.parametrize("site", BUILDERS, ids=lambda site: site[1])
@pytest.mark.parametrize("identity", ["", "/k/zab-deployer"])
def test_every_builder_reads_no_config_file(site, identity, monkeypatch):
    monkeypatch.setenv("ZAB_SSH_IDENTITY", identity)
    argv = BUILDERS[site]()
    assert argv[1:3] == NO_CONFIG and argv.count("-F") == 1
    # the options are ssh_options', whole and in order
    options = ac.ssh_options(KH, alias=VM.alias)
    assert argv[1 : 1 + len(options)] == options


@pytest.fixture
def hostile(tmp_path) -> pathlib.Path:
    """A config file that redirects every session, and touches `ran` when ssh reads it."""
    config = tmp_path / "config"
    config.write_text(
        f'Match exec "touch {tmp_path}/ran"\n  User mallory\n'
        "Host *\n  HostName hostile.invalid\n  Port 2222\n  ProxyJump jump.invalid\n"
        f"  IdentityFile {tmp_path}/hostile_id\n  IdentityAgent {tmp_path}/hostile_agent\n"
        "  KnownHostsCommand /bin/echo %H\n  VerifyHostKeyDNS yes\n  ForwardAgent yes\n"
        f"  ControlMaster auto\n  ControlPath {tmp_path}/mux\n  SendEnv SECRET\n"
        "  ServerAliveInterval 0\n"
    )
    return config


def resolved(tmp_path: pathlib.Path, config: pathlib.Path, argv: list[str]) -> list[str]:
    """What `ssh -G` prints for the ssh that `argv` runs, `config` read as `~/.ssh/config` is:
    given as an earlier `-F`, which a later one replaces. ssh takes `~/.ssh/config` from the
    passwd entry's home, not `$HOME`, so a temporary `HOME` can't hold it. For scp, the ssh is
    the command line scp itself makes: `-S` names a script in ssh's place. Nothing connects."""
    if argv[0] == "ssh":
        probe = ["ssh", "-G", "-F", str(config), *argv[1:]]
        done = subprocess.run(probe, capture_output=True, text=True, timeout=60)  # noqa: S603
        assert done.returncode == 0, done.stderr
        return done.stdout.splitlines()
    out, probe = tmp_path / "scp-ssh", tmp_path / "probe.sh"
    probe.write_text(f"#!/bin/sh\nexec ssh -G -F '{config}' \"$@\" >'{out}'\n")
    probe.chmod(0o755)
    subprocess.run(["scp", "-S", str(probe), *argv[1:]], capture_output=True, timeout=60)  # noqa: S603, S607
    return out.read_text().splitlines()


@pytest.mark.skipif(not (shutil.which("ssh") and shutil.which("scp")), reason="needs OpenSSH")
@pytest.mark.parametrize("site", BUILDERS, ids=lambda site: site[1])
def test_a_hostile_config_file_changes_nothing(site, hostile, tmp_path, monkeypatch):
    """The real ssh, asked what it would do (`ssh -G`). First without `-F /dev/null`, to show
    that the file is read and redirects the session, whatever the other options."""
    key = tmp_path / "deployer"
    key.write_text("ssh -G only names it\n")  # there, since ssh ignores an `-i` that isn't
    monkeypatch.setenv("ZAB_SSH_IDENTITY", str(key))
    argv = BUILDERS[site]()
    without = resolved(tmp_path, hostile, [argv[0], *argv[3:]])
    assert "hostname hostile.invalid" in without and "proxyjump jump.invalid" in without
    assert f"identityfile {tmp_path}/hostile_id" in without  # `IdentitiesOnly` doesn't stop it
    assert (tmp_path / "ran").exists()
    (tmp_path / "ran").unlink()

    lines = resolved(tmp_path, hostile, argv)
    assert not (tmp_path / "ran").exists()
    for line in (f"hostname {IP}", "user ubuntu", "port 22", "forwardagent no",
                 "serveraliveinterval 30", "serveralivecountmax 10",
                 "controlmaster false", "verifyhostkeydns false", "stricthostkeychecking true",
                 f"userknownhostsfile {KH}", "globalknownhostsfile /dev/null",
                 f"hostkeyalias {VM.alias}"):  # fmt: skip
        assert line in lines, line
    assert [line for line in lines if line.startswith("identityfile ")] == [f"identityfile {key}"]
    # the agent stays SSH_AUTH_SOCK's (no `identityagent` line), and the system's file is not
    # read either (Ubuntu's has a `SendEnv`)
    names = {line.split(" ", 1)[0] for line in lines}
    assert not names & {"proxyjump", "proxycommand", "knownhostscommand", "controlpath",
                        "identityagent", "sendenv"}  # fmt: skip


def test_a_session_ended_for_want_of_an_answer_is_never_tried_again():
    """What ssh prints then, with exit 255 (OpenSSH 9.6, seen with sshd's processes stopped): the
    command may have run, so it is no failed connect, though the VM answered before."""
    ended = ac.RunResult(255, "", f"Timeout, server {IP} not responding.\r\n")
    left = [ac.RunResult(0, "", ""), ended]
    retry = ac.ConnectRetry(lambda argv, **kw: left.pop(0), waits=(0.0,), sleep=lambda s: None)
    argv = ac.ssh_argv(VM, "true", known_hosts=KH)
    assert retry(argv).ok
    assert retry(argv) == ended and not left  # a further try would find `left` empty
