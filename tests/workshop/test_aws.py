"""`workshop/aws/launch.py` and `teardown.py` (workshop/aws/README.md; the first boot,
workshop/ami/README.md) against a fake EC2."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import types
import urllib.request
from pathlib import Path

import aws_common as ac
import launch
import protect
import pytest
import teardown

from .scope import FLEET_SCOPE, with_scope


@pytest.fixture(autouse=True)
def never_sleep(monkeypatch):
    """`FakeEc2` shows and enforces every change at once, so no protect.py or teardown.py run
    here may wait: one that would (#378's read-back or retries) fails at once, rather than
    sleeping for 300 s. tests/workshop/test_protect_lag.py has the lag, on its own clock."""

    def sleep(seconds):
        raise AssertionError(f"a script slept {seconds} s against a fake EC2 without lag")

    fake = types.SimpleNamespace(sleep=sleep, monotonic=time.monotonic)
    for script in (protect, teardown):
        monkeypatch.setattr(script, "time", fake)


ROSTER = """github,first_name,last_name,email,repo,github_id,host,ip,zulip_user_id,notes
alice,Alice,O'Neil,alice@example.org,alice/thesis,,,,,
bob-2,Bob,"Smith; rm -rf /",bob@example.org,sandbox,4242,,,,late
"""

#: Extra column, a row without a login, and a reordered header: all must survive a write-back.
ROSTER_MESSY = """notes,github,shirt,first_name,last_name,repo,github_id
,alice,M,Alice,O'Neil,thesis,
helper without a VM,,L,Hilda,Helper,,
late,bob-2,S,Bob,Smith,sandbox,4242
"""

GOOD_SG = {
    "GroupId": "sg-1",
    "GroupName": "zab-workshop",
    "IpPermissions": [
        {
            "IpProtocol": "tcp",
            "FromPort": 22,
            "ToPort": 22,
            "IpRanges": [{"CidrIp": "0.0.0.0/0"}],
            "Ipv6Ranges": [{"CidrIpv6": "::/0"}],
        }
    ],
}


def console_text(*fingerprints: str) -> str:
    """A console as AMI v3 prints it (read with get_console_output(Latest=True), Oct 5)."""
    lines = [f"<14>Oct  5 10:52:31 cloud-init: 256 {fp} root@ip-172-31-5-215 (ED25519)"
             for fp in fingerprints]  # fmt: skip
    return (
        "[   57.1] cloud-init[1053]: Cloud-init v. 26.1 running 'modules:final'\n"
        "<14>Oct  5 10:52:31 cloud-init: -----BEGIN SSH HOST KEY FINGERPRINTS-----\n"
        + "\n".join(lines)
        + "\n<14>Oct  5 10:52:31 cloud-init: -----END SSH HOST KEY FINGERPRINTS-----\n"
        "-----BEGIN SSH HOST KEY KEYS-----\nssh-ed25519 AAAAC3Nza root@ip\n"
        "-----END SSH HOST KEY KEYS-----\n"
    )


class FakeEc2:
    def __init__(self, existing: dict[str, dict] | None = None) -> None:
        self.calls: list[tuple] = []
        self.instances: dict[str, dict] = dict(existing or {})
        self.addresses: dict[str, dict] = {}
        self.security_groups: dict[str, dict] = {"sg-1": GOOD_SG}
        self._n = 0
        self.consoles: dict[str, list[str]] = {}  # instance id -> outputs, one per read
        self.console_reads: list[str] = []
        self.attributes: dict[str, list] = {}  # instance id -> [protected, shutdown behavior]
        self.broken: set[str] = set()  # instance ids whose attribute reads fail
        self.image_gb: int | None = None  # the image's root, as DescribeImages gives it

    def console_output(self, iid):
        """What cloud-init printed: by default the block at once (AMI v3's format)."""
        self.console_reads.append(iid)
        outputs = self.consoles.get(iid)
        if outputs is None:
            return console_text(f"SHA256:fp{iid.replace('-', '')}")
        return outputs.pop(0) if len(outputs) > 1 else outputs[0]

    def find_instances(self, tags, states, *, ids=None):
        """`ids` (teardown.py's read again, #1404): those alone, and the call logs them."""
        logged = [list(ids)] if ids is not None else []
        self.calls.append(("find_instances", tags, states, *logged))
        out = []
        for inst in self.instances.values():
            t = ac.tags_of(inst)
            if all(t.get(k) == v for k, v in tags.items()) and inst["State"]["Name"] in states:
                if ids is None or inst["InstanceId"] in ids:
                    out.append(inst)
        return out

    def find_addresses(self, tags, *, ids=None):
        """`ids` (teardown.py's read before a release, #1484 item 3): those alone, logged."""
        self.calls.append(("find_addresses", tags, *([list(ids)] if ids is not None else [])))
        return [
            a
            for a in self.addresses.values()
            if all(ac.tags_of(a).get(k) == v for k, v in tags.items())
            and (ids is None or a["AllocationId"] in ids)
        ]

    def image_root_gb(self, image_id):
        return self.image_gb

    def describe_security_group(self, group_id):
        self.calls.append(("describe_security_group", group_id))
        if group_id not in self.security_groups:
            raise ValueError(f"security group {group_id} not found")
        return self.security_groups[group_id]

    def run_instance(self, **params):
        """Its address, one AWS assigns (#917: `AssociatePublicIpAddress`, no Elastic IP)."""
        self._n += 1
        iid = f"i-{self._n:08d}"  # as EC2 shapes it (aws_common.INSTANCE_RE)
        self.calls.append(("run_instance", params))
        self.instances[iid] = {
            "InstanceId": iid,
            "State": {"Name": "running"},
            "PublicIpAddress": f"203.0.113.{self._n}",
            "Tags": params["TagSpecifications"][0]["Tags"],
        }
        self.attributes[iid] = [
            bool(params.get("DisableApiTermination", False)),
            params.get("InstanceInitiatedShutdownBehavior", "stop"),
        ]
        return iid

    def protection(self, iid):
        self.calls.append(("protection", iid))
        if iid in self.broken:
            raise RuntimeError("UnauthorizedOperation")
        protected, behavior = self.attributes.setdefault(iid, [False, "stop"])
        return protected, behavior

    def termination_protection(self, iid):
        """At once, unlike EC2 (#378: tests/workshop/test_protect_lag.py has the lag)."""
        return self.protection(iid)[0]

    def set_termination_protection(self, iid, on):
        self.calls.append(("set_termination_protection", iid, on))
        self.attributes[iid][0] = on

    def set_shutdown_stop(self, iid):
        self.calls.append(("set_shutdown_stop", iid))
        self.attributes[iid][1] = "stop"

    def wait_running(self, iid):
        self.calls.append(("wait_running", iid))

    def allocate_address(self, tags):
        self._n += 1
        aid = f"eipalloc-{self._n:04d}"
        self.calls.append(("allocate_address", tags))
        self.addresses[aid] = {
            "AllocationId": aid,
            "PublicIp": f"203.0.113.{self._n}",
            "Tags": tags,
        }
        return aid

    def associate_address(self, aid, iid):
        self.calls.append(("associate_address", aid, iid))
        self.addresses[aid]["InstanceId"] = iid  # describe_addresses reports the association
        return self.addresses[aid]["PublicIp"]

    def terminate(self, ids):
        self.calls.append(("terminate", list(ids)))
        for i in ids:
            self.instances[i]["State"]["Name"] = "shutting-down"

    def wait_terminated(self, ids):
        self.calls.append(("wait_terminated", list(ids)))

    def release_address(self, aid):
        self.calls.append(("release_address", aid))
        del self.addresses[aid]


def opts(**kw) -> argparse.Namespace:
    base = {
        "ami": "ami-123",
        "instance_type": launch.INSTANCE_TYPE,
        "key_name": "drew",
        "security_group_id": "sg-1",
        "subnet_id": None,
        "only": None,
        "dry_run": False,
        "spares": 0,
        "tag": ["workshop=nt-agents-2026"],  # required since #808
    }
    base.update(kw)
    return argparse.Namespace(**base)


def quiet(*a, **k):
    pass


ROW = {"slug": "alice", "email": "alice@example.org", "repo": "thesis", "ip": "", "host": ""}


def fresh_row():
    return dict(ROW)


# ------------------------------------------------------------------------------------ roster


def test_roster_round_trip(tmp_path):
    path = tmp_path / "roster.csv"
    path.write_text(ROSTER)
    rows = ac.read_roster(str(path))
    assert [r["github"] for r in rows] == ["alice", "bob-2"]
    assert rows[0]["github_id"] == "" and rows[1]["github_id"] == "4242"
    rows[0]["ip"] = "203.0.113.7"
    rows[0]["host"] = "ws-alice"
    ac.write_roster(str(path), rows)
    text = path.read_text()
    # the file's own column order, then the columns it lacked (slug written back,
    # workshop/admin/README.md §4)
    old = ROSTER.splitlines()[0].split(",")
    assert text.splitlines()[0] == ",".join([*old, *[c for c in ac.ROSTER_COLUMNS if c not in old]])
    assert [r["slug"] for r in ac.read_roster(str(path))] == ["alice", "bob-2"]
    again = ac.read_roster(str(path))
    assert again[0]["ip"] == "203.0.113.7" and again[1]["notes"] == "late"
    assert (tmp_path / "roster.csv.bak").read_text() == ROSTER
    assert not (tmp_path / "roster.csv.tmp").exists()


def test_roster_write_back_keeps_every_row_and_column(tmp_path):
    """Unknown columns, the file's own column order and rows without a login all survive."""
    path = tmp_path / "roster.csv"
    path.write_text(ROSTER_MESSY)
    rows = ac.read_roster(str(path))
    assert len(rows) == 3 and [r["github"] for r in ac.participants(rows)] == ["alice", "bob-2"]
    assert rows[1]["first_name"] == "Hilda" and rows[0]["shirt"] == "M"
    rows[0]["github_id"], rows[0]["ip"] = "111", "203.0.113.9"
    ac.write_roster(str(path), rows)
    lines = path.read_text().splitlines()
    header = lines[0].split(",")
    assert header[:7] == [
        "notes",
        "github",
        "shirt",
        "first_name",
        "last_name",
        "repo",
        "github_id",
    ]
    assert set(header) == set(ac.ROSTER_COLUMNS) | {"shirt", "github_id"}
    again = ac.read_roster(str(path))
    assert [r["github"] for r in again] == ["alice", "", "bob-2"]
    assert again[1]["notes"] == "helper without a VM" and again[1]["shirt"] == "L"
    assert again[0]["ip"] == "203.0.113.9" and again[2]["shirt"] == "S"
    assert (tmp_path / "roster.csv.bak").read_text() == ROSTER_MESSY


def test_roster_write_back_preserves_the_file_mode(tmp_path):
    """A 0600 roster (participant data) must not come back 0644 from the temp file;
    a brand-new roster is created 0600; the `.bak` keeps the mode (codex round 2 on PR #46)."""
    import os
    import stat

    path = tmp_path / "roster.csv"
    path.write_text(ROSTER)
    path.chmod(0o600)
    old_umask = os.umask(0o022)
    try:
        rows = ac.read_roster(str(path))
        ac.write_roster(str(path), rows)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_path / "roster.csv.bak").stat().st_mode) == 0o600
        # an existing 0644 roster keeps 0644 (the owner's choice is respected)
        path.chmod(0o644)
        ac.write_roster(str(path), rows)
        assert stat.S_IMODE(path.stat().st_mode) == 0o644
        # a new file, with no original to copy from, is restricted
        fresh = tmp_path / "new.csv"
        ac.write_roster(str(fresh), rows)
        assert stat.S_IMODE(fresh.stat().st_mode) == 0o600
        # another writer's temp file (the old fixed name, or one in use right now) is neither
        # blocked on nor touched: each write has its own unique temp file (PM on #36, Mon 20:15)
        (tmp_path / "roster.csv.tmp").write_text("someone else's")
        ac.write_roster(str(path), rows)
        assert (tmp_path / "roster.csv.tmp").read_text() == "someone else's"
        assert not list(tmp_path.glob("roster.csv.*.tmp"))  # ours is gone after the replace
    finally:
        os.umask(old_umask)


def test_roster_ignores_the_github_column(tmp_path):
    """Issue #36 (Mon Oct 5): `provision_repos.py` writes `github` from Zulip and the launch
    ignores it, so neither a malformed value nor one shared by two rows blocks a launch."""
    path = tmp_path / "roster.csv"
    path.write_text(
        "slug,github,email\nada,alice,a@example.org\nbob,Alice,b@example.org\n"
        "cy,-bad login,c@example.org\n"
    )
    rows = ac.read_roster(str(path))
    assert [r["slug"] for r in ac.participants(rows)] == ["ada", "bob", "cy"]
    ac.validate_row({"slug": "ada", "github": "a/b ev il"})  # not checked here


def test_roster_rejects_bad_repo(tmp_path):
    path = tmp_path / "roster.csv"
    path.write_text("github,repo\nalice,bad repo name\n")
    with pytest.raises(ValueError):
        ac.read_roster(str(path))


def test_roster_reads_a_byte_order_mark_and_keeps_the_header(tmp_path):
    """PM review on #46: a BOM from a spreadsheet export made the first column `\\ufeffgithub`, so
    every participant vanished and a run with `--spares` still reported success."""
    path = tmp_path / "roster.csv"
    path.write_bytes(("\ufeff" + ROSTER).encode("utf-8"))
    rows = ac.read_roster(str(path))
    assert [r["github"] for r in rows] == ["alice", "bob-2"]
    assert ac.roster_fieldnames(str(path), rows)[0] == "github"
    ac.write_roster(str(path), rows)
    assert path.read_bytes()[:6] == b"github"  # written back without the mark
    assert [r["github"] for r in ac.read_roster(str(path))] == ["alice", "bob-2"]


@pytest.mark.parametrize(
    ("rows", "what"),
    [
        ("alice,a@example.org\nAlice,b@example.org\n", "slug"),
        ("alice,Al@Example.org\nbob,al@example.org\n", "email"),
    ],
)
def test_roster_refuses_duplicates_case_insensitively(tmp_path, rows, what, monkeypatch):
    """PM review on #46: the second of two rows with one login silently got the first row's VM."""
    path = tmp_path / "roster.csv"
    path.write_text("github,email\n" + rows)
    with pytest.raises(ValueError, match=f"duplicate {what}"):
        ac.read_roster(str(path))
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    assert (
        with_scope(
            launch.main, ["--roster", str(path), "--ami", "a", "--security-group-id", "sg-1"]
        )
        == 1
    )
    assert ec2.calls == []  # refused before any AWS call


def test_roster_header_names_are_normalised(tmp_path):
    """PM follow-up on #53: a `GitHub` header hid every participant just as the BOM did."""
    path = tmp_path / "roster.csv"
    path.write_text("GitHub,First_Name,Last_Name,Email,Repo\nalice,Alice,O'Neil,a@example.org,t\n")
    rows = ac.read_roster(str(path))
    assert rows[0]["github"] == "alice" and rows[0]["first_name"] == "Alice"
    assert ac.roster_fieldnames(str(path), rows)[:2] == ["github", "first_name"]
    ac.write_roster(str(path), rows)
    assert path.read_text().splitlines()[0].startswith("github,first_name,last_name,email,repo")
    assert ac.read_roster(str(path))[0]["email"] == "a@example.org"


# ---------------------------------------------------------------------------------- user data


def lines_of(script: str) -> list[str]:
    return [line for line in script.splitlines() if line and not line.startswith("#")]


def test_user_data_quotes_every_value_for_bash():
    row = {
        "slug": "bob-2",
        "first_name": "Bob",
        "last_name": "Smith; rm -rf /",
        "email": "bob+x@example.org",
        "repo": "o/sandbox",
    }
    script = ac.render_user_data(row)
    assert script.startswith("#!/bin/bash\n")
    assert "hostnamectl set-hostname ws-bob-2\n" in script
    assert "ssh-import-id" not in script
    assert "user.name 'Bob Smith; rm -rf /'\n" in script
    assert "user.email bob+x@example.org\n" in script
    participant = shlex.quote(json.dumps({"slug": "bob-2", "repo": "sandbox"}))
    assert f"echo {participant} > /etc/zab-participant.json\n" in script
    words = shlex.split(next(line for line in script.splitlines() if "user.name" in line))
    assert words[-1] == "Bob Smith; rm -rf /"
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)  # noqa: S607


def test_user_data_runs_every_step_without_set_e():
    """The first boot (workshop/ami/README.md): one failing step must not skip the identity,
    ~/work or the participant file."""
    script = ac.render_user_data(fresh_row())
    code = lines_of(script)
    assert not any(line.startswith("set -e") for line in code)
    assert code[0] == "set -uo pipefail"
    order = [
        next(i for i, line in enumerate(code) if "set-hostname" in line),
        next(i for i, line in enumerate(code) if "user.name" in line),
        next(i for i, line in enumerate(code) if "user.email" in line),
        next(i for i, line in enumerate(code) if "/home/agent/work" in line),
        next(i for i, line in enumerate(code) if "zab-participant.json" in line),
    ]
    assert order == sorted(order)
    assert "zab-import-key" not in script and "cron" not in script and "{" + "github}" not in script
    assert code[-1] == "exit 0"
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)  # noqa: S607


def test_first_boot_applies_swap_pins_and_mcp():
    """Drew's decisions relayed on issue #36 (Fri 02:45 and 03:10): a swap file (5 GiB since
    #997, 8 GiB before), Claude Code's auto-updater off through managed settings, Codex's update
    check off, and the LMFDB MCP server for both CLIs, applied idempotently at first boot on
    participant and spare VMs."""
    for row in (fresh_row(), ac.spare_rows(1)[0]):
        script = ac.render_user_data(row)
        assert "fallocate -l 5G /swapfile" in script and "8G" not in script
        assert (
            "'/swapfile none swap sw,nofail 0 0'" in script
        )  # nofail: a lost swap file must not block boot
        assert "timeout 120 sudo -u agent" in script and "/var/log/zab-first-boot.log" in script
        assert "swapon --show=NAME --noheadings | grep -qx /swapfile" in script  # idempotent
        assert "/etc/claude-code/managed-settings.json" in script
        assert 'data.setdefault("env", {})["DISABLE_AUTOUPDATER"] = "1"' in script
        assert 'data["env"]["DISABLE_UPDATES"] = "1"' in script  # #1413
        assert 'data["disableClaudeAiConnectors"] = True' in script
        assert "check_for_update_on_startup = false" in script
        assert "[mcp_servers.lmfdb]" in script and 'url = "https://mcp.lmfdb.org/mcp"' in script
        assert "mcp add --transport http --scope user lmfdb" in script
        assert "/home/agent/.local/bin/claude" in script  # the agent's install, run as agent
        assert script.count("https://mcp.lmfdb.org/mcp") == 2  # one per CLI
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)  # noqa: S607
    script = ac.render_user_data(fresh_row())
    code = lines_of(script)
    swap = next(i for i, line in enumerate(code) if "fallocate" in line)
    mcp = next(i for i, line in enumerate(code) if "mcp add" in line)
    participant = next(i for i, line in enumerate(code) if "zab-participant.json" in line)
    assert participant < swap < mcp
    # the image's README describes the same block ("First boot")
    doc = (ac_dir().parent / "ami" / "README.md").read_text()
    for needle in (
        "fallocate -l 5G /swapfile",
        "DISABLE_AUTOUPDATER",
        "DISABLE_UPDATES",
        "check_for_update_on_startup = false",
        "[mcp_servers.lmfdb]",
        "mcp add --transport http --scope user lmfdb",
    ):
        assert needle in doc, needle


@pytest.mark.parametrize(
    ("active", "made"),
    [
        ("", ["fallocate -l 5G /swapfile", "mkswap /swapfile", "swapon /swapfile"]),
        ("/swapfile", []),
    ],
    ids=["no swap", "a swap file on already"],
)
def test_first_boot_makes_the_swap_file_only_where_none_is_on(tmp_path, active, made):
    """#997: the first boot makes a 5 GiB swap file where `/swapfile` isn't on, and leaves an
    active one alone, whatever its size: a VM launched before keeps its 8 GiB. The block is run
    as the user data runs it, with the commands that would change the machine recorded."""
    block = ac.COMMON_FIRST_BOOT.split("\nfi\n", 1)[0] + "\nfi\n"
    calls = tmp_path / "calls"
    stubs = (
        f'swapon() {{ if [ "$1" = --show=NAME ]; then printf "%s" "{active}"; '
        f'else echo "swapon $*" >> {calls}; fi; }}\n'
        f'fallocate() {{ echo "fallocate $*" >> {calls}; }}\nchmod() {{ :; }}\n'
        f'mkswap() {{ echo "mkswap $*" >> {calls}; }}\n'
    )
    subprocess.run(["bash", "-c", stubs + block], check=True)  # noqa: S603, S607
    assert (calls.read_text().splitlines() if calls.exists() else []) == made


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("", "/swapfile none swap sw,nofail 0 0\n"),
        ("/swapfile none swap sw 0 0\n", None),  # an image's own line, by a space
        ("/swapfile\tnone\tswap\tsw\t0\t0\n", None),  # or by a tab (#799)
        ("/swapfile2 none swap sw 0 0\n", "/swapfile none swap sw,nofail 0 0\n"),  # another file
        ("#/swapfile none swap sw 0 0\n", "/swapfile none swap sw,nofail 0 0\n"),  # a comment
    ],
)
def test_first_boot_adds_the_swap_files_fstab_line_once(tmp_path, before, after):
    """The first boot's fstab line, run as the user data runs it, twice, against a copy of
    /etc/fstab: it adds its line only when no `/swapfile` line is there, whatever separates
    its fields, so that an image that carries one doesn't get a second."""
    line = next(x for x in lines_of(ac.render_user_data(fresh_row())) if "/etc/fstab" in x)
    fstab = tmp_path / "fstab"
    fstab.write_text(before)
    for _ in range(2):
        run = line.replace("/etc/fstab", shlex.quote(str(fstab)))
        subprocess.run(["bash", "-c", run], check=True)  # noqa: S603, S607
    assert fstab.read_text() == before + (after or "")


def ac_dir():
    import pathlib

    return pathlib.Path(ac.__file__).resolve().parent


def test_first_boot_codex_config_edits_keep_root_scope(tmp_path):
    """Codex round 1 on PR #53: appending the update key to a config that ends inside a table
    (`[projects."…"]`) would put it in that table. The block is run for real against such a file,
    with the agent paths redirected into tmp_path, and the result parsed as TOML."""
    import tomllib

    codexrc = tmp_path / "config.toml"
    codexrc.write_text(
        'approval_policy = "never"\n\n[projects."/home/agent/work"]\ntrust_level = "trusted"\n'
    )
    block = ac.COMMON_FIRST_BOOT
    start, end = block.index("codexrc="), block.index("claude_bin=")
    lines = block[start:end].replace("/home/agent/.codex/config.toml", str(codexrc))
    lines = lines.replace("-o agent -g agent ", "").replace("/home/agent/.codex", str(tmp_path))
    subprocess.run(["bash", "-euo", "pipefail", "-c", lines], check=True)  # noqa: S603, S607
    subprocess.run(["bash", "-euo", "pipefail", "-c", lines], check=True)  # noqa: S603, S607
    data = tomllib.loads(codexrc.read_text())
    assert data["check_for_update_on_startup"] is False  # root scope, not in the table
    assert data["mcp_servers"]["lmfdb"] == {"url": "https://mcp.lmfdb.org/mcp"}
    assert data["projects"]["/home/agent/work"] == {"trust_level": "trusted"}
    assert codexrc.read_text().count("check_for_update_on_startup") == 1


def test_spare_user_data_imports_nobody():
    rows = ac.spare_rows(2)
    assert [r["slug"] for r in rows] == ["zab-spare-1", "zab-spare-2"]
    assert all(ac.is_spare(r) for r in rows)
    script = ac.render_user_data(rows[0])
    assert "ssh-import-id" not in script and "cron" not in script
    assert "hostnamectl set-hostname ws-zab-spare-1\n" in script
    participant = shlex.quote(json.dumps({"slug": "", "repo": "", "spare": "zab-spare-1"}))
    assert f"echo {participant} > /etc/zab-participant.json\n" in script
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)  # noqa: S607
    # a roster row called spare-1 is a participant with its own namespace, not a spare
    assert not ac.is_spare({"slug": "spare-1"})
    assert "ws-spare-1\n" in ac.render_user_data({**fresh_row(), "slug": "spare-1"})
    # but the spare namespace itself is reserved: such a slug never reaches the tags
    with pytest.raises(ValueError, match="collides with the spare"):
        ac.validate_row({"slug": "zab-spare-1", "repo": ""})
    assert not ac.is_spare({"slug": "zab-spare-1"})  # without the marker it is not a spare


def test_a_login_named_like_a_spare_shares_no_resources():
    """Codex round 3 on PR #46: a participant `spare-1` plus `--spares 1` used to collapse into one
    VM (same `participant` tag); spares now live under `zab-spare-N`, which the roster refuses."""
    ec2 = FakeEc2()
    person = {**fresh_row(), "slug": "spare-1"}
    spares = ac.spare_rows(1)
    summary = launch.Summary()
    launch.launch(
        [person],
        ec2,
        opts(spares=1),
        log=quiet,
        ssh_ready=lambda ip: True,
        summary=summary,
        spares=spares,
    )
    runs = [c for c in ec2.calls if c[0] == "run_instance"]
    assert len(runs) == 2 and summary.launched == ["spare-1", "zab-spare-1"]
    tags = [ac.tags_of({"Tags": c[1]["TagSpecifications"][0]["Tags"]})["participant"] for c in runs]
    assert tags == ["spare-1", "zab-spare-1"]
    assert person["ip"] != spares[0]["ip"]
    assert all("ssh-import-id" not in run[1]["UserData"] for run in runs)


def test_main_refuses_a_roster_slug_in_the_spare_namespace(tmp_path, capsys, monkeypatch):
    path = tmp_path / "roster.csv"
    path.write_text("slug,repo\nzab-spare-1,thesis\n")
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    rc = with_scope(
        launch.main, ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
    )
    assert rc == 1 and "zab-spare-1" in capsys.readouterr().err
    assert ec2.calls == []  # refused before any AWS call, queries included


def test_user_data_quotes_apostrophes_and_needs_an_email():
    row = {
        "slug": "alice",
        "first_name": "Alice",
        "last_name": "O'Neil",
        "email": "alice@example.org",
        "repo": "thesis",
    }
    script = ac.render_user_data(row)
    words = shlex.split(next(line for line in script.splitlines() if "user.name" in line))
    assert words[-1] == "Alice O'Neil"
    with pytest.raises(ValueError, match="no e-mail"):
        ac.render_user_data({**row, "email": ""})
    with pytest.raises(ValueError):
        ac.render_user_data({**row, "slug": "bad slug"})


# ------------------------------------------------------------------------------ security group


def test_validate_security_group():
    ac.validate_security_group(GOOD_SG)
    with pytest.raises(ValueError, match="default"):
        ac.validate_security_group({"GroupId": "sg-d", "GroupName": "default", "IpPermissions": []})
    with pytest.raises(ValueError, match="no inbound rule"):
        ac.validate_security_group({"GroupId": "sg-e", "GroupName": "empty", "IpPermissions": []})
    wide = {**GOOD_SG, "IpPermissions": [{"IpProtocol": "-1"}]}
    with pytest.raises(ValueError, match="more than TCP 22"):
        ac.validate_security_group(wide)
    extra = {
        **GOOD_SG,
        "IpPermissions": GOOD_SG["IpPermissions"]
        + [{"IpProtocol": "tcp", "FromPort": 80, "ToPort": 80}],
    }
    with pytest.raises(ValueError, match="80-80"):
        ac.validate_security_group(extra)


def test_main_requires_and_checks_the_security_group(tmp_path, capsys, monkeypatch):
    path = tmp_path / "roster.csv"
    path.write_text(ROSTER)
    with pytest.raises(SystemExit):
        with_scope(launch.main, ["--roster", str(path), "--ami", "ami-1", "--dry-run"])
    assert "--security-group-id" in capsys.readouterr().err
    bad = FakeEc2()
    bad.security_groups["sg-default"] = {"GroupId": "sg-default", "GroupName": "default"}
    monkeypatch.setattr(launch, "Ec2", lambda region: bad)
    rc = with_scope(
        launch.main, ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-default"]
    )
    assert rc == 1 and "default security group" in capsys.readouterr().err
    assert not any(c[0] == "run_instance" for c in bad.calls)
    rc = with_scope(
        launch.main, ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-missing"]
    )
    assert rc == 1 and "not found" in capsys.readouterr().err


# ------------------------------------------------------------------------------------- launch


def test_the_root_is_80_gb_or_an_older_images_own():
    """#998: 80 GB (`ROOT_GB`), the image's and the cost estimate's too; an image built before
    it, whose snapshot is 100 GB, launches with its own, since EC2 refuses a smaller volume."""
    from zab.admin import costs

    assert ac.ROOT_GB == costs.VOLUME_GB == 80
    log: list[str] = []
    ec2 = FakeEc2()
    assert launch.root_gb(ec2, "ami-123", log.append) == 80 and not log
    for size in (30, 80):
        ec2.image_gb = size
        assert launch.root_gb(ec2, "ami-123", log.append) == 80 and not log
    ec2.image_gb = 100
    assert launch.root_gb(ec2, "ami-123", log.append) == 100
    assert log == ["image ami-123: its root is 100 GB, so each VM's is too, not 80 GB"]

    class Unread(FakeEc2):
        def image_root_gb(self, image_id):
            raise RuntimeError("InvalidAMIID.NotFound")

    assert launch.root_gb(Unread(), "ami-9", log.append) == 80
    assert log[-1] == "image ami-9: its root's size not read (RuntimeError): 80 GB"
    rows = [{"slug": "alice", "email": "a@example.org"}]
    ec2.image_gb = 100
    launch.launch(rows, ec2, opts(), log=log.append, ssh_ready=lambda ip: True)
    (params,) = [c[1] for c in ec2.calls if c[0] == "run_instance"]
    assert params["BlockDeviceMappings"][0]["Ebs"]["VolumeSize"] == 100


def test_an_images_root_is_its_root_devices_snapshot():
    class Client:
        def describe_images(self, ImageIds):
            root = {"DeviceName": "/dev/sda1", "Ebs": {"VolumeSize": 100, "SnapshotId": "s"}}
            other = {"DeviceName": "/dev/sdb", "Ebs": {"VolumeSize": 500}}
            return {"Images": [{"RootDeviceName": "/dev/sda1",
                                "BlockDeviceMappings": [other, root]}]}  # fmt: skip

    ec2 = object.__new__(ac.Ec2)
    ec2._ec2 = Client()
    assert ec2.image_root_gb("ami-1") == 100
    ec2._ec2.describe_images = lambda ImageIds: {"Images": []}
    assert ec2.image_root_gb("ami-1") is None


def test_the_root_is_initialized_at_the_launch_rate():
    """#1007: every VM launched, a spare too, asks EBS for 200 MiB/s by default; `--init-rate 0`
    leaves the parameter out (EBS's default rate), and the output names the rate."""
    assert ac.INIT_RATE == 200
    key = "VolumeInitializationRate"
    assert ac.init_rate_params(200) == {key: 200} and ac.init_rate_params(0) == {}
    for bad in (-1, 1, 99, 301, True, "200", 200.0):
        with pytest.raises(ValueError, match="0, or 100 to 300 MiB/s"):
            ac.init_rate_params(bad)
    for rate, want in ((None, {key: 200}), (300, {key: 300}), (0, {})):
        ec2, log, summary = FakeEc2(), [], launch.Summary()
        kw = {} if rate is None else {"init_rate": rate}
        launch.launch([fresh_row()], ec2, opts(spares=1, **kw), log=log.append,
                      ssh_ready=lambda ip: True, summary=summary,
                      spares=ac.spare_rows(1))  # fmt: skip
        mappings = [c[1]["BlockDeviceMappings"] for c in ec2.calls if c[0] == "run_instance"]
        assert len(mappings) == 2  # the row's and the spare's
        for (mapping,) in mappings:
            assert {k: v for k, v in mapping["Ebs"].items() if k == key} == want
        said = "200 MiB/s" if rate is None else ac.init_rate_text(rate)
        assert sum(f"volume initialization {said}; waiting" in line for line in log) == 2
        assert f"  volume initialization: {said}\n" in summary.text() + "\n"
    assert "EBS's default" in ac.init_rate_text(0)
    assert "volume initialization" not in launch.Summary().text()  # nothing launched


def test_main_refuses_an_init_rate_outside_ebss_range(tmp_path, capsys, monkeypatch):
    path = tmp_path / "roster.csv"
    path.write_text(ROSTER)
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    base = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
    assert with_scope(launch.main, [*base, "--init-rate", "50"]) == 1
    assert "--init-rate: 0, or 100 to 300 MiB/s, got 50" in capsys.readouterr().err
    assert ec2.calls == []  # before any AWS call
    rc = with_scope(launch.main, [*base, "--init-rate", "300", "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0 and "volume initialization 300 MiB/s" in out


def test_botocore_takes_the_rate_in_both_calls():
    """The installed botocore's EC2 model has `VolumeInitializationRate` in RunInstances' EBS
    mapping and in CreateVolume (#999), and accepts launch.py's parameters as they are."""
    session = pytest.importorskip("botocore.session")
    validate = pytest.importorskip("botocore.validate")
    model = session.get_session().get_service_model("ec2")
    params = launch.instance_params(fresh_row(), opts(init_rate=300))
    params["MinCount"] = params["MaxCount"] = 1  # Ec2.run_instance's
    checks = [("RunInstances", params),
              ("CreateVolume", {"AvailabilityZone": "us-east-2a", "SnapshotId": "snap-1",
                                **ac.init_rate_params(200)})]  # fmt: skip
    for operation, given in checks:
        shape = model.operation_model(operation).input_shape
        report = validate.ParamValidator().validate(given, shape)
        assert not report.has_errors(), report.generate_report()


def test_launch_is_idempotent_and_fills_the_roster(tmp_path):
    path = tmp_path / "roster.csv"
    path.write_text(ROSTER)
    rows = ac.read_roster(str(path))
    ec2 = FakeEc2()
    log: list[str] = []
    summary = launch.Summary()
    out = launch.launch(
        rows,
        ec2,
        opts(),
        log=log.append,
        ssh_ready=lambda ip: True,
        summary=summary,
    )
    # #917: each VM's address is the one AWS assigned it, and its instance names it
    assert [(r["ip"], r["instance"]) for r in out] == [
        ("203.0.113.1", "i-00000001"), ("203.0.113.2", "i-00000002"),
    ]  # fmt: skip
    assert [r["host"] for r in out] == ["ws-alice", "ws-bob-2"]
    assert summary.launched == ["alice", "bob-2"] and not summary.failed
    run_calls = [c for c in ec2.calls if c[0] == "run_instance"]
    assert len(run_calls) == 2
    params = run_calls[0][1]
    assert params["ImageId"] == "ami-123" and params["InstanceType"] == "m7a.2xlarge"
    assert params["MetadataOptions"]["HttpTokens"] == "required"
    assert "IamInstanceProfile" not in params
    ebs = params["BlockDeviceMappings"][0]["Ebs"]
    assert (ebs["VolumeSize"], ebs["VolumeType"], ebs["DeleteOnTermination"]) == (80, "gp3", True)
    tags = ac.tags_of({"Tags": params["TagSpecifications"][0]["Tags"]})
    assert tags == {"Name": "ws-alice", "workshop": "nt-agents-2026", "participant": "alice"}
    assert params["KeyName"] == "drew" and "SecurityGroupIds" not in params
    assert params["NetworkInterfaces"] == [{  # an address AWS assigns, never an Elastic IP
        "DeviceIndex": 0, "AssociatePublicIpAddress": True, "DeleteOnTermination": True,
        "Groups": ["sg-1"],
    }]  # fmt: skip
    assert "ssh-import-id" not in params["UserData"]
    assert "user.email alice@example.org\n" in params["UserData"]
    assert not any(c[0] in ("allocate_address", "associate_address") for c in ec2.calls)
    # second run: both exist with their addresses; nothing launched or allocated
    ec2.calls.clear()
    summary = launch.Summary()
    launch.launch(
        out,
        ec2,
        opts(),
        log=log.append,
        ssh_ready=lambda ip: True,
        summary=summary,
    )
    kinds = [c[0] for c in ec2.calls]
    assert not any(k in ("run_instance", "allocate_address", "associate_address") for k in kinds)
    assert summary.existing == ["alice", "bob-2"]
    assert [r["ip"] for r in out] == ["203.0.113.1", "203.0.113.2"]
    # stopped since, with no address: the one each had stays, and so does its instance
    for inst in ec2.instances.values():
        inst["State"]["Name"] = "stopped"
        del inst["PublicIpAddress"]
    launch.launch(out, ec2, opts(), log=log.append, ssh_ready=lambda ip: True)
    assert [(r["ip"], r["instance"]) for r in out] == [
        ("203.0.113.1", "i-00000001"), ("203.0.113.2", "i-00000002"),
    ]  # fmt: skip


def test_an_edited_slug_names_the_previous_vm():
    """PM follow-up on #53: `host` names the VM of the slug as of the last run; a slug corrected
    in the roster afterwards gets a new VM, and the old one is named for teardown."""
    ec2 = FakeEc2()
    existing_instance(ec2, "alcie")  # the mistyped slug's VM, to be torn down separately
    row = {**fresh_row(), "host": "ws-alcie"}
    summary = launch.Summary()
    launch.launch([row], ec2, opts(), log=quiet, ssh_ready=lambda ip: True, summary=summary)
    assert row["host"] == "ws-alice" and summary.launched == ["alice"]
    assert ac.tags_of(ec2.instances["i-00000002"])["participant"] == "alice"
    assert summary.old_vms == {"alice": "alcie"}
    assert "previous name 'alcie' may still have a VM (none after a dry run)" in summary.text()
    assert "teardown.py --only alcie --dry-run" in summary.text()


def test_errors_are_per_row_and_summarized():
    """A row without an e-mail (git's identity, issue #36) fails on its own; the others launch."""
    rows = [
        fresh_row(),
        {**fresh_row(), "slug": "bob-2", "email": ""},
        {**fresh_row(), "slug": "carol", "email": "carol@example.org"},
    ]
    ec2 = FakeEc2()
    log: list[str] = []
    summary = launch.Summary()
    launch.launch(rows, ec2, opts(), log=log.append, ssh_ready=lambda ip: True, summary=summary)
    assert summary.launched == ["alice", "carol"]
    assert list(summary.failed) == ["bob-2"] and "no e-mail" in summary.failed["bob-2"]
    assert rows[2]["ip"] and not rows[1]["ip"]
    assert sum(1 for c in ec2.calls if c[0] == "run_instance") == 2
    assert any(line.startswith("[bob-2] ERROR") for line in log)
    text = summary.text()
    assert "launched 2, existing 0, skipped 0, failed 1" in text and "FAILED bob-2" in text


def test_spares_launch_without_key_import_and_are_idempotent():
    ec2 = FakeEc2()
    spares = ac.spare_rows(2)
    summary = launch.Summary()
    launch.launch(
        [],
        ec2,
        opts(spares=2),
        log=quiet,
        ssh_ready=lambda ip: True,
        summary=summary,
        spares=spares,
    )
    runs = [c for c in ec2.calls if c[0] == "run_instance"]
    assert len(runs) == 2 and summary.launched == ["zab-spare-1", "zab-spare-2"]
    for call, name in zip(runs, ("zab-spare-1", "zab-spare-2"), strict=True):
        tags = ac.tags_of({"Tags": call[1]["TagSpecifications"][0]["Tags"]})
        assert tags == {"Name": f"ws-{name}", "workshop": "nt-agents-2026", "participant": name}
        assert "ssh-import-id" not in call[1]["UserData"]
    assert all(s["ip"] for s in spares)
    assert "spare" in ac.ssh_config_snippet(spares[0])
    ec2.calls.clear()
    launch.launch(
        [],
        ec2,
        opts(spares=2),
        log=quiet,
        ssh_ready=lambda ip: True,
        spares=ac.spare_rows(2),
    )
    assert not any(c[0] == "run_instance" for c in ec2.calls)


def existing_instance(ec2: FakeEc2, name: str) -> str:
    tags = ac.tag_list(launch.participant_tags(name, FLEET_SCOPE))
    iid = ec2.run_instance(TagSpecifications=[{"ResourceType": "instance", "Tags": tags}])
    ec2.calls.clear()
    return iid


def test_a_rerun_records_an_existing_vms_address_and_never_allocates_one():
    """#917: a run that died after run_instances is completed on rerun by reading the VM's
    address and recording its instance; no Elastic IP is allocated or associated any more, not
    even a tagged one left free by an older run. A VM launched before #917 keeps its Elastic IP,
    and its row, named by that address, its pin there until `scan_hosts.py --rekey`."""
    kw = {"log": quiet, "ssh_ready": lambda ip: True}
    ec2 = FakeEc2()
    iid = existing_instance(ec2, "alice")
    ec2.allocate_address(ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE)))  # free
    ec2.calls.clear()
    out = launch.launch([fresh_row()], ec2, opts(), **kw)
    kinds = [c[0] for c in ec2.calls]
    assert not set(kinds) & {"run_instance", "allocate_address", "associate_address"}
    assert (out[0]["ip"], out[0]["instance"], out[0]["host"]) == ("203.0.113.1", iid, "ws-alice")
    # its dry run: queries only
    ec2.calls.clear()
    out = launch.launch([fresh_row()], ec2, opts(dry_run=True), **kw)
    assert all(c[0] in ("find_instances", "find_addresses", "console_output") for c in ec2.calls)
    # a VM with its Elastic IP, launched before #917: that address, and no instance recorded
    ec2 = FakeEc2()
    iid = existing_instance(ec2, "alice")
    aid = ec2.allocate_address(ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE)))
    ec2.associate_address(aid, iid)
    ec2.instances[iid]["State"]["Name"] = "stopped"
    del ec2.instances[iid]["PublicIpAddress"]
    row = {**fresh_row(), "ip": "203.0.113.2", "host": "ws-alice", "host_keys": "SHA256:x"}
    out = launch.launch([row], ec2, opts(), **kw)
    assert (out[0]["ip"], out[0].get("instance", "")) == ("203.0.113.2", "")


def test_a_row_named_by_its_instance_never_keeps_another_rows_elastic_ip():
    """Codex round 3 on #1327: alice's row, named by its instance, kept the address its VM had,
    which is bob's Elastic IP now; bob's row, launched before #917, is named by it. A roster in
    which a row named by an address shares it is refused (`check_duplicates`): a run of bob's
    row clears alice's `ip`, and keeps her `instance`. Two rows named by their instances may
    share one, and keep it."""
    kw = {"log": quiet, "ssh_ready": lambda ip: True}
    ec2 = FakeEc2()
    bob = existing_instance(ec2, "bob")
    aid = ec2.allocate_address(ac.tag_list(launch.participant_tags("bob", FLEET_SCOPE)))
    eip = ec2.associate_address(aid, bob)
    rows = [{**fresh_row(), "slug": "bob", "github": "bob", "email": "bob@example.org",
             "ip": eip, "host": "ws-bob", "host_keys": "SHA256:b"},
            {**fresh_row(), "slug": "alice", "ip": eip, "host": "ws-alice",
             "instance": "i-0alice", "host_keys": "SHA256:a"}]  # fmt: skip
    summary = launch.Summary()
    launch.launch(rows, ec2, opts(only="bob"), summary=summary, **kw)
    assert (rows[1]["ip"], rows[1]["instance"]) == ("", "i-0alice") and rows[0]["ip"] == eip
    assert summary.cleared == {"alice": eip}
    import admin_common  # as #604's test below does

    admin_common.check_duplicates(rows)
    # bob's row named by its instance too: alice's former address stays hers
    rows = [{**rows[0], "instance": bob}, {**rows[1], "ip": eip}]
    summary = launch.Summary()
    launch.launch(rows, ec2, opts(only="bob"), summary=summary, **kw)
    assert rows[1]["ip"] == eip and not summary.cleared


def test_a_row_that_names_another_instance_is_left_alone():
    """#917: alice's row names the spare she was given by hand (ORGANIZERS §7.2), while her
    broken VM is still tagged with her name: the row is left as it is, and said. Of two VMs
    tagged as hers, the one her row names is hers, whatever EC2's order (#1405)."""
    ec2 = FakeEc2()
    broken, spare = existing_instance(ec2, "alice"), existing_instance(ec2, "zab-spare-1")
    row = {**fresh_row(), "ip": "198.51.100.9", "host": "ws-alice", "instance": spare}
    summary = run_launch([row], ec2)
    assert (row["ip"], row["instance"]) == ("198.51.100.9", spare) and not summary.existing
    assert summary.held == {
        "alice": f"its instance {spare} is a live VM tagged participant=zab-spare-1 (a hand-over "
        f"by hand?), and {broken} is tagged participant=alice: left alone, no new VM; check"
    }
    row["instance"] = second = existing_instance(ec2, "alice")
    summary = run_launch([row], ec2)
    assert summary.existing == ["alice"] and row["instance"] == second and not summary.held


@pytest.mark.parametrize("own", [True, False])
def test_a_row_naming_another_participants_vm_fails(own):
    """#1405: alice's row names bob's live VM, which no hand-over leaves so: a failed row, with
    the tag, whether or not a VM carries hers. Nothing is launched and no cell changed."""
    ec2 = FakeEc2()
    bob = existing_instance(ec2, "bob")
    said = f" ({existing_instance(ec2, 'alice')} is tagged participant=alice)" if own else ""
    row = {**fresh_row(), "ip": "198.51.100.9", "host": "ws-alice", "instance": bob}
    before = dict(row)
    summary = run_launch([row], ec2, region="us-west-2")
    assert summary.failed == {
        "alice": f"its instance {bob} is a live VM tagged participant=bob, not alice: left alone, "
        f"no new VM; correct the wrong one, its `instance` in the roster or that VM's tag{said}"
    }
    assert row == before and not summary.held and not summary.launched


def test_a_row_whose_instance_is_gone_says_every_cell_to_clear(tmp_path, monkeypatch, capsys):
    """#1405: a row with its `host`, `ip` and `instance`, whose VM was terminated. The advice
    named `host` and `ip` first, and the next run failed the row for its `instance`. Now one line
    names the three, and the run after launches."""
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    monkeypatch.setattr(launch, "wait_for_ssh", lambda ip, **kw: True)
    iid = existing_instance(ec2, "alice")
    ec2.instances[iid]["State"] = {"Name": "terminated"}
    path = tmp_path / "roster.csv"
    head = "slug,first_name,last_name,email,host,ip,instance,region\n"
    text = f"{head}alice,Alice,Smith,a@example.org,ws-alice,198.51.100.9,{iid},us-west-2\n"
    path.write_text(text)
    argv = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
    assert with_scope(launch.main, argv) == 1 and path.read_text() == text
    assert (
        f"FAILED alice: its instance {iid} is no live VM of the workshop's scope in us-west-2: "
        "left alone, no new VM; if it is in another region, run launch.py there; if it is gone, "
        "clear the row's `host`, `ip` and `instance`, and the next run launches one\n"
    ) in capsys.readouterr().out
    path.write_text(f"{head}alice,Alice,Smith,a@example.org,,,,us-west-2\n")
    assert with_scope(launch.main, argv) == 0
    row = ac.read_roster(str(path))[0]
    assert row["host"] == "ws-alice" and row["instance"] not in ("", iid)


def test_a_row_whose_vm_has_another_elastic_ip_fails():
    """The maintainer's Q34 (#1405): alice's row, launched before #917, names her VM by its
    Elastic IP, and the VM tagged as hers has another: a broken one replaced by hand, say, which
    the row would be pointed back at. The row fails, unchanged. A VM that has the row's address
    among several is hers still."""
    ec2 = FakeEc2()
    iid = existing_instance(ec2, "alice")
    mine = ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE))
    other = ec2.associate_address(ec2.allocate_address(mine), iid)
    row = {**fresh_row(), "ip": "198.51.100.9", "host": "ws-alice"}
    before = dict(row)
    summary = run_launch([row], ec2)
    assert row == before and not summary.existing and not summary.addresses
    assert summary.failed == {
        "alice": f"its Elastic IP is 198.51.100.9, but {iid}, tagged participant=alice, has "
        f"{other}: left alone; check which VM is its own (a broken one replaced by hand keeps the "
        "tag), and put that VM's ID in its `instance`, then scan_hosts.py with --region and "
        "--scope-tag"
    }
    row["ip"] = ec2.associate_address(ec2.allocate_address(mine), iid)
    summary = run_launch([row], ec2)
    assert summary.existing == ["alice"] and summary.addresses == {"alice": row["ip"]} != other


@pytest.mark.parametrize("last", [False, True])
def test_a_row_whose_address_went_to_another_rows_vm_fails_in_either_order(last):
    """Codex round 2 on #1731: bob's VM has the address alice's row kept, so her `ip` is cleared,
    before her turn or after it. In both, her row fails, and takes no VM on its tag alone."""
    ec2 = FakeEc2()
    old, theirs = existing_instance(ec2, "alice"), existing_instance(ec2, "bob")
    at = {iid: ec2.associate_address(
        ec2.allocate_address(ac.tag_list(launch.participant_tags(name, FLEET_SCOPE))), iid)
        for iid, name in ((old, "alice"), (theirs, "bob"))}  # fmt: skip
    alice = {**fresh_row(), "ip": at[theirs], "host": "ws-alice"}
    bob = {**fresh_row(), "slug": "bob", "instance": theirs, "host": "ws-bob"}
    summary = run_launch([bob, alice] if last else [alice, bob], ec2)
    assert summary.failed["alice"].startswith(
        f"its Elastic IP is {at[theirs]}, but {old}, tagged participant=alice, has {at[old]}: "
    )
    assert (alice["ip"], alice.get("instance") or "", bob["ip"]) == ("", "", at[theirs])
    assert summary.existing == ["bob"]


def test_a_free_elastic_ip_of_the_scope_is_listed_with_its_release(tmp_path, monkeypatch, capsys):
    """#1405: an Elastic IP tagged as a row's or a spare's that is on nothing costs money, and
    nothing said so since #917. Each is listed with the command that releases it, by its ID;
    nothing is associated or released. One in use, on a VM or on an interface, isn't listed, nor
    one without a participant's tag. A read that fails is said, and the launch goes on."""
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "_DryRunEc2", lambda region: ec2)
    iid = existing_instance(ec2, "alice")

    def address(name, **on):
        aid = ec2.allocate_address(ac.tag_list(launch.participant_tags(name, FLEET_SCOPE)))
        ec2.addresses[aid].update(on)
        return aid, ec2.addresses[aid]["PublicIp"]

    free = [address("alice"), address("zab-spare-1")]
    address("alice", InstanceId=iid)
    address("bob", NetworkInterfaceId="eni-1")
    address("", Tags=ac.tag_list(FLEET_SCOPE))
    ec2.calls.clear()
    path = tmp_path / "roster.csv"
    path.write_text("slug,first_name,last_name,email\nalice,Alice,Smith,a@example.org\n")
    argv = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1", "--dry-run"]
    assert with_scope(launch.main, argv) == 0
    out = capsys.readouterr().out
    assert [line for line in out.splitlines() if "free Elastic IP" in line] == [
        f"  free Elastic IP {ip}, tagged participant={name}, on no VM: it costs money until a "
        "deployer releases it: aws ec2 release-address --region us-west-2 --allocation-id " + aid
        for (aid, ip), name in zip(free, ("alice", "zab-spare-1"), strict=True)
    ]
    reads = {"find_instances", "find_addresses", "describe_security_group"}
    assert {c[0] for c in ec2.calls} <= reads
    real = ec2.find_addresses
    monkeypatch.setattr(ec2, "find_addresses", lambda tags: (
        real(tags) if "participant" in tags else (_ for _ in ()).throw(RuntimeError("throttled"))
    ))  # fmt: skip
    assert with_scope(launch.main, argv) == 0
    assert "  free Elastic IPs: not read (RuntimeError: throttled)\n" in capsys.readouterr().out


def test_a_row_named_by_an_elastic_ip_its_vm_has_lost_is_left_alone():
    """Codex round 2 on #1327: alice's row, launched before #917, names her VM by its Elastic
    IP, which the VM no longer has: the address it has now is AWS's, another at each start,
    never recorded as hers. The row is left as it is, and said, with the repair."""
    ec2 = FakeEc2()
    iid = existing_instance(ec2, "alice")  # no Elastic IP: AWS's address
    row = {**fresh_row(), "ip": "198.51.100.9", "host": "ws-alice"}
    summary = launch.Summary()
    launch.launch([row], ec2, opts(), log=quiet, ssh_ready=lambda ip: True, summary=summary)
    assert (row["ip"], row.get("instance", "")) == ("198.51.100.9", "") and not summary.existing
    # a failed row (Codex round 3): the bot's chain stops before scanning at its old address
    assert summary.failed == {"alice": (
        f"its Elastic IP 198.51.100.9 is no longer on its VM {iid}: left alone; put {iid} in "
        "its `instance`, then scan_hosts.py with --region and --scope-tag"
    )}  # fmt: skip
    assert not any(c[0] == "run_instance" for c in ec2.calls)


def test_launch_only_and_dry_run(tmp_path):
    path = tmp_path / "roster.csv"
    path.write_text(ROSTER)
    rows = ac.read_roster(str(path))
    ec2 = FakeEc2()
    log: list[str] = []
    launch.launch(
        rows,
        ec2,
        opts(only="bob-2", dry_run=True),
        log=log.append,
        ssh_ready=lambda ip: True,
    )
    assert all(c[0] in ("find_instances", "find_addresses") for c in ec2.calls)
    assert any("would run_instances" in line and "ws-bob-2" in line for line in log)
    assert not any("alice" in line for line in log)


def test_main_dry_run_needs_no_boto3_and_no_network(tmp_path, capsys, monkeypatch):
    path = tmp_path / "roster.csv"
    path.write_text(ROSTER)

    def no_network(*a, **k):
        raise AssertionError("the offline test must not reach the network")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    monkeypatch.setitem(sys.modules, "boto3", None)  # importing boto3 raises ImportError
    rc = with_scope(
        launch.main,
        [
            "--roster",
            str(path),
            "--ami",
            "ami-1",
            "--security-group-id",
            "sg-1",
            "--dry-run",
            "--spares",
            "1",
        ],
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "GitHub" not in out
    assert "would run_instances" in out and "ws-zab-spare-1" in out
    assert "not checked" in out  # the security group cannot be inspected without boto3
    again = ac.read_roster(str(path))
    assert again[0]["github_id"] == "" and again[1]["github_id"] == "4242"  # left as they were
    # a dry run records nothing, so the roster is not even rewritten (PM, Mon 22:30)
    assert path.read_text() == ROSTER and not (tmp_path / "roster.csv.bak").exists()
    assert "launched 3, existing 0" in out


@pytest.mark.parametrize("cell", ["i-0123", "i-0123456789ABCDEF0", "i-0a0a0a0a*", "0a0a0a0a"])
def test_a_mistyped_instance_refuses_the_roster_naming_its_row(tmp_path, cell):
    """Codex round 8 on #1322: a row's `instance` names its VM to every script; a cell that
    isn't an EC2 instance ID (`i-` and 8 or 17 lower-case hex digits) would leave the row out of
    every read, and the roster judged as naming no VM by its instance. Every script reads it
    through `read_roster`, which refuses it, naming the row; an upload's is the current
    roster's (`instances=False`)."""
    path = tmp_path / "roster.csv"
    path.write_text(f"slug,ip,instance\nalice,198.51.100.9,i-0a0a0a0a\nbob,,{cell}\n")
    with pytest.raises(ValueError, match=f"invalid instance '{re.escape(cell)}' for bob"):
        ac.read_roster(str(path))
    assert [r["instance"] for r in ac.read_roster(str(path), instances=False)][1] == cell
    path.write_text("slug,ip,instance\nalice,198.51.100.9,i-0a0a0a0a\nbob,,i-0123456789abcdef0\n")
    assert len(ac.read_roster(str(path))) == 2
    path.write_text("slug,ip,instance\nalice,198.51.100.9,i-0a0a0a0a\nbob,,i-0a0a0a0a\n")
    with pytest.raises(ValueError, match="duplicate instance 'i-0a0a0a0a'"):
        ac.read_roster(str(path))  # one VM, one row: every script, as `admin_common`'s


@pytest.mark.parametrize(
    ("alice", "bob", "refused"),
    [("", "", True), ("i-0a0a0a0a", "", True), ("", "i-0b0b0b0b", True),
     ("i-0a0a0a0a", "i-0b0b0b0b", False)],
)  # fmt: skip
def test_two_rows_at_one_ip_refuse_the_roster_unless_each_has_an_instance(
    tmp_path, alice, bob, refused
):
    """#1406, item 4 (README §4): `read_roster` took two rows at one `ip`, and `named_vms` kept
    the last, so that grow_disk.py grew one row's VM and never saw the other. Refused as
    `admin_common.load_roster` refuses it, with its words. Three readers take it still, by
    `ips=False`: launch.py, which mends it, a write at a run's end, and a read of another
    workshop's people; and an upload, whose `ip` the import ignores (`instances=False`)."""
    import admin_common

    path = tmp_path / "roster.csv"
    path.write_text(f"slug,ip,instance\nalice,198.51.100.9,{alice}\nbob,198.51.100.9,{bob}\n")
    rows = ac.read_roster(str(path), ips=False)
    assert len(rows) == 2 and ac.read_roster(str(path), instances=False) == rows
    if not refused:
        assert ac.read_roster(str(path)) == rows
        return
    said = "duplicate ip '198.51.100.9': rows alice and bob" + admin_common.STALE_IP
    for read in (ac.read_roster, lambda _: admin_common.check_duplicates(rows)):
        with pytest.raises(ValueError) as exc:
            read(str(path))
        assert str(exc.value) == said
    assert ac.merge_roster_changes(str(path), {"bob": {"region": "us-west-2"}}) == []
    kept = ac.read_roster(str(path), ips=False)
    assert [(r["ip"], r["region"]) for r in kept] == [
        ("198.51.100.9", ""), ("198.51.100.9", "us-west-2")]  # fmt: skip


def test_a_row_without_a_name_holds_its_ip_too(tmp_path):
    """Codex on #1733: a row whose name was deleted by hand was passed over here, so that `!start`
    took a roster that every admin script refuses."""
    import admin_common

    path = tmp_path / "roster.csv"
    path.write_text("slug,ip\nalice,198.51.100.9\n,198.51.100.9\n")
    rows = ac.read_roster(str(path), ips=False)
    for read in (ac.read_roster, lambda _: admin_common.check_duplicates(rows)):
        with pytest.raises(ValueError) as exc:
            read(str(path))
        assert str(exc.value) == (
            "duplicate ip '198.51.100.9': rows alice and ?" + admin_common.STALE_IP
        )


@pytest.mark.parametrize("second", ["merge_roster_changes", "zulip_provision.py"])
def test_two_writers_of_the_roster_at_once_keep_both_updates(tmp_path, monkeypatch, second):
    """#1406, item 1: every script re-reads the roster just before it writes, but two run by hand
    at once could both read before either wrote, and the later write dropped the other's cells.
    Here the first writer holds its write back until the second has read, or for 0.3 s, which it
    takes when the second waits for the lock: without the lock, alice's `ip` is lost."""
    import zulip_provision

    path = tmp_path / "roster.csv"
    path.write_text("slug,ip,zulip_user_id\nalice,,\nbob,,\n")
    other_read, write, read = threading.Event(), ac.write_roster, ac.read_roster

    def held_back(*args):
        if threading.current_thread() is not other:
            other.start()
            other_read.wait(0.3)
        write(*args)

    def reading(*args, **kw):
        rows = read(*args, **kw)
        if threading.current_thread() is other:
            other_read.set()
        return rows

    def bob():
        if second == "zulip_provision.py":
            zulip_provision.merge_roster(str(path), [{"slug": "bob", "zulip_user_id": "102"}])
        else:
            ac.merge_roster_changes(str(path), {"bob": {"zulip_user_id": "102"}})

    other = threading.Thread(target=bob, daemon=True)
    for module in (ac, zulip_provision):
        monkeypatch.setattr(module, "write_roster", held_back)
        monkeypatch.setattr(module, "read_roster", reading)
    ac.merge_roster_changes(str(path), {"alice": {"ip": "203.0.113.1"}})
    other.join(10)
    assert not other.is_alive()
    assert [(r["ip"], r["zulip_user_id"]) for r in read(str(path))] == [
        ("203.0.113.1", ""), ("", "102")]  # fmt: skip
    assert sorted(p.name for p in tmp_path.iterdir()) == ["roster.csv", "roster.csv.bak"]


@pytest.mark.parametrize("path", ["roster.csv", "link/../roster.csv"])
def test_the_rosters_lock_is_on_the_folder_the_file_is_in(tmp_path, monkeypatch, path):
    """Codex round 1 on #1735: `link` leads to a folder inside the roster's, so that the kernel
    finds the roster at `link/../roster.csv`, where `abspath` names another folder."""
    (tmp_path / "here" / "sub").mkdir(parents=True)
    (tmp_path / "link").symlink_to("here/sub")
    monkeypatch.chdir(tmp_path / "here" if path == "roster.csv" else tmp_path)
    folder = os.open(tmp_path / "here", os.O_RDONLY)
    with ac.roster_locked(path), pytest.raises(BlockingIOError):
        fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)  # released
    os.close(folder)


def test_two_rows_at_one_ip_never_stop_the_reads_that_must_go_on(tmp_path):
    """#1406: another workshop's roster with two rows at one `ip` stops no `!roster import`, `sync`
    or `add` of this one, which read its slugs and people; nor does such a roster lose what
    zulip_provision.py records in it at its end."""
    import roster_import
    import roster_sync
    import zulip_provision

    path = tmp_path / "roster.csv"
    head = "slug,email,ip,zulip_user_id\n"
    path.write_text(f"{head}alice,a@example.org,198.51.100.9,101\n"
                    "bob,b@example.org,198.51.100.9,102\n")  # fmt: skip
    other = [f"other={path}"]
    assert roster_import.taken_slugs("", other) == {"alice": "other", "bob": "other"}
    assert set(roster_import.taken_addresses(other)) == {"a@example.org", "b@example.org"}
    assert set(roster_sync.vms_elsewhere(other)) == {"101", "102"}
    found = roster_sync.row_elsewhere(other, "bob")
    assert found is not None and found[0] == "other"
    zulip_provision.merge_roster(str(path), [{"slug": "bob", "zulip_user_id": "103"}])
    assert [r["zulip_user_id"] for r in ac.read_roster(str(path), ips=False)] == ["101", "103"]


def test_launch_is_the_way_out_of_a_roster_with_two_rows_at_one_ip(tmp_path, monkeypatch, capsys):
    """#1406: the refusals name `launch.py --only <the row whose VM has it>`, which reads such a
    roster, and leaves one that every script reads again."""
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    ip = ec2.associate_address(
        ec2.allocate_address(ac.tag_list(launch.participant_tags("bob", FLEET_SCOPE))),
        existing_instance(ec2, "bob"),
    )
    path = tmp_path / "roster.csv"
    path.write_text(f"slug,email,host,ip,host_keys\nalice,a@example.org,ws-alice,{ip},\n"
                    f"bob,b@example.org,ws-bob,{ip},SHA256:b\n")  # fmt: skip
    argv = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
    assert with_scope(launch.main, [*argv, "--only", "bob"]) == 0
    assert [r["ip"] for r in ac.read_roster(str(path))] == ["", ip]
    assert not [c for c in ec2.calls if c[0] == "run_instance"]


def test_a_guarded_change_applies_whole_or_not_at_all(tmp_path):
    """Codex round 3 on #1322: `guard` holds a row's changes unless the file still has every
    value it names; the row is reported in `refused`, and the others' changes apply."""
    path = tmp_path / "roster.csv"
    path.write_text("slug,ip,instance\nalice,198.51.100.9,\nbob,203.0.113.6,\n")
    changes = {"alice": {"instance": "i-0a0a0a0a"}, "bob": {"instance": "i-0b0b0b0b"}}
    guard = {s: {"ip": ip, "instance": ""} for s, ip in (("alice", "203.0.113.5"),
                                                         ("bob", "203.0.113.6"))}  # fmt: skip
    refused: list[str] = []
    assert ac.merge_roster_changes(str(path), changes, guard=guard, refused=refused) == []
    assert refused == ["alice"]
    assert [r["instance"] for r in ac.read_roster(str(path))] == ["", "i-0b0b0b0b"]


def test_main_writes_the_roster_even_when_launch_blows_up(tmp_path, monkeypatch, capsys):
    path = tmp_path / "roster.csv"
    path.write_text(ROSTER)
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)

    def boom(rows, *a, **k):
        rows[0]["ip"] = "203.0.113.77"
        raise RuntimeError("AWS exploded")

    monkeypatch.setattr(launch, "launch", boom)
    with pytest.raises(RuntimeError):
        with_scope(
            launch.main, ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
        )
    assert ac.read_roster(str(path))[0]["ip"] == "203.0.113.77"


def test_main_exit_code_reflects_failures(tmp_path, monkeypatch, capsys):
    path = tmp_path / "roster.csv"
    path.write_text(ROSTER.replace("alice@example.org", ""))  # alice: no e-mail, fails
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    monkeypatch.setattr(launch, "wait_for_ssh", lambda ip: True)
    rc = with_scope(
        launch.main, ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
    )
    out = capsys.readouterr().out
    assert rc == 1 and "FAILED alice" in out and "Host ws-bob-2" in out
    assert ac.read_roster(str(path))[1]["ip"].startswith("203.0.113.")


def test_lookups_ignore_resources_of_another_workshop():
    """`participant=alice` from another event (or an untagged ws-alice) must not be adopted,
    nor its spare Elastic IP attached (codex round 3 on PR #19)."""
    ec2 = FakeEc2()
    other = ac.tag_list({"Name": "ws-alice", "workshop": "another-event", "participant": "alice"})
    untagged = ac.tag_list({"Name": "ws-alice"})
    ec2.run_instance(TagSpecifications=[{"ResourceType": "instance", "Tags": other}])
    ec2.run_instance(TagSpecifications=[{"ResourceType": "instance", "Tags": untagged}])
    spare = ec2.allocate_address(other)  # unassociated, tagged for the other event
    ec2.calls.clear()
    out = launch.launch([fresh_row()], ec2, opts(), log=quiet, ssh_ready=lambda ip: True)
    kinds = [c[0] for c in ec2.calls]
    assert kinds.count("run_instance") == 1, "a new instance for THIS workshop"
    assert "associate_address" not in kinds, "the other event's address is not attached"
    assert ec2.addresses[spare].get("InstanceId") is None
    assert out[0]["ip"] != ec2.addresses[spare]["PublicIp"]
    new = [i for i in ec2.instances.values() if ac.tags_of(i).get("workshop") == "nt-agents-2026"]
    assert len(new) == 1 and ac.tags_of(new[0])["participant"] == "alice"
    for call in ec2.calls:
        if call[0] in ("find_instances", "find_addresses"):
            assert call[1] == {"workshop": "nt-agents-2026", "participant": "alice"}


def test_tag_override_scopes_lookups_and_creation():
    ec2 = FakeEc2()
    existing = ac.tag_list(
        {"Name": "ws-alice", "workshop": "nt-agents-2026", "participant": "alice"}
    )
    ec2.run_instance(TagSpecifications=[{"ResourceType": "instance", "Tags": existing}])
    ec2.calls.clear()
    launch.launch(
        [fresh_row()],
        ec2,
        opts(tag="workshop=dry-run-2026"),
        log=quiet,
        ssh_ready=lambda ip: True,
    )
    run_calls = [c for c in ec2.calls if c[0] == "run_instance"]
    assert len(run_calls) == 1, "the main workshop's instance is out of scope"
    tags = ac.tags_of({"Tags": run_calls[0][1]["TagSpecifications"][0]["Tags"]})
    assert tags["workshop"] == "dry-run-2026"
    assert ec2.calls[0] == (
        "find_instances",
        {"workshop": "dry-run-2026", "participant": "alice"},
        launch.LIVE_STATES,
    )


#: Each script's arguments, complete but for the scope and the region
COMPLETE = {
    launch.main: ["--roster", "r.csv", "--ami", "ami-1", "--security-group-id", "sg-1"],
    teardown.main: [],
    protect.main: [],
}


@pytest.mark.parametrize(("missing", "kept"), [("--tag", "--region"), ("--region", "--tag")])
def test_the_scripts_share_one_scope_and_require_it_and_the_region(missing, kept, capsys):
    """#808: no default scope or region, which would name a deployment, and reach its VMs from
    a script run without them: each script stops at argparse, naming the one missing."""
    assert launch.parse_tags is teardown.parse_tags is protect.parse_tags is ac.parse_tags
    for specs in ("workshop=nt-agents-2026", ["workshop=nt-agents-2026"]):
        assert ac.parse_tags(specs) == {"workshop": "nt-agents-2026"}
    for specs in (None, []):
        with pytest.raises(ValueError, match="no scope: give the workshop's --tag"):
            ac.parse_tags(specs)
    given = {"--tag": "workshop=w", "--region": "us-east-2"}
    for main, argv in COMPLETE.items():
        with pytest.raises(SystemExit) as stop:
            main([*argv, kept, given[kept], "--dry-run"])
        assert stop.value.code == 2
        assert f"the following arguments are required: {missing}\n" in capsys.readouterr().err


# ------------------------------------------------- several scope tags (the test rig, issue #263)

RIG_TAGS = ["zab-role=test", "workshop=zab-test"]
RIG_SCOPE = {"zab-role": "test", "workshop": "zab-test"}


def test_parse_tags_repeatable_and_refusals():
    assert ac.parse_tags(RIG_TAGS) == RIG_SCOPE
    assert ac.parse_tags([*RIG_TAGS, "workshop=zab-test"]) == RIG_SCOPE  # same value twice: fine
    for bad in (
        ["workshop=a", "workshop=b"],  # one key, two values
        ["participant=alice"],  # set per participant
        ["Name=ws-x"],
        ["zab-role"],
    ):
        with pytest.raises(ValueError):
            ac.parse_tags(bad)
    with pytest.raises(ValueError):
        ac.scope_tags({})  # an empty scope would match everything
    assert ac.scope_tags(("workshop", "x")) == {"workshop": "x"}  # the old single-tag form
    assert ac.scope_text(RIG_SCOPE) == "zab-role=test, workshop=zab-test"
    assert ac.scope_label(("workshop", "nt-agents-2026")) == "nt-agents-2026"  # spares.json
    assert ac.scope_label(RIG_SCOPE) == "workshop=zab-test,zab-role=test"


def test_launch_with_two_scope_tags_tags_everything_and_looks_up_by_both():
    """The test VM (#263 setup step 3): every resource carries both tags, no termination
    protection, the fleet's type; a VM carrying only one of the tags is not adopted."""
    ec2 = FakeEc2()
    half = ac.tag_list({"Name": "ws-alice", "workshop": "zab-test", "participant": "alice"})
    ec2.run_instance(TagSpecifications=[{"ResourceType": "instance", "Tags": half}])
    ec2.calls.clear()
    launch.launch([fresh_row()], ec2, opts(tag=RIG_TAGS), log=quiet, ssh_ready=lambda ip: True)
    assert ec2.calls[0] == (
        "find_instances",
        {**RIG_SCOPE, "participant": "alice"},
        launch.LIVE_STATES,
    )
    (run,) = [c[1] for c in ec2.calls if c[0] == "run_instance"]
    want = {"Name": "ws-alice", **RIG_SCOPE, "participant": "alice"}
    for spec in run["TagSpecifications"]:
        assert ac.tags_of(spec) == want, spec["ResourceType"]
    assert "DisableApiTermination" not in run and run["InstanceType"] == "m7a.2xlarge"
    assert not any(c[0] == "allocate_address" for c in ec2.calls)  # #917: AWS's address
    # teardown and protect see the new VM only, never the half-tagged one
    instances, addresses, _ = teardown.plan(ec2, RIG_SCOPE, None)
    assert [i["InstanceId"] for i in instances] == ["i-00000002"] and not addresses
    log: list[str] = []
    assert protect.protect(ec2, RIG_SCOPE, dry_run=True, log=log.append) == 0
    assert [line.split()[1] for line in log[:-1]] == ["i-00000002"]
    assert protect.protect(ec2, RIG_SCOPE, only=["bob"], log=log.append) == 1
    assert log[-1] == "bob: no live instance with zab-role=test, workshop=zab-test"


def test_scripts_parse_repeated_tags(monkeypatch, tmp_path):
    seen = {}

    def fake_teardown(ec2, tag, **kw):
        seen["teardown"] = tag
        return 0

    def fake_protect(ec2, tag, **kw):
        seen["protect"] = tag
        return 0

    monkeypatch.setattr(teardown, "Ec2", lambda region: object())
    monkeypatch.setattr(teardown, "teardown", fake_teardown)
    monkeypatch.setattr(protect, "Ec2", lambda region: object())
    monkeypatch.setattr(protect, "protect", fake_protect)
    args = ["--tag", RIG_TAGS[0], "--tag", RIG_TAGS[1]]
    assert with_scope(teardown.main, args) == 0 and with_scope(protect.main, args) == 0
    assert seen == {"teardown": RIG_SCOPE, "protect": RIG_SCOPE}
    assert with_scope(teardown.main, ["--tag", "participant=x"]) == 1


class _Paginator:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **kw):
        return self.pages


class _Boto:
    """What boto3 answers, unfiltered: the real `Ec2` must still keep only fully tagged ones."""

    def __init__(self):
        both = [{"Key": "zab-role", "Value": "test"}, {"Key": "workshop", "Value": "zab-test"}]
        self.instances = [
            {"InstanceId": "i-both", "Tags": both},
            {"InstanceId": "i-one", "Tags": both[1:]},
        ]
        self.filters = []

    def get_paginator(self, name):
        return _Paginator([{"Reservations": [{"Instances": self.instances}]}])

    def describe_addresses(self, Filters):
        self.filters.append(Filters)
        return {"Addresses": [{"AllocationId": "a", "Tags": self.instances[1]["Tags"]}]}


def test_real_ec2_requires_every_tag():
    ec2 = object.__new__(ac.Ec2)
    ec2._ec2 = _Boto()
    found = ec2.find_instances(RIG_SCOPE, ("running",))
    assert [i["InstanceId"] for i in found] == ["i-both"]
    assert ec2.find_addresses(RIG_SCOPE) == []
    assert ec2._ec2.filters[0] == [
        {"Name": "tag:zab-role", "Values": ["test"]},
        {"Name": "tag:workshop", "Values": ["zab-test"]},
    ]
    # an instance's own, by its ID, shows the one that lacks a tag (#1522): its caller refuses it
    assert [a["AllocationId"] for a in ec2.addresses_on("i-one")] == ["a"]
    assert ec2._ec2.filters[1] == [{"Name": "instance-id", "Values": ["i-one"]}]
    for call in (lambda: ec2.find_instances({}, ("running",)), lambda: ec2.find_addresses({})):
        with pytest.raises(ValueError):
            call()


def test_ssh_from_restricts_the_security_group_sources():
    rule = {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22}
    one = {**GOOD_SG, "IpPermissions": [{**rule, "IpRanges": [{"CidrIp": "198.51.100.7/32"}]}]}
    ac.validate_security_group(one, ["198.51.100.7"])  # a bare address is its /32
    ac.validate_security_group(GOOD_SG)  # without --ssh-from, any source as before
    with pytest.raises(ValueError, match=r"0\.0\.0\.0/0"):
        ac.validate_security_group(GOOD_SG, ["198.51.100.7"])
    pairs = [{**one["IpPermissions"][0], "UserIdGroupPairs": [{"GroupId": "sg-9"}]}]
    other_group = {**one, "IpPermissions": pairs}
    with pytest.raises(ValueError, match="sg-9"):
        ac.validate_security_group(other_group, ["198.51.100.7/32"])
    with pytest.raises(ValueError):
        ac.parse_cidr("devbox")
    ec2 = FakeEc2()
    ec2.security_groups["sg-1"] = one
    log: list[str] = []
    launch.check_security_group(ec2, "sg-1", log.append, ssh_from=["198.51.100.7/32"])
    assert "from 198.51.100.7/32 only" in log[0]


def test_one_row_test_roster_launches_by_slug(tmp_path):
    """The rig's roster (`~/.config/zab/test-roster.csv`): one row, slug `zab-test`."""
    path = tmp_path / "test-roster.csv"
    path.write_text("slug,first_name,last_name,email\nzab-test,Zab,Tester,zab-tester@example.org\n")
    rows = ac.read_roster(str(path))
    ec2 = FakeEc2()
    launch.launch(
        rows, ec2, opts(tag=RIG_TAGS, only="zab-test"), log=quiet, ssh_ready=lambda ip: True
    )
    assert rows[0]["host"] == "ws-zab-test" and rows[0]["ip"].startswith("203.0.113.")
    (run,) = [c[1] for c in ec2.calls if c[0] == "run_instance"]
    assert ac.tags_of(run["TagSpecifications"][0])["participant"] == "zab-test"


def test_ssh_snippet():
    """Organizers only, as `ubuntu`: participants get no SSH (issue #36, Mon Oct 5)."""
    for row in (
        {"slug": "alice", "ip": "1.2.3.4"},
        {"slug": "alice", "github": "alice", "ip": "1.2.3.4"},
    ):
        assert (
            ac.ssh_config_snippet(row) == "Host ws-alice\n    HostName 1.2.3.4\n    User ubuntu\n"
        )


def test_wait_for_ssh_times_out_and_succeeds():
    clock = iter(range(0, 1000, 5))
    attempts = []
    slept: list[float] = []

    def connect(addr, timeout):
        attempts.append(addr)
        raise OSError("refused")

    assert (
        ac.wait_for_ssh(
            "1.2.3.4",
            timeout_s=20,
            connect=connect,
            sleep=slept.append,
            clock=lambda: next(clock),
        )
        is False
    )
    assert attempts and attempts[0] == ("1.2.3.4", 22)
    assert slept == [5.0] * len(attempts)  # 5 s between tries, never a busy loop

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    assert (
        ac.wait_for_ssh(
            "1.2.3.4",
            timeout_s=20,
            connect=lambda a, t: Conn(),
            sleep=lambda s: None,
            clock=lambda: 0,
        )
        is True
    )


# ----------------------------------------------------------------------------------- teardown


def populated() -> FakeEc2:
    ec2 = FakeEc2()
    for name in ("alice", "bob-2"):
        tags = ac.tag_list(
            {"Name": f"ws-{name}", "workshop": "nt-agents-2026", "participant": name}
        )
        iid = ec2.run_instance(TagSpecifications=[{"ResourceType": "instance", "Tags": tags}])
        aid = ec2.allocate_address(tags)
        ec2.associate_address(aid, iid)
    ec2.calls.clear()
    return ec2


def test_teardown_asks_then_terminates_and_releases():
    ec2 = populated()
    log: list[str] = []
    rc = teardown.teardown(
        ec2,
        ("workshop", "nt-agents-2026"),
        region="us-west-2",
        confirm=lambda q: "y",
        log=log.append,
    )
    assert rc == 0
    kinds = [c[0] for c in ec2.calls]
    assert kinds.count("terminate") == 1 and kinds.count("wait_terminated") == 1
    assert kinds.count("release_address") == 2
    assert all(i["State"]["Name"] == "shutting-down" for i in ec2.instances.values())
    assert not ec2.addresses


def test_teardown_declined_or_dry_run_changes_nothing():
    for kwargs in ({"confirm": lambda q: "n"}, {"dry_run": True}):
        ec2 = populated()
        log: list[str] = []
        rc = teardown.teardown(
            ec2, ("workshop", "nt-agents-2026"), region="us-west-2", log=log.append, **kwargs
        )
        assert rc == (2 if "confirm" in kwargs else 0)
        assert not any(c[0] in ("terminate", "release_address") for c in ec2.calls)
        assert len(ec2.addresses) == 2
        assert any("terminate i-00000001 ws-alice" in line for line in log)


def test_teardown_only_one_participant():
    ec2 = populated()
    rc = teardown.teardown(
        ec2, ("workshop", "nt-agents-2026"), region="us-west-2", only="bob-2", yes=True, log=quiet
    )
    assert rc == 0
    assert [c for c in ec2.calls if c[0] == "terminate"] == [("terminate", ["i-00000003"])]
    assert list(ec2.addresses) == ["eipalloc-0002"]


def test_teardown_nothing_matching():
    ec2 = FakeEc2()
    assert (
        teardown.teardown(ec2, ("workshop", "other"), region="us-west-2", yes=True, log=quiet) == 0
    )


@pytest.mark.parametrize("bad", ["workshop", "=x", "k="])
def test_parse_tag_rejects(bad):
    with pytest.raises(ValueError):
        teardown.parse_tags([bad])


def test_modules_import_without_boto3(monkeypatch):
    monkeypatch.setitem(sys.modules, "boto3", None)
    with pytest.raises(ImportError):
        ac.Ec2("us-west-2")
    assert launch.instance_params and teardown.plan and protect.protect


def test_the_fleet_default_is_m7a_2xlarge():
    """D23 (Drew, Sat Oct 3): 8 vCPUs and 32 GiB for Mathlib, superseding D14's m7a.xlarge."""
    assert launch.INSTANCE_TYPE == "m7a.2xlarge"
    assert "[--instance-type m7a.2xlarge]" in launch.__doc__


def test_first_boot_warms_the_volume_in_the_background(tmp_path):
    """A fresh v2 VM took over 15 minutes for its first `import Mathlib` (EBS lazy loading, PR
    #79): every first boot reads the big trees once, Lean first, in a transient systemd unit."""
    assert ac.WARM_PATHS[:3] == ("/home/agent/.elan", "/opt/lean", "/home/agent/lean")
    block = ac.COMMON_FIRST_BOOT
    assert "systemd-run --unit=zab-warm-volume --nice=19" in block
    assert "IOSchedulingPriority=7" in block and "touch /var/lib/zab-warm.done" in block
    for row in (
        {"slug": "alice", "first_name": "A", "last_name": "B", "email": "a@example.org"},
        ac.spare_rows(1)[0],
    ):
        assert "zab-warm-volume" in ac.render_user_data(row)
    # the read itself, over a scratch tree: every file is read, a missing directory is skipped
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "b" / "f").write_text("x")
    cmd = ac.WARM_VOLUME.replace(" ".join(ac.WARM_PATHS), f"{tmp_path}/a {tmp_path}/missing")
    subprocess.run(["bash", "-c", "set -o pipefail; " + cmd], check=True)  # noqa: S603, S607


def test_first_boot_warms_the_shared_mathlib_behind_the_workspace_link(tmp_path):
    """Review on #259: with the shared Mathlib (issue #205), ~/lean/workspace/.lake/packages is
    a link to /opt/lean/packages/<tag>, and `find` doesn't follow it."""
    olean = tmp_path / "opt/lean/packages/v4.34.1/mathlib/.lake/build/lib/lean/Mathlib.olean"
    olean.parent.mkdir(parents=True)
    olean.write_bytes(b"olean")
    lake = tmp_path / "home/agent/lean/workspace/.lake"
    lake.mkdir(parents=True)
    (lake / "packages").symlink_to(tmp_path / "opt/lean/packages/v4.34.1")
    read = tmp_path / "read"
    cmd = ac.WARM_VOLUME.replace(
        " ".join(ac.WARM_PATHS), " ".join(f"{tmp_path}{p}" for p in ac.WARM_PATHS)
    ).replace("cat > /dev/null 2>&1", f"ls > {read}")
    subprocess.run(["bash", "-c", "set -o pipefail; " + cmd], check=True)  # noqa: S603, S607
    assert read.read_text().split() == [str(olean)]  # read once, through /opt/lean


# ------------------------------------------------------------ no GitHub (issue #36, Sun Oct 4)


def test_a_roster_without_github_launches_by_slug(tmp_path):
    """Drew's onboarding plan: participants need no GitHub account; the slug names everything,
    no GitHub request is made, and the first boot imports no keys."""
    path = tmp_path / "roster.csv"
    path.write_text(
        "slug,first_name,last_name,email\nada-l,Ada,Lovelace,ada@example.org\n"
        "kurt,Kurt,G,kurt@example.org\n"
    )
    rows = ac.read_roster(str(path))
    assert [r["slug"] for r in ac.participants(rows)] == ["ada-l", "kurt"]
    ec2 = FakeEc2()
    summary = launch.Summary()
    launch.launch(
        rows,
        ec2,
        opts(),
        log=quiet,
        ssh_ready=lambda ip: True,
        summary=summary,
    )
    assert summary.launched == ["ada-l", "kurt"] and not summary.failed
    tags = ac.tags_of(ec2.instances["i-00000001"])
    assert tags["participant"] == "ada-l" and tags["Name"] == "ws-ada-l"
    assert rows[0]["host"] == "ws-ada-l"
    script = ac.render_user_data(rows[0])
    assert "hostnamectl set-hostname ws-ada-l\n" in script
    assert "ssh-import-id" not in script and "cron" not in script
    assert "user.email ada@example.org\n" in script and "user.name 'Ada Lovelace'\n" in script
    record = json.loads(
        shlex.split(next(ln for ln in script.splitlines() if "participant.json" in ln))[1]
    )
    assert record == {"slug": "ada-l", "repo": "ada-l"}
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)  # noqa: S607
    assert "User ubuntu" in ac.ssh_config_snippet({**rows[0], "ip": "203.0.113.1"})


@pytest.mark.parametrize(
    "bad",
    ["Ada", "-ada", "ada-", "a_b", "a" * 33, "zab-spare-3", ""],
)
def test_slugs_are_restricted(bad):
    if bad == "":
        with pytest.raises(ValueError, match="invalid slug"):
            ac.validate_row({"slug": "", "github": ""})
        return
    with pytest.raises(ValueError):
        ac.validate_row({"slug": bad, "github": ""})


def test_email_is_checked_and_needed():
    with pytest.raises(ValueError, match="invalid e-mail"):
        ac.validate_row({"slug": "ada", "email": "ada at example.org"})
    with pytest.raises(ValueError, match="no e-mail"):
        ac.render_user_data({"slug": "ada", "github": "", "first_name": "Ada"})
    # a login and its id no longer stand in for the e-mail (no no-reply address; issue #36)
    with pytest.raises(ValueError, match="no e-mail"):
        ac.render_user_data({"slug": "ada", "github": "ada", "github_id": "5", "first_name": "A"})


def test_duplicate_slugs_and_emails_are_refused(tmp_path):
    path = tmp_path / "roster.csv"
    path.write_text("slug,email\nada,a@example.org\nada,b@example.org\n")
    with pytest.raises(ValueError, match="duplicate slug"):
        ac.read_roster(str(path))
    path.write_text("slug,email\nada,a@example.org\nbob,A@example.org\n")
    with pytest.raises(ValueError, match="duplicate email"):
        ac.read_roster(str(path))


def test_github_columns_play_no_part_in_the_launch(monkeypatch):
    """Issue #36 (Mon Oct 5): no participant SSH. A row with `github`, `github_id` and
    `github_id_login` (written by provision_repos.py, or left from an older roster) launches
    exactly like one without: no GitHub request, no key import, the roster e-mail for git, and
    no login in the owner record."""

    def no_network(*a, **k):
        raise AssertionError("no GitHub request may be made")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    plain = {**fresh_row(), "first_name": "Alice", "last_name": "O'Neil"}
    with_login = {**plain, "github": "alice", "github_id": "1", "github_id_login": "alicia"}
    ec2 = FakeEc2()
    summary = launch.Summary()
    launch.launch(
        [dict(with_login)], ec2, opts(), log=quiet, ssh_ready=lambda ip: True, summary=summary
    )
    assert summary.launched == ["alice"] and not summary.failed
    script = next(c[1]["UserData"] for c in ec2.calls if c[0] == "run_instance")
    assert script == ac.render_user_data(plain)
    for needle in ("ssh-import-id", "zab-import-key", "/etc/cron.d", "noreply"):
        assert needle not in script, needle
    assert "user.email alice@example.org\n" in script
    record = json.loads(
        shlex.split(next(ln for ln in script.splitlines() if "participant.json" in ln))[1]
    )
    assert record == {"slug": "alice", "repo": "thesis"} and "github" not in record
    # a rerun with an edited login reuses the VM: no login check, nothing refused
    summary = launch.Summary()
    launch.launch(
        [{**with_login, "github": "alice-new", "github_id": ""}],
        ec2,
        opts(),
        log=quiet,
        ssh_ready=lambda ip: True,
        summary=summary,
    )
    assert summary.existing == ["alice"] and not summary.failed
    assert "User ubuntu" in ac.ssh_config_snippet({**with_login, "ip": "203.0.113.1"})


@pytest.mark.parametrize(
    "flag", [["--verify-logins"], ["--allow-name-mismatch", "alice"]], ids=["verify", "mismatch"]
)
def test_main_has_no_github_options(tmp_path, capsys, flag):
    path = tmp_path / "roster.csv"
    path.write_text(ROSTER)
    with pytest.raises(SystemExit) as exc:
        with_scope(
            launch.main, ["--roster", str(path), "--ami", "a", "--security-group-id", "sg-1", *flag]
        )
    assert exc.value.code == 2 and "unrecognized arguments" in capsys.readouterr().err


@pytest.mark.parametrize("named", ["spare", "terminated", "unknown"])
def test_a_row_naming_a_vm_no_tag_finds_never_gets_a_new_one(tmp_path, monkeypatch, capsys, named):
    """Codex round 9 on #1327 (reproduced with this fake first: a new VM, alice's `instance`
    overwritten): alice's row names a live VM tagged as a spare, handed to her by hand, her
    `host` empty, and no VM is tagged alice. launch.py launches nothing, leaves every cell of
    her row as it was, and says why: a live VM is left alone and reported (`check`), an ID of
    none (terminated, unknown) fails the row until it is cleared. Main has the same path in
    `ip` form."""
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    monkeypatch.setattr(launch, "wait_for_ssh", lambda ip, **kw: True)
    spare = existing_instance(ec2, "zab-spare-1")
    iid = {"spare": spare, "terminated": spare, "unknown": "i-0fedcba9876543210"}[named]
    if named == "terminated":
        ec2.instances[spare]["State"] = {"Name": "terminated"}
    path = tmp_path / "roster.csv"
    text = ("slug,first_name,last_name,email,host,ip,instance,host_keys\n"
            f"alice,Alice,Smith,a@example.org,,198.51.100.40,{iid},SHA256:s1a\n")  # fmt: skip
    path.write_text(text)
    argv = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
    code = with_scope(launch.main, argv)
    out = capsys.readouterr().out
    assert not any(c[0] == "run_instance" for c in ec2.calls), ec2.calls
    assert path.read_text() == text  # no cell changed: instance, host_keys, host, ip
    if named == "spare":
        assert (
            code == 0 and f"its instance {iid} is a live VM tagged participant=zab-spare-1" in out
        )
        assert "check alice:" in out
    else:
        assert code == 1 and f"its instance {iid} is no live VM of the workshop's scope" in out


def test_a_legacy_mixed_case_vm_is_reused_not_duplicated(tmp_path):
    """Codex round 1 on #97: `participant=AndrewVSutherland` was launched from a login-only
    roster; the derived slug is lower-case and EC2 tags are case-sensitive."""
    path = tmp_path / "roster.csv"
    path.write_text("github,first_name,last_name,email\nAliceW,Alice,W,a@example.org\n")
    rows = ac.read_roster(str(path))
    assert rows[0]["slug"] == "alicew"
    ec2 = FakeEc2()
    existing_instance(ec2, "AliceW")
    summary = launch.Summary()
    launch.launch(rows, ec2, opts(), log=quiet, ssh_ready=lambda ip: True, summary=summary)
    assert summary.launched == [] and summary.existing == ["alicew"]
    assert summary.legacy == {"alicew": "AliceW"} and "participant=AliceW" in summary.text()
    assert rows[0]["host"] == "ws-AliceW"
    ac.write_roster(str(path), rows)
    assert "slug_given" not in path.read_text()  # internal key, never a column
    # codex round 2 on #97: after the save the slug is a column, and the recorded host still
    # leads back to the legacy tag, so the second run reuses it too
    again = ac.read_roster(str(path))
    assert again[0]["slug"] == "alicew" and again[0].get("slug_given") == "1"
    summary = launch.Summary()
    launch.launch(again, ec2, opts(), log=quiet, ssh_ready=lambda ip: True, summary=summary)
    assert summary.launched == [] and summary.legacy == {"alicew": "AliceW"}
    assert not summary.old_vms  # the same VM, not a previous one
    # an explicit slug is the participant's own: no legacy lookup; but a row that still names
    # the legacy VM by its instance never gets a new VM over it (Codex round 9 on #1327)
    named = [{**rows[0], "slug": "alicew", "slug_given": "1", "host": ""}]
    summary = launch.Summary()
    launch.launch(named, ec2, opts(), log=quiet, ssh_ready=lambda ip: True, summary=summary)
    assert summary.launched == [] and "alicew" in summary.held and not summary.failed
    explicit = [{**named[0], "instance": "", "ip": ""}]
    summary = launch.Summary()
    launch.launch(explicit, ec2, opts(), log=quiet, ssh_ready=lambda ip: True, summary=summary)
    assert summary.launched == ["alicew"] and not summary.failed


def test_a_host_with_a_blank_before_the_slug_leads_to_no_vm():
    """`ws- Alice` isn't alice's slug in another case, but a previous name: with bob's `host` the
    same and his row at the VM's Elastic IP, `--only alice` took his VM and cleared his `ip`
    (Codex 8010508450 on #1765)."""
    ec2 = FakeEc2()
    iid = existing_instance(ec2, " Alice")
    aid = ec2.allocate_address(ac.tag_list(launch.participant_tags(" Alice", FLEET_SCOPE)))
    ec2.associate_address(aid, iid)
    [vm] = ec2.find_instances({}, launch.LIVE_STATES)
    bob = {**ROW, "slug": "bob", "host": "ws- Alice", "ip": vm["PublicIpAddress"]}
    rows, summary = [{**ROW, "host": "ws- Alice"}, dict(bob)], launch.Summary()
    only = opts(only=["alice"], region="us-east-2")
    launch.launch(rows, ec2, only, log=quiet, ssh_ready=lambda ip: True, summary=summary)
    assert rows[1] == bob and rows[0]["instance"] != iid and not summary.legacy
    assert summary.launched == ["alice"] and summary.old_vms == {"alice": " Alice"}


# ----------------------------------------------------------------- regions (PM on #36, Sun 13:45)


def nameless_row(**kw):
    """A slug row without a GitHub login."""
    return {"slug": "alice", "github": "", "email": "a@example.org", "repo": "", "ip": "",
            "host": "", "region": "", **kw}  # fmt: skip


def test_a_row_recorded_in_another_region_is_left_alone():
    """launch.py sees instances only in --region: a second region must not duplicate a VM."""
    ec2 = FakeEc2()
    row = nameless_row(host="ws-alice", ip="198.51.100.4", region="us-east-2")
    summary = launch.Summary()
    launch.launch([row], ec2, opts(region="us-west-2"), log=quiet, summary=summary)
    assert ec2.calls == [] and not summary.failed and not summary.launched
    assert "us-east-2" in summary.other_region["alice"] and row["region"] == "us-east-2"
    assert "other region alice" in summary.text()


def test_a_row_without_a_vm_recorded_in_another_region_says_it_has_none():
    """#1550: a row with no `ip` and no `instance` has no VM in the roster: never "its VM is
    in". Both are sent to their region's run, the way on: it launches one never launched, and
    finds by its tag the VM of one whose `host` is kept, or, with `ws-<slug>`, says what to
    clear once it is gone, which the roster can't tell (Codex round 3 on #1555). A row with a VM
    keeps its words, byte for byte, whether the roster names it by its address or by its
    instance."""
    lines = {}
    for kw in ({"ip": "198.51.100.4"}, {"instance": "i-0b0b0b0b"}, {}, {"host": "ws-alice"}):
        ec2, summary = FakeEc2(), launch.Summary()
        row = nameless_row(region="us-east-2", **kw)
        launch.launch([row], ec2, opts(region="us-west-2"), log=quiet, summary=summary)
        assert ec2.calls == [] and not summary.failed and not summary.launched, kw
        assert row["region"] == "us-east-2"
        lines[tuple(kw)] = summary.other_region["alice"]
    vm = "its VM is in us-east-2; rerun with --region us-east-2"
    assert lines[("ip",)] == lines[("instance",)] == vm
    assert lines[()] == (
        "no VM in the roster yet, recorded for us-east-2; rerun with --region us-east-2"
    )
    assert lines[("host",)] == (
        "no VM in the roster, its host kept, recorded for us-east-2; rerun with --region us-east-2"
    )


def test_the_region_is_recorded_for_new_and_existing_vms():
    ec2 = FakeEc2()
    new = nameless_row()
    launch.launch([new], ec2, opts(region="us-west-2"), log=quiet, ssh_ready=lambda ip: True)
    assert new["region"] == "us-west-2" and new["host"] == "ws-alice"
    ec2 = FakeEc2()
    existing_instance(ec2, "alice")
    old = nameless_row(host="ws-alice")  # launched before the column: found here, recorded
    summary = launch.Summary()
    launch.launch([old], ec2, opts(region="us-west-2"), log=quiet, summary=summary)
    assert summary.existing == ["alice"] and old["region"] == "us-west-2"


def test_a_vm_from_before_the_region_column_that_is_not_here_is_left_alone():
    """Today's rc3/rc4 VMs have `host` but no `region`: in another region they look missing."""
    ec2 = FakeEc2()
    row = nameless_row(host="ws-alice", ip="198.51.100.4")
    summary = launch.Summary()
    launch.launch([row], ec2, opts(region="us-east-2"), log=quiet, summary=summary)
    assert not any(c[0] == "run_instance" for c in ec2.calls) and not summary.failed
    assert "has no VM in us-east-2" in summary.other_region["alice"] and row["region"] == ""


def test_an_edited_region_cannot_duplicate_a_vm():
    """codex round 2 on #103: a row launched in us-west-2, then re-marked us-east-2 by hand,
    has host ws-<slug> but no VM in us-east-2: left alone, not launched again."""
    ec2 = FakeEc2()  # the us-east-2 view: the VM is in us-west-2
    row = nameless_row(host="ws-alice", ip="198.51.100.4", region="us-east-2")
    summary = launch.Summary()
    launch.launch([row], ec2, opts(region="us-east-2"), log=quiet, summary=summary)
    assert not any(c[0] == "run_instance" for c in ec2.calls)
    assert "clear host and ip" in summary.other_region["alice"]
    # cleared host and ip (the VM is really gone): a new VM is launched
    row.update(host="", ip="")
    launch.launch([row], ec2, opts(region="us-east-2"), log=quiet, ssh_ready=lambda ip: True)
    assert sum(1 for c in ec2.calls if c[0] == "run_instance") == 1


def test_a_dry_run_records_no_region():
    ec2 = FakeEc2()
    row = nameless_row()
    launch.launch([row], ec2, opts(region="us-west-2", dry_run=True), log=quiet)
    assert row["region"] == "" and not any(c[0] == "run_instance" for c in ec2.calls)


def test_the_roster_has_a_region_column():
    assert "region" in ac.ROSTER_COLUMNS


def test_a_dry_run_then_a_real_run_launches(tmp_path, monkeypatch):
    """codex round 1 on #103: the dry run recorded host ws-<slug>, which the next real run took
    for a VM launched in another region, and launched nothing."""
    path = tmp_path / "roster.csv"
    path.write_text("slug,first_name,last_name,email\nalice,Alice,Smith,a@example.org\n")
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    monkeypatch.setattr(launch, "_DryRunEc2", lambda region: ec2)
    monkeypatch.setattr(launch, "wait_for_ssh", lambda ip, **kw: True)
    argv = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
    assert with_scope(launch.main, [*argv, "--dry-run"]) == 0
    assert ac.read_roster(str(path))[0]["host"] == ""
    assert with_scope(launch.main, argv) == 0
    row = ac.read_roster(str(path))[0]
    assert row["host"] == "ws-alice" and row["region"] == "us-west-2"
    assert sum(1 for c in ec2.calls if c[0] == "run_instance") == 1


def test_a_new_vms_address_is_read_until_ec2_shows_it():
    """Codex round 1 on #1327: EC2's reads lag its writes: a read of the scope just after the
    VM runs may not show it, or show it without its address yet. Read again, every
    `ADDRESS_POLL_S`, for `ADDRESS_WAIT_S`; then the row fails, saying so."""

    class Lagging:
        def __init__(self, shown: int) -> None:
            self.reads, self.shown = 0, shown

        def find_instances(self, tags, states):
            self.reads += 1
            inst = {"InstanceId": "i-1", "State": {"Name": "running"}}
            if self.reads >= self.shown:
                inst["PublicIpAddress"] = "203.0.113.9"
            return [] if self.reads == 1 else [inst]

    ec2, waits = Lagging(3), []
    got = launch.assigned_address(ec2, "alice", "i-1", workshop=TAG, sleep=waits.append,
                                  clock=lambda: 0.0)  # fmt: skip
    assert (got, ec2.reads, waits) == ("203.0.113.9", 3, [launch.ADDRESS_POLL_S] * 2)
    times = iter([0.0, 60.0, launch.ADDRESS_WAIT_S])
    with pytest.raises(RuntimeError, match="i-1 runs, but EC2 shows no public address for it"):
        launch.assigned_address(Lagging(99), "alice", "i-1", workshop=TAG, sleep=waits.append,
                                clock=lambda: next(times))  # fmt: skip


def test_a_dry_run_records_nothing_for_a_vm_that_exists(tmp_path, monkeypatch):
    """Codex round 1 on #1327: a row with neither `ip` nor `instance` whose VM exists, tagged
    as its participant's: its dry run (the bot's plan) leaves the roster as it was, and above
    all records no `instance`, by which every script would reach the VM before the approval."""
    path = tmp_path / "roster.csv"
    roster = "slug,first_name,last_name,email\nalice,Alice,Smith,a@example.org\n"
    path.write_text(roster)
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    monkeypatch.setattr(launch, "_DryRunEc2", lambda region: ec2)
    monkeypatch.setattr(launch, "wait_for_ssh", lambda ip, **kw: True)
    argv = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
    assert with_scope(launch.main, argv) == 0 and ac.read_roster(str(path))[0]["instance"]
    path.write_text(roster)  # its VM, launched, which the roster no longer names
    assert with_scope(launch.main, [*argv, "--dry-run"]) == 0
    assert path.read_text() == roster
    assert sum(1 for c in ec2.calls if c[0] == "run_instance") == 1


def test_a_launch_never_writes_over_a_hand_over_made_meanwhile(tmp_path, monkeypatch, capsys):
    """Codex round 5 on #1327: alice's VM is launched; meanwhile a deployer hands her a spare
    (ORGANIZERS §7.2: its instance and address in her row). The launch's save leaves her row as
    the hand-over wrote it, and fails her row, said."""
    path = tmp_path / "roster.csv"
    path.write_text("slug,first_name,last_name,email\nalice,Alice,Smith,a@example.org\n")
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    monkeypatch.setattr(launch, "wait_for_ssh", lambda ip, **kw: True)
    real = launch.save_roster_changes

    def handed(*args, **kw):
        path.write_text("slug,first_name,last_name,email,ip,instance\n"
                        "alice,Alice,Smith,a@example.org,198.51.100.77,i-05a4e000\n")  # fmt: skip
        return real(*args, **kw)

    monkeypatch.setattr(launch, "save_roster_changes", handed)
    argv = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
    assert with_scope(launch.main, argv) == 1
    row = ac.read_roster(str(path))[0]
    assert (row["instance"], row["ip"]) == ("i-05a4e000", "198.51.100.77")
    said = "alice: its row changed in the roster meanwhile (a hand-over? a teardown?): its VM "
    assert said in capsys.readouterr().out


def test_a_launch_never_records_an_instance_another_row_names_by_then(
    tmp_path, monkeypatch, capsys
):
    """Codex on #1327's round 7 head, the review's N7: alice's VM is launched; meanwhile a
    deployer puts its instance in bob's row by hand. Its save leaves alice's row as it was, and
    fails it, said: two rows never name one VM (`unique`), which every script would refuse."""
    path = tmp_path / "roster.csv"
    path.write_text("slug,first_name,last_name,email,instance\n"
                    "alice,Alice,Smith,a@example.org,\nbob,Bob,Jones,b@example.org,\n")  # fmt: skip
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    monkeypatch.setattr(launch, "wait_for_ssh", lambda ip, **kw: True)
    real = launch.save_roster_changes

    def by_hand(*args, **kw):
        path.write_text(path.read_text().replace("b@example.org,", "b@example.org,i-00000001"))
        return real(*args, **kw)

    monkeypatch.setattr(launch, "save_roster_changes", by_hand)
    argv = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1",
            "--only", "alice"]  # fmt: skip
    assert with_scope(launch.main, argv) == 1
    rows = {r["slug"]: r for r in ac.read_roster(str(path))}
    assert (rows["alice"]["instance"], rows["bob"]["instance"]) == ("", "i-00000001")
    said = "alice: its VM i-00000001 is bob's in the roster by now (a hand-over by hand?)"
    assert said in capsys.readouterr().out


def test_a_rerun_never_writes_an_address_onto_a_row_a_teardown_cleared(
    tmp_path, monkeypatch, capsys
):
    """Codex round 6 on #1327: alice's VM, named by its instance, has another address since
    its start; meanwhile a teardown ends it and clears her row. The rerun's address is written
    only while the row still names that instance: never alone, which would name her row by an
    address AWS reassigns. Her row stays cleared, and fails, said."""
    ec2 = FakeEc2()
    iid = existing_instance(ec2, "alice")
    path = tmp_path / "roster.csv"
    path.write_text("slug,first_name,last_name,email,ip,instance\n"
                    f"alice,Alice,Smith,a@example.org,198.51.100.9,{iid}\n")  # fmt: skip
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    monkeypatch.setattr(launch, "wait_for_ssh", lambda ip, **kw: True)
    real = launch.save_roster_changes

    def torn_down(*args, **kw):
        path.write_text("slug,first_name,last_name,email,ip,instance\n"
                        "alice,Alice,Smith,a@example.org,,\n")  # fmt: skip
        return real(*args, **kw)

    monkeypatch.setattr(launch, "save_roster_changes", torn_down)
    argv = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
    assert with_scope(launch.main, argv) == 1
    row = ac.read_roster(str(path))[0]
    assert (row["ip"], row["instance"]) == ("", "")
    assert f"its VM {iid}'s address 203.0.113.1 not recorded" in capsys.readouterr().out


def test_the_ssh_config_has_no_block_for_a_failed_row(tmp_path, monkeypatch, capsys):
    """Codex round 7 on #1327: alice's row, named by an Elastic IP its VM no longer has, fails:
    no `~/.ssh/config` block names that address, which may be another VM's now."""
    ec2 = FakeEc2()
    existing_instance(ec2, "alice")  # no Elastic IP
    path = tmp_path / "roster.csv"
    path.write_text("slug,first_name,last_name,email,ip,host\n"
                    "alice,Alice,Smith,a@example.org,198.51.100.9,ws-alice\n")  # fmt: skip
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    monkeypatch.setattr(launch, "wait_for_ssh", lambda ip, **kw: True)
    argv = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
    assert with_scope(launch.main, argv) == 1
    out = capsys.readouterr().out
    assert "HostName 198.51.100.9" not in out and "# ws-alice: failed in this run" in out


def test_the_ssh_config_names_only_an_address_read_in_this_run(tmp_path, monkeypatch, capsys):
    """Codex round 6 on #1327: a stopped VM without an Elastic IP has no address; the one its
    row kept may be another VM's now. Its `~/.ssh/config` block isn't printed, and a line says
    why; a running one's is, at the address read; a row named by its Elastic IP keeps its."""
    ec2 = FakeEc2()
    iid = existing_instance(ec2, "alice")
    ec2.instances[iid]["State"]["Name"] = "stopped"
    ec2.instances[iid].pop("PublicIpAddress", None)
    path = tmp_path / "roster.csv"
    path.write_text("slug,first_name,last_name,email,ip,instance,host_keys\n"
                    f"alice,Alice,Smith,a@example.org,198.51.100.9,{iid},SHA256:a\n")  # fmt: skip
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    monkeypatch.setattr(launch, "wait_for_ssh", lambda ip, **kw: True)
    argv = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
    assert with_scope(launch.main, argv) == 0
    out = capsys.readouterr().out
    assert "198.51.100.9" not in out.split("# ~/.ssh/config", 1)[1]
    assert f"# ws-alice ({iid}): no address read in this run (stopped, or a dry run)" in out
    ec2.instances[iid]["State"]["Name"] = "running"
    ec2.instances[iid]["PublicIpAddress"] = "203.0.113.44"
    assert with_scope(launch.main, argv) == 0
    out = capsys.readouterr().out
    assert f"Host ws-alice\n    HostName 203.0.113.44\n    HostKeyAlias {iid}\n" in out


def test_first_boot_merges_the_managed_settings(tmp_path):
    """AMI v3 (issue #36): the first boot adds the connector switch to an existing managed
    settings file without dropping what is there, and creates the file when it is missing.
    #882: and `CLAUDE_CODE_CERT_STORE=system`; #1413: and `DISABLE_UPDATES=1`; #1811: and
    `cleanupPeriodDays`; a rerun changes nothing; a file that isn't a JSON object is refused,
    not overwritten. build.sh runs the same lines."""
    snippet = ac.COMMON_FIRST_BOOT.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    build = (ac_dir().parent / "ami" / "build.sh").read_text()
    assert build.split("managed-settings.json <<'PY'\n", 1)[1].split("\nPY\n", 1)[0] == snippet

    def merge(path) -> subprocess.CompletedProcess[str]:
        argv = [sys.executable, "-c", snippet, str(path)]
        return subprocess.run(argv, capture_output=True, text=True, check=False)  # noqa: S603

    path = tmp_path / "managed-settings.json"
    path.write_text(json.dumps({"env": {"OTHER": "x"}, "permissions": {"deny": ["Bash(rm *)"]}}))
    assert merge(path).returncode == 0
    merged = {
        "env": {
            "OTHER": "x",
            "DISABLE_AUTOUPDATER": "1",
            "DISABLE_UPDATES": "1",
            "CLAUDE_CODE_CERT_STORE": "system",
        },
        "permissions": {"deny": ["Bash(rm *)"]},
        "disableClaudeAiConnectors": True,
        "cleanupPeriodDays": 3650,
    }
    assert json.loads(path.read_text()) == merged
    assert merge(path).returncode == 0 and json.loads(path.read_text()) == merged  # a rerun
    fresh = tmp_path / "new.json"
    assert merge(fresh).returncode == 0
    assert json.loads(fresh.read_text()) == {
        "env": {
            "DISABLE_AUTOUPDATER": "1",
            "DISABLE_UPDATES": "1",
            "CLAUDE_CODE_CERT_STORE": "system",
        },
        "disableClaudeAiConnectors": True,
        "cleanupPeriodDays": 3650,
    }
    for bad in ('{"env": {"OTHER": "x"}', "[]", '{"env": ["x"]}'):
        path.write_text(bad)
        assert merge(path).returncode != 0, bad
        assert path.read_text() == bad


# ---------------------------------------------------------- --admin-key (PM on #36, Mon 07:10)

# A real ed25519 public key (tests/workshop/test_admin_scan.py) under an organizer's name.
LAPTOP = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIw1k/2uq+sR/xmp2rpvzxiv4aHSdMJQPSmgtlFJv958 drew-laptop"
)


def test_parse_public_key_accepts_one_key_and_refuses_the_rest():
    assert ac.parse_public_key(f"# Drew's laptop\n{LAPTOP}\n") == LAPTOP
    assert ac.parse_public_key(LAPTOP.rsplit(" ", 1)[0]) == LAPTOP.rsplit(" ", 1)[0]
    bad = {
        "": "exactly one",
        f"{LAPTOP}\n{LAPTOP}": "exactly one",
        f'command="id" {LAPTOP}': "not an OpenSSH public key",
        "-----BEGIN OPENSSH PRIVATE KEY-----\nb3Bl\n-----END OPENSSH PRIVATE KEY-----": "exactly",
        "ssh-ed25519 not*base64": "base64",
        "ssh-rsa AAAAC3NzaC1lZDI1NTE5AAAAIIw1k/2uq+sR/xmp2rpvzxiv4aHSdMJQPSmgtlFJv958": "not a",
        LAPTOP.replace("drew-laptop", "x\x1brm"): "not printable ASCII",
        LAPTOP.replace("drew-laptop", "x" * 101): "at most 100",
        # codex on #144: the header alone, and a key cut short, are not keys
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5": "not a ssh-ed25519 key",
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIw1k/2uq+sR/xmp2rpvzxiv4aHSdMJQPSmgtlFJv9": "base64",
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIw1k/2uq+sR/xmp2rpvzxiv4aHSdMJQPSmgtlFJ": "not a",
    }
    for text, why in bad.items():
        with pytest.raises(ValueError, match=why):
            ac.parse_public_key(text, "k.pub")


def test_a_key_comment_may_contain_spaces():
    """PM nit on #144: `ssh-keygen -C "Drew's laptop"` is an ordinary key, not "not an OpenSSH
    public key". Whitespace runs become one space; the step stays shell-safe (quoted)."""
    key = LAPTOP.rsplit(" ", 1)[0]
    assert ac.parse_public_key(f"{key} Drew's  laptop\t(2026)") == f"{key} Drew's laptop (2026)"
    script = ac.admin_keys_script([f"{key} Drew's laptop; rm -rf /"])
    assert shlex.quote(f"{key} Drew's laptop; rm -rf /") in script


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs ssh-keygen")
@pytest.mark.parametrize("kind", ["ed25519", "rsa", "ecdsa"])
def test_parse_public_key_agrees_with_ssh_keygen(tmp_path, kind):
    """Real keys of every common type pass whole and fail cut short; a cut key whose base64
    still decodes is refused by ssh-keygen too."""
    key = tmp_path / "k"
    keygen = shutil.which("ssh-keygen")
    subprocess.run(  # noqa: S603
        [keygen, "-q", "-t", kind, "-N", "", "-C", "drew-laptop", "-f", str(key)], check=True
    )
    pub = key.with_suffix(".pub").read_text().strip()
    assert ac.parse_public_key(pub) == pub
    kind_, data, _ = pub.split()
    cut = f"{kind_} {data[: (len(data) // 2) // 4 * 4]}"  # still valid base64
    with pytest.raises(ValueError, match="not a"):
        ac.parse_public_key(cut)
    (tmp_path / "cut.pub").write_text(cut + "\n")
    res = subprocess.run(  # noqa: S603
        [keygen, "-l", "-f", str(tmp_path / "cut.pub")], capture_output=True
    )
    assert res.returncode != 0


def test_admin_keys_go_into_participant_and_spare_user_data():
    keys = [LAPTOP]
    for row in (dict(ROW), ac.spare_rows(1)[0]):
        script = ac.render_user_data(row, keys)
        assert shlex.quote(LAPTOP) in script
        assert script.index("authorized_keys") < script.index("/etc/zab-participant.json")
        assert "authorized_keys" not in ac.render_user_data(row)
    with pytest.raises(ValueError):
        ac.render_user_data(dict(ROW), ["ssh-ed25519 nope"])


def test_the_admin_keys_step_appends_once_in_bash(tmp_path):
    """The rendered step, run by bash against a temporary home: the key goes in once, after a
    file without a final newline, and a rerun of the first boot adds nothing."""
    ssh_dir = tmp_path / "ssh"
    step = (
        ac.admin_keys_script([LAPTOP])
        .replace("/home/ubuntu/.ssh", str(ssh_dir))
        .replace(" -o ubuntu -g ubuntu", "")
    )
    ssh_dir.mkdir()
    ak = ssh_dir / "authorized_keys"
    ak.write_text("ssh-ed25519 AAAAkeypair drew-desktop")  # no final newline
    for _ in range(2):
        subprocess.run(["bash", "-c", step], check=True)  # noqa: S603, S607
    assert ak.read_text() == f"ssh-ed25519 AAAAkeypair drew-desktop\n{LAPTOP}\n"
    ak.unlink()
    subprocess.run(["bash", "-c", step], check=True)  # noqa: S603, S607
    assert ak.read_text() == f"{LAPTOP}\n"


def test_main_reads_and_checks_the_admin_key_files(tmp_path, monkeypatch, capsys):
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,email\nalice,alice@example.org\n")
    good, bad = tmp_path / "laptop.pub", tmp_path / "id_ed25519"
    good.write_text(LAPTOP + "\n")
    bad.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nxx\n-----END OPENSSH PRIVATE KEY-----\n")
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    monkeypatch.setattr(launch, "wait_for_ssh", lambda ip: True)
    base = ["--roster", str(roster), "--ami", "ami-1", "--security-group-id", "sg-1"]
    assert with_scope(launch.main, [*base, "--admin-key", str(bad)]) == 1
    assert "--admin-key" in capsys.readouterr().err and ec2.calls == []
    assert with_scope(launch.main, [*base, "--admin-key", str(good)]) == 0
    params = next(c[1] for c in ec2.calls if c[0] == "run_instance")
    assert shlex.quote(LAPTOP) in params["UserData"]


# ------------------------------------------------- host keys from the console (Mon 07:10)


def test_console_host_keys_reads_the_v3_block():
    text = console_text("SHA256:EtxHF/jFO11Cnz+kOh6Kq1k0", "SHA256:kg0tnmfaTJSKibFg7T4ldOo7k=")
    assert ac.console_host_keys(text) == [
        "SHA256:EtxHF/jFO11Cnz+kOh6Kq1k0",
        "SHA256:kg0tnmfaTJSKibFg7T4ldOo7k=",
    ]
    assert ac.console_host_keys("[ 1.0] booting\nSHA256:outside-the-block\n") == []
    half = "-----BEGIN SSH HOST KEY FINGERPRINTS-----\n256 SHA256:abc root@x (ED25519)\n"
    assert ac.console_host_keys(half) == []  # not finished printing yet


def test_the_real_client_asks_for_the_latest_console_output():
    seen = {}

    class Client:
        def get_console_output(self, **kw):
            seen.update(kw)
            return {"Output": "text"}

    ec2 = ac.Ec2.__new__(ac.Ec2)
    ec2._ec2 = Client()
    assert ec2.console_output("i-1") == "text"
    assert seen == {"InstanceId": "i-1", "Latest": True}


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s


@pytest.fixture(autouse=True)
def _spares_file(tmp_path, monkeypatch):
    """launch.main records spares in workshop/admin/out/: never the checkout's own in tests."""
    monkeypatch.setattr(launch, "SPARES_FILE", tmp_path / "out" / "spares.json")


def run_launch(rows, ec2, clock=None, **kw):
    clock = clock or Clock()
    summary = launch.Summary()
    launch.launch(
        rows, ec2, opts(**kw), log=quiet, ssh_ready=lambda ip: True, summary=summary,
        sleep=clock.sleep, clock=clock, spares=kw.pop("spares_rows", None),
    )  # fmt: skip
    return summary


def test_a_new_vm_gets_its_host_keys_recorded_after_the_console_catches_up():
    ec2 = FakeEc2()
    ec2.consoles["i-00000001"] = ["", "[ 30.0] still booting", console_text("SHA256:new")]
    row = dict(ROW, host_keys="SHA256:of-a-previous-vm")
    clock = Clock()
    summary = run_launch([row], ec2, clock)
    assert row["host_keys"] == "SHA256:new" and ec2.console_reads == ["i-00000001"] * 3
    assert clock.sleeps == [15.0, 15.0] and not summary.host_keys


def test_host_keys_that_never_show_are_reported_and_a_stale_value_is_cleared():
    ec2 = FakeEc2()
    ec2.consoles["i-00000001"] = [""]
    row = dict(ROW, host_keys="SHA256:of-a-previous-vm")
    summary = run_launch([row], ec2)
    assert row["host_keys"] == ""  # the old VM's keys never vouch for the new one
    assert "not on the console after 900 s" in summary.host_keys["alice"]
    assert "host keys alice: not on the console" in summary.text()


def test_an_existing_vm_is_read_once_and_only_without_recorded_keys():
    ec2 = FakeEc2()
    existing = {"slug": "bob", "email": "bob@example.org", "repo": "", "ip": "", "host": ""}
    iid = existing_instance(ec2, "bob")
    ec2.consoles[iid] = [""]  # stopped and started since its first boot: the block is gone
    known = {"slug": "carol", "email": "c@example.org", "repo": "", "ip": "", "host": ""}
    existing_instance(ec2, "carol")
    known["host_keys"] = "SHA256:recorded"
    summary = run_launch([existing, known], ec2)
    assert ec2.console_reads == [iid]  # carol's keys are recorded already
    assert "stopped since its first boot" in summary.host_keys["bob"]
    assert known["host_keys"] == "SHA256:recorded" and not existing.get("host_keys")
    ec2.consoles[iid] = [console_text("SHA256:bob")]  # still there: recorded on a rerun
    run_launch([existing], ec2)
    assert existing["host_keys"] == "SHA256:bob"


def test_a_spares_host_keys_are_printed_for_the_hand_over():
    ec2 = FakeEc2()
    summary = run_launch([], ec2, spares_rows=ac.spare_rows(1))
    assert summary.host_keys["zab-spare-1"].startswith("SHA256:fpi00000001 (copy into host_keys")


def test_a_dry_run_reads_no_console_for_a_vm_it_would_launch():
    ec2 = FakeEc2()
    row = dict(ROW)
    run_launch([row], ec2, dry_run=True)
    assert ec2.console_reads == [] and not row.get("host_keys")


# ---------------------------------------------------- PM nits on #144 (Mon 09:30, item 4)


def test_reused_vms_are_listed_when_admin_keys_cannot_reach_them():
    """--admin-key applies at first boot only: an existing VM is named, with its address."""
    ec2 = FakeEc2()
    existing_instance(ec2, "bob")
    bob = {"slug": "bob", "email": "bob@example.org", "repo": "", "ip": "", "host": ""}
    new = dict(ROW)
    summary = run_launch([bob, new], ec2, admin_keys=[LAPTOP])
    assert list(summary.admin_key_missed) == ["bob"]
    text = summary.text()
    assert "--admin-key applies at first boot only" in text and "bob (203.0.113." in text
    assert "may not have it" in text  # a rerun with the same key: they may have it (PM, 13:45)
    # by hand as the guide has it, the VM's key pinned under its instance or its address (Codex
    # round 1 on #1771), and no bare `ssh` to paste
    assert "ORGANIZERS §7.1, 'Over SSH by hand' (a spare's: §7.2, step 0), with 'cat >>" in text
    assert "ssh ubuntu@" not in text
    guide = (Path(launch.__file__).parents[2] / "docs/ORGANIZERS.md").read_text()
    login = guide.split("\n### 7.1")[1].split("**Over SSH by hand,**")[1].split("\n### ")[0]
    for part in ("HostKeyAlias=$I", "StrictHostKeyChecking=yes", "GlobalKnownHostsFile=/dev/null"):
        assert part in login, part
    # a spare is listed too, and has no roster row or pinned key for §7.1: §7.2 checks its key
    # by `spares.json` (the fresh review of #1771)
    spares = ac.spare_rows(1)
    run_launch([], ec2, spares_rows=spares)
    again = run_launch([], ec2, spares_rows=spares, admin_keys=[LAPTOP])
    assert list(again.admin_key_missed) == ["zab-spare-1"]
    step = guide.split("\n### 7.2")[1].split("\n0. ")[1].split("\n1. ")[0]
    assert "ubuntu@<the spare's ip>" in step and "`host_keys` in its entry" in step
    assert not run_launch([bob], ec2).admin_key_missed  # no --admin-key: nothing to say
    # Codex round 5 on #1327: stopped, without an Elastic IP, it has no address: never the one
    # its row kept, which AWS may have given another VM
    for inst in ec2.instances.values():
        inst["State"]["Name"] = "stopped"
        inst.pop("PublicIpAddress", None)
    summary = run_launch([{**bob, "ip": "203.0.113.99"}], ec2, admin_keys=[LAPTOP])
    assert summary.admin_key_missed == {"bob": ""}
    assert "bob (stopped: start it, then read its address)" in summary.text()


def test_spares_are_recorded_under_out_for_the_hand_over(tmp_path):
    path = tmp_path / "out" / "spares.json"
    spares = ac.spare_rows(2)
    spares[0].update(ip="203.0.113.50", host_keys="SHA256:a SHA256:b", instance_id="i-1")
    spares[1].update(ip="")  # not launched, no instance: not recorded
    key = "nt-agents-2026/us-west-2/zab-spare-1"
    assert launch.record_spares(spares, path, "us-west-2", "nt-agents-2026") == [key]
    entry = json.loads(path.read_text())[key]
    assert entry["ip"] == "203.0.113.50" and entry["host_keys"] == "SHA256:a SHA256:b"
    assert entry["name"] == "zab-spare-1" and entry["instance_id"] == "i-1"
    assert entry["region"] == "us-west-2" and entry["updated"]
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    # a rerun whose console no longer shows the keys keeps them for the same instance only
    spares[0]["host_keys"] = ""
    other = {"slug": "zab-spare-2", "spare": "1", "ip": "203.0.113.51", "host_keys": "SHA256:c"}
    launch.record_spares([spares[0], other], path, "us-west-2", "nt-agents-2026")
    data = json.loads(path.read_text())
    assert data[key]["host_keys"] == "SHA256:a SHA256:b"
    assert data["nt-agents-2026/us-west-2/zab-spare-2"]["host_keys"] == "SHA256:c"
    # codex on #154: a replacement on the same (reused, tagged) Elastic IP is another VM
    spares[0]["instance_id"] = "i-2"
    launch.record_spares([spares[0]], path, "us-west-2", "nt-agents-2026")
    assert json.loads(path.read_text())[key]["host_keys"] == ""


def test_a_stopped_spare_is_recorded_by_its_instance_with_its_host_keys(tmp_path):
    """#1406, item 2: a stopped spare has no address since #917, and `record_spares` left it out:
    absent from the file it was never written back, and the fingerprints a rerun read from its
    console were printed and lost. An entry of its instance keeps the address and mark it has;
    another instance's gives way whole; one from before #154, which names none, is left."""
    path = tmp_path / "spares.json"

    def record(iid: str, keys: str = "") -> dict:
        spare = dict(ac.spare_rows(1)[0], instance_id=iid, host_keys=keys)
        launch.record_spares([spare], path, "us-west-2", "nt-agents-2026", log=log.append)
        return json.loads(path.read_text())[f"{W2}/zab-spare-1"]

    log: list[str] = []
    entry = record("i-1")  # written back
    assert (entry["instance_id"], entry["ip"], entry["host_keys"]) == ("i-1", "", "")
    assert record("i-1", "SHA256:a")["host_keys"] == "SHA256:a"  # read since
    by_hand = {**entry, "ip": "203.0.113.5", "host_keys": "SHA256:a", "adopted_by": "alice"}
    path.write_text(json.dumps({f"{W2}/zab-spare-1": by_hand}))
    entry = record("i-1")
    assert [entry[k] for k in ("ip", "host_keys", "adopted_by")] == [
        "203.0.113.5", "SHA256:a", "alice"]  # fmt: skip
    entry = record("i-2")  # a new VM under the name: nothing of the old one's
    assert (entry["instance_id"], entry["ip"], entry["host_keys"]) == ("i-2", "", "")
    assert "adopted_by" not in entry
    old = {"name": "zab-spare-1", "ip": "203.0.113.5", "adopted_by": "alice"}
    path.write_text(json.dumps({f"{W2}/zab-spare-1": old}))
    assert not log and record("i-2") == old
    assert log[0].startswith(f"spares.json: {W2}/zab-spare-1 left as it is: it names no instance")


@pytest.mark.parametrize("text", ["{torn", "[]"])
def test_a_spares_file_that_doesnt_read_is_never_written_over(tmp_path, monkeypatch, capsys, text):
    """#1406, item 2: a spares.json that didn't read was replaced by this run's spares alone, and
    every other entry was lost. Refused before any launch, a dry run too, naming the file; and
    one torn during the run is left as it is, the run failed, the roster written."""
    path = tmp_path / "roster.csv"
    path.write_text("slug,email\nalice,alice@example.org\n")
    target = tmp_path / "spares.json"
    target.write_text(text)
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    argv = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1",
            "--spares", "1", "--spares-file", str(target)]  # fmt: skip
    for run in ([*argv, "--dry-run"], argv):
        assert with_scope(launch.main, run) == 1
        assert f"refusing to launch: {target} " in capsys.readouterr().err
    assert not ec2.calls and target.read_text() == text

    def torn(ip):  # during the wait for SSH
        target.write_text(text)
        return True

    target.unlink()
    monkeypatch.setattr(launch, "wait_for_ssh", torn)
    assert with_scope(launch.main, argv) == 1
    assert f"spares.json: NOT written: {target} " in capsys.readouterr().out
    assert target.read_text() == text and ac.read_roster(str(path))[0]["instance"]


def test_spares_in_two_regions_are_both_kept(tmp_path):
    """codex on #154: `--spares 1` in us-west-2 and in us-east-2 makes two `zab-spare-1`."""
    path = tmp_path / "spares.json"
    west = dict(ac.spare_rows(1)[0], ip="203.0.113.50", host_keys="SHA256:w", instance_id="i-w")
    east = dict(ac.spare_rows(1)[0], ip="198.51.100.7", host_keys="SHA256:e", instance_id="i-e")
    launch.record_spares([west], path, "us-west-2", "nt-agents-2026")
    launch.record_spares([east], path, "us-east-2", "nt-agents-2026")
    data = json.loads(path.read_text())
    assert data["nt-agents-2026/us-west-2/zab-spare-1"]["ip"] == "203.0.113.50"
    assert data["nt-agents-2026/us-east-2/zab-spare-1"]["ip"] == "198.51.100.7"


def test_main_records_the_spares_it_launched(tmp_path, monkeypatch):
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,email\nalice,alice@example.org\n")
    ec2 = FakeEc2()
    monkeypatch.setattr(launch, "Ec2", lambda region: ec2)
    monkeypatch.setattr(launch, "wait_for_ssh", lambda ip: True)
    base = ["--roster", str(roster), "--ami", "ami-1", "--security-group-id", "sg-1"]
    assert with_scope(launch.main, [*base, "--spares", "1"]) == 0
    data = json.loads(launch.SPARES_FILE.read_text())
    key = "nt-agents-2026/us-west-2/zab-spare-1"
    assert list(data) == [key] and data[key]["host_keys"].startswith("SHA256:")
    assert data[key]["instance_id"].startswith("i-")


# ----------------------------------------------- the roster write-back (PM on #36, Mon 22:30)


def _launch_main_with(tmp_path, monkeypatch, during):
    """`launch.main` with a fake launch that records two VMs, and `during(path)` run while it
    "launches" (another script writing the roster meanwhile)."""
    path = tmp_path / "roster.csv"
    path.write_text(ROSTER)

    def fake_launch(rows, ec2, opts, *, summary, spares):
        for i, row in enumerate(rows):
            row.update(host=f"ws-{row['slug']}", ip=f"203.0.113.{10 + i}", host_keys=f"SHA256:k{i}")
        during(path)

    monkeypatch.setattr(launch, "launch", fake_launch)
    monkeypatch.setattr(launch, "Ec2", lambda region: object())
    monkeypatch.setattr(launch, "check_security_group", lambda ec2, sg, **kw: None)
    monkeypatch.setattr(launch, "SPARES_FILE", tmp_path / "out" / "spares.json")
    rc = with_scope(
        launch.main, ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
    )
    return rc, path


def test_launch_writes_back_only_its_columns_into_the_roster_as_it_is_now(tmp_path, monkeypatch):
    """A launch takes 20 to 40 minutes; what another script wrote meanwhile (a `github_invite`
    from the `--invites-only` loop, a `zulip_user_id`) survives the launch's write-back."""

    def meanwhile(path):
        rows = ac.read_roster(str(path))
        rows[0]["zulip_user_id"] = "101"
        rows[1]["notes"] = "edited by hand"
        ac.write_roster(str(path), rows)

    rc, path = _launch_main_with(tmp_path, monkeypatch, meanwhile)
    assert rc == 0
    after = ac.read_roster(str(path))
    assert after[0]["zulip_user_id"] == "101" and after[1]["notes"] == "edited by hand"
    assert [r["host"] for r in after] == [f"ws-{r['slug']}" for r in after]
    assert after[1]["host_keys"] == "SHA256:k1" and after[0]["ip"] == "203.0.113.10"


def test_a_roster_broken_meanwhile_is_not_written_and_the_changes_are_printed(
    tmp_path, monkeypatch, capsys
):
    """PM nit on #166: a roster that no longer reads is left as it is, the run says to fix it
    and rerun, and prints what it would have recorded (the host keys above all)."""

    def break_it(path):
        path.write_text(path.read_text() + "zab-spare-9,x,y,z@example.org\n")

    rc, path = _launch_main_with(tmp_path, monkeypatch, break_it)
    assert rc == 1
    err = capsys.readouterr().err
    assert "roster NOT written" in err and "rerun launch.py" in err
    assert "host_keys=SHA256:k1" in err and "ws-" in err
    assert "SHA256:k1" not in path.read_text()
    # and once more after the summary, the last thing printed (PM on #36, Tue 09:15)
    assert err.rstrip().splitlines()[-1].startswith("roster NOT written (see the changes")


# ------------------------------------------------------- kept VMs: protect.py (issue #207)

TAG = ("workshop", "nt-agents-2026")


def test_every_instance_stops_on_shutdown_and_protect_adds_protection():
    params = launch.instance_params(fresh_row(), opts())
    assert params["InstanceInitiatedShutdownBehavior"] == "stop"
    assert "DisableApiTermination" not in params
    assert launch.instance_params(fresh_row(), opts(protect=True))["DisableApiTermination"] is True


def test_protect_turns_protection_on_and_shutdown_to_stop_once():
    ec2 = populated()
    ec2.attributes["i-00000001"][1] = "terminate"
    log: list[str] = []
    assert protect.protect(ec2, TAG, log=log.append) == 0
    assert ec2.attributes == {"i-00000001": [True, "stop"], "i-00000003": [True, "stop"]}
    assert log == [
        "alice i-00000001 (running): set termination protection on; on shutdown: terminate → stop",
        "bob-2 i-00000003 (running): set termination protection on",
        "reading it back until EC2 shows it, for 300 s at most",
        "alice i-00000001: termination protection on: set; EC2 shows it now",
        "bob-2 i-00000003: termination protection on: set; EC2 shows it now",
    ]
    ec2.calls.clear()
    log.clear()
    # idempotent, but for the protection on, written whatever EC2 reads, which may lag behind a
    # `--off` of moments ago (#378; Codex round 2 on #1424): nothing else changes
    assert protect.protect(ec2, TAG, log=log.append) == 0
    assert [c for c in ec2.calls if c[0].startswith("set_")] == [
        ("set_termination_protection", "i-00000001", True),
        ("set_termination_protection", "i-00000003", True),
    ]
    assert log[:2] == [
        "alice i-00000001 (running): set termination protection on again (EC2's reads can lag, "
        "#378)",
        "bob-2 i-00000003 (running): set termination protection on again (EC2's reads can lag, "
        "#378)",
    ]
    ec2.calls.clear()
    assert protect.protect(ec2, TAG, off=True, log=quiet) == 0  # off: as it reads
    assert protect.protect(ec2, TAG, off=True, log=log.append) == 0
    assert "unchanged (not protected, stops on shutdown)" in log[-1]


def test_protect_off_lifts_protection_but_keeps_stop_on_shutdown():
    ec2 = populated()
    protect.protect(ec2, TAG, log=quiet)
    ec2.attributes["i-00000003"][1] = "terminate"
    assert protect.protect(ec2, TAG, only=["bob-2"], off=True, log=quiet) == 0
    assert ec2.attributes == {"i-00000001": [True, "stop"], "i-00000003": [False, "stop"]}


def test_protect_dry_run_changes_nothing():
    ec2 = populated()
    log: list[str] = []
    assert protect.protect(ec2, TAG, dry_run=True, log=log.append) == 0
    assert not any(c[0].startswith("set_") for c in ec2.calls)
    assert log[0] == "alice i-00000001 (running): would set termination protection on"
    assert log[-1] == "dry run: nothing changed"


def test_protect_reports_an_unknown_slug_and_changes_nothing():
    ec2 = populated()
    log: list[str] = []
    assert protect.protect(ec2, TAG, only=["carol"], log=log.append) == 1
    assert log == ["carol: no live instance with workshop=nt-agents-2026"]
    assert not any(c[0].startswith("set_") for c in ec2.calls)


def test_a_failure_on_one_instance_does_not_stop_the_others():
    ec2 = populated()
    ec2.broken.add("i-00000001")
    log: list[str] = []
    assert protect.protect(ec2, TAG, log=log.append) == 1
    assert log[0] == "alice i-00000001: FAILED: UnauthorizedOperation"
    assert ec2.attributes["i-00000003"] == [True, "stop"]


def test_teardown_keeps_protected_vms_and_their_addresses():
    ec2 = populated()
    protect.protect(ec2, TAG, only=["alice"], log=quiet)
    ec2.calls.clear()
    log: list[str] = []
    assert teardown.teardown(ec2, TAG, region="us-west-2", yes=True, log=log.append) == 0
    assert [c for c in ec2.calls if c[0] == "terminate"] == [("terminate", ["i-00000003"])]
    assert list(ec2.addresses) == ["eipalloc-0002"]  # alice's address stays with her VM
    assert ec2.instances["i-00000001"]["State"]["Name"] == "running"
    assert log[0].startswith("keep i-00000001 ws-alice: termination protection is on")
    # with `--roster`, which refuses first a VM another row names (#1404; review of #1424, N2)
    assert "(protect.py --off --roster roster.csv --only alice first, if it is to go)" in log[0]
    log.clear()
    assert teardown.teardown(ec2, TAG, region="us-west-2", dry_run=True, roster="/w/roster.csv",
                             log=log.append) == 0  # fmt: skip
    assert "(protect.py --off --roster /w/roster.csv --only alice first, if" in log[0], log
    # a path with a space, quoted for a shell (Codex round 4 on #1453)
    log.clear()
    assert teardown.teardown(ec2, TAG, region="us-west-2", dry_run=True,
                             roster="/w/a workshop/roster.csv", log=log.append) == 0  # fmt: skip
    assert "(protect.py --off --roster '/w/a workshop/roster.csv' --only alice first, if" in log[0]


def test_strict_teardown_fails_on_a_vm_still_protected():
    """`--strict` (`!retire`, #559): a protected VM is never torn down, and fails the run; the
    others go, with their addresses."""
    ec2 = populated()
    protect.protect(ec2, TAG, only=["alice"], log=quiet)
    ec2.calls.clear()
    log: list[str] = []
    assert (
        teardown.teardown(ec2, TAG, region="us-west-2", yes=True, strict=True, log=log.append) == 1
    )
    assert [c for c in ec2.calls if c[0] == "terminate"] == [("terminate", ["i-00000003"])]
    assert list(ec2.addresses) == ["eipalloc-0002"]
    assert ec2.instances["i-00000001"]["State"]["Name"] == "running"
    refused = [line for line in log if line.startswith("refused i-00000001 ws-alice (participant")]
    assert refused and "--strict: every VM selected must go" in refused[0]
    ec2.calls.clear()  # alone: nothing else to do, and still a failure, with nothing ended
    assert (
        teardown.teardown(
            ec2, TAG, region="us-west-2", only=["alice"], yes=True, strict=True, log=quiet
        )
        == teardown.NOTHING_ENDED
    )
    assert not any(c[0] in ("terminate", "release_address") for c in ec2.calls)
    # its dry run lists it `keep`, and passes: the plan shows it
    assert (
        teardown.teardown(
            ec2, TAG, region="us-west-2", only=["alice"], dry_run=True, strict=True, log=quiet
        )
        == 0
    )
    protect.protect(ec2, TAG, only=["alice"], off=True, log=quiet)
    assert (
        teardown.teardown(
            ec2, TAG, region="us-west-2", only=["alice"], yes=True, strict=True, log=quiet
        )
        == 0
    )
    assert ec2.instances["i-00000001"]["State"]["Name"] == "shutting-down" and not ec2.addresses
    assert (
        teardown.teardown(
            ec2, TAG, region="us-west-2", only=["alice"], yes=True, strict=True, log=quiet
        )
        == 0
    )


def test_teardown_with_only_protected_vms_changes_nothing():
    ec2 = populated()
    protect.protect(ec2, TAG, log=quiet)
    ec2.calls.clear()
    assert (
        teardown.teardown(ec2, TAG, region="us-west-2", confirm=lambda q: pytest.fail(q), log=quiet)
        == 0
    )
    assert not any(c[0] in ("terminate", "release_address") for c in ec2.calls)


# ------------------------------- the admin server's flags and guard (ADMIN.md §3.2, issue #311)

#: The admin server tagged with the fleet's scope by mistake: it has no `participant` tag.
SERVER_TAGS = {"Name": "zab-admin", "workshop": "nt-agents-2026", "zab-admin": "nt"}


def add_server(ec2: FakeEc2, tags: dict[str, str] = SERVER_TAGS) -> tuple[str, str]:
    """An instance with `tags` and its associated Elastic IP: (instance id, allocation id)."""
    spec = [{"ResourceType": "instance", "Tags": ac.tag_list(tags)}]
    iid = ec2.run_instance(TagSpecifications=spec)
    aid = ec2.allocate_address(ac.tag_list(tags))
    ec2.associate_address(aid, iid)
    ec2.attributes[iid] = [True, "stop"]  # its own termination protection
    ec2.calls.clear()
    return iid, aid


def test_has_participant_and_only_slugs():
    assert ac.has_participant({"Tags": ac.tag_list({"participant": "alice"})})
    for tags in ({}, {"participant": ""}, {"participant": "  "}, {"Name": "ws-alice"}):
        assert not ac.has_participant({"Tags": ac.tag_list(tags)}), tags
    assert ac.only_slugs(None) == [] and ac.only_slugs([]) == []
    assert ac.only_slugs("alice") == ["alice"]  # the form before --only was repeatable
    assert ac.only_slugs(["bob", "alice", "bob"]) == ["bob", "alice"]


def test_teardown_never_selects_what_has_no_participant_tag():
    """The scope tags alone (no `--only`) find the server, a blank-tagged VM and a free address
    with the server's tags (allocated, not yet associated): all are listed as `skip`, never
    asked about, terminated or released; dry run and real run alike."""
    for dry_run in (True, False):
        ec2 = populated()
        server, server_ip = add_server(ec2)
        blank, blank_ip = add_server(ec2, {**SERVER_TAGS, "Name": "ws-x", "participant": " "})
        free = ec2.allocate_address(ac.tag_list(SERVER_TAGS))  # only the address guard stops it
        # M17 (review of #316): on alice's VM, which the run terminates, still not released
        on_alice = ec2.allocate_address(ac.tag_list(SERVER_TAGS))
        ec2.associate_address(on_alice, "i-00000001")
        ec2.calls.clear()
        log: list[str] = []
        assert (
            teardown.teardown(
                ec2, TAG, region="us-west-2", dry_run=dry_run, yes=True, log=log.append
            )
            == 0
        )
        lines = log[0].splitlines()
        assert lines[:6] == [
            "skip i-00000005 zab-admin: no participant tag (not a participant's VM or a spare)",
            "skip i-00000007 ws-x: no participant tag (not a participant's VM or a spare)",
            "skip eipalloc-0006 203.0.113.6: no participant tag",
            "skip eipalloc-0008 203.0.113.8: no participant tag",
            f"skip {free} 203.0.113.9: no participant tag",
            f"skip {on_alice} 203.0.113.10: no participant tag",
        ]
        assert [line.split()[1] for line in lines[6:]] == [
            "i-00000001", "i-00000003", "eipalloc-0002", "eipalloc-0004"
        ]  # fmt: skip
        assert ("release_address", on_alice) not in ec2.calls and on_alice in ec2.addresses
        assert ("protection", server) not in ec2.calls and ("protection", blank) not in ec2.calls
        for iid, aid in ((server, server_ip), (blank, blank_ip)):
            assert ec2.instances[iid]["State"]["Name"] == "running"
            assert ec2.addresses[aid]["InstanceId"] == iid
        assert free in ec2.addresses and ("release_address", free) not in ec2.calls
        terminated = [c for c in ec2.calls if c[0] == "terminate"]
        released = [c[1] for c in ec2.calls if c[0] == "release_address"]
        if dry_run:
            assert not terminated and not released and log[-1] == "dry run: nothing changed"
        else:
            assert terminated == [("terminate", ["i-00000001", "i-00000003"])]
            assert released == ["eipalloc-0002", "eipalloc-0004"]


def test_a_zab_admin_tag_wins_over_a_participant_tag_in_teardown_and_protect():
    """Defence in depth for a manual run, where no IAM deny applies: the server, tagged as
    alice by mistake, is still never selected, by the scope alone or by `--only alice`."""
    for only in (None, ["alice"]):
        ec2 = populated()
        server, server_ip = add_server(ec2, {**SERVER_TAGS, "participant": "alice"})
        log: list[str] = []
        assert (
            teardown.teardown(ec2, TAG, region="us-west-2", only=only, yes=True, log=log.append)
            == 0
        )
        lines = log[0].splitlines()
        assert f"skip {server} zab-admin: tagged zab-admin (not a participant's VM or a spare)" in (
            lines
        )
        assert f"skip {server_ip} 203.0.113.6: tagged zab-admin" in lines
        assert ("protection", server) not in ec2.calls and server_ip in ec2.addresses
        assert ec2.instances[server]["State"]["Name"] == "running"
        assert ("terminate", ["i-00000001"] + ([] if only else ["i-00000003"])) in ec2.calls
    ec2 = populated()
    server, _ = add_server(ec2, {**SERVER_TAGS, "participant": "alice"})
    for only in ((), ["alice"]):
        log = []
        assert protect.protect(ec2, TAG, only=only, off=True, log=log.append) == 0
        assert ec2.attributes[server] == [True, "stop"] and ("protection", server) not in ec2.calls
    assert log == ["alice i-00000001 (running): unchanged (not protected, stops on shutdown)"]


def test_a_zab_admin_tag_wins_over_a_participant_tag_in_launch():
    ec2 = FakeEc2()
    server, server_ip = add_server(
        ec2, {**SERVER_TAGS, **launch.participant_tags("alice", FLEET_SCOPE)}
    )
    free = ec2.allocate_address(
        ac.tag_list({**launch.participant_tags("alice", FLEET_SCOPE), "zab-admin": "x"})
    )
    ec2.calls.clear()
    out = launch.launch([fresh_row()], ec2, opts(), log=quiet, ssh_ready=lambda ip: True)
    kinds = [c[0] for c in ec2.calls]
    assert kinds.count("run_instance") == 1 and "associate_address" not in kinds
    assert ec2.addresses[server_ip]["InstanceId"] == server
    assert "InstanceId" not in ec2.addresses[free]
    theirs = (ec2.addresses[server_ip]["PublicIp"], ec2.addresses[free]["PublicIp"])
    assert out[0]["ip"] not in theirs


def test_a_failed_lookup_is_one_line_in_teardown_and_protect():
    class Down(FakeEc2):
        def find_instances(self, tags, states):
            raise RuntimeError("ExpiredToken: the token expired\nRequest ID: 1")

    for run in (
        lambda log: teardown.teardown(Down(), TAG, region="us-west-2", yes=True, log=log),
        lambda log: protect.protect(Down(), TAG, log=log),
    ):
        log: list[str] = []
        assert run(log.append) == 1  # never NOTHING_ENDED: no VM read (Codex round 1 on #1424)
        assert log == ["FAILED: the EC2 lookup: RuntimeError: ExpiredToken: the token expired"]


def test_teardown_with_only_the_server_in_scope_changes_nothing():
    ec2 = FakeEc2()
    add_server(ec2)
    log: list[str] = []
    rc = teardown.teardown(
        ec2, TAG, region="us-west-2", confirm=lambda q: pytest.fail(q), log=log.append
    )
    assert rc == 0 and log[0].startswith("skip i-00000001 zab-admin")
    assert not any(c[0] in ("terminate", "release_address") for c in ec2.calls)


def test_teardown_keeps_an_address_attached_to_an_instance_it_does_not_terminate():
    """A participant-tagged address on the server (or on any VM outside this run) stays. In a
    default VPC, `ReleaseAddress` would silently disassociate it from that instance and release
    it; in another VPC, AWS would refuse it partway through the list."""
    ec2 = populated()
    server, _ = add_server(ec2)
    stray = ec2.allocate_address(ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE)))
    ec2.associate_address(stray, server)
    ec2.calls.clear()
    log: list[str] = []
    assert (
        teardown.teardown(ec2, TAG, region="us-west-2", only=["alice"], yes=True, log=log.append)
        == 0
    )
    want = f"skip {stray} 203.0.113.7: attached to {server}, which this run does not terminate"
    assert want in log[0].splitlines()
    assert [c for c in ec2.calls if c[0] == "terminate"] == [("terminate", ["i-00000001"])]
    assert [c[1] for c in ec2.calls if c[0] == "release_address"] == ["eipalloc-0002"]
    assert ec2.addresses[stray]["InstanceId"] == server


def test_teardown_keeps_an_address_associated_with_a_network_interface_alone():
    """Associated with an interface that has no instance, an address has an `AssociationId` and
    no `InstanceId` (the `Address` shape): it is not free, and is never released."""
    ec2 = populated()
    eni = ec2.allocate_address(ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE)))
    ec2.addresses[eni].update(AssociationId="eipassoc-1", NetworkInterfaceId="eni-1")
    ec2.calls.clear()
    log: list[str] = []
    assert (
        teardown.teardown(ec2, TAG, region="us-west-2", only=["alice"], yes=True, log=log.append)
        == 0
    )
    want = f"skip {eni} 203.0.113.5: attached to eni-1, which this run does not terminate"
    assert want in log[0].splitlines()
    assert [c[1] for c in ec2.calls if c[0] == "release_address"] == ["eipalloc-0002"]
    assert eni in ec2.addresses


def test_teardown_only_is_repeatable_and_looks_up_each_slug():
    ec2 = populated()
    add_server(ec2)
    spare = ac.tag_list(launch.participant_tags("zab-spare-1", FLEET_SCOPE))
    iid = ec2.run_instance(TagSpecifications=[{"ResourceType": "instance", "Tags": spare}])
    ec2.calls.clear()
    only = ["alice", "zab-spare-1", "alice"]
    assert teardown.teardown(ec2, TAG, region="us-west-2", only=only, yes=True, log=quiet) == 0
    lookups = [c[1] for c in ec2.calls if c[0] in ("find_instances", "find_addresses")]
    scope = {"workshop": "nt-agents-2026"}
    by_slug = [{**scope, "participant": "alice"}, {**scope, "participant": "zab-spare-1"}]
    # instances, then addresses; each slug once, by its own tag; then the scope's addresses
    # once, read again just before their release (#1463, item 1)
    assert lookups == [*by_slug * 2, scope]
    assert [c for c in ec2.calls if c[0] == "terminate"] == [("terminate", ["i-00000001", iid])]
    assert ec2.instances["i-00000003"]["State"]["Name"] == "running"  # bob-2 was not named


def test_teardown_main_takes_only_repeatedly(monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(teardown, "Ec2", lambda region: object())
    monkeypatch.setattr(teardown, "teardown", lambda ec2, tag, **kw: seen.update(kw) or 0)
    assert with_scope(teardown.main, ["--only", "alice", "--only", "zab-spare-1", "--dry-run"]) == 0
    assert seen["only"] == ["alice", "zab-spare-1"] and seen["dry_run"] is True
    assert with_scope(teardown.main, []) == 0 and seen["only"] == []  # no --only: the whole scope


def test_protect_never_touches_an_instance_without_a_participant_tag():
    """`protect.py --off` must not lift the protection of a server tagged `workshop=…`."""
    ec2 = populated()
    server, _ = add_server(ec2)
    log: list[str] = []
    assert protect.protect(ec2, TAG, off=True, log=log.append) == 0
    assert log[0] == (
        "skip i-00000005 zab-admin: no participant tag (not a participant's VM or a spare)"
    )
    assert ec2.attributes[server] == [True, "stop"] and ("protection", server) not in ec2.calls
    assert [line.split()[1] for line in log[1:]] == ["i-00000001", "i-00000003"]
    for only in (["alice"], "alice"):  # a bare string is one slug, as in teardown
        log.clear()
        assert protect.protect(ec2, TAG, only=only, log=log.append) == 0
        assert log[0].startswith("alice i-00000001")  # with --only: no skips
        assert all("i-00000001" in line or line.startswith("reading it back") for line in log)


def test_launch_never_adopts_or_attaches_what_has_no_participant_tag():
    """Even named like her VM, the server is not taken for alice's, and neither its address nor
    a free one with the workshop tag alone is attached to her new VM."""
    ec2 = FakeEc2()
    server, server_ip = add_server(ec2, {**SERVER_TAGS, "Name": "ws-alice"})
    free = ec2.allocate_address(ac.tag_list({"workshop": "nt-agents-2026"}))
    ec2.calls.clear()
    out = launch.launch([fresh_row()], ec2, opts(), log=quiet, ssh_ready=lambda ip: True)
    assert [c[0] for c in ec2.calls].count("run_instance") == 1
    assert ec2.addresses[server_ip]["InstanceId"] == server
    assert "InstanceId" not in ec2.addresses[free]
    theirs = (ec2.addresses[server_ip]["PublicIp"], ec2.addresses[free]["PublicIp"])
    assert out[0]["ip"] and out[0]["ip"] not in theirs
    for call in ec2.calls:
        if call[0] in ("find_instances", "find_addresses"):
            assert call[1]["participant"] == "alice"


def test_launch_only_is_repeatable_across_rows_and_spares(tmp_path):
    path = tmp_path / "roster.csv"
    path.write_text(ROSTER)
    summary = launch.Summary()
    launch.launch(
        ac.read_roster(str(path)),
        FakeEc2(),
        opts(only=["bob-2", "zab-spare-2"]),
        log=quiet,
        ssh_ready=lambda ip: True,
        summary=summary,
        spares=ac.spare_rows(2),
    )
    assert summary.launched == ["bob-2", "zab-spare-2"]


def test_main_refuses_an_unknown_only_before_any_aws_call(tmp_path, monkeypatch, capsys):
    path = tmp_path / "roster.csv"
    path.write_text(ROSTER)
    base = ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]

    def no_aws(region):
        raise ImportError("no AWS in this test")  # tolerated by a dry run only

    monkeypatch.setattr(launch, "Ec2", no_aws)
    for extra in (["--only", "alice", "--only", "carol"], ["--only", "zab-spare-1"]):
        assert with_scope(launch.main, [*base, *extra]) == 1
        assert "no such roster row or spare" in capsys.readouterr().err
    target = tmp_path / "state" / "spares.json"
    argv = [*base, "--dry-run", "--spares", "1", "--spares-file", str(target)]
    assert with_scope(launch.main, [*argv, "--only", "alice", "--only", "zab-spare-1"]) == 0
    out = capsys.readouterr().out
    assert "ws-alice" in out and "ws-zab-spare-1" in out and "ws-bob-2" not in out
    assert not target.exists() and path.read_text() == ROSTER  # a dry run writes nothing


def test_main_records_spares_in_the_spares_file_given(tmp_path, monkeypatch, capsys):
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,email\nalice,alice@example.org\n")
    monkeypatch.setattr(launch, "Ec2", lambda region: FakeEc2())
    monkeypatch.setattr(launch, "wait_for_ssh", lambda ip: True)
    target = tmp_path / "state" / "spares.json"
    base = ["--roster", str(roster), "--ami", "ami-1", "--security-group-id", "sg-1"]
    assert with_scope(launch.main, [*base, "--spares", "1", "--spares-file", str(target)]) == 0
    assert list(json.loads(target.read_text())) == ["nt-agents-2026/us-west-2/zab-spare-1"]
    assert oct(target.stat().st_mode & 0o777) == "0o600"
    assert not launch.SPARES_FILE.exists()
    assert f"recorded in {target}" in capsys.readouterr().out


# ------------------------------------------------------------- a released address, given again


#: Alice's and bob-2's VMs at `populated()`'s addresses, carol's elsewhere (#604).
ADDRESSED = """slug,email,host,ip,host_keys,zulip_user_id
alice,alice@example.org,ws-alice,203.0.113.2,SHA256:a,101
bob-2,bob@example.org,ws-bob-2,203.0.113.4,SHA256:b,102
carol,carol@example.org,ws-carol,198.51.100.9,SHA256:c,103
"""


def test_teardown_forgets_the_rows_and_spares_whose_instance_it_terminated(tmp_path):
    """#917: a VM without an Elastic IP has no address to release. The row that names its
    instance loses its `instance` and `ip`, and keeps its `host`; so does the spare's entry. A
    VM kept protected keeps its row's; a row or a spare naming another instance, at the
    address one terminated had, stays."""
    ec2 = FakeEc2()
    for name in ("alice", "bob-2", "zab-spare-1"):
        existing_instance(ec2, name)  # i-00000001 to i-00000003, at 203.0.113.1 to .3
    ec2.attributes["i-00000002"][0] = True  # bob-2's: protected, kept
    path, spares = tmp_path / "roster.csv", tmp_path / "spares.json"
    path.write_text(
        "slug,email,host,ip,instance\nalice,a@example.org,ws-alice,203.0.113.1,i-00000001\n"
        "bob-2,b@example.org,ws-bob-2,203.0.113.2,i-00000002\n"
        "carol,c@example.org,ws-carol,203.0.113.3,i-0c0c0c0c\n"
    )
    spares.write_text(json.dumps({
        f"{W2}/zab-spare-1": {"name": "zab-spare-1", "instance_id": "i-00000003",
                              "ip": "203.0.113.3"},
        f"{W2}/zab-spare-2": {"name": "zab-spare-2", "instance_id": "i-0999", "ip": "203.0.113.1"},
    }))  # fmt: skip
    log: list[str] = []
    assert teardown.teardown(ec2, FLEET_SCOPE, region="us-west-2", yes=True, roster=str(path),
                             spares_file=str(spares), log=log.append) == 0  # fmt: skip
    rows = {r["slug"]: r for r in ac.read_roster(str(path))}
    assert [(rows[s]["ip"], rows[s]["instance"], rows[s]["host"]) for s in rows] == [
        ("", "", "ws-alice"), ("203.0.113.2", "i-00000002", "ws-bob-2"),
        ("203.0.113.3", "i-0c0c0c0c", "ws-carol"),
    ]  # fmt: skip
    assert list(json.loads(spares.read_text())) == [f"{W2}/zab-spare-2"]
    assert "roster: alice's instance i-00000001 and ip cleared (terminated; its host stays)" in log
    assert f"spares.json: {W2}/zab-spare-1 removed (its instance i-00000003 terminated)" in log


@pytest.mark.parametrize(("spare", "lifted"), [(False, False), (True, False), (True, True)])
def test_a_whole_teardown_clears_two_rows_at_one_ip(tmp_path, spare, lifted):
    """#1406: a teardown by hand of a whole workshop, no `--only`, doesn't read the roster before
    it ends the VMs, so two rows at one `ip` can't refuse it then: both are cleared after. With
    an unprotected spare, which a row may name, it is refused, unless `--handed-over` lifts
    that check (Codex rounds 2 and 3 on #1733)."""
    ec2 = FakeEc2()
    aid = ec2.allocate_address(ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE)))
    ip = ec2.associate_address(aid, existing_instance(ec2, "alice"))
    path = tmp_path / "roster.csv"
    path.write_text(f"slug,email,host,ip\nalice,a@example.org,ws-alice,{ip}\n"
                    f"bob,b@example.org,ws-bob,{ip}\n")  # fmt: skip
    if spare:
        existing_instance(ec2, "zab-spare-1")
    before = path.read_text()
    log: list[str] = []
    code = teardown.teardown(ec2, FLEET_SCOPE, region="us-west-2", yes=True, roster=str(path),
                             handed_over_ok=lifted, log=log.append)  # fmt: skip
    refused = spare and not lifted
    assert code == (teardown.NOTHING_ENDED if refused else 0), log
    if refused:
        assert log[0].startswith(f"refused: the roster doesn't read (duplicate ip '{ip}': "), log
        assert "so no spare is torn down: fix" in log[0] and path.read_text() == before
        assert not [c for c in ec2.calls if c[0] in ("terminate", "release_address")]
        return
    assert [(r["host"], r["ip"]) for r in ac.read_roster(str(path))] == [
        ("ws-alice", ""), ("ws-bob", "")]  # fmt: skip


def test_a_teardown_whose_wait_failed_still_forgets_what_it_ended(tmp_path):
    """Codex rounds 2 and 3 on #1327: EC2 took the termination, but the wait for it failed: the
    run fails, and forgets alice's row's instance and the spare's entry all the same, as the
    termination can't be undone and a retry the next day would no longer find them. A roster
    an earlier release's run left naming terminated VMs is forgotten by the next run, plan or
    none, while EC2 still lists them; its dry run changes nothing."""

    class Lagging(FakeEc2):
        def wait_terminated(self, ids):
            super().wait_terminated(ids)
            raise RuntimeError("Waiter InstanceTerminated failed: Max attempts exceeded")

    ec2 = Lagging()
    alice, spare = existing_instance(ec2, "alice"), existing_instance(ec2, "zab-spare-1")
    path, spares = tmp_path / "roster.csv", tmp_path / "spares.json"
    roster = f"slug,email,host,ip,instance\nalice,a@example.org,ws-alice,,{alice}\n"
    entries = json.dumps({f"{W2}/zab-spare-1": {"name": "zab-spare-1", "instance_id": spare}})
    path.write_text(roster)
    spares.write_text(entries)
    kw = {"region": "us-west-2", "roster": str(path), "spares_file": str(spares)}
    log: list[str] = []
    assert teardown.teardown(ec2, FLEET_SCOPE, yes=True, log=log.append, **kw) == 1
    assert ac.read_roster(str(path))[0]["instance"] == "" and json.loads(spares.read_text()) == {}
    assert f"spares.json: {W2}/zab-spare-1 removed (its instance {spare} terminated)" in log
    # an earlier release's run, which kept them: the next run forgets them
    path.write_text(roster)
    spares.write_text(entries)
    for inst in ec2.instances.values():
        inst["State"]["Name"] = "terminated"
    assert teardown.teardown(ec2, FLEET_SCOPE, dry_run=True, log=quiet, **kw) == 0
    assert (path.read_text(), spares.read_text()) == (roster, entries)
    assert teardown.teardown(ec2, FLEET_SCOPE, yes=True, log=quiet, **kw) == 0
    assert ac.read_roster(str(path))[0]["instance"] == "" and json.loads(spares.read_text()) == {}


@pytest.mark.parametrize(
    ("meanwhile", "left"),
    [
        ("198.51.100.5,i-00000001", ("", "")),
        ("198.51.100.5,i-00000002", ("i-00000002", "198.51.100.5")),
    ],
)
def test_a_terminated_vms_row_is_cleared_whole_or_not_at_all(tmp_path, monkeypatch, meanwhile,
                                                             left):  # fmt: skip
    """Codex round 4 on #1327: alice's VM, named by its instance, terminated; meanwhile another
    run wrote her row's `ip`, the address it read. Both columns are cleared, whatever `ip` the
    file has by then, never the instance alone, which would leave her row named by an address
    AWS reassigns. A row that names another instance by then is left as it is, and said."""
    path = tmp_path / "roster.csv"
    path.write_text("slug,email,host,ip,instance\nalice,a@example.org,ws-alice,,i-00000001\n")
    real = teardown.save_roster_changes

    def late(*args, **kw):
        path.write_text(f"slug,email,host,ip,instance\nalice,a@example.org,ws-alice,{meanwhile}\n")
        return real(*args, **kw)

    monkeypatch.setattr(teardown, "save_roster_changes", late)
    log: list[str] = []
    assert teardown.forget(str(path), set(), log.append, frozenset({"i-00000001"}))
    row = ac.read_roster(str(path))[0]
    assert (row["instance"], row["ip"], row["host"]) == (*left, "ws-alice")
    assert ("roster: alice left as it is: it names another instance by now" in log) == bool(left[0])


def test_teardown_clears_the_ip_of_the_rows_whose_address_it_released(tmp_path):
    """#604: with `--roster`, a row whose address was released loses its `ip`, and keeps its
    `host` (launch.py leaves it alone); the others, and the other columns, are as they were.
    A dry run, and a VM kept protected with its address, change nothing."""
    path = tmp_path / "roster.csv"
    path.write_text(ADDRESSED)
    ec2 = populated()
    ec2.attributes["i-00000001"][0] = True  # alice's VM is protected: kept, with its address
    log: list[str] = []
    scope = ("workshop", "nt-agents-2026")
    assert (
        teardown.teardown(
            ec2, scope, region="us-west-2", dry_run=True, roster=str(path), log=log.append
        )
        == 0
    )
    assert path.read_text() == ADDRESSED
    assert (
        teardown.teardown(
            ec2, scope, region="us-west-2", yes=True, roster=str(path), log=log.append
        )
        == 0
    )
    rows = {r["slug"]: r for r in ac.read_roster(str(path))}
    assert [rows[s]["ip"] for s in ("alice", "bob-2", "carol")] == ["203.0.113.2", "",
                                                                     "198.51.100.9"]  # fmt: skip
    assert rows["bob-2"]["host"] == "ws-bob-2" and rows["bob-2"]["zulip_user_id"] == "102"
    assert "roster: bob-2's ip 203.0.113.4 cleared (released; its host stays)" in log
    assert list(ec2.addresses) == ["eipalloc-0002"]  # alice's


def test_teardown_says_which_rows_to_clear_when_the_roster_doesnt_read(tmp_path):
    path = tmp_path / "roster.csv"
    path.write_text(ADDRESSED + "alice,again@example.org,,,,\n")  # a duplicate slug
    log: list[str] = []
    # with --only, which rows the VM is named by can't be told: nothing torn down (#917)
    ec2 = populated()
    rc = teardown.teardown(ec2, ("workshop", "nt-agents-2026"), only="bob-2", yes=True,
                           region="us-west-2", roster=str(path), log=log.append)  # fmt: skip
    assert rc == teardown.NOTHING_ENDED and log[0].startswith("refused: the roster doesn't read (")
    assert not [c for c in ec2.calls if c[0] in ("terminate", "release_address")]
    log.clear()  # the whole scope: no row outside the run, torn down, the rows said
    rc = teardown.teardown(populated(), ("workshop", "nt-agents-2026"), yes=True,
                           region="us-west-2", roster=str(path), log=log.append)  # fmt: skip
    said = [s for s in log if "clear by hand the ip of its rows at" in s]
    assert rc == 1 and said and "203.0.113.4" in said[0], log
    # no VM found (Codex round 2 on #1424, point 2): refused as before, but never NOTHING_ENDED,
    # which the bot reads as "its VM is still there"
    log.clear()
    rc = teardown.teardown(FakeEc2(), ("workshop", "nt-agents-2026"), only="bob-2", yes=True,
                           region="us-west-2", roster=str(path), log=log.append)  # fmt: skip
    assert rc == 1 and log[0].startswith("refused: the roster doesn't read ("), log


class Refusing(FakeEc2):
    """`populated()`'s EC2, refusing to terminate the VMs in `protected` (EC2's lag, #378) and
    to release the addresses in `kept`: what teardown.py doesn't release, it must not clear."""

    def __init__(self, protected: tuple[str, ...] = (), kept: tuple[str, ...] = ()) -> None:
        super().__init__()
        source = populated()
        self.instances, self.addresses, self.attributes = (
            source.instances, source.addresses, source.attributes,
        )  # fmt: skip
        self.protected, self.kept = set(protected), set(kept)

    def terminate(self, ids):
        self.calls.append(("terminate", list(ids)))
        for iid in ids:
            if iid in self.protected:
                exc = RuntimeError(f"An error occurred (OperationNotPermitted): {iid}")
                exc.response = {"Error": {"Code": "OperationNotPermitted", "Message": iid}}
                raise exc
        for iid in ids:
            self.instances[iid]["State"]["Name"] = "shutting-down"

    def release_address(self, aid):
        if aid in self.kept:
            raise RuntimeError(f"An error occurred (InvalidIPAddress.InUse): {aid}")
        super().release_address(aid)


@pytest.mark.parametrize("ec2_kw", [{"kept": ("eipalloc-0004",)}, {"protected": ("i-00000003",)}])
def test_teardown_clears_only_the_addresses_it_released(tmp_path, ec2_kw):
    """Review of #606: bob-2's address isn't released, its release refused or its VM still
    refused as protected after the retries: bob-2 keeps his `ip`, alice's is cleared, exit 1."""
    path = tmp_path / "roster.csv"
    path.write_text(ADDRESSED)
    clock, log = Clock(), []
    scope = ("workshop", "nt-agents-2026")
    rc = teardown.teardown(Refusing(**ec2_kw), scope, yes=True, roster=str(path),
                           region="us-west-2", log=log.append, sleep=clock.sleep,
                           clock=clock)  # fmt: skip
    rows = {r["slug"]: r for r in ac.read_roster(str(path))}
    assert rc == 1 and (rows["alice"]["ip"], rows["bob-2"]["ip"]) == ("", "203.0.113.4"), log


def test_a_launch_that_fails_after_the_address_still_clears_the_stale_row():
    """Review of #606: the address is recorded, then the SSH wait raises; the row that kept the
    address still loses it (`launch()`'s `finally`)."""
    rows = [
        {"slug": "zab-test-a", "email": "a@example.org", "host": "ws-zab-test-a",
         "ip": "203.0.113.176"},
        {"slug": "zab-test-r", "email": "r@example.org", "host": "", "ip": ""},
    ]  # fmt: skip

    def broken(ip):
        raise OSError("no route")

    summary = launch.Summary()
    launch.launch(rows, Recycling("203.0.113.176"), opts(only=["zab-test-r"]), log=quiet,
                  ssh_ready=broken, summary=summary)  # fmt: skip
    assert "zab-test-r" in summary.failed and rows[0]["ip"] == "" and "zab-test-a" in summary.stale


def test_a_spare_launched_at_the_address_a_row_named_by_its_instance_had_clears_nothing():
    """The review of #1327 (N2): a spare launched now at the address alice's VM, named by its
    instance, had once: her `ip` is a cache of where it was, neither cleared nor reported, as for
    a participant launched there. A row named by that address, launched before #917, still is
    (#604): the address is the new spare's now."""
    summary = launch.Summary()
    summary.addresses["zab-spare-1"] = "203.0.113.9"
    alice = {"slug": "alice", "email": "a@example.org", "ip": "203.0.113.9",
             "instance": "i-0a0a0a0a"}  # fmt: skip
    launch._forget_stale([alice], "zab-spare-1", summary, quiet)
    assert alice["ip"] == "203.0.113.9" and not summary.stale and not summary.cleared
    bob = {"slug": "bob", "email": "b@example.org", "ip": "203.0.113.9"}
    launch._forget_stale([bob], "zab-spare-1", summary, quiet)
    assert bob["ip"] == "" and summary.cleared == {"bob": "203.0.113.9"}


def test_a_row_at_an_existing_spares_address_is_reported_not_cleared():
    """Review of #606: the hand-over by hand (ORGANIZERS §7.2) gave bob zab-spare-1's address and
    host keys, and left the VM tagged as the spare. `!launch all spares=2` reports bob, and leaves
    his row alone; a spare launched in this run clears nothing of his."""
    ec2 = FakeEc2()
    iid = existing_instance(ec2, "zab-spare-1")
    aid = ec2.allocate_address(ac.tag_list(launch.participant_tags("zab-spare-1", FLEET_SCOPE)))
    ip = ec2.associate_address(aid, iid)
    bob = {"slug": "bob", "email": "b@example.org", "host": "ws-bob", "ip": ip,
           "host_keys": "SHA256:spare1"}  # fmt: skip
    summary = run_launch([bob], ec2, spares=2, spares_rows=ac.spare_rows(2), region="us-west-2")
    assert bob["ip"] == ip and summary.stale == {}
    assert summary.held["bob"].startswith(f"holds zab-spare-1's address {ip}: a spare handed")
    assert f"check bob: holds zab-spare-1's address {ip}" in summary.text()
    assert "zab-spare-2" in summary.launched


class Recycling(FakeEc2):
    """EC2 that gives the next VM launched the address in `again`, as it gave zab-test-a's
    Elastic IP, released by A9 step 6, to zab-test-r on Oct 23 (#604); since #917, as the
    address it assigns."""

    def __init__(self, again: str) -> None:
        super().__init__()
        self.again = again

    def run_instance(self, **params):
        iid = super().run_instance(**params)
        self.instances[iid]["PublicIpAddress"] = self.again
        return iid


def test_a_launch_given_a_released_address_clears_it_from_the_row_that_kept_it(tmp_path):
    """#604: the row whose VM was torn down (before `teardown.py --roster`) kept its `ip`. The
    new VM's row gets it, the stale row loses it and keeps its `host`, and the roster written
    back is one that every admin script reads again."""
    import admin_common

    rows = [
        {"slug": "zab-test-a", "email": "a@example.org", "host": "ws-zab-test-a",
         "ip": "203.0.113.176"},
        {"slug": "zab-test-r", "email": "r@example.org", "host": "", "ip": ""},
    ]  # fmt: skip
    ec2 = Recycling("203.0.113.176")
    summary = run_launch(rows, ec2, only=["zab-test-r"])
    assert [r["ip"] for r in rows] == ["", "203.0.113.176"]
    assert rows[0]["host"] == "ws-zab-test-a" and summary.launched == ["zab-test-r"]
    assert summary.stale == {"zab-test-a": "its ip 203.0.113.176 is on zab-test-r's VM now "
                             "(released with its own, given again): cleared"}  # fmt: skip
    assert "stale ip zab-test-a: its ip 203.0.113.176" in summary.text()
    admin_common.check_duplicates(rows)  # what refused the roster on Oct 23
    with pytest.raises(ValueError, match=r"duplicate ip .*launch.py --only <the row whose VM"):
        legacy = dict(rows[1], instance="")  # two rows reached at their `ip` (#917)
        admin_common.check_duplicates([dict(rows[0], ip="203.0.113.176"), legacy])


def test_a_conditional_change_applies_only_while_the_file_has_the_value(tmp_path):
    """Codex on #606: `expect` clears a stale `ip` only while the roster still holds it."""
    path = tmp_path / "roster.csv"
    path.write_text(ADDRESSED)
    changes = {"alice": {"ip": ""}, "bob-2": {"ip": "", "host_keys": "SHA256:new"}}
    expect = {"alice": {"ip": "203.0.113.2"}, "bob-2": {"ip": "198.51.100.1"}}
    assert ac.merge_roster_changes(str(path), changes, expect) == []
    rows = {r["slug"]: r for r in ac.read_roster(str(path))}
    assert rows["alice"]["ip"] == ""  # still the stale value: cleared
    assert (rows["bob-2"]["ip"], rows["bob-2"]["host_keys"]) == ("203.0.113.4", "SHA256:new")


def test_a_launch_keeps_an_address_written_meanwhile_on_the_row_it_cleared(tmp_path, monkeypatch):
    """Codex on #606: zab-test-a's stale address went to zab-test-r, and a spare was handed over
    to zab-test-a by hand while the launch ran. The launch's write clears zab-test-a's `ip` only
    if the file still has the stale one, so the spare's address stays."""
    path = tmp_path / "roster.csv"
    path.write_text("slug,email,host,ip\nzab-test-a,a@example.org,ws-zab-test-a,203.0.113.176\n"
                    "zab-test-r,r@example.org,,\n")  # fmt: skip

    def fake_launch(rows, ec2, opts, *, summary, spares):
        stale, new = rows
        new.update(host="ws-zab-test-r", ip="203.0.113.176")
        summary.addresses["zab-test-r"] = "203.0.113.176"
        launch._forget_stale(rows, "zab-test-r", summary, quiet)
        assert stale["ip"] == "" and summary.cleared == {"zab-test-a": "203.0.113.176"}
        text = path.read_text().replace("ws-zab-test-a,203.0.113.176", "ws-zab-test-a,198.51.100.7")
        path.write_text(text)  # zab-test-a's hand-over, by hand, meanwhile

    monkeypatch.setattr(launch, "launch", fake_launch)
    monkeypatch.setattr(launch, "Ec2", lambda region: object())
    monkeypatch.setattr(launch, "check_security_group", lambda ec2, sg, **kw: None)
    assert (
        with_scope(
            launch.main, ["--roster", str(path), "--ami", "ami-1", "--security-group-id", "sg-1"]
        )
        == 0
    )
    rows = {r["slug"]: r for r in ac.read_roster(str(path))}
    assert (rows["zab-test-a"]["ip"], rows["zab-test-r"]["ip"]) == (
        "198.51.100.7",
        "203.0.113.176",
    )


def test_a_launch_unsticks_a_roster_where_two_rows_have_one_address():
    """#604: a roster stuck already. A run for the row whose VM EC2 shows the address on clears
    the other's; a run for the stale row alone (no VM, its host recorded: left alone) and a
    dry run clear nothing, since neither learns from EC2 where the address is."""
    ec2 = FakeEc2()
    iid = existing_instance(ec2, "zab-test-r")
    aid = ec2.allocate_address(ac.tag_list(launch.participant_tags("zab-test-r", FLEET_SCOPE)))
    ip = ec2.associate_address(aid, iid)

    def stuck():
        return [
            {"slug": "zab-test-a", "email": "a@example.org", "host": "ws-zab-test-a", "ip": ip},
            {"slug": "zab-test-r", "email": "r@example.org", "host": "ws-zab-test-r", "ip": ip,
             "host_keys": "SHA256:r"},
        ]  # fmt: skip

    for kw in (
        {"only": ["zab-test-a"], "region": "us-west-2"},  # its host: left alone
        {"only": ["zab-test-r"], "dry_run": True},
    ):
        rows = stuck()
        assert run_launch(rows, ec2, **kw).stale == {} and rows == stuck(), kw
    rows = stuck()
    summary = run_launch(rows, ec2, only=["zab-test-r"])
    assert [r["ip"] for r in rows] == ["", ip] and set(summary.stale) == {"zab-test-a"}
    assert summary.existing == ["zab-test-r"] and "run_instance" not in [c[0] for c in ec2.calls]


def test_a_rows_ip_written_meanwhile_is_not_cleared_by_teardown(tmp_path, monkeypatch):
    """#611's criterion 5: `forget`'s `expect` guard. bob-2's address is released; by then the
    file has another `ip` for bob-2 (a hand-over meanwhile), which stays. Without the guard,
    the write would clear it."""
    path = tmp_path / "roster.csv"
    path.write_text(ADDRESSED.replace("203.0.113.4", "198.51.100.44"))  # the file, now
    read = ac.read_roster  # what teardown.py read before the write: bob-2 at the released one
    monkeypatch.setattr(teardown, "read_roster", lambda p, **kw: [
        {**r, "ip": "203.0.113.4"} if r["slug"] == "bob-2" else r for r in read(p, **kw)
    ])  # fmt: skip
    assert teardown.forget(str(path), {"203.0.113.4"}, quiet)
    rows = {r["slug"]: r for r in ac.read_roster(str(path))}
    assert rows["bob-2"]["ip"] == "198.51.100.44" and rows["alice"]["ip"] == "203.0.113.2"


# ----------------------------------------------- spares.json after a teardown, a launch (#607)

W2 = "nt-agents-2026/us-west-2"


def spares_file(tmp_path, entries: dict) -> str:
    path = tmp_path / "spares.json"
    path.write_text(json.dumps(entries))
    return str(path)


def test_teardown_drops_the_spares_json_entries_at_the_addresses_it_released(tmp_path):
    """#607: a spare torn down, and an adopted one's entry once its row's VM is, go; an entry
    at an address kept (a protected VM), another region's or another scope's, stays; written
    atomically, 0600. A dry run changes nothing."""
    ec2 = populated()  # alice's VM at 203.0.113.2, bob-2's at 203.0.113.4
    ec2.attributes["i-00000001"][0] = True  # alice's is protected: kept, with its address
    entries = {
        f"{W2}/zab-spare-1": {"name": "zab-spare-1", "ip": "203.0.113.4", "adopted_by": "bob-2"},
        f"{W2}/zab-spare-2": {"name": "zab-spare-2", "ip": "203.0.113.2"},
        "nt-agents-2026/us-east-2/zab-spare-1": {"name": "zab-spare-1", "ip": "203.0.113.4"},
        "other-event/us-west-2/zab-spare-1": {"name": "zab-spare-1", "ip": "203.0.113.4"},
    }
    path = spares_file(tmp_path, entries)
    scope, log = ("workshop", "nt-agents-2026"), []
    assert (
        teardown.teardown(
            ec2, scope, region="us-west-2", dry_run=True, spares_file=path, log=log.append
        )
        == 0
    )
    assert json.loads(open(path).read()) == entries
    rc = teardown.teardown(ec2, scope, yes=True, spares_file=path, region="us-west-2",
                           log=log.append)  # fmt: skip
    assert rc == 0, log
    left = json.loads(open(path).read())
    assert sorted(left) == sorted(set(entries) - {f"{W2}/zab-spare-1"})
    assert f"spares.json: {W2}/zab-spare-1 removed (its address 203.0.113.4 released)" in log
    assert oct((tmp_path / "spares.json").stat().st_mode & 0o777) == "0o600"


@pytest.mark.parametrize("ec2_kw", [{"kept": ("eipalloc-0004",)}, {"protected": ("i-00000003",)}])
def test_teardown_drops_only_the_spares_whose_address_it_released(tmp_path, ec2_kw):
    """#607's "only for addresses actually released": a release refused, or a VM still refused
    as protected, keeps its spare's entry."""
    entries = {f"{W2}/zab-spare-1": {"name": "zab-spare-1", "ip": "203.0.113.4"},
               f"{W2}/zab-spare-2": {"name": "zab-spare-2", "ip": "203.0.113.2"}}  # fmt: skip
    path, clock = spares_file(tmp_path, entries), Clock()
    rc = teardown.teardown(Refusing(**ec2_kw), ("workshop", "nt-agents-2026"), yes=True,
                           region="us-west-2", spares_file=path, log=quiet, sleep=clock.sleep,
                           clock=clock)  # fmt: skip
    assert rc == 1 and sorted(json.loads(open(path).read())) == [f"{W2}/zab-spare-1"]


def test_a_protected_handed_over_spare_never_refuses_the_rest(tmp_path):
    """Codex round 7 on #1311: zab-spare-1, handed over to alice by hand, is protected, so kept
    as every protected VM is; the run ends bob's VM all the same."""
    ec2 = FakeEc2()
    spare, bob = existing_instance(ec2, "zab-spare-1"), existing_instance(ec2, "bob")
    ec2.attributes[spare][0] = True
    path = tmp_path / "roster.csv"
    path.write_text(f"slug,email,host,instance\nalice,a@example.org,ws-alice,{spare}\n")
    assert teardown.teardown(ec2, FLEET_SCOPE, region="us-west-2", yes=True, roster=str(path),
                             log=quiet) == 0  # fmt: skip
    assert [c[1] for c in ec2.calls if c[0] == "terminate"] == [[bob]]


def shared_vm(tmp_path, tagged: str, alice: str, bob: str):
    """A VM tagged `tagged`, with an Elastic IP, that the roster's alice and bob both name, each
    by its `instance` or at that address (`alice`, `bob`: "instance" or "ip")."""
    ec2 = FakeEc2()
    iid = existing_instance(ec2, tagged)
    aid = ec2.allocate_address(ac.tag_list(launch.participant_tags(tagged, FLEET_SCOPE)))
    ip = ec2.associate_address(aid, iid)
    ec2.instances[iid]["PublicIpAddress"] = ip  # as EC2 describes it
    cell = {"instance": (iid, "198.51.100.40"), "ip": ("", ip)}
    path = tmp_path / "roster.csv"
    path.write_text("slug,email,host,ip,instance\n"
                    f"alice,a@example.org,ws-alice,{cell[alice][1]},{cell[alice][0]}\n"
                    f"bob,b@example.org,ws-bob,{cell[bob][1]},{cell[bob][0]}\n")  # fmt: skip
    return ec2, iid, ip, path


@pytest.mark.parametrize(
    ("tagged", "alice", "bob", "only"),
    [
        ("alice", "instance", "ip", "alice"),  # Codex on #1311 at 2aa93bbf, reproduced
        ("bob", "instance", "ip", "bob"),  # the mirror: bob's legacy VM, alice's by instance
    ],
)
def test_teardown_refuses_a_vm_a_row_outside_the_run_names(tmp_path, tagged, alice, bob, only):
    """#917, README.md §4's "One VM, one row": a VM `--only` selects that a row outside the run
    names too, by its instance or at an address EC2 shows on it, is never terminated. The whole
    run is refused, dry run or not, naming the VM and both rows: nothing terminated, released
    or written, bob's `ip` kept. The refusal says which row is likely wrong, by the VM's tag, as
    protect.py's does, and keeps `--handed-over` for a VM whose other row's work was saved
    otherwise (#1404, item 6; Codex round 2 on #1424, point 4)."""
    ec2, iid, ip, path = shared_vm(tmp_path, tagged, alice, bob)
    before = path.read_text()
    wrong = "bob's `ip` is usually stale (clear it)" if tagged == "alice" else (
        "alice's `instance` names it by mistake (correct it)")  # fmt: skip
    for dry_run in (True, False):
        log: list[str] = []
        assert teardown.teardown(ec2, FLEET_SCOPE, only=[only], region="us-west-2", yes=True,
                                 dry_run=dry_run, roster=str(path),
                                 log=log.append) == teardown.NOTHING_ENDED  # fmt: skip
        assert log[0].startswith(f"refused: {iid} (participant {tagged}) is named in the roster ")
        assert "alice (" in log[0] and "bob (" in log[0] and f"its ip {ip}" in log[0], log[0]
        assert log[0].endswith(
            f"a row outside this run among them: never terminated then; it is tagged "
            f"participant={tagged}, so the other row is likely wrong: {wrong}; check, then fix it "
            '(workshop/admin/README.md §4, "One VM, one row"); --handed-over, by hand, is for a VM '
            "whose other row's work was saved otherwise"
        ), log[0]
        assert log[-1] == "nothing terminated, released or written"
        assert not [c for c in ec2.calls if c[0] in ("terminate", "release_address")]
        assert path.read_text() == before


def test_two_rows_at_one_ip_refuse_a_teardown_and_protection_off(tmp_path):
    """#1406, item 4: two rows without an `instance` at one `ip` are a roster that doesn't read,
    for teardown.py and `protect.py --off` as for every script: refused, dry run or not, with the
    fix, nothing terminated, unprotected, released or written."""
    ec2, iid, ip, path = shared_vm(tmp_path, "alice", "ip", "ip")
    before = path.read_text()
    ec2.attributes[iid] = [True, "stop"]
    fault = f"the roster doesn't read (duplicate ip '{ip}': rows alice and bob. One of them kept"
    for dry_run in (True, False):
        log: list[str] = []
        run = {"only": ["alice"], "roster": str(path), "dry_run": dry_run, "log": log.append}
        assert teardown.teardown(ec2, FLEET_SCOPE, region="us-west-2", yes=True, **run) == (
            teardown.NOTHING_ENDED
        )
        assert log[0].startswith(f"refused: {fault}"), log
        assert log[-1] == "nothing terminated, released or written"
        assert protect.protect(ec2, FLEET_SCOPE, off=True, **run) == 1
        assert log[-1].startswith(f"refused: {fault}") and "launch.py --only" in log[-1], log
    assert not [c for c in ec2.calls if c[0] in ("terminate", "release_address")]
    assert path.read_text() == before and ec2.attributes[iid] == [True, "stop"]


def test_teardown_checks_again_after_its_question_and_a_protected_vm_too(tmp_path):
    """Codex round 1 on #1372: a row that comes to name the VM while the question waits is seen
    by the check made again after the answer, nothing terminated; and a protected VM another
    row names refuses the run (dry run included), as `!retire` lifts its protection before its
    teardown."""
    ec2, iid, ip, path = shared_vm(tmp_path, "alice", "instance", "ip")
    alone = path.read_text().replace(f"bob,b@example.org,ws-bob,{ip},\n", "")
    path.write_text(alone)  # bob's row not there yet

    def meanwhile(question: str) -> str:
        path.write_text(alone + f"bob,b@example.org,ws-bob,{ip},\n")
        return "y"

    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice"], region="us-west-2", confirm=meanwhile,
                           roster=str(path), log=log.append)  # fmt: skip
    assert rc == teardown.NOTHING_ENDED and log[-1] == "nothing terminated, released or written"
    assert f"bob (its ip {ip})" in log[-2] and not [c for c in ec2.calls if c[0] == "terminate"]
    ec2.attributes[iid] = [True, "stop"]  # protected, bob's row there
    for dry_run in (True, False):
        log.clear()
        rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice"], region="us-west-2", yes=True,
                               dry_run=dry_run, roster=str(path), log=log.append)  # fmt: skip
        assert rc == teardown.NOTHING_ENDED, log
        assert log[0].startswith(f"refused: {iid} (participant alice)"), log


def test_protect_off_refuses_a_vm_a_row_outside_the_run_names(tmp_path, monkeypatch):
    """#1404, item 1 (review 7477944422 on #1372, N6): alice's kept VM is named by bob's row
    too. `protect.py --off --roster --only alice` (`!retire`'s step before her teardown, which
    would refuse it) lifts nothing, dry run or not: the run is refused whole, naming the VM, both
    rows and which to fix, exit `NAMED`. The protection turned on, or the whole scope (no row
    outside it): as before. A roster that doesn't read refuses it too."""
    ec2, iid, ip, path = shared_vm(tmp_path, "alice", "instance", "ip")
    ec2.attributes[iid] = [True, "stop"]
    for dry_run in (True, False):
        log: list[str] = []
        assert protect.protect(ec2, FLEET_SCOPE, only=["alice"], off=True, roster=str(path),
                               dry_run=dry_run, log=log.append) == protect.NAMED  # fmt: skip
        assert log == [
            f"refused: {iid} (participant alice) is named in the roster by alice (its instance "
            f"{iid}); bob (its ip {ip}), a row outside this run among them: its termination "
            "protection is never lifted then, as no teardown of this run would end it; it is "
            "tagged participant=alice, so the other row is likely wrong: bob's `ip` is usually "
            'stale (clear it); check, then fix it (workshop/admin/README.md §4, "One VM, one '
            'row")',
            "nothing changed",
        ]
        assert ec2.attributes[iid] == [True, "stop"]
        assert not [c for c in ec2.calls if c[0].startswith("set_")]
    # the mirror (Codex round 1 on #1424, point 2): bob's own VM, at his `ip`; alice's row names
    # it by its instance, by mistake. The advice is about alice's row, never bob's `ip`
    (tmp_path / "b").mkdir()
    ec2b, iidb, _, pathb = shared_vm(tmp_path / "b", "bob", "instance", "ip")
    log = []
    assert protect.protect(ec2b, FLEET_SCOPE, only=["bob"], off=True, roster=str(pathb),
                           log=log.append) == protect.NAMED  # fmt: skip
    assert log[0].endswith(
        "it is tagged participant=bob, so the other row is likely wrong: alice's `instance` "
        'names it by mistake (correct it); check, then fix it (workshop/admin/README.md §4, "One '
        'VM, one row")'
    ), log[0]
    # neither row is the tag's (a spare handed over by hand): which is right is checked
    naming = ac.Naming(ac.read_roster(str(pathb)))
    spare = {**ec2b.instances[iidb], "Tags": [{"Key": "participant", "Value": "zab-spare-1"}]}
    assert naming.fix(spare) == (
        "check which row is right (it is tagged participant=zab-spare-1): the one named by its "
        'address is usually stale: clear its `ip` (workshop/admin/README.md §4, "One VM, one '
        'row")'
    )
    # one row alone (Codex round 2 on #1424, point 3): zab-spare-1, handed over to alice by hand
    # at its address. Refused all the same, and her `ip`, which may be right, is never to clear
    (tmp_path / "s").mkdir()
    ec2s, iids, ips, paths = shared_vm(tmp_path / "s", "zab-spare-1", "ip", "instance")
    paths.write_text(f"slug,email,host,ip\nalice,a@example.org,ws-alice,{ips}\n")
    log = []
    assert protect.protect(ec2s, FLEET_SCOPE, only=["zab-spare-1"], off=True, roster=str(paths),
                           log=log.append) == protect.NAMED  # fmt: skip
    assert log[0] == (
        f"refused: {iids} (participant zab-spare-1) is named in the roster by alice (its ip "
        f"{ips}), a row outside this run among them: its termination protection is never lifted "
        "then, as no teardown of this run would end it; alice's row alone names it, tagged "
        "participant=zab-spare-1: check whose VM it is; a spare handed over by hand (ORGANIZERS "
        "§7.2) is that row's, and goes with it by hand; otherwise correct that row "
        '(workshop/admin/README.md §4, "One VM, one row")'
    )
    assert protect.protect(ec2, FLEET_SCOPE, only=["alice"], roster=str(path), log=quiet) == 0
    path.write_text(path.read_text() + "alice,again@example.org,,,\n")  # a duplicate slug
    log.clear()
    assert protect.protect(ec2, FLEET_SCOPE, only=["alice"], off=True, roster=str(path),
                           log=log.append) == 1  # fmt: skip
    assert log[0].startswith("refused: the roster doesn't read (") and ec2.attributes[iid][0]
    seen: dict = {}
    monkeypatch.setattr(protect, "Ec2", lambda region: ec2)
    monkeypatch.setattr(protect, "protect", lambda ec2_, tag, **kw: seen.update(kw) or 0)
    assert with_scope(protect.main, ["--off", "--roster", str(path), "--only", "alice"]) == 0
    assert seen["roster"] == str(path) and seen["off"] is True
    monkeypatch.undo()
    path.write_text(path.read_text().replace("alice,again@example.org,,,\n", ""))
    assert protect.protect(ec2, FLEET_SCOPE, off=True, roster=str(path), log=quiet) == 0
    assert ec2.attributes[iid][0] is False  # the whole scope: no row is outside it


class OnceProtected(FakeEc2):
    """EC2 that refuses the first two terminations as protected (the batch, and its VM's first
    try alone: #378's lag), then takes them."""

    def __init__(self) -> None:
        super().__init__()
        self.refusals = 2

    def terminate(self, ids):
        if self.refusals:
            self.refusals -= 1
            self.calls.append(("refused", list(ids)))
            exc = RuntimeError(f"An error occurred (OperationNotPermitted): {ids[0]}")
            exc.response = {"Error": {"Code": "OperationNotPermitted", "Message": ids[0]}}
            raise exc
        return super().terminate(ids)


@pytest.mark.parametrize("when", ["question", "retry"])
def test_a_vm_handed_over_during_the_run_is_never_ended(tmp_path, when):
    """Codex round 2 on #1372: while the question waits, the VM is retagged to bob and his row
    takes its instance; or, while a VM EC2 refused as protected waits for its retry, bob's row
    comes to name it. Each is checked again just before (`read_again`): the VM is not
    terminated, its address kept, and the run exits 1."""
    ec2 = OnceProtected() if when == "retry" else FakeEc2()
    iid = existing_instance(ec2, "alice")
    aid = ec2.allocate_address(ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE)))
    ip = ec2.associate_address(aid, iid)
    ec2.instances[iid]["PublicIpAddress"] = ip
    path = tmp_path / "roster.csv"
    alone = f"slug,email,host,ip,instance\nalice,a@example.org,ws-alice,198.51.100.40,{iid}\n"
    path.write_text(alone)
    log: list[str] = []

    def question(text: str) -> str:  # retagged to bob, whose row names it by its instance
        ec2.instances[iid]["Tags"] = ac.tag_list(launch.participant_tags("bob", FLEET_SCOPE))
        path.write_text(alone.replace(f",{iid}\n", ",\n") + f"bob,b@example.org,,,{iid}\n")
        return "y"

    def meanwhile(seconds: float) -> None:  # bob's row comes to name it, at its address
        path.write_text(alone + f"bob,b@example.org,ws-bob,{ip},\n")

    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice"], region="us-west-2",
                           yes=when == "retry", confirm=question, sleep=meanwhile,
                           clock=lambda: 0.0, roster=str(path), log=log.append)  # fmt: skip
    # never NOTHING_ENDED: a termination was sent, or the VM was lost to the read again
    # (Codex rounds 1 and 3 on #1424); a roster conflict alone after the question is 3
    # (`test_teardown_checks_again_after_its_question_and_a_protected_vm_too`)
    assert rc == 1, log
    assert not [c for c in ec2.calls if c[0] in ("terminate", "release_address")], ec2.calls
    if when == "question":
        assert (
            log[-2] == f"refused: {iid} no longer selected by --only (retagged, or gone): not ended"
        )
    else:
        said = next(line for line in log if line.startswith(f"refused {iid} "))
        assert "not tried again: " in said and f"bob (its ip {ip})" in said, said
        assert f"keep {aid} {ip}: its instance {iid} is not terminated" in "\n".join(log)


def test_the_first_try_alone_is_checked_again_too(tmp_path):
    """Codex round 3 on #1372: EC2 refuses the call for all, and a row outside the run comes to
    name the VM at that moment. The first try alone that follows is checked again too, one read
    of the VMs for the round: nothing terminated, its address kept."""
    ec2 = FakeEc2()
    iid = existing_instance(ec2, "alice")
    aid = ec2.allocate_address(ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE)))
    ip = ec2.associate_address(aid, iid)
    ec2.instances[iid]["PublicIpAddress"] = ip
    path = tmp_path / "roster.csv"
    alone = f"slug,email,host,ip,instance\nalice,a@example.org,ws-alice,198.51.100.40,{iid}\n"
    path.write_text(alone)
    taken: list[list[str]] = []

    def terminate(ids):  # the call for all refused; bob's row names the VM from then on
        if not taken:
            taken.append(list(ids))
            path.write_text(alone + f"bob,b@example.org,ws-bob,{ip},\n")
            exc = RuntimeError(f"An error occurred (OperationNotPermitted): {ids[0]}")
            exc.response = {"Error": {"Code": "OperationNotPermitted", "Message": ids[0]}}
            raise exc
        ec2.calls.append(("terminate", list(ids)))

    ec2.terminate = terminate
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice"], region="us-west-2", yes=True,
                           sleep=lambda s: None, clock=lambda: 0.0, roster=str(path),
                           log=log.append)  # fmt: skip
    assert rc == 1  # a call for all was sent (Codex round 1 on #1424)
    assert not [c for c in ec2.calls if c[0] in ("terminate", "release_address")]
    said = next(line for line in log if line.startswith(f"refused {iid} "))
    assert "not tried again: " in said and f"bob (its ip {ip})" in said, said


def test_a_vm_ended_while_the_question_waits_is_never_said_still_there(tmp_path):
    """Codex round 4 on #1424, reproduced: while the question waits, alice's VM ends (by hand,
    say) and carol's row comes to name bob's. The run is refused, nothing sent, but alice's VM
    is no longer there: exit 1, never `NOTHING_ENDED`, "each still there"."""
    ec2 = FakeEc2()
    a, b = existing_instance(ec2, "alice"), existing_instance(ec2, "bob")
    path = tmp_path / "roster.csv"
    head = f"slug,email,host,ip,instance\nalice,a@example.org,,,{a}\nbob,b@example.org,,,{b}\n"
    path.write_text(head)
    bip = ec2.instances[b]["PublicIpAddress"]

    def question(text: str) -> str:
        ec2.instances[a]["State"]["Name"] = "shutting-down"
        path.write_text(head + f"carol,c@example.org,,{bip},\n")
        return "y"

    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice", "bob"], region="us-west-2",
                           confirm=question, roster=str(path), log=log.append)  # fmt: skip
    assert rc == 1 and log[-1] == "nothing terminated, released or written", log
    assert f"carol (its ip {bip})" in log[-2] and not [c for c in ec2.calls if c[0] == "terminate"]


def test_a_run_that_sent_a_termination_never_says_nothing_ended(tmp_path):
    """Codex round 1 on #1424, point 1, reproduced: EC2 takes the call for all, but its answer is
    lost, and the read again fails. Whether the VM ended can't be told, so the exit is 1, which
    the bot reads as "may be gone", never `NOTHING_ENDED`, "still there"."""
    ec2 = FakeEc2()
    iid = existing_instance(ec2, "alice")
    path = tmp_path / "roster.csv"
    path.write_text(f"slug,email,host,ip,instance\nalice,a@example.org,ws-alice,,{iid}\n")

    def terminate(ids):
        FakeEc2.terminate(ec2, ids)  # taken

        def down(*_, **__):
            raise RuntimeError("Could not connect to the endpoint URL")

        ec2.find_instances = down  # every read from now on
        raise RuntimeError("Read timeout on endpoint URL")  # its answer lost

    ec2.terminate = terminate
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice"], region="us-west-2", yes=True,
                           sleep=quiet, clock=lambda: 0.0, roster=str(path),
                           log=log.append)  # fmt: skip
    assert ec2.instances[iid]["State"]["Name"] == "shutting-down"
    assert rc == 1, log
    assert any("not tried again: the EC2 lookup again failed" in line for line in log), log


def test_a_protected_spare_a_row_names_blocks_no_other_vm(tmp_path):
    """Codex round 3 on #1372: zab-spare-1, protected, was handed to alice by hand, and every
    teardown keeps it. `--only zab-spare-1 --only bob` tears bob's VM down and keeps the spare,
    as without `--only`. A protected participant's VM another row names still refuses the run
    (`test_teardown_checks_again_after_its_question_and_a_protected_vm_too`)."""
    ec2 = FakeEc2()
    spare, bob = existing_instance(ec2, "zab-spare-1"), existing_instance(ec2, "bob")
    ec2.attributes[spare] = [True, "stop"]
    path = tmp_path / "roster.csv"
    path.write_text("slug,email,host,ip,instance\n"
                    f"alice,a@example.org,ws-alice,198.51.100.40,{spare}\n"
                    "bob,b@example.org,ws-bob,,\n")  # fmt: skip
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["zab-spare-1", "bob"], region="us-west-2",
                           yes=True, roster=str(path), log=log.append)  # fmt: skip
    assert rc == 0, log
    assert ("terminate", [bob]) in ec2.calls and f"keep {spare}" in "\n".join(log)


def not_permitted(iid: str) -> RuntimeError:
    exc = RuntimeError(f"An error occurred (OperationNotPermitted): {iid}")
    exc.response = {"Error": {"Code": "OperationNotPermitted", "Message": iid}}
    return exc


@pytest.mark.parametrize("when", ["first", "retry"])
def test_a_vm_a_batch_ended_in_part_goes_as_any_ended_vm(tmp_path, when):
    """Codex round 4 on #1372: EC2 ends alice's VM (another zone) and refuses the call for
    bob's, protected. Alice's VM, already shutting-down, goes as any ended VM, in the first
    round of tries alone: her row cleared, her address released. Bob's is refused throughout,
    reported, its address kept, exit 1; or it ends meanwhile, during a retry's wait, and goes
    too, exit 0."""
    ec2 = FakeEc2()
    a, b = existing_instance(ec2, "alice"), existing_instance(ec2, "bob")
    rows, addrs = [], {}
    for slug, iid in (("alice", a), ("bob", b)):
        aid = ec2.allocate_address(ac.tag_list(launch.participant_tags(slug, FLEET_SCOPE)))
        addrs[slug] = (aid, ec2.associate_address(aid, iid))
        rows.append(f"{slug},{slug[0]}@example.org,ws-{slug},{addrs[slug][1]},{iid}\n")
    path = tmp_path / "roster.csv"
    path.write_text("slug,email,host,ip,instance\n" + "".join(rows))
    calls: list[list[str]] = []

    def terminate(ids):
        calls.append(list(ids))
        if len(calls) == 1:
            ec2.instances[a]["State"]["Name"] = "shutting-down"
        raise not_permitted(b)

    t = [0.0]

    def sleep(seconds: float) -> None:
        t[0] += seconds
        if when == "retry":
            ec2.instances[b]["State"]["Name"] = "shutting-down"

    ec2.terminate = terminate
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice", "bob"], region="us-west-2", yes=True,
                           sleep=sleep, clock=lambda: t[0], roster=str(path),
                           log=log.append)  # fmt: skip
    assert [a] not in calls, calls  # never tried again
    text, released = "\n".join(log), [c[1] for c in ec2.calls if c[0] == "release_address"]
    roster = path.read_text()
    assert addrs["alice"][0] in released and a not in roster and addrs["alice"][1] not in roster
    assert "no longer selected" not in text
    if when == "first":
        assert rc == 1 and f"refused {b} ws-bob (participant bob): EC2 still refuses" in text
        assert addrs["bob"][0] not in released and f",{addrs['bob'][1]},{b}," in roster
    else:
        assert rc == 0 and addrs["bob"][0] in released and b not in roster, text


@pytest.mark.parametrize("when", ["question", "retry", "unnamed"])
def test_a_spare_a_row_comes_to_name_is_refused_again(tmp_path, when):
    """Codex round 4 on #1372: zab-spare-1 comes to be named by alice's row while the question
    waits (`--only zab-spare-1 --only alice`), or while its retry waits in a whole-scope run:
    the spare check is made again then, as before the question, and the spare isn't ended. A
    spare no row names is still ended."""
    ec2 = FakeEc2()
    spare, alice = existing_instance(ec2, "zab-spare-1"), existing_instance(ec2, "alice")
    path = tmp_path / "roster.csv"
    head = "slug,email,host,ip,instance\nalice,a@example.org,ws-alice,,"
    path.write_text(f"{head}{alice}\n")
    named = [False]

    def handed_to_alice(*_) -> str:  # her row comes to name the spare
        if when != "unnamed":
            path.write_text(f"{head}{spare}\n")
            named[0] = True
        return "y"

    def terminate(ids):
        if spare in ids and when == "retry" and not named[0]:
            raise not_permitted(spare)  # #378's lag, until the wait
        FakeEc2.terminate(ec2, ids)

    ec2.terminate = terminate
    log: list[str] = []
    only = None if when == "retry" else ["zab-spare-1", "alice"]
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=only, region="us-west-2",
                           yes=when == "retry", confirm=handed_to_alice, sleep=handed_to_alice,
                           clock=lambda: 0.0, roster=str(path), log=log.append)  # fmt: skip
    ended = [iid for c in ec2.calls if c[0] == "terminate" for iid in c[1]]
    if when == "unnamed":
        assert rc == 0 and sorted(ended) == sorted([spare, alice]), log
        return
    assert rc == (teardown.NOTHING_ENDED if when == "question" else 1) and spare not in ended, log
    said = next(line for line in log if f"{spare} is alice's VM in the roster" in line)
    assert said.startswith("refused"), log
    if when == "question":
        assert not ended and log[-1] == "nothing terminated, released or written", log


@pytest.mark.parametrize("how", ["both", "handed-over", "scope"])
def test_a_vm_two_rows_name_goes_with_both_or_by_hand(tmp_path, how):
    """Both rows in the run (`!teardown alice bob`: `!retire alice bob` runs each row's teardown
    alone, which refuses it; #1404, item 7), the deployer's `--handed-over` once bob's work is
    saved otherwise, or the whole scope (no `--only`, no row outside): the VM goes, and the rows
    that named it are cleared as before."""
    ec2, iid, _, path = shared_vm(tmp_path, "alice", "instance", "ip")
    only = {"both": ["alice", "bob"], "handed-over": ["alice"], "scope": None}[how]
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=only, region="us-west-2", yes=True,
                           roster=str(path), handed_over_ok=how == "handed-over",
                           log=quiet)  # fmt: skip
    assert rc == 0 and ("terminate", [iid]) in ec2.calls
    rows = {r["slug"]: r for r in ac.read_roster(str(path))}
    assert (rows["alice"]["instance"], rows["bob"]["ip"]) == ("", "")


@pytest.mark.parametrize("how", ["handed-over", "without the roster"])
def test_a_vm_retagged_during_the_question_is_never_ended_by_hand_either(tmp_path, how):
    """#1404, item 5 (review 7477944422 on #1372, N4): `--handed-over` lifts the roster's checks
    alone, and a run without `--roster` makes none; the VMs read again after the question still
    refuse one no longer selected. Alice's VM, retagged to bob while the question waits, is not
    terminated, nothing released or written, exit 1 (the read again lost it: Codex round 3 on
    #1424)."""
    ec2 = FakeEc2()
    iid = existing_instance(ec2, "alice")
    path = tmp_path / "roster.csv"
    path.write_text(f"slug,email,host,ip,instance\nalice,a@example.org,ws-alice,,{iid}\n")

    def question(text: str) -> str:
        ec2.instances[iid]["Tags"] = ac.tag_list(launch.participant_tags("bob", FLEET_SCOPE))
        return "y"

    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice"], region="us-west-2", confirm=question,
                           roster=str(path) if how == "handed-over" else None,
                           handed_over_ok=how == "handed-over", log=log.append)  # fmt: skip
    assert rc == 1 and not [c for c in ec2.calls if c[0] == "terminate"], log
    assert log[-2:] == [
        f"refused: {iid} no longer selected by --only (retagged, or gone): not ended",
        "nothing terminated, released or written",
    ]


@pytest.mark.parametrize("when", ["question", "retry"])
def test_a_vm_protected_since_the_first_read_is_never_submitted(tmp_path, when):
    """#1404, item 3 (Codex 7477630687 on #1372, point 2): alice's VM, read unprotected first,
    is protected by hand while the question waits, or while EC2 refuses the call for all (bob's
    VM, #378's lag). The VMs read again see it, and it is never submitted, whether EC2 would
    enforce its protection or not (this one wouldn't): after the question the whole run is
    refused, exit 3; in a round of tries alone it alone, its address kept, and bob's VM goes,
    exit 1. #378's own case, a protection lifted that EC2 still enforces, reads unprotected and
    is tried again (test_protect_lag.py's `test_teardown_retries_a_vm_whose_lifted_…`)."""
    ec2 = FakeEc2()
    vms, addrs = {}, {}
    for slug in ("alice", "bob"):
        vms[slug] = existing_instance(ec2, slug)
        aid = ec2.allocate_address(ac.tag_list(launch.participant_tags(slug, FLEET_SCOPE)))
        addrs[slug] = (aid, ec2.associate_address(aid, vms[slug]))
    a, b = vms["alice"], vms["bob"]

    def protected_by_hand(*_) -> str:
        ec2.attributes[a][0] = True
        return "y"

    def terminate(ids):
        if len(ids) > 1:  # the call for all, refused for bob's VM; alice's protected meanwhile
            protected_by_hand()
            raise not_permitted(b)
        FakeEc2.terminate(ec2, ids)

    ec2.terminate = terminate
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice", "bob"], region="us-west-2",
                           yes=when == "retry", confirm=protected_by_hand, sleep=quiet,
                           clock=lambda: 0.0, log=log.append)  # fmt: skip
    ended = [c[1] for c in ec2.calls if c[0] == "terminate"]
    released = [c[1] for c in ec2.calls if c[0] == "release_address"]
    assert [a] not in ended and addrs["alice"][0] not in released, log
    said = f"{a} protected since the first read: kept"
    if when == "question":
        assert rc == teardown.NOTHING_ENDED and ended == [] and f"refused: {said}" in log, log
        return
    assert rc == 1 and ended == [[b]] and released == [addrs["bob"][0]], log
    assert f"refused {a} ws-alice (participant alice): not tried again: {said}" in log


def test_a_vm_protected_during_another_vms_try_is_never_submitted():
    """Codex round 1 on #1453 (#1404, item 3): EC2 refuses the call for all; during alice's try
    alone, bob's VM is protected by hand. Its protection is read again just before its own try,
    as the roster is: never submitted, its address kept, exit 1; alice's VM goes."""
    ec2 = FakeEc2()
    vms, addrs = {}, {}
    for slug in ("alice", "bob"):
        vms[slug] = existing_instance(ec2, slug)
        aid = ec2.allocate_address(ac.tag_list(launch.participant_tags(slug, FLEET_SCOPE)))
        addrs[slug] = (aid, ec2.associate_address(aid, vms[slug]))
    a, b = vms["alice"], vms["bob"]

    def terminate(ids):
        if len(ids) > 1:
            raise not_permitted(a)  # #378's lag, for the call for all
        if ids == [a]:
            ec2.attributes[b][0] = True  # bob's, protected by hand meanwhile
        FakeEc2.terminate(ec2, ids)

    ec2.terminate = terminate
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice", "bob"], region="us-west-2", yes=True,
                           sleep=quiet, clock=lambda: 0.0, log=log.append)  # fmt: skip
    released = [c[1] for c in ec2.calls if c[0] == "release_address"]
    assert rc == 1 and [c[1] for c in ec2.calls if c[0] == "terminate"] == [[a]], log
    assert released == [addrs["alice"][0]], released
    assert (
        f"refused {b} ws-bob (participant bob): not tried again: {b} protected since the first "
        "read: kept"
    ) in log


@pytest.mark.parametrize("yes", [False, True])
def test_a_refusal_with_no_vm_found_is_never_said_still_there(tmp_path, yes):
    """The review of #1453, N1 (Codex 7567786858, point 2), the reviewer's reproduction:
    `--only alice`, a free address of hers and no VM; the roster made unreadable while the
    question waits, or before a `--yes` run. Its check refuses the release, nothing changed, and
    exits 1, as before the question: no VM was read, so none is said to be still there."""
    ec2 = FakeEc2()
    ec2.allocate_address(ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE)))
    path = tmp_path / "roster.csv"
    path.write_text("slug,email,host,ip,instance\nalice,a@example.org,ws-alice,,\n")

    def question(text: str) -> str:
        path.write_bytes(b"\xff\xfe not utf-8")
        return "y"

    if yes:
        path.write_bytes(b"\xff\xfe not utf-8")
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice"], region="us-west-2", yes=yes,
                           confirm=question, roster=str(path), log=log.append)  # fmt: skip
    assert rc == 1, log
    assert not [c for c in ec2.calls if c[0] in ("terminate", "release_address")], ec2.calls
    assert log[-2].startswith("refused: the roster doesn't read ("), log
    assert log[-1] == "nothing terminated, released or written"


def test_a_roster_left_unparseable_refuses_every_later_try(tmp_path):
    """The review of #1453, N3 (a): EC2 refuses the call for all; during alice's try alone the
    roster is made unparseable, and left so. Bob's and carol's tries each find a roster that
    doesn't read, and are refused: a roster that failed to parse is never kept as the last good
    read (`Claims.now`), whose rows would let later tries through. Alice's VM goes, exit 1."""
    ec2 = FakeEc2()
    vms = {slug: existing_instance(ec2, slug) for slug in ("alice", "bob", "carol")}
    path = tmp_path / "roster.csv"
    path.write_text("slug,email,host,ip,instance\n" + "".join(
        f"{s},{s}@example.org,ws-{s},,{iid}\n" for s, iid in vms.items()))  # fmt: skip

    def terminate(ids):
        if len(ids) > 1:
            raise not_permitted(ids[0])  # #378's lag, for the call for all
        if ids == [vms["alice"]]:
            path.write_bytes(b"\xff\xfe not utf-8")  # a hand edit, meanwhile, left so
        FakeEc2.terminate(ec2, ids)

    ec2.terminate = terminate
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=list(vms), region="us-west-2", yes=True,
                           sleep=quiet, clock=lambda: 0.0, roster=str(path),
                           log=log.append)  # fmt: skip
    assert rc == 1 and [c[1] for c in ec2.calls if c[0] == "terminate"] == [[vms["alice"]]], log
    for slug in ("bob", "carol"):
        said = next(line for line in log if line.startswith(f"refused {vms[slug]} "))
        assert "not tried again: the roster doesn't read (" in said, said


def test_a_try_alone_reads_its_protection_then_the_roster(tmp_path):
    """The review of #1453, N3 (b): within a try alone, the VM's protection is read, then the
    roster, then its call. EC2 refuses the call for all; carol's row comes to name bob's VM at
    its address during the read of bob's own protection. The roster, read after it, refuses
    bob's try; alice's VM goes, exit 1."""
    ec2 = FakeEc2()
    a, b = existing_instance(ec2, "alice"), existing_instance(ec2, "bob")
    bip = ec2.instances[b]["PublicIpAddress"]
    path = tmp_path / "roster.csv"
    head = f"slug,email,host,ip,instance\nalice,a@example.org,,,{a}\nbob,b@example.org,,,{b}\n"
    path.write_text(head)

    def terminate(ids):
        if len(ids) > 1:
            raise not_permitted(a)  # #378's lag, for the call for all
        FakeEc2.terminate(ec2, ids)

    def protection(iid):  # only the tries alone read it (no question)
        if iid == b:
            path.write_text(head + f"carol,c@example.org,,{bip},\n")
        return FakeEc2.termination_protection(ec2, iid)

    ec2.terminate, ec2.termination_protection = terminate, protection
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice", "bob"], region="us-west-2", yes=True,
                           sleep=quiet, clock=lambda: 0.0, roster=str(path),
                           log=log.append)  # fmt: skip
    assert rc == 1 and [c[1] for c in ec2.calls if c[0] == "terminate"] == [[a]], log
    said = next(line for line in log if line.startswith(f"refused {b} "))
    assert "not tried again: " in said and f"carol (its ip {bip})" in said, said


def test_a_failed_protection_read_again_is_never_said_still_there():
    """Codex round 2 on #1453: after the question, the read again finds alice's VM live, but
    the read of its protection fails (`InvalidInstanceID.NotFound`, say). The run is refused,
    nothing sent, and exits 1: that VM is not known to be there."""
    ec2 = FakeEc2()
    a = existing_instance(ec2, "alice")

    def question(text: str) -> str:
        ec2.broken.add(a)
        return "y"

    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice"], region="us-west-2",
                           confirm=question, log=log.append)  # fmt: skip
    assert rc == 1 and not [c for c in ec2.calls if c[0] == "terminate"], log
    assert log[-2:] == [
        "refused: the EC2 lookup again failed: RuntimeError: UnauthorizedOperation",
        "nothing terminated, released or written",
    ]


def test_after_the_question_one_roster_read_follows_every_ec2_read(tmp_path):
    """Codex round 4 on #1453, point 1: after the question, carol's row comes to name alice's
    VM, at its address, during the read of bob's protection. Every EC2 read comes first, then
    one read of the roster for every live VM, just before the call for all: the whole run is
    refused, exit 3, nothing sent, as main refused it (#1372)."""
    ec2 = FakeEc2()
    a, b = existing_instance(ec2, "alice"), existing_instance(ec2, "bob")
    aip = ec2.instances[a]["PublicIpAddress"]
    path = tmp_path / "roster.csv"
    head = f"slug,email,host,ip,instance\nalice,a@example.org,,,{a}\nbob,b@example.org,,,{b}\n"
    path.write_text(head)

    def protection(iid):  # the read again's, after the question
        if iid == b:
            path.write_text(head + f"carol,c@example.org,,{aip},\n")
        return FakeEc2.termination_protection(ec2, iid)

    ec2.termination_protection = protection
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice", "bob"], region="us-west-2",
                           confirm=lambda text: "y", roster=str(path), log=log.append)  # fmt: skip
    assert rc == teardown.NOTHING_ENDED and not [c for c in ec2.calls if c[0] == "terminate"], log
    assert log[-2].startswith(f"refused: {a} (participant alice) is named in the roster by ")
    assert f"carol (its ip {aip})" in log[-2], log[-2]
    assert log[-1] == "nothing terminated, released or written"


def test_a_roster_that_stops_parsing_during_the_tries_alone_fails_cleanly(tmp_path):
    """Codex round 4 on #1453, point 2: EC2 refuses the call for all; during alice's try alone,
    the roster gets a field over the CSV module's size limit. Bob's check before his try finds a
    roster that doesn't read, so his VM is not tried, and the run goes on: alice's VM waited
    for, her address released, the roster's failure said, exit 1; never a traceback."""
    ec2 = FakeEc2()
    vms, addrs, rows = {}, {}, []
    for slug in ("alice", "bob"):
        vms[slug] = existing_instance(ec2, slug)
        aid = ec2.allocate_address(ac.tag_list(launch.participant_tags(slug, FLEET_SCOPE)))
        addrs[slug] = (aid, ec2.associate_address(aid, vms[slug]))
        rows.append(f"{slug},{slug[0]}@example.org,ws-{slug},{addrs[slug][1]},{vms[slug]},\n")
    a, b = vms["alice"], vms["bob"]
    path = tmp_path / "roster.csv"
    head = "slug,email,host,ip,instance,notes\n" + "".join(rows)
    path.write_text(head)

    def terminate(ids):
        if len(ids) > 1:
            raise not_permitted(a)  # #378's lag, for the call for all
        if ids == [a]:  # a hand edit, meanwhile: a field over csv.field_size_limit()
            path.write_text(head + "carol,c@example.org,,,," + "x" * 200_000 + "\n")
        FakeEc2.terminate(ec2, ids)

    ec2.terminate = terminate
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice", "bob"], region="us-west-2", yes=True,
                           sleep=quiet, clock=lambda: 0.0, roster=str(path),
                           log=log.append)  # fmt: skip
    released = [c[1] for c in ec2.calls if c[0] == "release_address"]
    assert rc == 1 and ("wait_terminated", [a]) in ec2.calls and released == [addrs["alice"][0]]
    said = next(line for line in log if line.startswith(f"refused {b} "))
    assert "not tried again: the roster doesn't read (" in said, said
    assert any(line.startswith("FAILED: the roster (") for line in log), log


def test_a_vm_kept_as_protected_is_never_refused_as_protected_since(tmp_path):
    """#1404, item 3: only the VMs read unprotected first have their protection read again.
    Alice's, kept as protected, is read again after the question (a row may have come to name
    it), but never refused as protected since: bob's VM goes, exit 0, and alice's protection is
    not read again."""
    ec2 = FakeEc2()
    a, b = existing_instance(ec2, "alice"), existing_instance(ec2, "bob")
    ec2.attributes[a] = [True, "stop"]
    path = tmp_path / "roster.csv"
    path.write_text("slug,email,host,ip,instance\n"
                    f"alice,a@example.org,,,{a}\nbob,b@example.org,,,{b}\n")  # fmt: skip
    asked: list[int] = []

    def question(text: str) -> str:
        asked.append(len(ec2.calls))
        return "y"

    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice", "bob"], region="us-west-2",
                           confirm=question, roster=str(path), log=log.append)  # fmt: skip
    assert rc == 0 and [c[1] for c in ec2.calls if c[0] == "terminate"] == [[b]], log
    assert [c for c in ec2.calls[asked[0] :] if c[0] == "protection"] == [("protection", b)]


def test_each_try_alone_reads_the_roster_again_just_before_its_call(tmp_path):
    """#1404, item 2 (Codex 7477630687 on #1372, point 1): EC2 refuses the call for all; during
    alice's try alone, carol's row comes to name bob's VM at its Elastic IP. Bob's try alone is
    checked just before its call, the roster read again: two rows at one `ip`, it doesn't read
    (#1406), so bob's VM is never submitted, his address and row kept; alice's VM goes, and her
    row is cleared all the same."""
    ec2 = FakeEc2()
    vms, addrs, rows = {}, {}, []
    for slug in ("alice", "bob"):
        vms[slug] = existing_instance(ec2, slug)
        aid = ec2.allocate_address(ac.tag_list(launch.participant_tags(slug, FLEET_SCOPE)))
        addrs[slug] = (aid, ec2.associate_address(aid, vms[slug]))
        ec2.instances[vms[slug]]["PublicIpAddress"] = addrs[slug][1]
        rows.append(f"{slug},{slug[0]}@example.org,ws-{slug},{addrs[slug][1]},{vms[slug]}\n")
    a, b, bip = vms["alice"], vms["bob"], addrs["bob"][1]
    path = tmp_path / "roster.csv"
    head = "slug,email,host,ip,instance\n" + "".join(rows)
    path.write_text(head)
    tried: list[list[str]] = []

    def terminate(ids):
        tried.append(list(ids))
        if len(ids) > 1:
            raise not_permitted(b)
        if ids == [a]:  # a hand edit while alice's call is under way
            path.write_text(head + f"carol,c@example.org,ws-carol,{bip},\n")
        FakeEc2.terminate(ec2, ids)

    ec2.terminate = terminate
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice", "bob"], region="us-west-2", yes=True,
                           sleep=quiet, clock=lambda: 0.0, roster=str(path),
                           log=log.append)  # fmt: skip
    assert rc == 1 and tried == [[a, b], [a]], (tried, log)
    said = next(line for line in log if line.startswith(f"refused {b} "))
    assert "not tried again: " in said and f"'{bip}': rows bob and carol" in said, said
    released = [c[1] for c in ec2.calls if c[0] == "release_address"]
    left = {r["slug"]: (r["ip"], r["instance"]) for r in ac.read_roster(str(path), ips=False)}
    assert released == [addrs["alice"][0]]
    assert left == {"alice": ("", ""), "bob": (bip, b), "carol": (bip, "")}


def test_a_round_reads_its_pending_vms_once_and_the_roster_once(tmp_path, monkeypatch):
    """#1404, item 4 (Codex 7477029664 point 3 and 7477630687 point 3 on #1372): a round of
    tries alone of four VMs reads EC2 once for those four IDs alone, live and ended together,
    never per `--only` slug and no address, and the protection of the live ones once each (dave's
    VM, which the refused call ended in part, goes as ended, unread); and parses the roster
    once, though each try reads it again, and once more only when it changed, here once during
    the round."""
    ec2 = FakeEc2()
    slugs = ["alice", "bob", "carol", "dave"]
    vms = {slug: existing_instance(ec2, slug) for slug in slugs}
    path = tmp_path / "roster.csv"
    head = "slug,email,host,ip,instance\n" + "".join(
        f"{s},{s}@example.org,ws-{s},,{vms[s]}\n" for s in slugs
    )
    path.write_text(head)
    passes: list[int] = []

    class Counted(ac.Naming):
        def __init__(self, rows):
            passes.append(len(rows))
            super().__init__(rows)

    monkeypatch.setattr(teardown, "Naming", Counted)
    marks: list[int] = []

    def terminate(ids):
        if len(ids) > 1:  # the round begins after this
            marks.extend([len(ec2.calls), len(passes)])
            ec2.instances[vms["dave"]]["State"]["Name"] = "shutting-down"  # taken in part
            raise not_permitted(ids[0])
        if ids == [vms["bob"]]:  # an edit that names no VM: one more pass, not one per VM
            path.write_text(head + "erin,e@example.org,,,\n")
        FakeEc2.terminate(ec2, ids)

    ec2.terminate = terminate
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=slugs, region="us-west-2", yes=True,
                           sleep=quiet, clock=lambda: 0.0, roster=str(path),
                           log=quiet)  # fmt: skip
    assert rc == 0
    reads = ("find_instances", "find_addresses", "protection")
    pending = [vms[s] for s in slugs]
    assert [c for c in ec2.calls[marks[0] :] if c[0] in reads] == [
        ("find_instances", ac.scope_tags(FLEET_SCOPE), teardown.LIVE_STATES + teardown.ENDED_STATES,
         pending),
        *(("protection", iid) for iid in pending[:3]),
    ]  # fmt: skip
    assert [c[1] for c in ec2.calls[marks[0] :] if c[0] == "terminate"] == [
        [vms[s]] for s in slugs[:3]]  # fmt: skip
    assert passes[marks[1] :] == [5]  # the edit's, of five rows; none for the rest


def test_a_read_again_asks_for_at_most_ids_per_read(tmp_path, monkeypatch):
    """#1404, item 4: EC2's limit on an `instance-id` filter's values couldn't be checked
    offline (the PR's live checks), so a read again asks for at most `IDS_PER_READ` IDs a
    call, here 2 of 5 VMs after the question."""
    monkeypatch.setattr(teardown, "IDS_PER_READ", 2)
    ec2 = FakeEc2()
    ids = [existing_instance(ec2, slug) for slug in ("alice", "bob", "carol", "dave", "erin")]
    rc = teardown.teardown(ec2, FLEET_SCOPE, region="us-west-2", confirm=lambda text: "y",
                           log=quiet)  # fmt: skip
    assert rc == 0 and [c[1] for c in ec2.calls if c[0] == "terminate"] == [ids]
    asked = [c[3] for c in ec2.calls if c[0] == "find_instances" and len(c) == 4]
    assert asked == [ids[:2], ids[2:4], ids[4:]]


def test_a_failed_chunk_of_a_read_again_refuses_its_own_vms_alone(tmp_path, monkeypatch):
    """Codex 7567786858 on #1453, point 1 (#1463, item 2): EC2 refuses the call for all, which
    it took in part, for alice's VM; the round's read again asks for one ID a call, and the
    read of bob's fails. Alice's VM, which her own chunk found ended, goes as any ended VM: her
    row cleared, her address released. Bob's alone is refused, never tried, his address and row
    kept, exit 1. On main the one failure refused both, alice's included."""
    monkeypatch.setattr(teardown, "IDS_PER_READ", 1)
    ec2 = FakeEc2()
    vms, addrs, rows = {}, {}, []
    for slug in ("alice", "bob"):
        vms[slug] = existing_instance(ec2, slug)
        aid = ec2.allocate_address(ac.tag_list(launch.participant_tags(slug, FLEET_SCOPE)))
        addrs[slug] = (aid, ec2.associate_address(aid, vms[slug]))
        rows.append(f"{slug},{slug[0]}@example.org,ws-{slug},{addrs[slug][1]},{vms[slug]}\n")
    a, b = vms["alice"], vms["bob"]
    path = tmp_path / "roster.csv"
    path.write_text("slug,email,host,ip,instance\n" + "".join(rows))
    tried: list[list[str]] = []

    def terminate(ids):
        tried.append(list(ids))
        if len(ids) > 1:  # EC2 takes alice's, and refuses the call for bob's
            ec2.instances[a]["State"]["Name"] = "shutting-down"
            raise not_permitted(b)
        FakeEc2.terminate(ec2, ids)

    def find_instances(tags, states, *, ids=None):
        if ids == [b]:
            raise RuntimeError("RequestLimitExceeded")
        return FakeEc2.find_instances(ec2, tags, states, ids=ids)

    ec2.terminate, ec2.find_instances = terminate, find_instances
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice", "bob"], region="us-west-2", yes=True,
                           sleep=quiet, clock=lambda: 0.0, roster=str(path),
                           log=log.append)  # fmt: skip
    assert rc == 1 and tried == [[a, b]] and ("wait_terminated", [a]) in ec2.calls, (tried, log)
    said = next(line for line in log if line.startswith(f"refused {b} "))
    assert "not tried again: the EC2 lookup again failed: RuntimeError: Request" in said, said
    assert [c[1] for c in ec2.calls if c[0] == "release_address"] == [addrs["alice"][0]]
    cells = {r["slug"]: (r["ip"], r["instance"]) for r in ac.read_roster(str(path))}
    assert cells == {"alice": ("", ""), "bob": (addrs["bob"][1], b)}


@pytest.mark.parametrize(
    "change", ["associated", "eni", "retagged", "untagged", "unread", "wait failed"]
)
def test_an_address_held_since_the_first_read_is_never_released(change):
    """Codex 7572014487 on #1453 and the re-review 7572272601 there (#1463, item 1): an Elastic
    IP of alice's is free at the first read. While her VM's end is waited for, it is associated
    by hand with carol's VM, outside the run, which its release would disassociate in a default
    VPC, or with a network interface alone; or it is retagged as carol's (`--only alice`), or
    loses its `participant` tag (a whole-scope run); or the read of the addresses again, just
    before the release, fails; or the wait fails, and it was associated with alice's VM itself,
    which may still be there. It is kept, and the run says why and exits 1; alice's VM goes as
    before. The fake answers with copies, as EC2 does, so that a decision taken on the first
    read's dict fails too (the review of #1471, N2 and N3)."""
    ec2 = FakeEc2()
    a = existing_instance(ec2, "alice")
    c = existing_instance(ec2, "carol") if change == "associated" else ""
    aid = ec2.allocate_address(ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE)))
    ip = ec2.addresses[aid]["PublicIp"]
    reads: list[int] = []

    def wait_terminated(ids):
        FakeEc2.wait_terminated(ec2, ids)
        if change == "associated":
            ec2.associate_address(aid, c)
        elif change == "eni":  # a network interface alone: no `InstanceId`
            ec2.addresses[aid] |= {"NetworkInterfaceId": "eni-9", "AssociationId": "eipassoc-9"}
        elif change == "retagged":
            ec2.addresses[aid]["Tags"] = ac.tag_list(launch.participant_tags("carol", FLEET_SCOPE))
        elif change == "untagged":  # the scope's tags alone
            ec2.addresses[aid]["Tags"] = ac.tag_list(ac.scope_tags(FLEET_SCOPE))
        elif change == "wait failed":
            ec2.associate_address(aid, a)
            raise RuntimeError("Waiter InstanceTerminated failed: Max attempts exceeded")

    def find_addresses(tags, **ids):
        reads.append(len(reads))
        if change == "unread" and len(reads) > 1:  # the first read's passes
            raise RuntimeError("RequestLimitExceeded")
        return [dict(x) for x in FakeEc2.find_addresses(ec2, tags, **ids)]  # copies, as EC2's

    ec2.wait_terminated, ec2.find_addresses = wait_terminated, find_addresses
    only = None if change == "untagged" else ["alice"]
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=only, region="us-west-2", yes=True,
                           log=log.append)  # fmt: skip
    why = {
        "associated": f"associated with {c} since the first read: not released",
        "eni": "associated with eni-9 since the first read: not released",
        "retagged": "no longer selected by --only (retagged, or gone) since the first read: not "
        "released",
        "untagged": "no longer selected (retagged, or gone) since the first read: not released",
        "unread": "the address lookup again failed: RuntimeError: RequestLimitExceeded: not "
        "released; run teardown.py again",
        "wait failed": f"associated with {a} since the first read: not released",
    }[change]
    assert rc == 1 and f"keep {aid} {ip}: {why}" in log, log
    assert not [x for x in ec2.calls if x[0] == "release_address"] and aid in ec2.addresses
    assert [x[1] for x in ec2.calls if x[0] == "terminate"] == [[a]] and len(reads) == 2


def test_each_address_is_read_again_just_before_its_own_release():
    """Codex round 1 on #1471 (#1463, item 1): two free Elastic IPs of alice's; during the first
    one's release, the second is associated by hand with carol's VM. Read again just before its
    own release, rather than once for both, the second is kept, exit 1. The fake answers with
    copies, as EC2 does, so that an earlier read can't see a later change."""
    ec2 = FakeEc2()
    existing_instance(ec2, "alice")
    c = existing_instance(ec2, "carol")
    tags = ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE))
    first, second = ec2.allocate_address(tags), ec2.allocate_address(tags)

    def release_address(aid):
        FakeEc2.release_address(ec2, aid)
        if aid == first:
            ec2.associate_address(second, c)

    ec2.release_address = release_address
    ec2.find_addresses = lambda tags, **ids: [
        dict(a) for a in FakeEc2.find_addresses(ec2, tags, **ids)
    ]
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice"], region="us-west-2", yes=True,
                           log=log.append)  # fmt: skip
    ip = ec2.addresses[second]["PublicIp"]
    assert rc == 1 and [x[1] for x in ec2.calls if x[0] == "release_address"] == [first], log
    assert f"keep {second} {ip}: associated with {c} since the first read: not released" in log


def test_each_read_before_a_release_asks_for_that_address_alone():
    """#1484, item 3 (Codex 7605188446 on #1471): the read just before each release asks EC2 for
    that address alone, by an `allocation-id` filter, so that its answer is one record however
    many Elastic IPs the workshop has; the calls are as many as before. The real `Ec2` sends the
    filter beside the scope's."""
    ec2 = FakeEc2()
    existing_instance(ec2, "alice")
    tags = ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE))
    first, second = ec2.allocate_address(tags), ec2.allocate_address(tags)
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice"], region="us-west-2", yes=True,
                           log=quiet)  # fmt: skip
    reads = [c[2:] for c in ec2.calls if c[0] == "find_addresses"]
    assert rc == 0 and reads == [(), ([first],), ([second],)], ec2.calls  # `plan`'s, then each
    real = object.__new__(ac.Ec2)
    real._ec2 = _Boto()
    real.find_addresses(RIG_SCOPE, ids=[first])
    assert real._ec2.filters[-1] == [
        {"Name": "tag:zab-role", "Values": ["test"]},
        {"Name": "tag:workshop", "Values": ["zab-test"]},
        {"Name": "allocation-id", "Values": [first]},
    ]


@pytest.mark.parametrize("when", ["between its first reads", "during the question"])
def test_a_strict_run_that_saw_its_vm_end_never_says_nothing_ended(tmp_path, when):
    """Codex 7487854258 on #1424, point 1, both paths (#1404, comment 7538783088, 1a): a
    `--strict` run reads alice's VM protected, so kept, and sends no termination; but the VM is
    ended by hand, between its first read and the lookup of the VMs ended before this run, or
    while the question waits (where her free address is released first). Its VM isn't still
    there: exit 1, which the bot reads as "may be gone", never `NOTHING_ENDED`; her row is
    cleared, as any ended VM's."""
    ec2 = FakeEc2()
    iid = existing_instance(ec2, "alice")
    ec2.attributes[iid] = [True, "stop"]
    if when == "during the question":
        ec2.allocate_address(ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE)))  # free
    path = tmp_path / "roster.csv"
    path.write_text(f"slug,email,host,ip,instance\nalice,a@example.org,ws-alice,,{iid}\n")
    read = ec2.protection

    def protection(i):  # ended by hand right after the first read's
        out = read(i)
        if when == "between its first reads":
            ec2.instances[i]["State"]["Name"] = "shutting-down"
        return out

    def question(text: str) -> str:
        ec2.instances[iid]["State"]["Name"] = "shutting-down"
        return "y"

    ec2.protection = protection
    log: list[str] = []
    rc = teardown.teardown(ec2, FLEET_SCOPE, only=["alice"], region="us-west-2", strict=True,
                           yes=when != "during the question", confirm=question, roster=str(path),
                           log=log.append)  # fmt: skip
    assert rc == 1 and not [c for c in ec2.calls if c[0] == "terminate"], log
    assert f"refused {iid} ws-alice (participant alice): EC2 still reads its termination " in (
        "\n".join(log))  # fmt: skip
    assert ac.read_roster(str(path))[0]["instance"] == "", log
    if when == "during the question":
        assert [c[0] for c in ec2.calls].count("release_address") == 1, ec2.calls


def test_teardown_help_gives_its_exit_codes(capsys):
    """#1404, comment 7538783088, 1c (Codex 7487854258 on #1424, point 3): `--strict`'s help no
    longer says exit 1, which a run whose only VM is kept no longer gives; the codes follow."""
    with pytest.raises(SystemExit):
        teardown.main(["--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "(exit 1)" not in out
    assert "--strict a VM selected but still protected fails the run (exit codes below)" in out
    assert (
        "Exit codes: 0 done; 2 the question declined or a usage error, nothing changed; "
        f"{teardown.NOTHING_ENDED} no termination sent, at least one VM read and each still there "
        "(refused, or a VM kept under --strict); 1 anything else (the module doc's 'The exit "
        "code')."
    ) in out


#: The cases of teardown.py's exit code (its module doc, "The exit code"), each with the code it
#: gives (the review of #1470, N2, and its re-review; the review of #1471, N4).
EXIT_ROWS = [
    ("declined", 2),
    ("done", 0),
    ("kept without --strict", 0),
    ("dry run", 0),
    ("nothing to do", 0),
    ("refused: a spare a row names", 3),
    ("refused: a row outside --only", 3),
    ("refused: a roster that doesn't read, a VM it would end read", 3),  # Codex 7606321047, 1
    # each still there: no guard of its own since #1484, item 1 (1 before)
    ("refused at the first check, none but protected spares read", 3),
    ("refused at the first check, no VM read", 1),
    ("refused after the question", 3),
    ("refused after the question, the VM retagged within --only", 3),  # Codex 7606321047, 2
    ("after the question, the VM lost", 1),
    ("kept under --strict", 3),
    ("kept under --strict, the roster failing at the end", 3),
    ("kept without --strict, the roster failing at the end", 1),
    ("the first read failing", 1),
    ("a termination sent, the wait failing", 1),
    ("kept under --strict, seen ended between the first reads", 1),
    # the re-review of #1470: what the paragraph claims that no row above covered
    ("refused after the question, no VM read", 1),
    ("kept without --strict, with its Elastic IP", 0),
    ("refused after the question, the VM seen ended", 1),
    ("kept under --strict, an address released, nothing else failing", 3),
    # its second re-review
    ("a usage error", 2),
    ("kept under --strict, another VM terminated", 1),
    # Codex 7607727107 on #1470 (#1484, item 2): argparse takes it, `parse_tags` refuses it
    ("a malformed --tag", 1),
]


@pytest.mark.parametrize(("case", "code"), EXIT_ROWS)
def test_teardown_exits_as_its_module_doc_says(tmp_path, monkeypatch, case, code):
    """Each case of `teardown.py`'s exit code, run on a set-up of its own: the run returns its
    code, and what the module doc's "The exit code" says that code guarantees holds on the fake
    EC2 after it (the review of #1470, N2, and its re-review). Alice's VM, named by her row's
    `instance`, `--only alice` and `--yes`, unless the case says otherwise; a missing file is a
    roster that doesn't read. The two cases through `main()` read and change nothing."""
    ec2 = FakeEc2()
    a = existing_instance(ec2, "alice")
    aip = ec2.instances[a]["PublicIpAddress"]
    roster = tmp_path / "roster.csv"
    roster.write_text(f"slug,email,host,ip,instance\nalice,a@example.org,ws-alice,,{a}\n")
    missing = str(tmp_path / "missing.csv")
    kw: dict = {"only": ["alice"], "yes": True, "roster": str(roster)}

    def ask(change):  # the question, `change` made while it waits
        def confirm(text):
            change()
            return "y"

        return {"yes": False, "confirm": confirm}

    def tag(iid, slug):
        ec2.instances[iid]["Tags"] = ac.tag_list(launch.participant_tags(slug, FLEET_SCOPE))

    def spare(protected: bool) -> str:
        iid = existing_instance(ec2, "zab-spare-1")
        ec2.attributes[iid] = [protected, "stop"]
        return iid

    carol = f"carol,c@example.org,ws-carol,{aip},\n"  # a row outside --only at alice's address
    if case == "declined":
        kw |= {"yes": False, "confirm": lambda text: "n"}
    elif case == "kept without --strict" or case.startswith("kept "):
        ec2.attributes[a] = [True, "stop"]
    elif case == "dry run":  # with a free address of alice's, which it must not release
        ec2.allocate_address(ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE)))
        kw["dry_run"] = True
    elif case == "nothing to do":
        kw["only"] = ["bob"]
    elif case == "refused: a spare a row names":
        s = spare(False)
        roster.write_text(f"slug,email,host,ip,instance\nbob,b@example.org,ws-bob,,{s}\n")
        kw["only"] = ["zab-spare-1"]
    elif case == "refused: a row outside --only":
        roster.write_text(roster.read_text() + carol)
    elif case == "refused: a roster that doesn't read, a VM it would end read":
        kw["roster"] = missing
    elif case == "refused after the question, the VM retagged within --only":

        def bob_protected():  # still selected, by bob's tag; protected since the first read
            tag(a, "bob")
            ec2.attributes[a] = [True, "stop"]

        kw |= {"only": ["alice", "bob"], **ask(bob_protected)}
    elif case == "refused after the question, no VM read":  # bob's free address alone
        ec2.allocate_address(ac.tag_list(launch.participant_tags("bob", FLEET_SCOPE)))
        kw |= {"only": ["bob"], **ask(roster.unlink)}
    elif case == "refused after the question, the VM seen ended":

        def ended_and_unread():
            ec2.instances[a]["State"]["Name"] = "shutting-down"
            roster.unlink()

        kw |= ask(ended_and_unread)
    elif case.endswith("none but protected spares read"):
        spare(True)
        kw |= {"only": ["zab-spare-1"], "roster": missing}
    elif case.endswith("no VM read"):
        kw |= {"only": ["bob"], "roster": missing}
    elif case == "refused after the question":
        kw |= ask(lambda: roster.write_text(roster.read_text() + carol))
    elif case == "after the question, the VM lost":
        kw |= ask(lambda: tag(a, "dave"))
    elif case == "the first read failing":
        ec2.find_instances = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("expired"))
    elif case == "a termination sent, the wait failing":
        ec2.wait_terminated = lambda ids: (_ for _ in ()).throw(RuntimeError("Waiter failed"))
    if case.startswith("kept "):
        kw["strict"] = "under --strict" in case
    if case.endswith("the roster failing at the end"):  # a whole-scope run: no check reads it
        ec2.allocate_address(ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE)))
        kw |= {"only": None, "roster": missing}
    if case.endswith("seen ended between the first reads"):

        def find_instances(tags, states, *, ids=None):
            if states == teardown.ENDED_STATES:  # `ended_earlier`, after `plan`'s read
                ec2.instances[a]["State"]["Name"] = "shutting-down"
            return FakeEc2.find_instances(ec2, tags, states, ids=ids)

        ec2.find_instances = find_instances
    tags = ac.tag_list(launch.participant_tags("alice", FLEET_SCOPE))
    aid = ""
    if case.endswith("with its Elastic IP"):
        aid = ec2.allocate_address(tags)
        ec2.associate_address(aid, a)
    if case.endswith("an address released, nothing else failing"):
        ec2.allocate_address(tags)  # free
    if case.endswith("another VM terminated"):  # bob's, unprotected
        existing_instance(ec2, "bob")
        kw["only"] = ["alice", "bob"]
    if case in ("a usage error", "a malformed --tag"):  # through `main()`
        monkeypatch.setattr(teardown, "Ec2", lambda region: ec2)  # never reached
        if case == "a usage error":  # no `--tag`, no `--region`
            with pytest.raises(SystemExit) as stop:
                teardown.main(["--yes"])
            rc = stop.value.code
        else:  # a tag without `=`
            rc = teardown.main(["--tag", "workshop", "--region", "us-west-2", "--yes"])
        assert not ec2.calls, case
    else:
        rc = teardown.teardown(ec2, FLEET_SCOPE, region="us-west-2", log=quiet, sleep=quiet,
                               clock=lambda: 0.0, **kw)  # fmt: skip
    assert rc == code, case
    # what each code guarantees (module doc, "The exit code"; the re-review of #1470)
    calls = [c[0] for c in ec2.calls]
    if code in (2, 3):  # no termination was sent
        assert "terminate" not in calls, case
    if case.startswith("refused"):  # a refused run released nothing (its second re-review)
        assert "release_address" not in calls, case
    if code == 2 or kw.get("dry_run"):  # nothing was changed
        assert "release_address" not in calls and "terminate" not in calls, case
    if code == 0 and not kw.get("dry_run"):  # every unprotected VM selected ended
        only = kw["only"]
        live = [
            i
            for i, inst in ec2.instances.items()
            if inst["State"]["Name"] in teardown.LIVE_STATES
            and not ec2.attributes[i][0]
            and (only is None or ac.tags_of(inst)["participant"] in only)
        ]
        assert not live, case
        assert not aid or aid in ec2.addresses, case  # a protected VM keeps its Elastic IP


def test_a_lone_row_hears_of_a_spare_only_for_a_spares_vm():
    """#1404, comment 7538783088, 4 (the review of #1424, N7): bob's row alone names a VM tagged
    alice: check whose it is, with no word of a spare handed over; a spare's tag keeps it."""
    naming = ac.Naming([{"slug": "bob", "email": "b@example.org", "ip": "203.0.113.9"}])
    vm = {"InstanceId": "i-0b", "PublicIpAddress": "203.0.113.9",
          "Tags": [{"Key": "participant", "Value": "alice"}]}  # fmt: skip
    assert naming.fix(vm) == (
        "bob's row alone names it, tagged participant=alice: check whose VM it is; correct that "
        'row if it names it by mistake (workshop/admin/README.md §4, "One VM, one row")'
    )
    spare = {**vm, "Tags": [{"Key": "participant", "Value": "zab-spare-1"}]}
    assert "; a spare handed over by hand (ORGANIZERS §7.2) is that row's" in naming.fix(spare)


@pytest.mark.parametrize("named", ["ip", "instance"])
def test_teardown_refuses_a_spare_that_a_row_names(tmp_path, named):
    """Codex round 4 on #1311: zab-spare-1 was handed over to alice by hand (ORGANIZERS §7.2),
    and keeps its tag; alice's row names it by its instance, or by its Elastic IP, and the
    spare's entry may name neither (from before #154). `!teardown spares` would end alice's VM
    without her sync: refused, nothing changed, dry run or not. A deployer's own teardown of it
    says `--handed-over`."""
    ec2 = FakeEc2()
    iid = existing_instance(ec2, "zab-spare-1")
    ec2.instances[iid]["PublicIpAddress"] = "203.0.113.50"
    path = tmp_path / "roster.csv"
    value = {"ip": "203.0.113.50", "instance": iid}[named]
    path.write_text(f"slug,email,host,{named}\nalice,a@example.org,ws-alice,{value}\n")
    for dry_run in (True, False):
        log: list[str] = []
        assert teardown.teardown(ec2, FLEET_SCOPE, only=["zab-spare-1"], region="us-west-2",
                                 yes=True, dry_run=dry_run, roster=str(path),
                                 log=log.append) == teardown.NOTHING_ENDED  # fmt: skip
        assert f"refused: zab-spare-1 {iid} is alice's VM in the roster (handed over" in log[-1]
        assert not ec2.calls or all(c[0] != "terminate" for c in ec2.calls)
    assert (
        teardown.teardown(
            ec2,
            FLEET_SCOPE,
            only=["zab-spare-1"],
            region="us-west-2",
            yes=True,
            roster=str(path),
            handed_over_ok=True,
            log=quiet,
        )
        == 0
    )
    assert ("terminate", [iid]) in ec2.calls


def test_a_spare_named_by_its_instance_goes_only_with_its_instance(tmp_path):
    """Codex round 1 on #1327: a stopped spare without an Elastic IP keeps, in spares.json, the
    address it had, which AWS may give another VM, as an Elastic IP that another teardown then
    releases: its entry stays while its instance does. An entry from before #154, without an
    `instance_id`, still goes with its address."""
    path = spares_file(tmp_path, {
        f"{W2}/zab-spare-1": {"name": "zab-spare-1", "instance_id": "i-00000003",
                              "ip": "203.0.113.4"},
        f"{W2}/zab-spare-2": {"name": "zab-spare-2", "ip": "203.0.113.5"},
    })  # fmt: skip
    log: list[str] = []
    assert teardown.forget_spares(path, {"203.0.113.4", "203.0.113.5"}, f"{W2}/", log.append)
    assert list(json.loads(open(path).read())) == [f"{W2}/zab-spare-1"]
    assert log == [f"spares.json: {W2}/zab-spare-2 removed (its address 203.0.113.5 released)"]


def test_a_spare_recorded_drops_an_entry_without_an_instance_at_its_address(tmp_path):
    """Codex round 6 on #1327, #607's cleanup kept for entries from before #154: zab-spare-1's
    entry has no instance and the address zab-spare-2 has now, so `power.py --spares` would
    take zab-spare-2 for it; it goes. One with an instance stays (found by it), and so does
    another region's."""
    path = tmp_path / "spares.json"
    path.write_text(json.dumps({
        f"{W2}/zab-spare-1": {"name": "zab-spare-1", "ip": "203.0.113.4"},
        f"{W2}/zab-spare-3": {"name": "zab-spare-3", "ip": "203.0.113.4", "instance_id": "i-3"},
        "nt-agents-2026/us-east-2/zab-spare-1": {"name": "zab-spare-1", "ip": "203.0.113.4"},
    }))  # fmt: skip
    log: list[str] = []
    spare = {"slug": "zab-spare-2", "ip": "203.0.113.4", "instance_id": "i-2", "host_keys": ""}
    launch.record_spares([spare], path, "us-west-2", "nt-agents-2026", log=log.append)
    assert sorted(json.loads(path.read_text())) == sorted([
        f"{W2}/zab-spare-2", f"{W2}/zab-spare-3", "nt-agents-2026/us-east-2/zab-spare-1",
    ])  # fmt: skip
    assert log == [f"spares.json: {W2}/zab-spare-1 removed (no instance, at 203.0.113.4: "
                   "zab-spare-2's now)"]  # fmt: skip


def test_a_spares_file_teardown_cant_read_is_named_and_fails_the_run(tmp_path):
    log = []
    assert teardown.forget_spares(str(tmp_path / "none.json"), {"203.0.113.4"}, f"{W2}/", quiet)
    bad = tmp_path / "spares.json"
    bad.write_text("{")
    assert not teardown.forget_spares(str(bad), {"203.0.113.4"}, f"{W2}/", log.append)
    assert "remove by hand its entries at 203.0.113.4" in log[0] and bad.read_text() == "{"
    rc = teardown.teardown(populated(), ("workshop", "nt-agents-2026"), yes=True,
                           region="us-west-2", spares_file=str(bad), log=quiet)  # fmt: skip
    assert rc == 1


def test_teardown_takes_the_spares_file_on_its_command_line(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(teardown, "Ec2", lambda region: "ec2")
    monkeypatch.setattr(teardown, "teardown", lambda ec2, tag, **kw: seen.update(kw) or 0)
    argv = ["--tag", "workshop=x", "--region", "us-east-2", "--spares-file", "s.json", "--yes"]
    assert with_scope(teardown.main, argv) == 0
    assert (seen["spares_file"], seen["region"]) == ("s.json", "us-east-2")


@pytest.mark.parametrize(
    ("theirs", "named", "kept"),
    [
        ("SHA256:s1a", "", True),  # the spare's fingerprints: handed over by hand
        ("", "", True),  # none: can't be told from a hand-over
        ("SHA256:other", "", False),  # another VM's for certain: its own, torn down
        ("SHA256:s1a", "i-0a0a0a0a", False),  # named by its instance: the address isn't its VM
    ],
)
def test_a_spare_that_lost_its_elastic_ip_keeps_the_entry_a_row_holds(
    tmp_path, theirs, named, kept
):
    """Codex round 8 on #1327: zab-spare-1 was handed to alice by hand before #917, at its
    Elastic IP, which it has lost since, and runs at another address. A launch that recorded
    that address would leave no trace of alice at the address spares.json has, which
    `adopt_spare.py` and `power.py --spares` check: the entry stays, and alice is reported,
    unless her row's fingerprints and the spare's differ for certain, or she is named by her
    instance."""
    path = tmp_path / "spares.json"
    entry = {"name": "zab-spare-1", "instance_id": "i-00000001", "ip": "203.0.113.5",
             "host_keys": "SHA256:s1a SHA256:s1b"}  # fmt: skip
    path.write_text(json.dumps({f"{W2}/zab-spare-1": entry}))
    alice = {"slug": "alice", "email": "a@example.org", "ip": "203.0.113.5", "host_keys": theirs,
             "instance": named}  # fmt: skip
    one = dict(ac.spare_rows(1)[0], ip="198.51.100.40", instance_id="i-00000001", host_keys="")
    log: list[str] = []
    held: dict[str, str] = {}
    names = launch.record_spares([one], path, "us-west-2", "nt-agents-2026", log=log.append,
                                 rows=[alice], held=held)  # fmt: skip
    recorded = json.loads(path.read_text())[f"{W2}/zab-spare-1"]
    if kept:
        assert recorded == entry and names == []
        assert held["alice"].startswith("holds zab-spare-1's address 203.0.113.5 as spares.json")
        assert log == [f"[alice] {held['alice']}"]
    else:
        assert recorded["ip"] == "198.51.100.40" and names == [f"{W2}/zab-spare-1"]
        assert not held and not log


def test_record_spares_keeps_the_same_instances_fields_and_another_spares_entry(tmp_path):
    """#611 in #607: for the same instance, `adopted_by` (the mark of a hand-over by hand) and
    any other field stay; a new instance gets a fresh entry. Another entry of the scope and
    region at the address recorded, with another instance, stays since #917: a spare is found
    by its instance, and one stopped keeps the address it had, which AWS may give another;
    teardown.py drops the entry of a spare it terminated."""
    path = tmp_path / "spares.json"
    path.write_text(json.dumps({
        f"{W2}/zab-spare-1": {"name": "zab-spare-1", "instance_id": "i-1", "ip": "203.0.113.5",
                              "host_keys": "SHA256:a", "adopted_by": "alice", "note": "kept"},
        f"{W2}/zab-spare-2": {"name": "zab-spare-2", "instance_id": "i-old", "ip": "203.0.113.6"},
        "nt-agents-2026/us-east-2/zab-spare-2": {"name": "zab-spare-2", "ip": "203.0.113.6"},
    }))  # fmt: skip
    one = dict(ac.spare_rows(1)[0], ip="203.0.113.5", instance_id="i-1", host_keys="")
    log: list[str] = []
    launch.record_spares([one], path, "us-west-2", "nt-agents-2026", log=log.append)
    entry = json.loads(path.read_text())[f"{W2}/zab-spare-1"]
    assert (entry["adopted_by"], entry["note"], entry["host_keys"]) == ("alice", "kept", "SHA256:a")
    # zab-spare-3, launched now, at the address stopped zab-spare-2 had: both stay (#917)
    three = dict(ac.spare_rows(3)[2], ip="203.0.113.6", instance_id="i-3", host_keys="SHA256:c")
    launch.record_spares([three], path, "us-west-2", "nt-agents-2026", log=log.append)
    data = json.loads(path.read_text())
    assert data[f"{W2}/zab-spare-2"]["instance_id"] == "i-old"
    assert data[f"{W2}/zab-spare-3"]["ip"] == "203.0.113.6"
    assert "nt-agents-2026/us-east-2/zab-spare-2" in data and not log
    one["instance_id"] = "i-9"  # a replacement: none of the old instance's fields
    launch.record_spares([one], path, "us-west-2", "nt-agents-2026", log=log.append)
    entry = json.loads(path.read_text())[f"{W2}/zab-spare-1"]
    assert "adopted_by" not in entry and "note" not in entry and entry["host_keys"] == ""
