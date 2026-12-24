"""The files host's runbook (workshop/files/README.md; issue #442) against what it runs: its shell
blocks parse, the staged unit is the shipped one with the three changes the runbook shows, the
import check passes on this tree, and the selftest takes the options the runbook gives it."""

from __future__ import annotations

import importlib.util
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
DIRECTORY = ROOT / "workshop" / "files"
#: The service's unit: under workshop/adminserver/files-host, privileged (D31; #993, design §3).
UNIT = ROOT / "workshop" / "adminserver" / "files-host" / "zab-files.service"
TEXT = (DIRECTORY / "README.md").read_text()
BLOCKS = re.findall(r"^```bash\n(.*?)^```$", TEXT, re.S | re.M)
UPDATE = TEXT[TEXT.index("## Updating a running server") :]


def block(marker: str) -> str:
    """The one block of the update runbook that contains `marker`."""
    found = [b for b in re.findall(r"^```bash\n(.*?)^```$", UPDATE, re.S | re.M) if marker in b]
    assert len(found) == 1, marker
    return found[0]


@pytest.mark.parametrize("number", range(len(BLOCKS)))
def test_every_shell_block_parses(number):
    # a placeholder left in is a syntax error by design (BOOTSTRAP's convention): one word here
    text = re.sub(r"<[^<>\n]*>", "X", BLOCKS[number])
    result = subprocess.run(
        ["/bin/bash", "-n"], input=text, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


#: A shell assignment that starts a command, `NAME=value`, its value a `<placeholder>` (quoted
#: or not, its quotes dropped) or one word; not one quoted in a message, nor a command's
#: `env NAME=value`.
ASSIGNED = re.compile(r"(?:^\s*|[;&|(]\s*)([A-Z][A-Z0-9_]*)=(?:(['\"]?)(<[^<>\n]*>)\2|([^\s;]+))")


def test_a_variable_the_deployer_sets_is_never_assigned_anything_else():
    """#768: the share probe's temporary repository took `P`, the AWS profile that the update's
    step 8 still needed in the same terminal to close port 22. A variable the deployer sets,
    `NAME=<placeholder>`, always takes the same placeholder, and no block assigns it anything
    else."""
    values: dict[str, set[str]] = {}
    for body in BLOCKS:
        for line in body.splitlines():
            if not line.lstrip().startswith("#"):  # an expected output, not a command
                for name, _, placeholder, word in ASSIGNED.findall(line.split(" #", 1)[0]):
                    values.setdefault(name, set()).add(placeholder or word)
    given = {name: found for name, found in values.items() if any(v[0] == "<" for v in found)}
    assert {"P", "FR", "FILES_HOST", "FILES_ORG", "SCRATCH", "URL"} <= set(given)
    assert {name: found for name, found in given.items() if len(found) > 1} == {}
    assert values["PD"] == {"$(mktemp"}  # the probe's repository has a name of its own


def test_the_staged_unit_is_the_shipped_one_with_three_changes(tmp_path):
    text = block("sudo tee /run/systemd/system/zab-files-staged.service")
    command = text[text.index("sed ") : text.index(" |\n")]
    # the runbook's `sed`, as written, on the shipped unit (only its path changes)
    argv = shlex.split(command.replace("\\\n", " "))
    unit = UNIT
    argv[-1] = str(unit)
    staged = tmp_path / "zab-files-staged.service"
    staged.write_bytes(subprocess.check_output(argv))  # noqa: S603
    shown = re.search(r"^diff [^\n]*\n((?:# [^\n]*\n)+)", text, re.M)
    expected = "".join(line[2:] + "\n" for line in shown.group(1).splitlines())
    diff = subprocess.run(  # noqa: S603
        ["/usr/bin/diff", str(unit), str(staged)], capture_output=True, text=True, check=False
    )
    assert diff.stdout == expected


def test_the_import_check_passes_on_this_tree(tmp_path):
    text = block("<<'CHECK'")
    script = re.search(r"<<'CHECK'\n(.*?)\nCHECK\n", text, re.S).group(1)
    script = script.replace("/opt/zab-files.new/workshop/files/", f"{DIRECTORY}/")
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith(" rendering on"), result.stdout + result.stderr


def test_selftest_runs_take_its_options():
    source = (DIRECTORY / "selftest.py").read_text()
    options = set(re.findall(r'add_argument\(\s*"(--[a-z-]+)"', source))
    runs = [line for b in BLOCKS for line in b.splitlines() if "selftest.sh" in line]
    assert len(runs) >= 4
    for line in runs:
        used = set(re.findall(r"(?<=\s)--[a-z-]+", line.split("selftest.sh", 1)[1]))
        assert used <= options, line
    assert any("--url http://127.0.0.1:8081" in line for line in runs)


def test_the_update_pushes_its_selftests_over_ssh():
    """#470: over HTTPS, the push used whatever credentials git had stored, and GitHub answered
    `Repository not found`; steps 5 and 7 push over SSH, to the one repository they name."""
    blocks = re.findall(r"^```bash\n(.*?)^```$", UPDATE, re.S | re.M)
    runs = [line for b in blocks for line in b.splitlines() if "selftest.sh" in line]
    assert len(runs) == 2
    for line in runs:
        assert line.split("selftest.sh", 1)[1].startswith(' "$SCRATCH" --org "$FILES_ORG" '), line
        assert line.endswith(' --push-url "git@github.com:$FILES_ORG/$SCRATCH.git"'), line


def server_module():
    name = "files_server_readme"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, DIRECTORY / "server.py")
        sys.modules[name] = module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # registered first: its dataclasses look it up
    return sys.modules[name]


def test_the_organization_is_where_the_unit_reads_it_and_the_runbook_writes_it():
    """#693: the unit's `EnvironmentFile` is the file the server's error names, §3 and the
    update's step 3 write the variable the server reads into it, the steps that start the
    service look for its `serving` line, and no selftest run goes without `--org`."""
    server = server_module()
    unit = UNIT.read_text()
    assert f"\nEnvironmentFile=-{server.ORG_FILE}\n" in unit
    # no organization: no restart loop, on the server's own status alone (review of #770, N4)
    assert f"\nRestartPreventExitStatus={server.EX_CONFIG}\n" in unit
    assert "MathAgents" not in unit
    writes = [b for b in BLOCKS if f"| sudo tee {server.ORG_FILE}" in b]
    assert len(writes) == 2  # §3, and the update's step 3
    for body in writes:
        # root's, 0644, before its one line: the owner and mode the update's note names
        made = f"sudo install -m 0644 -o root -g root /dev/null {server.ORG_FILE} &&"
        assert made in body
        assert f"printf '{server.ORG_ENV}=%s\\n' \"$FILES_ORG\" | sudo tee " in body
        # written only in the form the server takes (review of #770, N3)
        bash_pattern = server.ORG_NAME.pattern.replace("(?:", "(")  # POSIX ERE has no (?:
        assert f"[[ $FILES_ORG =~ ^{bash_pattern}$ ]]" in body
    assert "sudo test -f /etc/zab-files/zab-files.env ||" in writes[1]  # never overwritten
    serving = [b for b in BLOCKS if "grep -e serving -e organization" in b]
    assert len(serving) == 3  # §3, the staged server (step 5), the switch's check (step 7)
    runs = [line for b in BLOCKS for line in b.splitlines() if "selftest.sh" in line]
    assert all(" --org " in line for line in runs)
    assert "MathAgents" not in "".join(BLOCKS)  # every command takes the deployment's own


def test_the_server_logs_the_line_the_runbook_looks_for(tmp_path, monkeypatch, caplog):
    from unittest.mock import MagicMock, Mock

    server = server_module()
    monkeypatch.setattr(server, "Server", MagicMock())
    monkeypatch.setattr(server.Checker, "start", Mock())
    monkeypatch.setenv(server.ORG_ENV, "Example-Org")
    assert server.main(["--cache", str(tmp_path / "c"), "--shares", str(tmp_path / "s")]) == 0
    expected = re.search(r"# (serving the repositories of )<org>\n", TEXT).group(1)
    assert f"{expected}Example-Org" in caplog.text


#: `sudo` as a shell function on one file, `$ENVFILE`, standing in for `zab-files.env`
#: (`$ORG_FILE`): each command the runbook's blocks run on it, word for word; `stat` reads the
#: stand-in's mode, and names root, which owns no file of the test's.
ENV_STUBS = """
sudo() {
  case "$*" in
    "test -f $ORG_FILE") [ -f "$ENVFILE" ] ;;
    "install -m 0644 -o root -g root /dev/null $ORG_FILE")
      : > "$ENVFILE" && chmod 0644 "$ENVFILE" ;;
    "tee $ORG_FILE") cat > "$ENVFILE"; cat "$ENVFILE" ;;
    "stat -c %a %U:%G $ORG_FILE") echo "$(stat -c %a "$ENVFILE") root:root" ;;
    "cat $ORG_FILE") cat "$ENVFILE" ;;
    *) echo "unexpected: sudo $*"; return 9 ;;
  esac
}
"""
ORGS = ["Example-Org", "MathAgents", "a", "x" * 39, "", "-x", "x-", "a b", "a/b", "a.b", "x" * 40,
        "Org;true", "Org\nx"]  # fmt: skip


@pytest.mark.parametrize("org", ORGS)
@pytest.mark.parametrize("where", ["§3", "step 3"])
def test_the_runbook_writes_only_an_organization_the_server_takes(tmp_path, org, where):
    """Review of #770, N3: §3's line and the update's step 3 write `zab-files.env` only for a
    `FILES_ORG` that the server takes, so that a typo stops there, not at a failed start;
    step 3 says `stopped` then, and never changes a file that is there."""
    server = server_module()
    writes = [b for b in BLOCKS if f"| sudo tee {server.ORG_FILE}" in b]
    body = (
        writes[1]
        if where == "step 3"
        else next(
            line for line in writes[0].splitlines() if f"| sudo tee {server.ORG_FILE}" in line
        )
    )
    envfile = tmp_path / "zab-files.env"
    env = {
        "PATH": "/usr/bin:/bin",
        "ENVFILE": str(envfile),
        "ORG_FILE": server.ORG_FILE,
        "FILES_ORG": org,
    }
    result = subprocess.run(  # noqa: S603 — the runbook's own block, with sudo stubbed
        ["/bin/bash", "-c", ENV_STUBS + body], capture_output=True, text=True, check=False, env=env
    )
    assert "unexpected" not in result.stdout
    if server.ORG_NAME.fullmatch(org):
        assert envfile.read_text() == f"ZAB_FILES_ORG={org}\n"
        assert envfile.stat().st_mode & 0o7777 == 0o644
        assert result.stdout.endswith(f"ZAB_FILES_ORG={org}\n")
        if where == "step 3":  # its read-back, as the runbook expects it
            assert result.stdout == f"644 root:root\nZAB_FILES_ORG={org}\n"
    else:
        assert not envfile.exists()
        assert ("stopped: FILES_ORG=" in result.stdout) is (where == "step 3"), result.stdout
    if where == "step 3":
        envfile.write_text("ZAB_FILES_ORG=Kept-Org\n")
        again = subprocess.run(  # noqa: S603
            ["/bin/bash", "-c", ENV_STUBS + body], capture_output=True, text=True, env=env
        )
        assert envfile.read_text() == "ZAB_FILES_ORG=Kept-Org\n"  # never overwritten
        assert ("Kept-Org" in again.stdout) is bool(server.ORG_NAME.fullmatch(org))


#: The port 22 blocks of *SSH to the files host*, which the update repeats where it runs them
#: (#470: step 0 opens, step 8 closes), and how many copies it has of each.
SSH = TEXT[TEXT.index("## SSH to the files host") : TEXT.index("## Updating a running server")]
PORT_22 = {
    "home": (lambda b: 'HOMEIP="$(curl' in b, 1),
    "group": (lambda b: "FSG=$(aws ec2 describe-instances" in b, 1),
    "open": (lambda b: "authorize-security-group-ingress" in b, 1),
    "close": (lambda b: "revoke-security-group-ingress" in b and "authorize" not in b, 1),
    "read back": (lambda b: "describe-security-groups " in b, 2),
}


def commands(body: str) -> str:
    """A block without its comment lines, which say what it prints where it runs."""
    return "".join(line for line in body.splitlines(keepends=True) if not line.startswith("#"))


@pytest.mark.parametrize("kind", PORT_22)
def test_the_update_repeats_the_port_22_blocks_exactly(kind):
    matches, copies = PORT_22[kind]
    [original] = [b for b in re.findall(r"^```bash\n(.*?)^```$", SSH, re.S | re.M) if matches(b)]
    repeated = [b for b in re.findall(r"^```bash\n(.*?)^```$", UPDATE, re.S | re.M) if matches(b)]
    assert len(repeated) == copies
    assert all(commands(b) == commands(original) for b in repeated)


#: Every rule for port 22 alone, whatever its source (IPv4, IPv6, a group, a prefix list); never
#: a wider one, which may also carry 80 or 443 (review on #445).
RULES = "SecurityGroupRules[?!IsEgress && FromPort==`22` && ToPort==`22`].SecurityGroupRuleId"
DOCS = {
    "workshop/files/README.md": (TEXT, 4),  # Open and Close, and their copies in the update
    "docs/BOOTSTRAP.md": ((ROOT / "docs" / "BOOTSTRAP.md").read_text(), 1),
}


@pytest.mark.parametrize("doc", DOCS)
def test_port_22_is_revoked_by_rule_id_and_never_opened_to_home(doc):
    text, count = DOCS[doc]
    blocks = re.findall(r"^```(?:bash|sh)\n(.*?)^```$", text, re.S | re.M)
    revoking = [b for b in blocks if "revoke-security-group-ingress" in b]
    assert len(revoking) == count
    for body in revoking:
        assert "--cidr" not in body and "IpRanges[].CidrIp' --output text); do" not in body
        assert RULES in body and "describe-security-group-rules" in body
        assert '--security-group-rule-ids "$R" --query Return --output text' in body
        if "authorize-security-group-ingress" in body:
            # the development machine's address is the home network's: refused, and required to be
            # known
            assert '== "$HOMEIP" ]]' in body and "${HOMEIP:-} == none" in body
        result = subprocess.run(
            ["/bin/bash", "-n"], input=body, capture_output=True, text=True, check=False
        )
        assert result.returncode == 0, result.stderr


#: `aws` and `curl` as shell functions: checkip answers 192.0.2.7, the group holds two 22 rules.
STUBS = """
aws() {
  echo "aws $*" >> "$LOG"
  case "$*" in
    *describe-security-group-rules*) echo "sgr-1	sgr-2" ;;
    *describe-security-groups*) echo "sg-0abc" ;;
    *--query\\ Return*) echo True ;;
  esac
}
curl() { echo 192.0.2.7; }
FSG=sg-0abc
"""


@pytest.mark.parametrize("doc", DOCS)
@pytest.mark.parametrize(
    ("home", "opens"),
    [(None, False), ("", False), ("192.0.2.7/32", False), ("/32", False), ("none", True),
     ("198.51.100.1/32", True)],
)  # fmt: skip
def test_opening_refuses_home_and_revokes_each_rule(tmp_path, doc, home, opens):
    text, _ = DOCS[doc]
    blocks = re.findall(r"^```(?:bash|sh)\n(.*?)^```$", text, re.S | re.M)
    body = next(b for b in blocks if "authorize-security-group-ingress" in b and "HOMEIP" in b)
    log = tmp_path / "aws.log"
    log.touch()
    env = {"PATH": "/usr/bin:/bin", "LOG": str(log)} | ({} if home is None else {"HOMEIP": home})
    result = subprocess.run(  # noqa: S603 — the runbook's own block, with aws and curl stubbed
        ["/bin/bash", "-c", STUBS + body], capture_output=True, text=True, check=False, env=env
    )
    calls = log.read_text().splitlines()
    revokes = [c for c in calls if "revoke-security-group-ingress" in c]
    authorizes = [c for c in calls if "authorize-security-group-ingress" in c]
    if opens:
        assert [r.split("--security-group-rule-ids ")[1].split()[0] for r in revokes] == [
            "sgr-1",
            "sgr-2",
        ]
        assert len(authorizes) == 1 and "CidrIp=192.0.2.7/32" in authorizes[0]
    else:
        assert not revokes and not authorizes, calls
        assert "stopped" in result.stdout, result.stdout


@pytest.mark.parametrize("doc", DOCS)
@pytest.mark.parametrize("group", ["None", "", "sg-0abc\tsg-0def", "sg-0abc; true"])
def test_opening_needs_one_group_id(tmp_path, doc, group):
    """Review of #445 (#435): the open touches the group only when its lookup gave one ID
    (`sg-…`), in BOOTSTRAP §3.1's refresh as in the files host's Open. `None` is what the AWS
    CLI prints when no group matches."""
    text, _ = DOCS[doc]
    blocks = re.findall(r"^```(?:bash|sh)\n(.*?)^```$", text, re.S | re.M)
    body = next(b for b in blocks if "authorize-security-group-ingress" in b and "HOMEIP" in b)
    stubs = STUBS.replace('echo "sg-0abc"', f"echo '{group}'").replace(
        "FSG=sg-0abc", f"FSG='{group}'"
    )
    assert stubs.count(f"'{group}'") == 2  # both stand-ins replaced
    log = tmp_path / "aws.log"
    log.touch()
    env = {"PATH": "/usr/bin:/bin", "LOG": str(log), "HOMEIP": "198.51.100.1/32"}
    result = subprocess.run(  # noqa: S603 — the runbook's own block, with aws and curl stubbed
        ["/bin/bash", "-c", stubs + body], capture_output=True, text=True, check=False, env=env
    )
    calls = log.read_text().splitlines()
    assert not [c for c in calls if "-security-group-rules" in c or "-ingress" in c], calls
    assert "stopped: group" in result.stdout, result.stdout


# --- the bootstrap's own procedure, from two fresh terminals (#1139) ---------------------------

BOOT = TEXT[TEXT.index("## The in-band update's bootstrap (once)") :]
BOOT_BLOCKS = re.findall(r"^```bash\n(.*?)^```$", BOOT, re.S | re.M)
#: What a block may use without setting it: the login's own, the offline test's seam, bash's
#: own `BASH_REMATCH`, and two that are no variables of the shell's: awk's `$NF`, dpkg-query's
#: `${db:Status-Status}`.
SESSION = {"HOME", "USER", "SSH_CONNECTION", "ZAB_BOOTSTRAP_ROOT", "BASH_REMATCH", "NF", "db"}


def test_every_variable_a_block_of_the_bootstraps_uses_is_set_in_that_block():
    """#1145: the bootstrap starts from two fresh terminals, A on the host and B on the laptop,
    with no terminal of an update by hand before it to hold `FILES_HOST`. So each of its blocks
    sets what it uses. Only the port's closing reads what another section's blocks set (`P`,
    `FR`, `FSG`), and it is that section's own block."""
    assert len(BOOT_BLOCKS) >= 4
    for body in BOOT_BLOCKS:
        code = "\n".join(line.split(" #", 1)[0] for line in body.splitlines()
                         if not line.lstrip().startswith("#"))  # fmt: skip
        used = set(re.findall(r"\$\{?#?([A-Za-z_][A-Za-z0-9_]*)", code))
        given = set(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)=", code))
        given |= set(re.findall(r"\b(?:for|local) ([A-Za-z_][A-Za-z0-9_]*)", code))
        for names in re.findall(r"\bread -r ([A-Za-z_ ]+)", code):
            given |= set(names.split())
        assert used - given - SESSION == set(), (sorted(used - given - SESSION), body[:80])


@pytest.mark.parametrize(
    ("ssh", "said"),
    [
        ("return 0", "ok\n"),
        ('echo "ubuntu@files.example.org: Permission denied (publickey)." >&2; return 255',
         "refused: the host answered, and took no key of this login: ubuntu@files.example.org"),
        ('echo "ssh: connect to host files.example.org port 22: Connection timed out" >&2; '
         "return 255", "not confirmed: ssh: connect to host files.example.org port 22"),
        ('echo "hostname contains invalid characters" >&2; return 255',
         "not confirmed: hostname contains invalid characters"),
        ('echo "Connection reset by 203.0.113.5 port 22" >&2; return 255',
         "not confirmed: Connection reset by 203.0.113.5 port 22"),
    ],
)  # fmt: skip
def test_terminal_bs_last_login_says_which_of_three_things_happened(ssh, said):
    """#1145: B's check sets `FILES_HOST` itself. Run in a terminal that had never set it, ssh
    would fail before any key was offered, and a reader who took that for a refusal would put
    the old authorized_keys back after a bootstrap that worked. The check tells a login that
    was refused from one it can't confirm: the keys go back after the first alone. Its
    catch-all says no more than its `case` knows: ssh can end so before it offers the key, or
    after (a connection reset), so the line is `not confirmed`, never "no login was tried"."""
    (check,) = [body for body in BOOT_BLOCKS if '"$FILES_HOST" true' in body]
    assert check.startswith("FILES_HOST=<host>\n")  # B's own: A's was the host's shell
    body = f"ssh() {{ {ssh}; }}\n" + check.replace("<host>", "files.example.org")
    env = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}
    done = subprocess.run(["/bin/bash", "-c", body], capture_output=True, text=True,  # noqa: S603
                          check=False, env=env)  # fmt: skip
    assert done.stdout.startswith(said) and done.stdout.count("\n") == 1, done.stdout + done.stderr
    after = BOOT[BOOT.index(check) :]
    assert "**Nothing is put back.**" in after
    assert "After `refused` twice, and never after `not confirmed`, in A:" in after
    assert "no login was tried" not in BOOT
    (back,) = [b for b in BOOT_BLOCKS if ".before-bootstrap ~/.ssh/authorized_keys" in b]
    assert back.startswith("[ ! -e ~/.ssh/authorized_keys.before-bootstrap ] || cp -p ")


def test_the_route_by_hand_on_a_bootstrapped_host_is_break_glass_behind_two_checks(tmp_path):
    """#1146: on a bootstrapped host the helper's timer runs it every minute, and each run
    settles first (`update.settle`): it removes a staged server as a cut run's (the unit in
    `/run/systemd/system` that step 5 makes), starts `zab-files` again on a broken status, and
    takes a switch or rollback marker for its own, rolling a hand update back. So there the
    route by hand is break-glass alone, and begins with the timer disabled, a run under way
    ended (*Break-glass, later*'s first two lines), and root's answer about the two markers:
    `none` goes on, anything else stops. Step 8, every way out, turns the timer on again."""
    start = UPDATE.index("**On a host bootstrapped already**")
    first = UPDATE[start : UPDATE.index("\nFor the deployer")]
    words = " ".join(first.split())
    assert "this route is break-glass alone" in words
    later = TEXT[TEXT.index("**Break-glass, later**") :]
    glass = re.findall(r"^```bash\n(.*?)^```$", later, re.S | re.M)[0].splitlines()
    assert glass[0] == "sudo systemctl disable --now zab-files-update.timer &&"
    assert glass[1].endswith("; do sleep 5; done && echo idle") and glass[2] == "# idle"
    # the timer on again last, once the staged server's directories are made again (#1159's
    # Codex review: step 5 removes them, and a directory made after the helper's unit started
    # is read-only to it), by the tmpfiles.d the bootstrap installs
    tmpfiles = "/etc/tmpfiles.d/zab-files-update.conf"
    # and says `active` only when both worked (#1159's review, N7)
    assert glass[-4:] == [f"sudo systemd-tmpfiles --create {tmpfiles} &&",
                          "  sudo systemctl enable --now zab-files-update.timer &&",
                          "  systemctl is-active zab-files-update.timer", "# active"]  # fmt: skip
    assert f'"$R{tmpfiles}"' in " ".join(re.findall(r"^```bash\n(.*?)^```$", BOOT, re.S | re.M))
    (check,) = re.findall(r"^```bash\n(.*?)^```$", first, re.S | re.M)
    lines = check.splitlines()
    # the timer disabled, a run under way ended: `idle`; one chain, which says `idle` and
    # `none` only when each step before worked (#1146's last Codex review, P1; #1149)
    assert lines[:2] == [glass[0], glass[1] + " &&"] and lines[-2:] == ["# idle", "# none"]
    hostpy = (UNIT.parent / "host.py").read_text()
    state = re.search(r'def state\(self\) -> str:.*?return f"\{self\.prefix\}([^"]+)"',
                      hostpy, re.S)[1]  # fmt: skip
    switchpy = (UNIT.parent / "switch.py").read_text()
    for name in ("switch-pending", "rollback-pending"):
        assert f'return f"{{paths.state}}/{name}"' in switchpy  # switch._switching, _marker
    asked = (f"sudo sh -c 'if test -e {state}/switch-pending || test -e {state}/rollback-pending; "
             "then echo pending; else echo none; fi'")  # fmt: skip
    assert lines[2] == "  " + asked
    for said in ("anything but `not-found`: `enabled`, or `disabled` once this paragraph's block "
                 "has run, even cut", "- `idle`, then `none`: for an update, go on with step 1; "
                 # a rollback alone keeps the .old that step 1 removes (#1159's Codex review)
                 "for a rollback alone, go straight on with *Rollback*'s chain, and not with step "
                 "1, whose last block removes `/opt/zab-files.old`, the release a rollback puts "
                 "back. Step 8 turns the timer on again, in A, whichever way this route ends: "
                 "step 7, a failed step 4 or 5, step 6 stopped before its renames, *Rollback*, a "
                 "chain put right as *Rollback*'s last paragraph says, or a stop at step 1",
                 # and that it stays off until then (#1159's review, N6)
                 "Until then the timer stays off, and each of step 8's own stops keeps it off.",
                 "- Anything "
                 "else: stop, and change nothing. "
                 "`pending` is a switch or a rollback the helper hasn't finished", "or, a rollback "
                 "out of its tries, leave the host broken as it is. `sudo systemctl enable --now "
                 "zab-files-update.timer`, and open an issue", "No `idle` (systemctl's `Failed to "
                 "…` instead): the timer may not be stopped", "`idle` and neither word (sudo's own "
                 "line instead): nothing was asked"):  # fmt: skip
        assert said in words, said
    # the chain, run with systemctl stood in for: `disable` that fails says neither word
    chain = check.replace(state, str(tmp_path / "chain-state")).split("\n# idle")[0]
    for disable, said in ((0, "idle\nnone\n"), (1, "")):
        body = ('sudo() { "$@"; }\nsystemctl() { case $1 in disable) echo "Failed to disable" '
                f'>&2; return {disable} ;; show) echo inactive ;; esac; }}\n{chain}')  # fmt: skip
        done = subprocess.run(["/bin/bash", "-c", body], capture_output=True, text=True,  # noqa: S603
                              check=False, env={"PATH": "/usr/bin:/bin"})  # fmt: skip
        assert done.stdout == said, (disable, done.stdout, done.stderr)
    ours = tmp_path / "state"
    for left, sudo, answer in (
        ((), '"$@"', "none\n"), (("switch-pending",), '"$@"', "pending\n"),
        (("rollback-pending",), '"$@"', "pending\n"),
        ((), "echo 'sudo: a password is required' >&2; return 1", ""),
    ):  # fmt: skip
        shutil.rmtree(ours, ignore_errors=True)
        ours.mkdir()
        for name in left:
            (ours / name).write_text("{}")
        body = f"sudo() {{ {sudo}; }}\n" + asked.replace(state, str(ours))
        done = subprocess.run(["/bin/bash", "-c", body], capture_output=True, text=True,  # noqa: S603
                              check=False, env={"PATH": "/usr/bin:/bin"})  # fmt: skip
        assert done.stdout == answer, (left, sudo, done.stdout, done.stderr)
    step8 = UPDATE[UPDATE.index("### 8. Close port 22 (B)") :]
    aside, enable, wait = re.findall(r"^```bash\n(.*?)^```$", step8, re.S | re.M)[:3]
    assert enable == "\n".join(glass[-4:]) + "\n"  # step 8's second in A, every way out
    # each exit and claim of the route by hand, by its words, as the gate's bullet above
    # (#1159's review, B1: each of these put back to its base wording broke no test)
    everything = " ".join(TEXT.split())
    for said in (
        # item 14: the failure and rollback exits go through step 8 from its start, in A
        "**If step 4 or 5 failed,** stop here: `sudo rm -rf /opt/zab-files.new` in A, then step 8 "
        "from its start (in A on a host bootstrapped already, then its two blocks in B, which "
        "close port 22)",
        # (and not at sudo's own line: review round 2's N2)
        "Then, once it said `it has the helper`, or on a host not bootstrapped, step 8 from its "
        "start (in A on a host bootstrapped already; then its two blocks in B, which close port "
        "22).",
        # N6: step 6 stopped before its renames, and a chain put right, end there too; the
        # staged server stopped before `.new` goes (review round 2's N3)
        "then step 5's last block, `.new` removed, then step 8 from its start.",
        # review round 2's N1: step 7 to a release without the helper, in both lists
        "not after step 7 or *Rollback* to a release without the helper, which step 8 and "
        "*Rollback* say.",
        "but not after step 7 or a rollback to a release without the helper, which this step's "
        "first paragraph and *Rollback* say",
        # review round 2's N5: the ledger asked first, after a failed first install
        "at once after it, whether a request could be replayed (the question below); then the "
        "helper's state moved aside",
        "Either way, once `zab-files` is `active` and B's curls print what 0.4 printed (as after "
        "the rollback's chain).",
        # Codex round 8 (8.1): a switch's cut undone changed nothing, and keeps its status
        "Then, after the switch's, which puts back what ran and so changes nothing: on a host "
        "bootstrapped already, step 8's timer block in A, with the status kept (a `broken` one "
        "is what has the helper's next run check the service); then step 8's two blocks in B.",
        "After the rollback's, as after that chain: on a host bootstrapped already, the question "
        "of *After a first install* first; then, once it said `it has the helper`, or on a host "
        "not bootstrapped, step 8 from its start.",
        "After a route that changed nothing (a stop at step 1, a failed step 4 or 5, a switch's "
        "cut undone), the status stays as it is",
        # 8.2: no `active` is no answer; 9.1: no approval during a paste, now kept out by the
        # block itself, with nothing to check or hold back by hand (#1164, item 1)
        "No `active` (a lost connection, say): the timer may be on or off. Before any further "
        "change by hand, the chain of *On a host bootstrapped already* again; at the route's "
        "end, this block again.",
        "From that stop on, no run of the timer's starts before step 7's own, so a request "
        "approved just before the paste, or during it, is taken at step 7 (*Requests are read "
        "from step 7 on*, above), never under steps 4 to 6, which could rewrite the files it "
        "verifies with, or install the new release's Caddyfile under a check that then rolls the "
        "release back. Nothing is to be checked, or held back, by hand before a paste.",
        # Codex's reviews 6 and 7 of this PR: a switch cut by a reboot left nothing running;
        # the release step 7 installed asked about too; no paste during an in-band update; a
        # request served before the state is moved after a failed first install
        "Then, in any case, `sudo systemctl restart zab-files && sleep 5 && systemctl is-active "
        "zab-files`, which must say `active` (a reboot meanwhile found no code to start);",
        "After step 7, as after *Rollback*, root says first whether the release that runs now "
        "has the helper, by *Rollback*'s question (*After a first install*): at `no helper`, its "
        "`no helper` path, and none of the blocks below in A",
        "On a host bootstrapped already it stops the timer before step 3 too, and on any host it "
        "waits there for a run under way or queued, so that no update reads step 4's files as "
        "they are rewritten, or switches the release that steps 5 and 6 read (#1164).",
        # 9.2: the 404 asked only where a request could be replayed, so that recovery needs
        # no admin server where the helper took none
        "- `none taken`: no request can be replayed, whether the admin server answers or not. "
        "Go on with the state's move.",
        "- `requests taken`: first step 8's first block (*Updating a running server*), until it "
        "says `moved aside`, since a request that a killed apply left served would keep the "
        "helper from saying `ready` at the block's step 7",
        # item 15 and N3: step 1's listing on a host the helper installed, and after a rollback
        "and FILES_TREE first, then # REVISION, on a host the update helper installed; and "
        "zab-files.service.installed last in # a tree a rollback put back",
        # item 16, in Codex round 5's (P2b) wording, the wait before step 3 since #1164
        "between the helper's two renames the block stops at once; at any other point it stops "
        "the timer and waits up to a minute for that update to end, before step 3 writes "
        "anything, and stops there if it still runs, with nothing from step 3 on changed (#1164)",
        # *Rollback*'s own way in, which a reader who starts there follows (Codex round 2, P1)
        "then log in, in A, as step 1 begins, and on a host bootstrapped already, the chain of "
        "*On a host bootstrapped already* (above), which must say `idle` and `none`. Not the "
        "rest of step 1: its last block removes `/opt/zab-files.old`, which is what this puts "
        "back.",
        "So on a bootstrapped host, before step 8, once the rollback's chain has said `active`, "
        "root says in A whether the release put back has the helper",
        # the bootstrap's last sentence: what status.json says after a change by hand
        "says what it runs: what the helper last installed, or, after a change by hand, what "
        "runs then (*Updating a running server*, step 8, makes it say so).",
    ):
        assert said in everything, said
    # N5: *Rollback*'s question before its step 8
    assert everything.index("root says in A whether the release put back has the helper") < (
        everything.index("Then, once it said `it has the helper`, or on a host not bootstrapped")
    )
    assert f"sudo sh -c 'test ! -e {state}/status/status.json || mv -f " in aside
    # the ledger asked first (#1164, item 2), then the request's URL from update.toml
    ledger = (
        f"LEDGER=$(sudo sh -c 'if test -s {state}/taken.jsonl; then echo \"requests "
        'taken"; else echo "none taken"; fi\') &&\n  U=$(sudo sed -n \'s/^request = '
    )
    assert aside.startswith(ledger) and "/etc/zab-files/update.toml" in aside
    # the status written by the timer's own run, in the helper's unit (#1159's second Codex
    # review: no update.py run as root outside its sandbox)
    assert f"sudo cat {state}/status/status.json" in wait
    alone = step8[: step8.index("### Rollback")]
    assert "runpy" not in alone and "files-host/update.py" not in alone
    head = " ".join(step8[: step8.index("### Rollback")].split())
    for said in ("**After a change by hand alone** (step 7, *Rollback*), the helper's status "
                 "moved aside", "a `broken` one is what has the helper's next run check the "
                 "service", "**Then, whichever way this route ends** (step 7, a failed step 4 or "
                 "5, step 6 stopped before its renames, *Rollback*, a chain put right as "
                 "*Rollback*'s last paragraph says, a stop at step 1;",
                 # and no claim that a cut block left it off (review round 2's B1)
                 "Until this block runs, the timer is off: each stop of step 8's before it keeps "
                 "it off; a block cut before `active` leaves it unknown (below).",
                 # a request served: the timer stays off until it is gone, since a status kept
                 # would name the release before the change (#1159's third Codex review)
                 "nor while the block above says no `moved aside` after a change by hand",
                 "- `stopped: a request is served at …`: nothing was moved; **not** the timer's "
                 "block below, which stays off.", "Then this block again, on the files host, "
                 "until it says `moved aside`.", "- No line of the block's: nothing was moved "
                 "(root couldn't say whether the helper took a request, `update.toml` couldn't "
                 "be read or has no `request` line, or sudo failed: the line above says which, "
                 "or there is no line at all). The timer stays off",
                 # moved only at a 404 (#1159's fourth Codex review), where a request could be
                 # replayed: one the helper took before (#1164, item 2)
                 # a 2xx other than 200 is a body the helper takes for a request (Codex's
                 # review of #1252): nothing moved at any 2xx
                 "Where it took none, the status is moved at any answer of the request's URL, "
                 "from `update.toml`, but a `2xx`: with no request read, the helper's next run "
                 "writes `ready` all the same, while any `2xx` is a body it takes for a request. "
                 "Where it took one, only at `404`, none served; at any other answer, nothing is "
                 "moved, and the timer stays off.",
                 "- `stopped: … answered …, neither a request nor none`: on a host whose helper "
                 "took requests before, or at a `2xx` other than `200`, nothing was moved, and the "
                 "timer stays off",
                 # a request may stay served up to its `expires` after a killed apply (#1164)
                 "`expires` not past: an apply at work, which withdraws it at its end, within 20 "
                 "minutes; or one that was killed after it published the request (a `kill -9` "
                 "withdraws nothing), which stays served. Either way, wait until `expires`, at "
                 "most 25 minutes after the request was published, then run this block again "
                 "until it says `moved aside`",
                 "Its `running` names the release that runs now"):  # fmt: skip
        assert said in head, said
    assert "rm -f /var/lib/zab-files-request" not in head  # by its nonce alone (below)
    staged = (UNIT.parent / "staged.py").read_text()
    assert 'STAGED = "zab-files-staged"' in staged and "runtime_units" in staged
    assert "| sudo tee /run/systemd/system/zab-files-staged.service" in " ".join(UPDATE.split())
    ops = TEXT[TEXT.index("- Update the code, its libraries and the unit with") :]
    ops = " ".join(ops[: ops.index("```")].split())
    assert ("by hand only for break-glass, which begins as that section's paragraph *On a host "
            "bootstrapped already* says") in ops  # fmt: skip


def test_a_request_a_killed_apply_left_is_withdrawn_by_its_nonce_alone(tmp_path):
    """#1159's fourth Codex review: step 8 withdraws a request that a killed apply left, on the
    admin server, as an apply withdraws its own (upgrade_files.withdraw): under the request
    directory's lock, by its nonce, so that a request a new apply has put there since is
    kept. As `zab-admin`, whose the directory and its `.lock` are: a lock root made would be
    one the bot can't open. Run here with that user's sudo stood in for."""
    step8 = UPDATE[UPDATE.index("### 8. Close port 22 (B)") : UPDATE.index("### Rollback")]
    (block,) = re.findall(r"^  ```bash\n(.*?)^  ```$", step8, re.S | re.M)
    command = block.splitlines()[0].strip()
    where = "/var/lib/zab-files-request"
    assert command.startswith(f"sudo -u zab-admin flock {where}/.lock /usr/bin/python3 -I -c ")
    assert command.endswith(" <the nonce you noted>")
    script = (ROOT / "workshop/admin/upgrade_files.py").read_text()
    assert 'target.with_name(".lock")' in script and 'f.get("nonce") == ' in command
    actions = (ROOT / "src/zab/admin/actions.py").read_text()
    assert f'files_request: str = "{where}"' in actions
    request = tmp_path / "request.json"
    body = 'sudo() { shift 2; "$@"; }\n' + command.replace(where, str(tmp_path)).replace(
        "<the nonce you noted>", "a" * 32)  # fmt: skip
    for served, answer, said in (
        ("b" * 32, "", "another request, kept\n"), ("a" * 32, "withdrawn\n", ""),
        (None, "", "none served: withdrawn already\n"),  # gone since (#1159's review, N8)
    ):  # fmt: skip
        if served:
            request.write_text(f'{{"version": 1, "nonce": "{served}", "expires": "x"}}')
        done = subprocess.run(["/bin/bash", "-c", body], capture_output=True, text=True,  # noqa: S603
                              check=False, env={"PATH": "/usr/bin:/bin"})  # fmt: skip
        assert (done.returncode, done.stdout, done.stderr) == (int(bool(said)), answer, said)
        assert request.exists() == (served == "b" * 32)  # another's kept, its own withdrawn
        request.unlink(missing_ok=True)
    words = " ".join(step8.split())
    assert "`none served: withdrawn already`: an apply has withdrawn it since." in words
    # Codex on #1297, folded into #1295: a 200 after the wait may be a new apply's request, so
    # the nonce is the one read first, and a later one only once its own `expires` is past
    for said in ("prints it, with its `expires` and `nonce`. Note both.",
                 "A request still served then is the one a killed apply left only where `curl` "
                 "prints the nonce you noted; another nonce is a new apply's, at work (Codex on "
                 "#1297): note its own, and wait for its `expires` in turn. Past, with the nonce "
                 "you noted:", "by the nonce you noted, whose `expires` is past,",
                 "`another request, kept`: the one served now is a new apply's, and nothing was "
                 "withdrawn: note its nonce, and wait for its `expires` as above."):  # fmt: skip
        assert said in words, said
    assert "a request still served then is one a killed apply left" not in words


def test_a_first_paste_is_never_promised_a_timer_and_a_re_exec_is_said():
    """#1348 (Codex round 6 on #1305, its trials): the step-1 stop's entry promises the helper's
    run by its timer only where one runs, and sends a first paste, whose timer was never enabled,
    to start it; *Paste again first* sends a first paste whose step 7 met the disk back to *The
    timer, after a cut*'s block once the disk is put right, where a paste would stop at step 1,
    and one whose `first.py` did, before step 5 installs the unit that block starts, to paste
    again (Codex on #1358); the listing says what a paste prints while systemd re-executes; and
    the block says its reads take systemd's order."""
    flat = " ".join(TEXT.split())
    for said in (
        # where no timer runs, a check the reader can make (#1369 item 2)
        "within a minute by its timer where one runs. Where `systemctl is-active "
        "zab-files-update.timer` says anything but `active`, no timer starts it, as after a "
        "first paste cut in its step 7 before the timer was started (a power loss, say): start "
        "that run as the line says",
        "**`first.py`'s, before step 5** (`sudo ls /var/lib/zab-files-update` lists "
        "`first-install`, the first install's mark): just paste again.",
        "**step 7's** (no `first-install` there): go back to *The timer, after a cut*'s block "
        "instead",
        # step 1 names the run's command only where /opt/zab-files is missing (Codex round 2)
        "only where `/opt/zab-files` itself is missing, a switch cut between its renames",
        # a rollback's first rename refused leaves a release whose helper passes step 1 (#1369
        # item 4)
        "or where the rollback's first rename was refused, so that `/opt/zab-files` still holds "
        "the release that failed, its helper whole (#1369), the paste goes on",
        "start the run first either way.",
        "`Failed to get properties: Message recipient disconnected from message bus without "
        "replying`",
        "# systemd prints the two in its own order, ActiveState then Job, whatever the order",
    ):
        assert said in flat, said
    assert "a queued start that began between two reads would be in" not in TEXT


def test_the_re_exec_sentence_says_each_read_and_quotes_the_blocks_own_stops():
    """#1369 items 1 and 3 (#1358's review, N1 and N3): systemd's re-exec can fail any of the
    bootstrap block's `systemctl show` reads, not the two the listing named; each read's stop
    that the sentence quotes is the one the block makes after that read, so that a quote of
    another stop (the review's mutant M7) fails here. A read added to the block fails the count
    until the sentence says it."""
    flat = " ".join(TEXT.split())
    [bootstrap] = [b for b in BLOCKS if "first.py" in b and "idle()" in b]
    assert bootstrap.count("$(systemctl show ") == 9  # six places: the sentence's six

    def stop_after(anchor: str) -> str:
        assert bootstrap.count(anchor) == 1, anchor
        return re.search(r'stop "([^"]*)"', bootstrap[bootstrap.index(anchor) :]).group(1)

    for where, anchor in (
        ("step 1's, ", "LoadState --value zab-files-first-install.service) ||"),
        ("the timer's before step 3, ", "TIMER=$(systemctl show"),
        ("step 7's, ", "BEFORE=$(systemctl show"),
        ("or, after a run of the helper's that failed, ", "RUN=$(systemctl show"),
    ):
        assert f"{where}`{stop_after(anchor)}`" in flat, where
    assert "NOW=$(systemctl show -p ActiveState -p Job zab-files-update.service) || NOW=" in (
        bootstrap
    )
    assert "LoadState --value zab-files-first-install.service) &&" in bootstrap  # after first.py
    for said in (
        "from any of the block's `systemctl show` reads (#1305's trials)",
        "In the wait for a run of the helper's, the read counts as failed, so the wait goes on",
        "The read after `first.py` only leaves needrestart's drop-in as it is, which step 5, or "
        "a later paste, settles.",
    ):
        assert said in flat, said


def test_the_readme_says_how_a_version_is_removed_for_good_and_which_link_a_rollback_opens():
    """#1386 items 2 and 5: the steps and their order, each of whose claims
    `test_a_version_removed_for_good_in_the_readmes_order` runs; "a minute later" was no bound.
    #1599 item 4: weeks after an update, step 0.1's link may answer 410."""
    text = " ".join(TEXT.split())
    section = text[text.index("**Removing a version for good,**") :]
    section = section[: section.index("**Upgrading to live links.**")]
    steps = [
        "1. **On GitHub, delete every ref at the version's commit,** which `git ls-remote` of the "
        "repository lists: each `refs/zab/shares/*` (a version pushed under a second name has two",
        "and each `refs/zab/turns/*`",
        "2. **On the host, `sudo systemctl restart zab-files`**",
        "3. **Have the host fetch the repository, which drops those refs from its mirror:**",
        "for-each-ref --points-at <the version's commit>` must print nothing.",
        "4. **`shares <repo>`,** on the host, until no line of it names the version's commit.",
        "run `unshare <repo> '<the live link>'`",
        "If a share's line does, run `unshare <repo> '<its link>'`",
        "That answer alone, without these steps, is a spot check",
    ]
    at = [section.find(step) for step in steps]
    assert -1 not in at and at == sorted(at), at
    live = text[text.index("## Live links") : text.index("**Upgrading to live links.**")]
    assert "on the host a minute later" not in live
    rollback = text[text.index("### Rollback (A, then B)") :]
    assert "give `URL=` a link from the last 29 days, as 0.1 says" in rollback
