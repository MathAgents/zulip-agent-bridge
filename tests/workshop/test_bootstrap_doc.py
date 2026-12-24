"""docs/BOOTSTRAP.md, the bootstrap of an admin server, quotes what it runs.

A deployer types these commands once, on the day, against production. So:

- **The `admin.toml` template** (§7.2) loads with the strict loader (`zab.admin.config`) once its
  `<PLACEHOLDER>`s are filled with sample values, holds every key the loader reads, and is
  refused as written, so a placeholder left in can't load. The role's policy renders from it.
- **The secrets listing** (§8.1) is exactly what `deploy.sh --bootstrap` installs for that
  `admin.toml`: the two every server has, as `install_secrets` names them, and every zuliprc the
  loader lists. Every `~/zab-admin/secrets/…` path the runbook names is one of them.
- **The role's policy** rendered from it has the five denies and the scope §10 tells the
  deployer to check: every Allow on the fleet's scope tag, in `[global] regions`, `m7a.2xlarge`,
  nothing but `ec2:`.
- **The server and its first workshop** (#417, #427): the bootstrap makes the global admin bot
  and one workshop by hand, which `!new-workshop` needs for its first `like=`, and never another,
  which `!new-workshop` creates. §5.3's bots, §5.4's channels, the template's one workshop and
  §12's `bot check` count agree.
- **Deployment-neutral** (#427): no person, release, account, scope or resource ID of one
  deployment; the release is one variable, `$V`.
- **The commands.** Every `deploy.sh`, `render_policy.py`, `python -m zab.admin.config`,
  `python -m zab.admin bot` and `python -m zab.admin.inflight` command quoted, in a code block
  or a code span, uses only options the command accepts: `deploy.sh`'s laptop half, read from
  its `case` arms, and the others' `--help`. An option that takes a value has one, and a
  positional is one of its choices. A `deploy.sh` command in a block is whole: a bootstrap or a
  wheel names the host, the `etc/` directory and the release, `$V`, a bootstrap its secrets.
- **Bot commands.** Each code span that starts with `!` parses with the bot's grammar, or names
  a verb, as prose does.
- **The ID reader** (§5.6) runs against a fake Zulip: it prints each key's identity, each bot's
  owner, its channels, whether each is public or private and with which history, and members,
  and never a key.
"""

import ast
import base64
import contextlib
import inspect
import io
import json
import re
import shlex
import subprocess
import sys
import threading
import tomllib
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import httpx
import protect
import pytest
import regenerate_bots
import render_policy
import zulip_provision

from zab.admin import config, upgradehelper
from zab.admin.grammar import _GROUPS, LATER, SPECS, Command, Context, Roster, parse

from .member_realm import MODERATOR, MemberRealm
from .test_admin_provision import KEY_A, KEY_NEW, FakeAdmin

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "BOOTSTRAP.md"
TEXT = DOC.read_text(encoding="utf-8")
DEPLOY = ROOT / "workshop" / "adminserver" / "deploy.sh"
FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.S | re.M)
#: A fenced block, at the margin or indented in a list item: (indent, language, body).
ANY_FENCE = re.compile(r"^( *)```(\w*)\n(.*?)^\1```", re.S | re.M)
TESTED = re.compile(r"<!-- tested: [^>]*-->\n```(\w+)\n(.*?)^```", re.S | re.M)
PLACEHOLDER = re.compile(r"<([A-Z][A-Z_]*)>")
#: A sample value for each placeholder of the template, valid for the loader.
SAMPLES = {
    "YOUR_USER_ID": "101",
    "ORGANIZER_USER_ID": "102",
    "HOST": "admin.example.org",
    "FILES_HOST": "files.example.org",
    "RELEASE_OWNER": "ExampleOrg",  # release_repo, !upgrade-server's (#569)
    "RELEASE_REPO": "zulip-agent-bridge",
    "SCOPE": "example",
    "WR": "us-west-2",
    "WS": "first-workshop",
    "GITHUB_ORG": "ExampleOrg",
    "FILE_SERVER_URL": "https://files.example.org",
    "GLOBAL_BOT_USER_ID": "900",
    "GLOBAL_BOT_EMAIL": "workshop-admin-bot@example.zulipchat.com",
    "ZAB_ADMINS_CHANNEL_ID": "40",
    "WS_BOT_USER_ID": "902",
    "WS_BOT_EMAIL": "first-workshop-admin-bot@example.zulipchat.com",
    "WS_ORGANIZERS_CHANNEL_ID": "43",
    "WS_ALERTS_CHANNEL_ID": "44",
    "WS_PARTICIPANTS_CHANNEL_ID": "45",
    "AMI_ID": "ami-0123456789abcdef0",
    "SG_ID": "sg-0123456789abcdef0",
}
WS = SAMPLES["WS"]  # the first workshop, which the bootstrap makes by hand (#427)
SCOPE = SAMPLES["SCOPE"]  # [global] scope: the fleet-wide tag zab-scope=<scope> (#422)
REGION = SAMPLES["WR"]  # the first workshop's region, [global]'s one region at the bootstrap
KEY = "zab-deployer"  # the dedicated key's file name in the runbook (§2.1; #429, #427)
#: One deployment's record (#427): its people, releases, account, scope, workshops and IDs: a
#: 12-digit account, a 7-digit Zulip Cloud user ID. The development machines' names, other people's
#: and the development process's are left to the public export's scan, which looks in every file
#: (#593).
SPECIFIC = re.compile(
    r"\bDrew\b|v0\.\d+\.\d+|nt-agents|mathagents|\bUCI\b|slmath|harvard"
    r"|--profile drew|\b(?:ami|sg|i|eni|snap|vol)-[0-9a-f]{8,17}\b|(?<!\d)\d{7}(?!\d)"
    r"|zab-drew|AndrewVSutherland|(?<!\d)\d{12}(?!\d)",  # review of #582
    re.IGNORECASE,
)
#: What ends a command on a shell line.
OPERATORS = frozenset({"&&", "||", "|", ";", "(", ")", "&", ">", ">>", "<"})  # and redirections


def marked_block(lang: str) -> str:
    """The one block of `lang` marked `<!-- tested: … -->`."""
    found = [body for kind, body in TESTED.findall(TEXT) if kind == lang]
    assert len(found) == 1, f"expected one tested {lang} block, got {len(found)}"
    return found[0]


def template() -> str:
    return marked_block("toml")


def fill(text: str) -> str:
    """`text` with each of the template's placeholders replaced by its sample."""
    return PLACEHOLDER.sub(lambda m: SAMPLES.get(m[1], m[0]), text)


def filled() -> str:
    return fill(template())


def loaded() -> config.AdminConfig:
    return config.parse_admin_config(filled(), "BOOTSTRAP.md §7.2")


# ------------------------------------------------------------------------- admin.toml


def test_the_template_has_exactly_the_sampled_placeholders():
    assert set(PLACEHOLDER.findall(template())) == set(SAMPLES)
    # §7.4's check for a placeholder left in finds every one of them
    assert all(re.search(r"<[A-Z_]*>", f"<{name}>") for name in SAMPLES)


def test_the_template_is_refused_as_written():
    with pytest.raises(config.AdminConfigError):
        config.parse_admin_config(template())


def test_the_filled_template_loads_with_the_strict_loader():
    cfg = loaded()
    assert cfg.release == "final" and cfg.console_url == "https://admin.example.org"
    assert cfg.destructive_approvals == 2 and cfg.global_bot is not None
    assert cfg.admins == {101, 102} and cfg.deployers == {101}
    assert list(cfg.regions) == [REGION]
    assert [ws.name for ws in cfg.workshops] == [WS]  # the first workshop alone (#417, #427)
    for ws in cfg.workshops:
        assert ws.aws.region == REGION
        assert ws.aws.key_name == f"zab-admin-{ws.name}"
        assert dict(ws.tags) == {"workshop": ws.name, "zab-scope": SCOPE}  # #422
        assert ws.bot.zuliprc == f"/etc/zab-admin/secrets/bots/{ws.name}.zuliprc"
        assert ws.aws.admin_keys == (f"/etc/zab-admin/break-glass/{KEY}.pub",)
        assert ws.alerts_channel is not None
    first = cfg.workshop(WS)
    assert first is not None and first.organizers == frozenset()
    # the global admins approve its plans, each alone for a destructive one, and !new-workshop
    # (§7.1; #558)
    assert cfg.approvers(first) == cfg.admins and len(cfg.admins) == cfg.destructive_approvals
    assert f"~/zab-admin/etc/break-glass/{KEY}.pub" in TEXT  # §8.3 puts that key there


def test_the_runbook_is_deployment_neutral():
    """#427: roles for people, one variable for the release, placeholders for IDs, and the
    lookups of §6.1 and §6.2 for a region's image and group: nothing of one deployment's
    record, which ADMIN §8.4 at v0.2.15 keeps as history."""
    assert sorted({m[0] for m in SPECIFIC.finditer(TEXT)}) == []
    assert "V=<release>" in TEXT and '~/zab-"$V"' in TEXT  # §9's one variable, and its worktree
    # the pattern finds what it is for
    assert SPECIFIC.search("ami-0ba46381132495168") and SPECIFIC.search("Drew's v0.2.4")
    names = ("~/.ssh/zab-drew", "AndrewVSutherland2", "arn:aws:iam::123456789012:x", "ID 1234567")
    assert all(SPECIFIC.search(name) for name in names)


def test_every_key_file_named_is_the_dedicated_key():
    """§2.1: one key of zab's own, `~/.ssh/zab-deployer`, serves all four roles, never a personal
    key (#429, #427). Every `~/.ssh/…` file the runbook names is that key, its `.pub`, the ssh
    config, or, on the server, `authorized_keys` and its replacement (§3.8, §17); or the
    replaced key, set aside under its `.old` name while §17 replaces it everywhere (#516)."""
    named = set(re.findall(r"(?:~|\$HOME)/\.ssh/([A-Za-z0-9_.-]*[A-Za-z0-9])", TEXT))
    assert {KEY, f"{KEY}.pub", "config"} <= named
    old = {f"{KEY}.old", f"{KEY}.old.pub"}
    assert named <= {KEY, f"{KEY}.pub", "config", "authorized_keys", "ak.new", *old}, named
    assert f"  IdentityFile ~/.ssh/{KEY}\n" in TEXT  # §3.6
    assert f'user.signingkey "$HOME/.ssh/{KEY}"' in TEXT  # §2.3


def _asked_keys(monkeypatch) -> set[str]:
    """Every key the loader asks for, whether the file has it or not, as `a.b.c`."""
    asked: set[str] = set()
    original = config._Table.get

    def get(self, key, kind, default=config._MISSING):
        asked.add(re.sub(r"\[\d+\]", "", self.prefix) + key)
        return original(self, key, kind, default)

    monkeypatch.setattr(config._Table, "get", get)
    loaded()
    return asked


def _keys(data: object, prefix: str = "") -> set[str]:
    found: set[str] = set()
    items = data if isinstance(data, list) else [data]
    for item in items:
        if not isinstance(item, dict):
            continue
        for key, value in item.items():
            found.add(prefix + key)
            if isinstance(value, dict) or (
                isinstance(value, list) and value and isinstance(value[0], dict)
            ):
                found |= _keys(value, f"{prefix}{key}.")
    return found


def test_the_template_has_every_key_the_loader_reads(monkeypatch):
    asked = _asked_keys(monkeypatch)
    present = _keys(tomllib.loads(filled()))
    assert "workshop.aws.admin_keys" in asked and "global.email" in asked  # the walk works
    assert asked - present == set(), "the template leaves these to the loader's defaults"
    # every workshop has all of them, not only the first
    for entry in tomllib.loads(filled())["workshop"]:
        ws_keys = _keys(entry, "workshop.")
        assert {k for k in asked if k.startswith("workshop.")} <= ws_keys


def test_the_policy_renders_from_the_template(tmp_path):
    path = tmp_path / "admin.toml"
    path.write_text(filled(), encoding="utf-8")
    assert render_policy.main(["--config", str(path), "--out-dir", str(tmp_path / "policies")]) == 0
    docs = sorted((tmp_path / "policies").glob("zab-admin-*.json"))
    assert docs and all(json.loads(p.read_text()) for p in docs)
    text = " ".join(p.read_text() for p in docs)
    assert SCOPE in text and REGION in text
    assert WS not in text  # no workshop enters it (#422)
    assert not re.search(r"(?<!\d)\d{12}(?!\d)", text)  # no account


DENIES = {"DenyServer", "DenyServerTag", "DenyScopeRetag", "DenyUntag", "DenyExistingInterface"}
EXISTING_INTERFACE = "arn:aws:ec2:*:*:network-interface/eni-*"  # its resource, any region
UNSCOPED = {"Read", "LaunchNetwork"}  # ADMIN §5's two Allows without the workshop condition


def _listed(value: object) -> list:
    return list(value) if isinstance(value, list) else [value]


def _scope(condition: dict, key: str = "zab-scope") -> set[str]:
    """The values of the tag `key` a condition requires, under any operator."""
    return {
        v
        for operator in condition.values()
        for name, values in operator.items()
        if name.endswith(f"/{key}")
        for v in _listed(values)
    }


def test_the_policy_holds_what_section_10_checks(tmp_path):
    """§10's checklist, on §7.2's template: the five denies in every file; every Allow scoped to
    `zab-scope=<SCOPE>` but `Read` and `LaunchNetwork`, and to some `workshop` (never one named)
    but `LaunchFrom`; `[global] regions` only; `m7a.2xlarge` only; no action outside `ec2:`."""
    path = tmp_path / "admin.toml"
    path.write_text(filled(), encoding="utf-8")
    assert render_policy.main(["--config", str(path), "--out-dir", str(tmp_path / "p")]) == 0
    docs = [json.loads(p.read_text()) for p in sorted((tmp_path / "p").glob("zab-admin-*.json"))]
    assert docs
    for sid in DENIES | UNSCOPED:
        assert f"`{sid}`" in TEXT, f"§10 doesn't name {sid}"
    types = set()
    for doc in docs:
        statements = {s["Sid"]: s for s in doc["Statement"]}
        assert {sid for sid, s in statements.items() if s["Effect"] == "Deny"} == DENIES
        cond = {sid: statements[sid].get("Condition", {}) for sid in DENIES}
        assert cond["DenyServer"] == {"Null": {"aws:ResourceTag/zab-admin": "false"}}
        assert cond["DenyServerTag"] == {"Null": {"aws:RequestTag/zab-admin": "false"}}
        retag = cond["DenyScopeRetag"]["ForAnyValue:StringEqualsIgnoreCase"]["aws:TagKeys"]
        assert {"workshop", "zab-admin", "zab-scope"} <= set(retag)
        assert cond["DenyScopeRetag"]["Null"] == {"ec2:CreateAction": "true"}
        assert _listed(statements["DenyUntag"]["Action"]) == ["ec2:DeleteTags"]
        attach = statements["DenyExistingInterface"]
        assert _listed(attach["Action"]) == ["ec2:RunInstances"] and "Condition" not in attach
        assert attach["Resource"] == EXISTING_INTERFACE and f"`{EXISTING_INTERFACE}`" in TEXT
        assert all(statements[sid]["Resource"] == "*" for sid in DENIES - {attach["Sid"]})
        assert UNSCOPED <= set(statements)
        for sid, s in statements.items():
            assert all(a.startswith("ec2:") for a in _listed(s["Action"])), sid
            if s["Effect"] != "Allow":
                continue
            resources = _listed(s["Resource"])
            condition = s.get("Condition", {})
            if sid == "Read":
                assert resources == ["*"]
                assert condition == {"StringEquals": {"aws:RequestedRegion": REGION}}
                continue
            assert all(r.startswith(f"arn:aws:ec2:{REGION}:*:") for r in resources), sid
            if sid == "LaunchNetwork":
                assert condition == {} and all(
                    r.split(":")[-1] in ("subnet/*", "network-interface/*") for r in resources
                )
                continue
            assert _scope(condition) == {SCOPE}, sid
            named = {"false"} if not sid.endswith("LaunchFrom") else set()
            assert _scope(condition, "workshop") == named, sid  # `Null`: any workshop, one
            assert set(condition.get("Null", {}).values()) <= {"false"}, sid
            for operator in condition.values():
                types.update(_listed(operator.get("ec2:InstanceType", [])))
    assert types == {"m7a.2xlarge"}


def section(number: str) -> str:
    """The text of `### <number> …`, up to the next heading of its level or above."""
    found = re.search(rf"^### {re.escape(number)} .*?(?=^##? |^### )", TEXT, re.S | re.M)
    assert found, f"BOOTSTRAP.md has no §{number}"
    return found[0]


def test_the_bootstrap_makes_the_server_and_its_first_workshop_only():
    """§5.3's bots and §5.4's channels are the global bot's and the first workshop's, as the
    template has them, and §12 counts them: every later workshop comes from `!new-workshop`
    (#417), which needs the first for its `like=` (#427)."""
    cfg = loaded()
    bots = re.findall(r"^\| `(Workshop admin[^`]*)` \|", fill(section("5.3")), re.M)
    assert bots == ["Workshop admin", f"Workshop admin · {WS}"]
    assert len(bots) == 1 + len(cfg.workshops)
    channels = re.findall(r"^\| `(#[^`]+)` \|", fill(section("5.4")), re.M)
    assert channels == ["#zab-admins", f"#{WS}-organizers", f"#{WS}-fleet-alerts"]
    counts = re.findall(r"bot check: OK \((\d+) bots\)", TEXT)  # §12's, on the new server
    assert counts and set(counts) == {str(len(bots))}
    assert re.findall(r"^\./bots/(.*)\.zuliprc$", fill(marked_block("text")), re.M) == [WS]
    # one workshop's entry, and the template's last line sends the others to §7.3
    assert template().count("[[workshop]]") == 1
    assert "added by !new-workshop: docs/BOOTSTRAP.md §7.3" in template()


# ---------------------------------------------------------------------------- secrets


def _expected_secrets(tmp_path, capsys) -> set[str]:
    path = tmp_path / "admin.toml"
    path.write_text(filled(), encoding="utf-8")
    capsys.readouterr()
    assert config.main(["--config", str(path), "zuliprcs"]) == 0
    zuliprcs = capsys.readouterr().out.split()
    root = "/etc/zab-admin/secrets/"
    assert zuliprcs and all(p.startswith(root) for p in zuliprcs)
    # deploy.sh's install_secrets: the two every server has, then admin.toml's zuliprcs
    found = re.search(r"local -a want=\(([^)]*)\)", DEPLOY.read_text(encoding="utf-8"))
    assert found, "deploy.sh's install_secrets changed: update this test and BOOTSTRAP.md §8.1"
    return set(found[1].split()) | {p.removeprefix(root) for p in zuliprcs}


def test_the_secrets_listing_is_what_deploy_installs(tmp_path, capsys):
    expected = _expected_secrets(tmp_path, capsys)
    listing = fill(marked_block("text")).split()
    assert all(line.startswith("./") for line in listing)
    assert listing == sorted(listing)  # as `find . -type f | sort` prints it
    assert {line[2:] for line in listing} == expected
    assert expected == {
        "provisioner.zuliprc",
        "github-token",
        "global.zuliprc",
        f"bots/{WS}.zuliprc",
    }


def test_every_secrets_path_named_is_one_deploy_installs(tmp_path, capsys):
    expected = _expected_secrets(tmp_path, capsys)
    # the first workshop's name as `<WS>` in prose and `"$WS"` in commands, the sample's here
    text = fill(TEXT).replace('"$WS"', WS)
    named = set(re.findall(r"~/zab-admin/secrets/([A-Za-z0-9_./-]*[A-Za-z0-9])", text))
    files = {n for n in named if "." in n or n == "github-token"}
    assert files >= expected - {"global.zuliprc"} - {"provisioner.zuliprc"} | {"github-token"}
    assert files <= expected, files - expected


def _function(name: str) -> str:
    """The body of deploy.sh's shell function `name`."""
    text = DEPLOY.read_text(encoding="utf-8")
    found = re.search(rf"^{name}\(\) \{{\n(.*?)^\}}", text, re.S | re.M)
    assert found, f"deploy.sh has no {name}: update this test and BOOTSTRAP.md §16, §17"
    return found[1]


def test_a_replaced_secret_gets_the_owner_and_mode_deploy_gives_it():
    """#406: §16 installs a secret on a running server by hand, as `install_secrets` does at the
    bootstrap: `root:zab-admin`, 0640, under /etc/zab-admin/secrets/, which the bot's own start
    checks (`checks.check_files`). Every such install the runbook quotes says so, and §16's
    read-back shows it."""
    body = _function("install_secrets")
    assert 'install -m 0640 "$PAYLOAD/secrets/$rel" "$ETC/secrets/$rel"' in body
    assert 'own root:zab-admin "$ETC/secrets/$rel"' in body
    installs = re.findall(r"sudo install (-o \S+ -g \S+ -m \d+) \S+ (/etc/zab-admin/\S*)", TEXT)
    secrets = [flags for flags, dest in installs if dest.startswith("/etc/zab-admin/secrets/")]
    assert secrets and set(secrets) == {"-o root -g zab-admin -m 0640"}
    assert "# root:zab-admin 640 /etc/zab-admin/secrets/<F>" in section_text("16")
    assert "sudo systemctl restart zab-admin-bot.service" in section_text("16")


def test_the_trust_files_get_the_owner_and_mode_deploy_gives_them():
    """#516: §17 and §6.5 install `admin.toml`, `allowed_signers`, `backup_recipients` and the
    break-glass keys by hand, as `install_etc` does at the bootstrap: root's, 0644."""
    body = _function("install_etc")
    assert 'install -m 0644 "$PAYLOAD/etc/$f" "$ETC/$f"' in body
    assert 'install -m 0644 "$f" "$ETC/break-glass/"' in body
    installs = re.findall(r"sudo install (-o \S+ -g \S+ -m \d+) (.*?) (/etc/zab-admin/\S*)", TEXT)
    trust = [(flags, dest) for flags, _, dest in installs if "/secrets/" not in dest]
    assert {dest for _, dest in trust} >= {"/etc/zab-admin/", "/etc/zab-admin/break-glass/"}
    assert {flags for flags, _ in trust} == {"-o root -g root -m 0644"}


#: `age` as a shell function: `-R FILE` "encrypts" stdin unchanged, refusing an empty recipients
#: file as age refuses a bad one; `-d … FILE` "decrypts" FILE unchanged, or fails when $NOKEY.
AGE_STUB = r"""
age() {
  if [ "$1" = -R ]; then
    [ -s "$2" ] || { echo "age: no recipients" >&2; return 1; }
    cat; return
  fi
  [ -z "$NOKEY" ] || { echo "age: no identity matched" >&2; return 1; }
  eval "cat \"\${$#}\""
}
"""


def seal_block() -> str:
    """§14's block that seals `secrets/` into the bundle, without its `D=<…>` line."""
    found = [b for _, b in FENCE.findall(section_text("14")) if "secrets.tar.age.new" in b]
    assert len(found) == 1
    lines = found[0].splitlines()
    assert lines[0].startswith("D=<")
    return "\n".join(lines[1:]) + "\n"


@pytest.mark.parametrize("fault", [None, "recipients", "key"])
def test_the_bundle_is_replaced_only_once_the_new_one_opens(tmp_path, fault):
    """Codex on #586: sealing straight into `secrets.tar.age` lost the old bundle when `age`
    failed, and the `rm` after it the plaintext. §14's block, run with a stand-in `age`, seals
    into `.new`, under `pipefail`, compares the new bundle's listing with `secrets/`, and only
    then replaces the bundle and removes the plaintext. A bad recipients file, or a key that
    can't open the new bundle, leaves both as they were."""
    home = tmp_path / "home"
    (home / "zab-admin" / "etc").mkdir(parents=True)
    recipients = "" if fault == "recipients" else "ssh-ed25519 AAAAC3Nz new\n"
    (home / "zab-admin" / "etc" / "backup_recipients").write_text(recipients)
    (home / "zab-admin" / "secrets.tar.age").write_text("the old bundle\n")
    s = tmp_path / "s"
    (s / "secrets" / "bots").mkdir(parents=True)
    for name in ("github-token", "provisioner.zuliprc", "global.zuliprc", "bots/ws.zuliprc"):
        (s / "secrets" / name).write_text("secret\n")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "D": str(s)}
    env |= {"NOKEY": "1"} if fault == "key" else {}
    done = subprocess.run(  # noqa: S603 - the runbook's own block, with age stubbed
        ["/bin/bash", "-c", AGE_STUB + seal_block()], capture_output=True, text=True,
        env=env, timeout=60, check=False,
    )  # fmt: skip
    bundle = home / "zab-admin" / "secrets.tar.age"
    if fault is None:
        assert done.returncode == 0 and done.stdout.strip() == "sealed", done.stderr
        assert not (s / "secrets").exists() and not Path(f"{bundle}.new").exists()
        listed = subprocess.run(  # noqa: S603
            ["/usr/bin/env", "tar", "-tf", str(bundle)], capture_output=True, text=True, check=True
        ).stdout.split()
        assert "secrets/bots/ws.zuliprc" in listed and "secrets/github-token" in listed
    else:
        assert done.returncode != 0 and "sealed" not in done.stdout
        assert bundle.read_text() == "the old bundle\n"  # the old bundle stays
        assert (s / "secrets" / "github-token").read_text() == "secret\n"  # and the plaintext


def test_a_replaced_key_leaves_no_vm_with_the_old_one():
    """Codex on #586: `launch.py --admin-key` gives the break-glass key to the spares too, which
    `join_server.py` can't reach (it reads the roster only, and `read_roster` refuses a
    `zab-spare-N` row), so §17 swaps the key on the roster's VMs and replaces the spares."""
    launch = (ROOT / "workshop" / "aws" / "launch.py").read_text(encoding="utf-8")
    assert "for row in participants(rows) + list(spares or [])" in launch  # spares launched alike
    text = section_text("17")
    assert "join_server.py" in text and "--server-key ~/.ssh/zab-deployer.pub" in text
    assert "--server-key ~/.ssh/zab-deployer.old.pub --remove" in text
    assert "`!teardown spares`" in text and "`!launch all spares=2`" in text
    assert text.index("`!teardown spares`") < text.index("`!launch all spares=2`")
    with pytest.raises(ValueError, match="spare"):  # why join_server.py can't take the spares
        sys.path.insert(0, str(ROOT / "workshop" / "aws"))
        try:
            from aws_common import validate_row
        finally:
            sys.path.pop(0)
        validate_row({"slug": "zab-spare-1"})


def section_text(number: str) -> str:
    """The text of `## <number>. …`, up to the next heading of its level."""
    found = re.search(rf"^## {re.escape(number)}\. .*?(?=^## |\Z)", TEXT, re.S | re.M)
    assert found, f"BOOTSTRAP.md has no §{number}"
    return found[0]


# ------------------------------------------------------------------ the scripts' options


def deploy_options() -> tuple[set[str], set[str]]:
    """(every option of deploy.sh's laptop half, those that take a value), from its case arms."""
    text = DEPLOY.read_text(encoding="utf-8")
    body = re.search(r"^laptop_main\(\) \{\n(.*?)^\}", text, re.S | re.M)
    assert body, "deploy.sh has no laptop_main"
    # digits too: --expect-diff-sha256 (#772)
    arms = re.findall(r"^\s+((?:--[a-z0-9-]+)(?:\s*\|\s*--[a-z0-9-]+)*)\)(.*)$", body[1], re.M)
    every, valued = set(), set()
    for names, rest in arms:
        flags = {n.strip() for n in names.split("|")}
        every |= flags
        if "needs a value" in rest:
            valued |= flags
    assert {"--bootstrap", "--wheel", "--host", "--etc", "--secrets", "--review"} <= every
    assert valued >= {"--host", "--etc", "--secrets", "--review", "--since", "--out"}
    assert {"--with-wheel", "--expect-diff-sha256"} <= every and "--expect-diff-sha256" in valued
    return every, valued


def help_options(argv: list[str]) -> tuple[set[str], set[str], set[str]]:
    """(its options, those that take a value, its positional's choices) from `argv --help`."""
    done = subprocess.run(  # noqa: S603 - an argument list of this module's own
        [*argv, "--help"], capture_output=True, text=True, check=True, timeout=60, cwd=ROOT
    )
    every, valued = set(), set()
    option = re.compile(r"^\s+(--[a-z][a-z-]*)(?: ([A-Z][A-Z_=]*))?", re.M)
    for name, metavar in option.findall(done.stdout):
        every.add(name)
        if metavar:
            valued.add(name)
    found = re.search(r"\{([a-z,-]+)\}", done.stdout)
    return every, valued, set(found[1].split(",")) if found else set()


#: Where a token sequence names a command, the index of its first argument, or None.
Match = Callable[[list[str], int], int | None]


def ends_with(name: str) -> Match:
    return lambda tokens, i: i + 1 if tokens[i].endswith(name) else None


def module(name: str, sub: str | None = None) -> Match:
    """`-m NAME` (and its subcommand `sub`)."""

    def match(tokens: list[str], i: int) -> int | None:
        if i == 0 or tokens[i - 1] != "-m" or tokens[i] != name:
            return None
        if sub is None:
            return i + 1
        return i + 2 if tokens[i + 1 : i + 2] == [sub] else None

    return match


#: The argparse commands the runbook quotes: how to find each, and its `--help`.
ARGPARSE: dict[str, tuple[Match, list[str]]] = {
    "render_policy.py": (
        ends_with("render_policy.py"),
        [sys.executable, "-I", str(ROOT / "workshop" / "adminserver" / "render_policy.py")],
    ),
    "python -m zab.admin.config": (
        module("zab.admin.config"),
        [sys.executable, "-m", "zab.admin.config"],
    ),
    "python -m zab.admin bot": (
        module("zab.admin", "bot"),
        [sys.executable, "-m", "zab.admin", "bot"],
    ),
    # the check of the plans in flight before a restart by hand (#1055)
    "python -m zab.admin.inflight": (
        module("zab.admin.inflight"),
        [sys.executable, "-m", "zab.admin.inflight"],
    ),
}


def code_texts() -> list[tuple[str, bool]]:
    """Every fenced block (lines joined at `\\`) and every inline code span of the runbook, each
    with whether it is a block, where a command is quoted whole. A block in a list item, indented,
    counts too, its indentation removed (review of #586: §17's upgrade is one)."""
    texts = []
    for indent, _, body in ANY_FENCE.findall(TEXT):
        body = re.sub(rf"^{indent}", "", body, flags=re.M)
        texts.append((body.replace("\\\n", " "), True))
    prose = ANY_FENCE.sub("", TEXT)
    texts += [(span, False) for span in re.findall(r"``(.+?)``", prose)]
    prose = re.sub(r"``.+?``", "", prose)
    texts += [(span, False) for span in re.findall(r"`([^`\n]+)`", prose)]
    return texts


def line_tokens(line: str) -> list[list[str]]:
    """The words of `line`, and those of each quoted command in it, such as the one `ssh` runs.
    A line that opens or closes an SSH command's double quote, which spans lines, is read with
    it closed (Codex on #1294: such commands went unchecked)."""
    tries = [line, line + '"', '"' + line] if line.count('"') % 2 else [line]
    for text in tries:
        lex = shlex.shlex(text, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        try:
            tokens = list(lex)
        except ValueError:  # prose with an apostrophe, never a command
            continue
        return [
            tokens,
            *(t for word in tokens if re.search(r"\s", word) for t in line_tokens(word)),
        ]
    return []


def invocations(match: Match) -> list[tuple[list[str], bool]]:
    """The argument lists of every quoted command `match` finds, each with whether it is in a
    fenced block."""
    found = []
    for text, fenced in code_texts():
        for line in text.splitlines():
            line = re.sub(r"<[^<>\n]*>", "X", line)  # a placeholder is one word
            for tokens in line_tokens(line):
                found += commands(match, tokens, fenced)
    return found


def commands(match: Match, tokens: list[str], fenced: bool) -> list[tuple[list[str], bool]]:
    """The commands `match` finds in one line's words: each one's arguments, up to an operator."""
    found = []
    for i in range(len(tokens)):
        start = match(tokens, i)
        if start is None:
            continue
        args = []
        for arg in tokens[start:]:
            if arg in OPERATORS:
                break
            args.append(arg)
        found.append((args, fenced))
    return found


def check_options(args: list[str], every: set[str], valued: set[str], *, eq: bool) -> list[str]:
    positional, i = [], 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("--"):
            name, has_eq, _ = arg.partition("=")
            assert name in every, f"{args}: {name} is not an option of the script"
            assert eq or not has_eq, f"{args}: the script takes `{name} VALUE`, not `{arg}`"
            if name in valued and not has_eq:
                assert i + 1 < len(args) and not args[i + 1].startswith("--"), (
                    f"{args}: {name} needs a value"
                )
                i += 1
        else:
            positional.append(arg)
        i += 1
    return positional


def test_every_deploy_command_uses_options_deploy_accepts():
    every, valued = deploy_options()
    calls = invocations(ends_with("deploy.sh"))
    whole = set()
    for args, fenced in calls:
        positional = check_options(args, every, valued, eq=False)
        used = {a for a in args if a.startswith("--")}
        if not fenced or not used:  # a mention in prose, or `less …/deploy.sh`
            continue
        # a command in a block is quoted whole: the shape deploy.sh's laptop half requires
        if used & {"--bootstrap", "--wheel"}:
            assert {"--host", "--etc"} <= used and positional == ["$V"], args
            assert "--bootstrap" not in used or "--secrets" in used, args
            whole |= used & {"--bootstrap", "--wheel"}
        elif "--review" in used:  # a host only with --base-signers, which checks the base (#587)
            assert "--etc" in used and positional == [], args
            assert "--host" not in used or "--base-signers" in used, args
            assert "--secrets" not in used, args
            whole.add("--review")
        elif "--host" in used:  # an upgrade (§17's first after a key change)
            assert "--etc" in used and positional == ["$V"], args
            assert "--secrets" not in used, args
            whole.add("upgrade")
        else:
            pytest.fail(f"{args}: a block quotes a bootstrap, a wheel, a review or an upgrade")
    assert whole == {"--bootstrap", "--wheel", "--review", "upgrade"}


@pytest.mark.parametrize("name", sorted(ARGPARSE))
def test_every_command_uses_options_its_argparse_accepts(name):
    match, argv = ARGPARSE[name]
    every, valued, choices = help_options(argv)
    assert "--config" in every or "--state-dir" in every  # its --help was read
    calls = invocations(match)
    assert any(fenced for _, fenced in calls), f"BOOTSTRAP.md quotes no {name} command"
    for args, _ in calls:
        positional = check_options(args, every, valued, eq=True)
        assert len(positional) == (1 if choices else 0), f"{args}: positionals {positional}"
        assert positional[0] in choices if choices else True, f"{args}: not one of {choices}"


#: The check before a restart by hand, as each SSH block runs it: from #1298, a hold of the
#: bots' approvals until the restart, once nothing is under way, a result and its backup
#: included; before, #1055's wait, 20 s for a plan that just ended, and the check again, which
#: the blocks that restart nothing keep (a target without the check, §16's check before step 1).
INFLIGHT = "sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -m zab.admin.inflight"
BOT_CHECK = "sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -m zab.admin bot --check"
HOLD = f"{INFLIGHT} --hold --wait 900 >/dev/null &&"
#: §16 step 2's, which also refuses a plan planned since its quiet moment (#1325's Codex), the
#: hold then withdrawn, so that the step run again isn't refused as another check's (#1337)
HOLD_NONE = f"{INFLIGHT} --hold --none-planned --wait 900 >/dev/null &&"
#: §16's check before step 1, which must exit 0 and print no plan ID: a plan being planned
#: refuses too, since its dry run may read the secret (Codex on #1294 at 2d4056f9), and says so
#: (#1298's comment). As typed in the ssh command's double quotes.
EMPTY = (
    f'ids=\\$({INFLIGHT} --wait 0) &&\n  {{ test -z \\"\\$ids\\" || {{ echo \\"not quiet: '
    '\\$ids still being planned: run this again once posted\\"; false; }; }'
)
STOPGAP = re.compile(
    rf"{re.escape(INFLIGHT)} --wait 900 >/dev/null && sleep 20 &&\s+"
    rf"(?:{re.escape(INFLIGHT)} --wait 0 >/dev/null|{re.escape(EMPTY)})(?: &&|\")"
)


def test_every_inflight_command_is_checked():
    """Codex on #1294: each `python -m zab.admin.inflight` the runbook quotes is one the option
    check above reads: in an SSH command's quoted remote command too, on one line or several.
    Each restart's is a hold (#1298); the two blocks that restart nothing keep #1055's form, a
    wait, 20 s, then the check again (the review of #1294, N1). The fourth hold is §16 step 2's
    check and restart after a failed restart (#1462 item 22)."""
    calls = invocations(module("zab.admin.inflight"))
    holds, blocks = TEXT.count(HOLD) + TEXT.count(HOLD_NONE), len(STOPGAP.findall(TEXT))
    assert (TEXT.count(HOLD), TEXT.count(HOLD_NONE), blocks) == (4, 1, 2)
    assert len(calls) == TEXT.count("-m zab.admin.inflight") == holds + 2 * blocks
    assert sorted(args for args, _ in calls) == sorted(
        [["--hold", "--wait", "900"]] * 4
        + [["--hold", "--none-planned", "--wait", "900"]]
        + [["--wait", "0"], ["--wait", "900"]] * blocks
    ), calls
    assert TEXT.count(INFLIGHT) == holds + 2 * blocks


def test_each_hold_ends_with_its_own_restart():
    """#1325's Codex, round 5: a second check refuses while a hold the bot granted lasts, since
    that hold ends at its own check's restart. So each SSH command that holds restarts the bot
    itself, after its check, at its end, and no block relies on a hold an earlier one took: §16's
    install and restart are one command."""
    commands = re.findall(r'ssh -t "\$HOST" "((?:[^"\\]|\\.)*)"', TEXT)
    held = [c for c in commands if "inflight --hold" in c]
    assert len(held) == TEXT.count("inflight --hold") == 5  # §16 step 2's since #1462 item 22
    for command in held:
        last = command.rstrip().rsplit("&&", 1)[-1].strip()
        restarts = [c for c in command.split("&&") if "systemctl restart" in c]
        assert restarts == [restarts[0]] and "zab-admin-bot.service" in restarts[0], command
        assert command.index("inflight --hold") < command.index("systemctl restart"), command
        assert last in (restarts[0].strip(), f"{BOT_CHECK}"), command


def test_the_in_band_restart_names_the_upgrade_it_doesnt_hold_for_first():
    """#1337 (#1325's re-review): §13.4's restart after an in-band upgrade says, before its
    block, that on the upgrade bringing #1298 its check holds nothing, and to run ADMIN's older
    form there; the paragraph came after the block it qualifies."""
    text = TEXT[TEXT.index("- **The bot restarted while the apply ran**") :]
    block = f'ssh -t "$HOST" "{HOLD}\n    sudo systemctl restart zab-admin-bot.service"'
    said = "If that release is from before #1298 (the upgrade that brings it)"
    assert TEXT.count(block) == 1 and TEXT.count(said) == 1
    assert text.index(said) < text.index(block) < text.index("**Onto the public repository")


def test_a_secret_is_installed_only_after_the_check():
    """Codex on #1294 (P2 at a7826187): up to 0.2.26 the bot's first reload of the secrets
    after an install, its loop's, a progress edit's or an apply's end's, whichever comes first,
    drops a replaced secret's old value, so a step that read the old GitHub token while the
    new one was installed would be scrubbed against the new one alone (#1300 keeps it from the
    next release on; #1320).
    §16 installs every secret, the token included, only after the check, in the same SSH
    command, from #1298 a hold, which waits for a plan being planned too: the quiet moment its
    text asked for before #1055, kept for a server on any release."""
    text = section_text("16")
    installs = re.findall(r"sudo install -o root -g zab-admin", text)
    checked = re.findall(rf"{re.escape(HOLD_NONE)}\s+sudo install -o root -g zab-admin", text)
    assert len(installs) == len(checked) == 1
    assert "needs no such check" not in text
    # its check before step 1 refuses a plan being planned too, and says so
    assert text.count(EMPTY) == 1 and TEXT.count(EMPTY) == 1
    # the temp file is the staging directory's own, so two replacements never share it
    assert text.count("/etc/zab-admin/secrets/$F.${T##*/}") == 2 and "$F.new" not in text


def test_section_16_step_2_parts_its_states_at_the_lines_restart():
    """#1462 items 21 and 22, and #1480's last reviews (7608116350, 7608372859). After a restart
    that `systemctl` says failed, the two states part at the line's restart, its last command,
    not at its start: a bot that crashed during the line's check, which systemd started again,
    then a restart job canceled before its stop, still runs and holds the grant, which systemd's
    stop never ended. Both send the deployer to the check and the restart alone, quoted once in
    §16 as ADMIN gives it, not to §13.4's block, whose first lines are an in-band upgrade's. The
    bot that runs may read the GitHub token and the provisioning key afresh, so "on the old
    secret" goes. Step 3: a `ProxyError` comes before any request is sent, so "Other names", not
    "Any other name", can come once it was."""
    text = section_text("16")
    for said in (
        "since a time before the line's restart** (its last command, which ran just before "
        "`systemctl` said the job failed)",
        "That bot may be one that systemd started again during the line's check, after a crash: "
        "it holds the grant all the same.",
        "or `active` since that restart): systemd's stop of the bot ended the hold",
        "Other names in parentheses (a `ReadTimeout`, a `ValueError`) can come once the request "
        "was sent, or from an answer to it.",
    ):
        assert said in text, said
    for gone in (
        "since a time before the second line ran",
        "or `active` since the line ran)",
        "on the old secret",
        "Any other name",
        "The bot restarted while the apply ran",
    ):
        assert gone not in text, gone
    remote = f"{HOLD} sudo systemctl restart zab-admin-bot.service"
    assert text.count(f'ssh -t "$HOST" "{remote}"') == 1 and text.count("the line below") == 2
    assert f"`{remote}`" in (ROOT / "docs" / "ADMIN.md").read_text(encoding="utf-8")  # ADMIN's


@pytest.mark.parametrize(
    ("code", "out", "goes"), [(0, "", True), (0, "P-3", False), (1, "", False), (1, "P-4", False)]
)
def test_sections_16s_last_check_goes_on_only_on_status_0_and_no_plan(code, out, goes):
    """Codex on #1294 at 81b944e5: `test -z "$(…)"` alone dropped the check's status, and a
    check that can't read state.db exits 1 with nothing on stdout. §16's check before step 1, as
    the local shell hands it to the remote one, run with the check stubbed: it goes on only when
    the check exits 0 and prints no plan ID, and says why when it prints one (#1298's comment).
    Step 2's hold refuses a plan being planned itself (`--none-planned`, #1337)."""
    unquote = ["bash", "-c", f'printf %s "{EMPTY}"']  # the local shell's part
    remote = subprocess.run(unquote, capture_output=True, text=True, check=True).stdout  # noqa: S603
    assert (
        remote.startswith(f"ids=$({INFLIGHT} --wait 0) &&\n") and '{ test -z "$ids" || ' in remote
    )
    # the check as inflight.main ends: the IDs a restart would cut, or an empty line, on stdout
    stub = f'check() {{ printf "%s\\n" {shlex.quote(out)}; return {code}; }}; '
    run = ["bash", "-c", stub + remote.replace(INFLIGHT, "check") + " && echo GO"]
    done = subprocess.run(run, capture_output=True, text=True)  # noqa: S603 - this module's own
    assert ("GO" in done.stdout) is goes, (done.stdout, done.stderr)
    said = f"not quiet: {out} still being planned: run this again once posted"
    assert (said in done.stdout) is (code == 0 and bool(out)), done.stdout


def test_the_option_check_catches_a_wrong_option():
    every, valued = deploy_options()
    with pytest.raises(AssertionError):
        check_options(["--server", "x", "v1.2.3"], every, valued, eq=False)  # the server half's
    with pytest.raises(AssertionError):
        check_options(["--host"], every, valued, eq=False)
    with pytest.raises(AssertionError):
        check_options(["--etc=x"], every, valued, eq=False)


# ---------------------------------------------------------------------- bot commands

BOT = f"Workshop admin · {WS}"
CTX = Context(  # a workshop with one row and one spare (§17 tears the spares down)
    901, BOT, re.compile(config.RELEASE_PATTERNS["final"]), Roster(("alice",), ("zab-spare-1",))
)
#: A command named by its verb alone, as prose does.
NAMES = frozenset(
    ["!" + name for name in (*SPECS, *_GROUPS, *LATER)]
    + [f"!{verb} {on}" for verb in ("protect", "waker") for on in ("on", "off")]
)


#: The server's `[global]` bot, for its verbs (§13.4's `!upgrade-server`).
GLOBAL = Context(902, "Workshop admin", re.compile(config.RELEASE_PATTERNS["final"]), None)
#: A span's placeholders, as a deployer fills them in: a release, and their review's SHA-256.
FILLED = (
    (re.compile(r"\bvX\.Y\.Z\b"), "v1.2.3"),
    (re.compile(r"sha256=<[^>]*>"), "sha256=" + "0" * 64),
    (re.compile(r"<ws>"), "harvard-2026"),  # a workshop's name (#1043's `!set-workshop <ws>`)
)


def test_every_bot_command_parses():
    spans = [s for s, _ in code_texts() if s.startswith("!") and "\n" not in s]
    assert {"!help", "!version", "!status all", "!roster show", "!plans"} <= set(spans)
    for span in spans:
        if span in NAMES:
            continue
        verb = span[1:].split()[0]
        context = GLOBAL if verb in SPECS and SPECS[verb].only_global else CTX
        for placeholder, value in FILLED:
            span = placeholder.sub(value, span)
        assert isinstance(parse(span, context), Command), span


# ---------------------------------------------------------------------- the ID reader


def id_reader() -> str:
    block = next(body for _, body in FENCE.findall(TEXT) if "users/me/subscriptions" in body)
    found = re.search(r"<<'EOF'\n(.*?)^EOF$", block, re.S | re.M)
    assert found, "§5.6's reader is a heredoc"
    return found[1]


class FakeZulip(BaseHTTPRequestHandler):
    KEYS: ClassVar = {"bot@example.org": "k-bot-secret", "prov@example.org": "k-prov-secret"}
    USERS: ClassVar = {101: "Drew", 950: "zab-provisioner", 901: BOT}
    OWNER: ClassVar = {"bot_owner_id": 950}  # the bot's owner field, as users/me returns it

    def log_message(self, *args):  # quiet
        pass

    def do_GET(self):
        auth = self.headers.get("Authorization", "")
        email, _, key = base64.b64decode(auth.removeprefix("Basic ")).decode().partition(":")
        if self.KEYS.get(email) != key:
            self.send_response(401)
            self.end_headers()
            return
        path = self.path.removeprefix("/api/v1/")
        bot = email == "bot@example.org"
        if path == "users/me":
            body = {"user_id": 901 if bot else 950, "full_name": BOT if bot else "zab-provisioner",
                    "email": email, "is_bot": bot, "role": 400 if bot else 300}  # fmt: skip
            if bot:  # Zulip's format_user_row gives a bot its bot_owner_id
                body.update(self.OWNER)
        elif path == "users/me/subscriptions":
            subs = [{"stream_id": 41, "name": f"{WS}-organizers", "invite_only": True,
                     "history_public_to_subscribers": True}]  # fmt: skip
            if not bot:
                subs = [{"stream_id": 42, "name": f"{WS}-fleet-alerts", "invite_only": True,
                         "history_public_to_subscribers": False},
                        {"stream_id": 7, "name": "general", "invite_only": False,
                         "history_public_to_subscribers": True, "is_web_public": False},
                        {"stream_id": 8, "name": "news", "invite_only": False,
                         "history_public_to_subscribers": True, "is_web_public": True}]  # fmt: skip
            body = {"subscriptions": subs}
        elif m := re.fullmatch(r"streams/(\d+)/members", path):
            body = {"subscribers": [101, 901] if m[1] == "41" else [950, 101]}
        elif m := re.fullmatch(r"users/(\d+)", path):
            body = {"user": {"full_name": self.USERS[int(m[1])]}}
        else:
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def read_ids(tmp_path, handler=FakeZulip) -> subprocess.CompletedProcess:
    """§5.6's reader on a bot's and the provisioner's zuliprc, against `handler`."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    site = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        (tmp_path / "bots").mkdir()
        for name, email in (("bots/x.zuliprc", "bot@example.org"),
                            ("provisioner.zuliprc", "prov@example.org")):  # fmt: skip
            key = FakeZulip.KEYS[email]
            (tmp_path / name).write_text(f"[api]\nemail={email}\nkey={key}\nsite={site}\n")
        return subprocess.run(
            [sys.executable, "-I", "-", "bots/x.zuliprc", "provisioner.zuliprc"],
            input=id_reader(), capture_output=True, text=True, cwd=tmp_path, timeout=60,
        )  # fmt: skip
    finally:
        server.shutdown()


def test_the_id_reader_prints_ids_and_never_a_key(tmp_path):
    done = read_ids(tmp_path)
    assert done.returncode == 0, done.stderr
    out = done.stdout
    bot = f'bots/x.zuliprc: user 901 "{BOT}" <bot@example.org>, bot, owner 950 zab-provisioner\n'
    assert bot in out  # §5.3: the provisioner owns the admin bots
    organizers = f"  #{WS}-organizers: channel 41, private, shared history, members: 101 Drew, "
    assert f"{organizers}901 {BOT}\n" in out
    assert 'provisioner.zuliprc: user 950 "zab-provisioner" <prov@example.org>, moderator\n' in out
    alerts = f"  #{WS}-fleet-alerts: channel 42, private, protected history, members: 101 Drew, "
    assert f"{alerts}950 zab-provisioner\n" in out
    # §5.6: a public channel says so, with no members (Drew's alerts channel, at first)
    assert "  #general: channel 7, public\n" in out
    assert "  #news: channel 8, web-public\n" in out
    assert "secret" not in out + done.stderr


@pytest.mark.parametrize("owner", [{"bot_owner_id": None}, {}], ids=["null", "absent"])
def test_the_id_reader_says_when_a_bot_has_no_owner(tmp_path, owner):
    """Review of #434 (#435): a bot without an owner, its `bot_owner_id` null or left out,
    reads `owner none`, an owner other than `zab-provisioner`, which §5.6 has fixed (§5.3)."""

    class NoOwner(FakeZulip):
        OWNER: ClassVar = owner

    done = read_ids(tmp_path, NoOwner)
    assert done.returncode == 0, done.stderr
    bot = f'bots/x.zuliprc: user 901 "{BOT}" <bot@example.org>, bot, owner none\n'
    assert bot in done.stdout
    assert "secret" not in done.stdout + done.stderr


@pytest.mark.parametrize(
    ("text", "error"),
    [
        (None, "missing, or not a zuliprc (no [api] section)"),
        ("[other]\nkey=k-secret\n", "missing, or not a zuliprc (no [api] section)"),
        ("[api]\nemail=b@example.org\nkey=k-sec\n", "its [api] section lacks site, email or key"),
        ("key=k-secret\n", "not a zuliprc (it doesn't parse)"),  # no section header
        ("[api]\nsite=https://x.example\nk-secret\n", "not a zuliprc (it doesn't parse)"),
        (b"\xffkey=k-secret\n", "not a zuliprc (it doesn't parse)"),  # not UTF-8, in any locale
    ],
)
def test_the_id_reader_names_a_file_it_cant_use(tmp_path, text, error):
    """Drew's run of Oct 17: a zuliprc not where §5.3's table puts it gave `KeyError: 'api'`,
    since `configparser.read` skips a missing file. The reader now stops with one line naming
    the file, before any request. A file configparser can't parse stops it the same way: its
    error would quote the offending line, which may be the key (review of #430)."""
    if isinstance(text, bytes):
        (tmp_path / "global.zuliprc").write_bytes(text)
    elif text is not None:
        (tmp_path / "global.zuliprc").write_text(text)
    done = subprocess.run(
        [sys.executable, "-I", "-", "global.zuliprc"],
        input=id_reader(), capture_output=True, text=True, cwd=tmp_path, timeout=60,
    )  # fmt: skip
    assert done.returncode == 1 and done.stdout == ""
    assert done.stderr == f"global.zuliprc: {error}\n"
    assert "k-sec" not in done.stdout + done.stderr


# ------------------------------------------------------------ §6.5: the policies replaced

#: `aws` as a shell function over a fake IAM: `$IAM/<name>` holds a managed policy's versions,
#: one per line, the default last; `$IAM/attached` lists the role's policies; each call is logged
#: as `<subcommand> <policy>` in `$IAM/log`. IAM refuses to delete a policy that still has
#: versions besides its default. `$FAIL` names a call that fails, as `<subcommand> <policy>`.
IAM_STUB = r"""
aws() {
  local sub=$2 arn= name= q= vid= f n v
  shift 2
  while [ $# -gt 0 ]; do
    case $1 in
      --policy-arn) arn=$2; shift ;;
      --policy-name) name=$2; shift ;;
      --query) q=$2; shift ;;
      --version-id) vid=$2; shift ;;
    esac
    shift
  done
  n=${arn##*/}
  echo "$sub ${name:-$n}" >> "$IAM/log"
  [ "$FAIL" != "$sub ${name:-$n}" ] || return 1
  case $sub in
    list-policies)
      f=${q#*==\'}; f=${f%%\'*}
      [ ! -e "$IAM/$f" ] || echo "arn:aws:iam::123456789012:policy/$f" ;;
    list-policy-versions)
      case $q in
        'length(Versions)') wc -l < "$IAM/$n" | tr -d ' ' ;;
        sort_by*) head -n 1 "$IAM/$n" ;;
        *) sed '$d' "$IAM/$n" | tr '\n' ' ' ;;
      esac ;;
    delete-policy-version) grep -vx "$vid" "$IAM/$n" > "$IAM/t"; mv "$IAM/t" "$IAM/$n" ;;
    create-policy-version)
      [ "$(wc -l < "$IAM/$n")" -lt 5 ] || return 1
      v=$(( $(sed 's/v//' "$IAM/$n" | sort -n | tail -1) + 1 ))
      echo "v$v" >> "$IAM/$n"; echo "v$v" ;;
    create-policy) echo v1 > "$IAM/$name"; echo "arn:aws:iam::123456789012:policy/$name" ;;
    attach-role-policy) grep -qx "$n" "$IAM/attached" || echo "$n" >> "$IAM/attached" ;;
    detach-role-policy) grep -vx "$n" "$IAM/attached" > "$IAM/t"; mv "$IAM/t" "$IAM/attached" ;;
    delete-policy) [ "$(wc -l < "$IAM/$n")" -eq 1 ] || return 1; rm "$IAM/$n" ;;
    list-attached-role-policies) sort "$IAM/attached" | tr '\n' ' '; echo ;;
  esac
}
"""


def policy_blocks() -> tuple[str, str]:
    """§6.5's step 3: the block that applies the new render, and the one that removes its
    temporary copies once read back, each out of its list item."""
    fenced = [
        re.sub(r"^ {3}", "", b, flags=re.M)
        for b in re.findall(r"^ {3}```sh\n(.*?)^ {3}```", section("6.5"), re.S | re.M)
    ]
    apply = [b for b in fenced if "create-policy-version" in b]
    cleanup = [b for b in fenced if "zab-admin-next-*)" in b]
    assert len(apply) == 1 and len(cleanup) == 1
    return apply[0], cleanup[0]


def fake_iam(tmp_path, in_force, rendered, *, local=True, unattached=()) -> tuple[Path, dict]:
    """A fake IAM with `in_force`'s policies attached (`zab-admin-1` at five versions), and
    `unattached` ones that exist but aren't; the new render's files in `policies.new`, and the
    render in force in `policies/` when `local` (a first machine; a second has none)."""
    iam, policies = tmp_path / "iam", tmp_path / "zab-admin" / "policies"
    new = tmp_path / "zab-admin" / "policies.new"
    for path in (iam, new):
        path.mkdir(parents=True)
    if local:
        policies.mkdir()
    for i in in_force:
        if local:
            (policies / f"zab-admin-{i}.json").write_text("{}")
        (iam / f"zab-admin-{i}").write_text("v1\nv2\nv3\nv4\nv5\n" if i == 1 else "v1\nv2\n")
    for name in unattached:
        (iam / name).write_text("v1\n")
    (iam / "attached").write_text("".join(f"zab-admin-{i}\n" for i in in_force))
    (iam / "log").write_text("")
    for i in rendered:
        (new / f"zab-admin-{i}.json").write_text("{}")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "IAM": str(iam), "P": "prof",
           "NEWP": str(new)}  # fmt: skip
    return iam, env


def run_block(block: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - the runbook's own block, with aws stubbed
        ["/bin/bash", "-c", IAM_STUB + block], capture_output=True, text=True, env=env,
        timeout=60, check=False,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("in_force", "rendered", "deleted"),
    [
        ((1,), (1, 2), ()),  # a region added: a second file
        ((1, 2), (1, 2), ()),  # statements move between two existing policies (Codex on #582)
        ((1, 2), (1,), (2,)),  # a region removed: the extra policy goes (Codex on #582)
        ((1,), (1,), ()),
    ],
)
@pytest.mark.parametrize("local", [True, False], ids=["first-machine", "second-machine"])
def test_the_policies_in_force_become_the_new_render(tmp_path, in_force, rendered, deleted, local):
    """§6.5 step 3 against a fake IAM (Codex and the reviewer on #582, the reviewer on #586).
    The apply attaches the whole new render as temporary copies before it replaces any policy,
    so the role never holds less than either render, even while statements move between files;
    it replaces each policy that stays (at five versions, the oldest deleted first), creates and
    attaches each new one, and detaches and deletes each one the new render lacks, read from
    IAM, not from the machine's `policies/`, which a second machine lacks. The last block then
    removes the copies. Nothing printed is an ARN."""
    iam, env = fake_iam(tmp_path, in_force, rendered, local=local)
    apply, cleanup = policy_blocks()
    done = run_block(apply, env)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert lines[-2] == "applied"
    names = [f"zab-admin-{i}" for i in rendered]
    assert lines[-1].split() == sorted(names + [f"zab-admin-next-{i}" for i in rendered])
    assert "zab-admin-1: deleted v1" in lines and "zab-admin-1: v6, now the default" in lines
    for i in rendered:
        assert (f"zab-admin-{i}: created" in lines) == (i not in in_force)
    calls = (iam / "log").read_text().splitlines()
    copies = [k for k, c in enumerate(calls) if c.startswith("attach-role-policy zab-admin-next-")]
    changes = [
        k
        for k, c in enumerate(calls)
        if c.split()[0] in ("create-policy-version", "detach-role-policy", "delete-policy")
        and not c.split()[1].startswith("zab-admin-next-")
    ]
    assert len(copies) == len(rendered) and max(copies) < min(changes)  # the union first
    for i in deleted:
        assert f"zab-admin-{i}: detached and deleted" in lines
        assert not (iam / f"zab-admin-{i}").exists()
    done = run_block(cleanup, env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-1].split() == names
    assert not list(iam.glob("zab-admin-next-*"))
    assert "123456789012" not in done.stdout + done.stderr


def test_a_run_cut_short_after_a_create_is_finished_by_the_next(tmp_path):
    """Codex on #582: a policy that a run cut short created but didn't attach is attached by the
    next run, though it exists already, before any policy is replaced."""
    iam, env = fake_iam(tmp_path, (1,), (1, 2), unattached=("zab-admin-2", "zab-admin-next-1"))
    apply, _ = policy_blocks()
    done = run_block(apply, env)
    assert done.returncode == 0 and done.stdout.splitlines()[-2] == "applied", done.stderr
    assert "zab-admin-next-1: v2, now the default" in done.stdout
    calls = (iam / "log").read_text().splitlines()
    first = calls.index("create-policy-version zab-admin-1")
    assert calls.index("attach-role-policy zab-admin-next-1") < first
    assert calls.index("attach-role-policy zab-admin-2") > first  # in its own turn, attached


@pytest.mark.parametrize(
    "fail",
    ["attach-role-policy zab-admin-next-1", "create-policy-version zab-admin-1"],
    ids=["a-copy-not-attached", "a-replacement"],
)
def test_a_failure_stops_the_apply_there(tmp_path, fail):
    """Codex on #582: a failed step stops the block where it is. A copy not attached replaces
    nothing; a replacement that fails removes nothing, so `zab-admin-2`, which holds what the
    failed one would have taken over, stays attached."""
    iam, env = fake_iam(tmp_path, (1, 2), (1,))
    apply, _ = policy_blocks()
    done = run_block(apply, {**env, "FAIL": fail})
    assert "stopped: nothing after the failed step ran" in done.stdout
    calls = (iam / "log").read_text().splitlines()
    assert not [c for c in calls if c.startswith(("detach", "delete-policy "))]
    assert "zab-admin-2" in (iam / "attached").read_text().split()
    if fail.startswith("attach"):
        assert "create-policy-version zab-admin-1" not in calls


def test_the_runbook_says_what_a_deploy_hung_by_bash_after_a_ctrl_c_needs():
    """#1388, from #1378's review, N5: bash 5.2 can hang after a Ctrl-C that lands just as it
    starts waiting for a command (jobs.c's wait_for installs its SIGINT handler before it saves
    the one it replaced; fixed in 5.3), spinning in its handler. With an exit trap set, SIGTERM
    and SIGHUP are caught too, so only SIGKILL ends it, and the trap never runs: the PR's forced
    reproduction measured both. The runbook says so, and how to find and end it, on the
    deployer's machine or on the server, whose half runs under `ssh -t` from a terminal."""
    words = " ".join(TEXT.split())
    for said in ("**A `deploy.sh` that doesn't end after a Ctrl-C** (#1388)",
                 "with its exit trap set, only SIGKILL ends it, and closing the terminal leaves "
                 "it running",
                 "It is on your machine, or on the server, where its arguments begin with "
                 "`--server`: from a terminal, the server half runs under `ssh -t`,",
                 # macOS's ps has no -C (Codex round 1 on #1440)
                 "`ps -A -o pid,pcpu,etime,args | grep '[d]eploy\\.sh'` (Linux and macOS alike)",
                 "`kill -9 <that PID>`, or `ssh -t \"$HOST\" sudo kill -9 <that PID>`. Its "
                 "clean-up doesn't run then.",
                 # cut after the switch, `!version` may still say the release before, and a run
                 # again stops at `already runs` (Codex round 2 on #1440)
                 # read under the deploy lock, which waits for a rename the killed run had
                 # begun (#1458's review, B1)
                 "ask what `current` names, which `!version` may not say yet, under the deploy "
                 "lock, which waits for a rename the killed run had begun: `ssh -t \"$HOST\" sudo "
                 "flock /run/zab-admin-deploy.lock readlink /opt/zab-admin/current`.",
                 # a first bootstrap cut before its switch: §11 again for a release of 0.2.27 or
                 # later, refused where a kill inside its build left a tree (#1464); an older one
                 # only once no child of the cut run is left
                 "**Nothing** (no `current` at all): a first bootstrap cut before its switch, "
                 "which left `current` unmade.",
                 "For a release of 0.2.27 or later, run §11's command again. Where the kill came "
                 "inside the build, it refuses the release and removes nothing: stop there, and "
                 "bootstrap another release.",
                 "For an older release, whose build removes the release and builds it again in "
                 "place, first `ssh \"$HOST\" pgrep -u zab-admin -a` must print nothing.",
                 "That is not §11's *If it stops* before `current is …`, which runs the same "
                 "command again: a run that stopped on an error has ended,",
                 # a first bootstrap cut after its switch stops, until a later release (#1462's
                 # phase 1, §3, and its fresh review, 7641925629)
                 "**A first bootstrap cut after its switch** (`--bootstrap` again stops at `… "
                 "already runs …: deploy without --bootstrap`): stop there. Don't take `current` "
                 "away, and don't run §11 again over this release:",
                 "it would restart the bot with no check where one runs, and install your `etc/` "
                 "copies and secrets over the server's, which a `!set-server`, a `!new-workshop` "
                 "or a secret replaced since may have changed. Nor start or restart a unit by "
                 "hand, but with lines this run printed (§11's *If it was cut*).",
                 "Nothing is exposed as it stands: the release was built whole and taken back by "
                 "root before the switch, and nothing rebuilds it. No earlier release ran on this "
                 "server.",
                 "Before the bot's turn, no bot runs, so nothing writes a request to those sockets "
                 "and path units, and no command is taken. From its turn on, the bot may run,",
                 "How it ends (until one of these can run, the server stays so):",
                 "the next deploy from your machine of a release later than this one, without "
                 "`--bootstrap`:",
                 # seal now: the server holds the secrets, and the next deploy takes none (Codex
                 # on #1508, 7642726572, point 1)
                 "On your machine, seal `~/zab-admin/secrets` now, with §14's block and "
                 "`D=~/zab-admin`, not after the wheel as §11 does:",
                 "§11's *Then seal* is then done.",
                 # a laptop half killed at a bootstrap leaves its copy of the secrets (the same)
                 "At a bootstrap it holds a copy of the files of `--secrets`, in plaintext",
                 "Its check asks the bot to hold where one runs, as at any upgrade, and passes at "
                 "once where none does (`No bot holds state.db …`). It records that release as "
                 "from this one, and restarts every unit onto it, starting those that never ran;",
                 # #1483's finish is the running release's own mode, as designed: not one
                 # "with a release later" (#1508's review, the developer's note 1)
                 "or #1483's finish, where this release's own `deploy.sh` has one: no release has "
                 "one yet.",
                 "Where the cut came before the record, nothing here adds it: the next deploy's "
                 "record names this release as the one it ran from, and this bootstrap's own "
                 "record stays missing from the audit log.",
                 "**A bootstrap that finished and lost only its last lines** (a dropped connection "
                 "at its end, say): where you have no lines of this run's to run, as when the "
                 "connection dropped, and ran none by hand,",
                 "Go on with §11 from *Then place the fleet wheel*.",
                 # quoted for the server's shell too (round 4, N3)
                 '`ssh "$HOST" systemctl list-units --all --no-pager "\'zab-*\'"`',
                 # a cut in --with-wheel's second run leaves the release deployed (round 3), which
                 # its arguments tell, not `!version`: the bot restarts before the other units
                 # (round 4)
                 "The release you deployed, where the `bash` you ended was the server's and its "
                 "arguments, in the `ps` line, held `--wheel`:** that was the wheel's own run,",
                 "--out ~/zab-admin --wheel \"$V\"``, with your command's `--repo` if it had one,",
                 "The release you deployed, otherwise:** the deploy may have been cut anywhere "
                 "after its switch, in its record, its units' install or their restarts, one by "
                 "one, which neither `current` nor `!version` tells apart,",
                 # killed after its switch: stop there, and what ends it (#1482's design review,
                 # C2; the modes that would finish it are #1483)
                 "**Stop there, and change nothing.** Don't go back to the release before "
                 "while a unit may still run from it: a release before 0.2.27 removes its own "
                 "tree and builds it again in place, under those units (#1464).",
                 "The next deploy from your machine restarts every unit onto its release. Make it "
                 "before a workshop day.",
                 "With `--with-wheel`, place the wheel as the branch above says."):  # fmt: skip
        assert said in words, said
    deploy = (ROOT / "workshop" / "adminserver" / "deploy.sh").read_text()
    # `--wheel` is a wheel's run's alone (`--with-wheel`'s second, or `--wheel`'s): the deploy's
    # run, the last `run_server "$TMP/payload"` before `DEPLOYED=1`, passes none of it
    assert 'run_server "$TMP/wheel" --version "$V" --commit "$commit" --manifest' in deploy
    assert '--wheel "$WHEEL" --wheel-sha256' in deploy
    run = deploy[deploy.rindex('run_server "$TMP/payload"') : deploy.index("DEPLOYED=1")]
    assert "--wheel" not in run, run
    assert "[ ! -t 0 ] || tty=-t" in deploy  # the server half under `ssh -t` from a terminal
    assert '"$SSH" ${tty:+"$tty"} -- "$HOST" "sudo bash $REMOTE_TMP/deploy.sh --server' in deploy
    # the bullet takes no `current` away and runs nothing over a release units may run from:
    # a rebuild in place would put the build user's files under the collector, which reads the
    # secrets (#1458's review, round 3, Codex's P1 at c94f80bf)
    bullet = words[words.index("**A `deploy.sh` that doesn't end after a Ctrl-C**") :]
    bullet = bullet[: bullet.index("- **A release without the check, a downgrade's target")]
    assert "rm /opt/zab-admin/current" not in bullet and "--downgrade" not in bullet
    assert "deploy without --bootstrap`): stop there." in bullet
    # the withdrawn recovery (items 11 and 12) is gone with its pointer (#1462)
    assert "#1462's" not in bullet and "the bot stopped after its check" not in bullet
    inflight = (ROOT / "src" / "zab" / "admin" / "inflight.py").read_text()
    assert '"No bot holds state.db (zab-admin-bot.service is stopped' in inflight  # the line quoted
    assert "**Then place the fleet wheel,**" in TEXT  # where a bootstrap that finished goes on
    # the in-band way is no way out of a first bootstrap cut after its switch: its two path
    # units may never have started, `restart()` going on past a unit that fails (Codex on #1508,
    # 7642726572, point 2)
    first = bullet[bullet.index("**A first bootstrap cut after its switch**") :]
    assert "in-band" not in first, first
    # what the seal and the secrets' copy rest on: `--secrets` is a bootstrap's alone, installed
    # before the switch, and the laptop copies it into its temporary payload
    assert "**Seal it** with this block:" in TEXT and "**Open it** to a temporary directory" in TEXT
    assert '[[ -n $secrets && -d $secrets ]] || die "--bootstrap needs --secrets DIR"' in deploy
    assert 'cp -R "$secrets" "$TMP/payload/secrets"' in deploy
    assert deploy.index("    install_secrets\n") < deploy.index('  switch "$REL"')
    nothing = bullet[bullet.index("**Nothing** (no `current` at all)") :]
    nothing = nothing[: nothing.index("**The release you deployed")]
    assert "--downgrade" not in nothing and "`--bootstrap` and all" not in nothing
    # the facts the branches rest on, in deploy.sh: a bootstrap is refused only where `current`
    # exists, on the laptop first; `build` refuses any tree there but a finished one of its
    # commit, and removes none (#1464); a child runs in a session of its own (`setsid`), which a
    # signal to the cut run doesn't reach, and the key pair's import runs as zab-admin from the
    # release
    assert 'die "$HOST already runs $running: deploy without --bootstrap"' in deploy
    assert (
        'if [ -e "$OPT/current" ] || [ -L "$OPT/current" ]; then die "already bootstrapped"'
        in deploy
    )
    assert 'FOUND="broken $rel has no marker: a build cut before its end, or a tree' in deploy
    assert 'setsid -w runuser -u "$user" --' in deploy
    assert (
        'as_user zab-admin "$REL/.venv/bin/python" -E -s -B "$REL/workshop/aws/import_key_pair.py"'
        in deploy
    )


def test_a_clean_up_cut_twice_stops_where_the_bullet_does():
    """#1458's review, B1 and round 4, then #1464 (#1482's design review, C6): ADMIN §2.4 step
    6's sentence for a clean-up that a second signal cut decides by what `current` names, read
    under the deploy lock. The release before: the deploy again. Nothing (a first bootstrap cut
    before its switch): BOOTSTRAP §13.4's bullet's two cases. The release deployed: stop there,
    as that bullet says, which also says what ends it and what stays missing from the audit log;
    after a first bootstrap too, no longer "#1462's" (#1462, its fresh review 7641925629). The
    sentence names no `--downgrade` and no `--bootstrap`."""
    admin = " ".join((ROOT / "docs" / "ADMIN.md").read_text(encoding="utf-8").split())
    start = admin.index("But a second signal during the clean-up that a first one started")
    sentence = admin[start : admin.index("The hold also ends when the check gives up", start)]
    assert "--downgrade" not in sentence and "--bootstrap" not in sentence
    for said in (
        "is finished by what `current` names, read under the deploy lock, which waits for a "
        'rename the cut run had begun: `ssh -t "$HOST" sudo flock /run/zab-admin-deploy.lock '
        "readlink /opt/zab-admin/current`.",
        "The release before: the deploy again,",
        "Nothing (no `current`), a first bootstrap cut before its switch: as BOOTSTRAP §13.4's "
        "bullet for a `deploy.sh` killed outright says, §11 again for a release of 0.2.27 or later",
        "The release deployed: stop there, and change nothing, as BOOTSTRAP §13.4's bullet for a "
        "`deploy.sh` killed outright says, which also says what ends it, and what stays missing "
        "from the audit log where the cut came before the deploy's record.",
        "After a first bootstrap too: stop there, change nothing, and don't take `current` away;",
    ):
        assert said in sentence, said
    assert "#1462's" not in sentence
    # what ends it is the bullet's to say: #1483's finish would be no later release (#1508)
    assert (
        "that bullet's branch for a first bootstrap cut after its switch says what ends it, and "
        "how to read whether the bootstrap in fact finished" in sentence
    )


#: The read of every unit a first bootstrap's restart starts, in BOOTSTRAP §13.4's bullet:
#: whether each runs, under the deploy lock, then whether each is enabled
FINISHED_READ = re.compile(
    r'^ +ssh -t "\$HOST" sudo flock /run/zab-admin-deploy\.lock systemctl is-active ([^\n]+)$',
    re.M,
)
ENABLED_READ = re.compile(r'^ +ssh "\$HOST" systemctl is-enabled ([^\n]+)$', re.M)


def test_the_read_of_a_finished_bootstrap_names_every_unit_its_restart_starts():
    """#1462's fresh review of §3 (7641925629, Q4): the read that tells a first bootstrap that
    finished and lost only its last lines from one cut after its switch is fail-safe only while
    it names every unit of zab `restart()` starts, in its order, the last one included: the IMDS
    rule, then `SERVICES` as `deploy.sh` has it, the waker last, which the words name. "Eleven"
    is that count, in words; it runs over `ssh -t`, under the deploy lock. Caddy is left to §12,
    whose first line and `curl` read whether it serves the console, which is what a finished
    bootstrap needs of it (#1508's re-review). Each unit is read
    enabled too, and the IMDS rule's table as `imds_active` reads it (Codex on #1508,
    7642137454): the bot's unit and the waker's pull in the two sockets (`Wants=`), so `active`
    alone reads a socket the run failed to enable; and at a first bootstrap nothing but the
    restart enables a unit of `SERVICES`, so the waker's `enabled` says the restart reached it."""
    (units,) = FINISHED_READ.findall(TEXT)
    (enabled,) = ENABLED_READ.findall(TEXT)
    deploy = (ROOT / "workshop" / "adminserver" / "deploy.sh").read_text()
    (services,) = re.findall(r"^SERVICES=\(([^)]*)\)", deploy, re.M)
    assert units.split() == ["zab-admin-imds.service", *services.split()]
    assert enabled.split() == units.split()
    assert services.split()[-1] == "zab-waker.service"
    nft = '      ssh -t "$HOST" "sudo nft list table inet zab_imds >/dev/null && echo imds rule"'
    assert nft in TEXT.splitlines()
    assert "! nft list table inet zab_imds >/dev/null" in deploy  # imds_active's own read
    words = " ".join(TEXT.split())
    assert len(units.split()) == 11 and (
        "the first command prints eleven lines, each `active`; the second, eleven, each "
        "`enabled`; and the third, `imds rule`." in words
    )
    assert "read every unit of zab its restart starts, whether it runs and whether it is" in words
    assert (
        "the bootstrap finished, Caddy aside. Caddy is left to §12, whose first line and `curl` "
        "tell whether it serves the console." in words
    )
    (first,) = [line for line in TEXT.splitlines() if line.startswith('ssh "$HOST" \'readlink')]
    assert " caddy.service " in first  # §12's first line reads Caddy, and its curl the console
    assert 'curl -sS -o /dev/null -D - "https://$HOST/" | head -1   # HTTP/2 303' in TEXT
    assert (
        "so the waker's `enabled` says that the restart reached the waker, its last unit, after "
        "the record and the units' install;" in words
    )
    # no line of deploy.sh enables a unit but restart()'s two and the IMDS rule's, before the
    # build (the in-band one is the bot's, never at a bootstrap)
    enables = [
        line.strip()
        for line in deploy.splitlines()
        if re.search(r"\b(unit_ctl|systemctl) enable\b", line) and "note " not in line
    ]
    start = deploy.index("\nrestart() {")
    body = deploy[start : deploy.index("\n}\n", start)]
    assert len(enables) == 3 and enables[2] == "priv systemctl enable --now zab-admin-imds.service"
    assert all("unit_ctl enable" in line and line in body for line in enables[:2]), enables
    # of the eleven, the units another unit pulls in: the IMDS rule, which the third command
    # reads, and the two sockets the words name
    pulled = set()
    for unit in (ROOT / "workshop" / "adminserver").rglob("*"):
        if unit.is_file() and unit.suffix in (".service", ".socket", ".path", ".conf"):
            for line in unit.read_text().splitlines():
                if line.startswith(("Wants=", "Requires=")):
                    pulled.update(line.split("=", 1)[1].split())
    assert pulled & set(units.split()) == {
        "zab-admin-imds.service",
        "zab-archive-check.socket",
        "zab-admin-starter.socket",
    }
    assert (
        "`active` alone would not do: the bot's unit starts the archive check's socket, and the "
        "waker's the starter's (`Wants=`), even where this run failed to enable that socket, and "
        "§12 checks only that they run." in words
    )
    for line in ("local -a units=(zab-admin-imds.service) failed=()",  # restart()'s own list
                 '[ -z "$CONSOLE_HOST" ] || units+=(caddy.service)',
                 'units+=("${SERVICES[@]}")'):  # fmt: skip
        assert line in deploy, line


def test_section_11_says_what_to_do_after_a_cut_or_a_kill():
    """#1462's fresh review of §3 (A and B): §11's *If it stops* is for a run that stopped on
    an error; one cut or killed, before `current is …` or after it, reads `current` under the
    lock and goes on as §13.4's bullet says, or runs the lines a single Ctrl-C printed. §13.1's
    line points there. The refusal it quotes is the laptop's."""
    words = " ".join(TEXT.split())
    for said in (
        "**If it stops** on an error:",
        "**If it was cut** (a Ctrl-C, a closed terminal, a dropped connection) **or killed**",
        "ask what `current` names, under the deploy lock, and go on as §13.4's bullet for a "
        "`deploy.sh` killed outright says",
        "a second `--bootstrap` is refused (`… already runs vX.Y.Z: deploy without --bootstrap`)",
        "After a cut or a kill, §11's *If it was cut* says what to read first.",
    ):
        assert said in words, said
    assert "installed and recorded" not in section_text("11")
    assert "restart the units it lists" not in words
    deploy = (ROOT / "workshop" / "adminserver" / "deploy.sh").read_text()
    assert 'die "$HOST already runs $running: deploy without --bootstrap"' in deploy


def test_the_cut_upgrades_missing_record_is_said():
    """#1462 item 2: where a cut came before an upgrade's record, nothing documented adds it, and
    the bullet says so; the plans the bot's restart cut are still recorded, as `interrupted`, at
    its next start (`planning.py`)."""
    words = " ".join(TEXT.split())
    assert (
        "Where the cut came before this deploy's record, nothing here adds it: the next deploy's "
        "record names this release as the one it ran from, and this deploy's own record, with its "
        "`--interrupt-plans` reason and the plans it cut where it had them, stays missing from the "
        "audit log. The bot's next start still records each plan its restart cut as "
        "`interrupted`, as at any restart." in words
    )
    planning = (ROOT / "src" / "zab" / "admin" / "planning.py").read_text()
    assert 'server.audit("interrupted"' in planning


def test_admin_says_where_a_running_process_takes_its_packages_from():
    """#1462 item 19 (its fresh review, E): ADMIN §1.6 says that a process started through
    `current` takes its own code from its release's real path and its third-party packages from
    the release `current` names when each loads; that the units import theirs as they start,
    and a script boto3 at its first EC2 call. The facts, in the code: the bot's scripts start
    through `current`; the starter imports boto3 before it serves; `aws_common.Ec2` imports it
    lazily; and no function of `zab.admin` or `zab.waker` imports a third-party module late,
    but the starter's `sdk`, `Clients.client` (an exception's module, which `sdk`'s boto3 has
    loaded already) and the waker's `main` on a participant's VM (the central waker on the admin
    server takes `run_fleets` first), which keeps "The units import theirs as they start" true."""
    from zab.admin import actions, starter

    admin = " ".join((ROOT / "docs" / "ADMIN.md").read_text(encoding="utf-8").split())
    for said in ("imports its own code from it by its real path",
                 "from the release `current` names when each loads",
                 "The units import theirs as they start",
                 "a script imports boto3 at its first EC2 call (`aws_common`'s `Ec2`, "
                 "`push_waker.py`'s `!waker`)"):  # fmt: skip
        assert said in admin, said
    layout = actions.Layout()
    assert layout.release == "/opt/zab-admin/current"
    assert layout.python == "/opt/zab-admin/current/.venv/bin/python"
    main = inspect.getsource(starter.main)
    assert main.index(" sdk()") < main.index(".serve(")
    tree = ast.parse((ROOT / "workshop" / "aws" / "aws_common.py").read_text())
    ec2 = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Ec2")
    boto3 = [n for n in ast.walk(ec2) if isinstance(n, ast.Import) and n.names[0].name == "boto3"]
    assert boto3 and not [n for n in tree.body if isinstance(n, ast.Import | ast.ImportFrom)
                          and "boto3" in ast.dump(n)]  # fmt: skip
    late = set()
    for path in sorted(
        [*(ROOT / "src/zab/admin").rglob("*.py"), *(ROOT / "src/zab/waker").rglob("*.py")]
    ):
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                else:
                    continue
                for name in names:
                    top = name.split(".")[0]
                    if top not in sys.stdlib_module_names and top != "zab":
                        late.add((path.relative_to(ROOT / "src").as_posix(), function.name, top))
    assert late == {
        ("zab/admin/starter.py", "sdk", "boto3"),
        ("zab/admin/starter.py", "sdk", "botocore"),
        ("zab/admin/starter.py", "client", "botocore"),
        ("zab/waker/__main__.py", "main", "boto3"),
        ("zab/waker/__main__.py", "main", "botocore"),
    }, late


#: The deploy record's whole lines, as its readers take them: split as a text file splits them,
#: a carriage return ending a line as a newline does (#1506's Codex), then one flat object each
#: (#1462 item 6)
WHOLE = "tr '\\r' '\\n' | grep -xE '[{][^][{}]*[}]'"
#: Each by-hand read of the record that sets a commit: `C=$(…)` or `RC=$(…)`, and its pipeline
COMMIT_READ = re.compile(
    r"\b(R?C)=\$\(ssh \"\$HOST\" cat /opt/zab-admin/deploys\.jsonl \| "
    r"(.*?\(\[0-9a-f\]\{24\}\)\?')\)",
    re.S,
)


def test_the_hand_reads_of_the_deploy_record_take_its_readers_rule(tmp_path):
    """#1462 item 6: BOOTSTRAP's reads of `deploys.jsonl` by hand, the rollback's (§13.4), §15
    step 7's and §17's two, run as pasted (`ssh` standing in for the server), take the same
    commit as `upgradehelper.deployed`, which `test_deploy_sh_python` holds equal to deploy.sh's
    `RECORDED_PY`: the last whole record of the release, its commit only where it is one. A line
    that isn't one whole record is skipped first, an append cut short anywhere (before its
    commit, or after it, where `tail | sed` took it), or one an older deploy.sh joined to the
    next; a last record whose commit isn't one gives none, as the readers give none. A
    carriage return ends a line, as for the readers, which split as a text file does: a record
    ending in CRLF is whole, and two that a lone CR parts are two (#1506's Codex). The two reads
    whose line the deployer reads take the same first steps.
    That is on every line `deploy.sh` writes. A line it never writes, one edited by hand, can
    read otherwise, as the rollback's sentence says and the last two cases show (#1506's Codex,
    round 2): a record with a blank after its `}` is whole to `json` and not to the `grep`, so
    the reads take the record before it; one ending `,}` is the reverse, so they take its commit
    where the readers skip it."""
    reads = COMMIT_READ.findall(TEXT)
    assert [name for name, _ in reads] == ["C", "C", "RC", "RC"]
    assert TEXT.count("cat /opt/zab-admin/deploys.jsonl | ") == 6
    assert TEXT.count(f"cat /opt/zab-admin/deploys.jsonl | {WHOLE} |") == 6
    words = " ".join(TEXT.split())  # the rollback's sentence says where the rule holds
    for said in ("On every line `deploy.sh` writes, a cut one included, it is read as `deploy.sh` "
                 "and the server read it:",
                 "a record with a blank after its closing `}` is skipped, so the record before it "
                 "counts, and one that ends `,}` is taken, where the server's readers take the "
                 "other.",
                 # a `wheel` record, which `--wheel` writes from any clone with no marker's check,
                 # is held to nothing (#1506's Codex, round 3)
                 "every bootstrap or upgrade record of `$V` names the same one while its marker "
                 "stands (#1464)."):  # fmt: skip
        assert said in words, said

    def record(version: str, commit: str, event: str = "upgrade", **more) -> str:
        fields = {"ts": "2026-12-12T00:00:00Z", "event": event, "version": version,
                  "commit": commit, "tree": "e" * 64, "files_tree": "f" * 64,
                  "deployer": "alice", "from": "v0.3.0", "base": "v0.3.0",
                  "diff_sha256": "d" * 64, "downgrade": False}  # fmt: skip
        return json.dumps(fields | more, separators=(",", ":"))  # as `record_line` writes it

    a, b = "a" * 40, "b" * 40
    first, second = record("v0.3.1", a, "bootstrap"), record("v0.3.1", b)
    end = second.index(b) + 40  # the commit's last digit
    cuts = [1, second.index('"commit"'), end, end + 1, len(second) - 1]
    cases = [
        [first],
        [first, "", second, record("v0.3.2", "9" * 40),
         record("v0.3.1", "7" * 40, "wheel", wheel="x.whl", sha256="5" * 64)],
        [first, record("v0.3.1", "c" * 64)],
        [first, record("v0.3.1", "A" * 40)],
        [first, record("v0.3.1", a + "\n")],  # an escape that bash would strip
        [first, second[:end] + record("v0.3.2", "9" * 40)],  # joined, by an older deploy.sh
        *([first, second[:n]] for n in cuts),
        *([second[:n]] for n in cuts),
        [first, second + "\r"],  # its line ends in CRLF
        [first + "\r" + second],  # two records a lone CR parts
        [first, second + " "],  # edited by hand: a blank after its `}`
        [first, second[:-1] + ",}"],  # edited by hand: not JSON
    ]  # fmt: skip
    dirs = []
    for n, lines in enumerate(cases):
        (tmp_path / str(n)).mkdir()
        (tmp_path / str(n) / "deploys.jsonl").write_text("\n".join(lines) + "\n")
        dirs.append(str(tmp_path / str(n)))
    want = [upgradehelper.deployed(upgradehelper.Paths(opt=d), "v0.3.1") for d in dirs]
    assert want[:3] == [a, b, "c" * 64] and set(want[3:-4]) == {"", a}
    assert want[-4:] == [b, b, b, a]  # the readers, on the last four
    hand = [*want[:-2], a, b]  # the reads: the two hand-edited lines read the other way
    for name, pipeline in reads:
        script = (
            'ssh() { cat "$D/deploys.jsonl"; }\nV=v0.3.1 RUNNING=v0.3.1\nfor D in "$@"; do\n'
            f'  {name}=$(ssh "$HOST" cat /opt/zab-admin/deploys.jsonl | {pipeline})\n'
            f'  printf "%s\\n" "${name}"\ndone\n'
        )
        argv = ["bash", "-c", script, "bash", *dirs]  # this document's pipeline, this test's files
        done = subprocess.run(argv, capture_output=True, text=True, check=True)  # noqa: S603
        assert done.stdout.splitlines() == hand, (name, done.stdout)


# ------------------------------------------------------------------- §13.3 step 5's VMs
#
# #1461 (form C of the review 7617884495 on #1487): §13.3 ends no VM. After main's key removal,
# step 5 protects every VM of the scope, lists what the backup's roster doesn't name, and, after
# a compromise, stops what may still have the old key; step 7 removes the restored
# `spares.json` before the new bots start. Each block runs as pasted, with stand-ins on `PATH`:
# `aws` answers from a JSON world of instances, filtered as EC2 filters (a tag's values are
# patterns; an unknown or malformed instance ID is an error), and logs each call; `uv` logs the
# script it is given. The variables §13.3 sets before them come first.

#: The variables step 5's blocks read, as §13.3 sets them before.
STEP5_HEAD = 'P=p R=us-west-2 WS=ws1 SCOPE=sc W="$HOME/w"\n'

AWS_STANDIN = r'''#!/usr/bin/env python3
"""A stand-in `aws ec2`: the world is $AWS_WORLD, each call logged to $HOME/aws.log."""
import fnmatch, json, os, re, sys
args = sys.argv[1:]
with open(os.path.join(os.environ["HOME"], "aws.log"), "a") as log:
    log.write(json.dumps(args) + "\n")
if os.environ.get("AWS_FAIL"):  # every call refused, as an expired session is
    sys.stderr.write(f"An error occurred ({os.environ['AWS_FAIL']}) when calling the operation\n")
    sys.exit(254)
path = os.environ["AWS_WORLD"]
world = json.load(open(path))
verb = args[1]
filters, ids, query, i = [], [], "", 2
while i < len(args):
    if args[i] == "--filters":
        i += 1
        while i < len(args) and not args[i].startswith("--"):
            filters.append(args[i])
            i += 1
    elif args[i] == "--instance-ids":
        ids.append(args[i + 1])
        i += 2
    elif args[i] == "--query":
        query = args[i + 1]
        i += 2
    elif not args[i].startswith("--"):
        i += 1
    else:
        i += 2
for iid in ids:  # as EC2 answers an ID it can't take, or doesn't know
    if not re.fullmatch(r"i-(?:[0-9a-f]{8}|[0-9a-f]{17})", iid):
        sys.exit(f"An error occurred (InvalidInstanceID.Malformed): Invalid id: \"{iid}\"")
    if iid not in [vm["InstanceId"] for vm in world["instances"]]:
        sys.exit(f"An error occurred (InvalidInstanceID.NotFound): '{iid}' does not exist")
def keep(vm):
    """EC2's filters: a tag's values are patterns, `*` and `?` wildcards, any one matching."""
    tags = {t["Key"]: t["Value"] for t in vm.get("Tags", [])}
    if ids and vm["InstanceId"] not in ids:
        return False
    for f in filters:
        name, values = f.split(",", 1)
        name, values = name.removeprefix("Name="), values.removeprefix("Values=").split(",")
        if name == "tag-key":
            if not set(values) & set(tags):
                return False
        elif name.startswith("tag:"):
            value = tags.get(name[4:])
            if value is None or not any(fnmatch.fnmatchcase(value, v) for v in values):
                return False
        elif name == "instance-state-name":
            if vm["State"]["Name"] not in values:
                return False
    return True
if verb == "describe-instances":
    found = [vm for vm in world["instances"] if keep(vm)]
    if query == "Reservations[].Instances[].InstanceId":
        print("\t".join(vm["InstanceId"] for vm in found))
    else:
        print(json.dumps({"Reservations": [{"Instances": found}]}))
elif verb == "stop-instances":
    for vm in world["instances"]:
        if vm["InstanceId"] in ids:
            vm["State"]["Name"] = "stopped"
    json.dump(world, open(path, "w"))
    print("stopping")
else:
    sys.exit(f"stand-in aws: {verb} not served")
'''

#: `uv run [--with X] …` logs what it is given, as JSON, to $HOME/uv.log: no script runs.
UV_STANDIN = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[2:]
while args and args[0] == "--with":
    args = args[2:]
with open(os.path.join(os.environ["HOME"], "uv.log"), "a") as log:
    log.write(json.dumps(args) + "\n")
"""


def step_block(first: str) -> str:
    """The fenced block of §13 whose first line is `first`, its list indentation removed."""
    found = []
    for indent, _, body in ANY_FENCE.findall(section_text("13")):
        body = re.sub(rf"^{indent}", "", body, flags=re.M)
        if body.splitlines()[0] == first:
            found.append(body)
    assert len(found) == 1, (first, len(found))
    return found[0]


PROTECT = step_block(
    "cd ~/zab-main && AWS_PROFILE=$P uv run --with boto3 python workshop/aws/protect.py \\"
)
LISTING = step_block(
    'cd ~/zab-main && aws ec2 describe-instances --profile "$P" --region "$R" --output json \\'
)
STOP = step_block("VM=i-…   # the instance of one UNPLACED line that runs")
STOP_ROW = step_block(
    "cd ~/zab-main && AWS_PROFILE=$P uv run --with boto3 python workshop/aws/power.py --roster "
    '"$W/ws/$WS/roster.csv" \\'
)
SPARES_GONE = step_block('sudo rm /var/lib/zab-admin/ws/"$WS"/out/spares.json')
#: Every block step 5 and step 7 add (#1461), with the variables each assigns.
NEW_BLOCKS = {PROTECT: (), LISTING: (), STOP: ("VM", "VM_READ"), STOP_ROW: (), SPARES_GONE: ()}
ROSTER_HEAD = "slug,first_name,last_name,email,host,ip,instance,region,host_keys\n"


def vm(iid: str, tag: str | None, state: str = "running", ip: str = "", **more) -> dict:
    """One instance of the stand-in world, in the workshop's scope (`ws1`, `sc`)."""
    tags = [{"Key": "workshop", "Value": "ws1"}, {"Key": "zab-scope", "Value": "sc"}]
    tags += [] if tag is None else [{"Key": "participant", "Value": tag}]
    found = {"InstanceId": iid, "State": {"Name": state}, "Tags": tags,
             "LaunchTime": "2026-12-01T10:00:00+00:00", **more}  # fmt: skip
    if ip:
        found["PublicIpAddress"] = ip
        found["NetworkInterfaces"] = [{"Association": {"PublicIp": ip}}]
    return found


def stage(tmp_path, world: list[dict], roster: str = "") -> dict:
    """A laptop: `$HOME` with `zab-main` (this checkout) and the copy of the backup at
    `$HOME/w/ws/ws1`, the stand-ins, and the world. The environment to run with."""
    home = tmp_path / "home"
    (home / "w" / "ws" / "ws1" / "out").mkdir(parents=True)
    (home / "zab-main").symlink_to(ROOT)
    (home / "w" / "ws" / "ws1" / "roster.csv").write_text(ROSTER_HEAD + roster)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, text in {"aws": AWS_STANDIN, "uv": UV_STANDIN}.items():
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    (tmp_path / "world.json").write_text(json.dumps({"instances": world}))
    return {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(home),
            "AWS_WORLD": str(tmp_path / "world.json")}  # fmt: skip


def run_step(block: str, env: dict, head: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - the runbook's own block, with stand-ins on PATH
        ["/bin/bash", "-c", STEP5_HEAD + head + block], capture_output=True, text=True,
        env=env, timeout=60, check=False,
    )  # fmt: skip


def logged(env: dict, name: str) -> list[list[str]]:
    """The calls the stand-in `name` (`aws` or `uv`) logged, each its argument list."""
    log = Path(env["HOME"]) / f"{name}.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def assert_options(script: str, args: list[str]) -> None:
    """`args`, a `python workshop/<script> …` the stand-in `uv` logged, uses options the
    script's `--help` lists, each valued one with its value."""
    assert args[:2] == ["python", f"workshop/{script}"], args
    every, valued, _ = help_options([sys.executable, str(ROOT / "workshop" / script)])
    check_options(args[2:], every, valued, eq=True)


def test_the_listing_places_a_vm_only_where_one_row_names_it_as_its_own(tmp_path):
    """The listing (#1461; the review 7617884495's C4, with phase 1's review R7): every live VM
    of the scope, each `row <slug>` only where one row names it, its owner check
    (`aws_common.owner_problem`) is clean, and a match by address is not a spare's; every other
    VM `UNPLACED: <why>`. The admin server, tagged `zab-admin`, and a blank `participant` are
    never listed. X1 (a row's kept address on another participant's VM) and X3 (two rows on
    one VM) are never a `row` line: Codex 2 on #1487."""
    world = [
        vm("i-0000000a", "alice"),  # her row's, by its instance (H)
        vm("i-0000000b", "zab-spare-1", ip="198.51.100.21"),  # handed over to bob (D)
        vm("i-0000000c", "carol", state="stopped", ip="203.0.113.3"),  # a row before #917
        vm("i-0000000d", "zab-spare-2", ip="203.0.113.4"),  # a spare at dave's kept address (X2)
        vm("i-0000000e", "erin"),  # adopted since the backup (B)
        vm("i-0000000f", "frank"),  # frank's VM replaced since the backup (R1)
        vm("i-00000010", "alice"),  # a second VM with alice's tag
        vm("i-00000011", "gina"),  # a row the backup lacks
        vm("i-00000012", "zab-spare-3"),  # a spare as the backup has it (A)
        vm("i-00000013", "hank", ip="203.0.113.9"),  # at ivy's kept address (X1)
        vm("i-00000014", "judy", ip="203.0.113.10"),  # judy's, and kim's by its address (X3)
        vm(
            "i-00000015",
            "zab-spare-6",
            **{
                "Tags": [
                    {"Key": "workshop", "Value": "ws1"},
                    {"Key": "zab-scope", "Value": "sc"},
                    {"Key": "participant", "Value": "zab-spare-6"},
                    {"Key": "zab-admin", "Value": "x"},
                ]
            },
        ),
        vm("i-00000016", "  "),  # a blank tag
        vm("i-00000017", "zab-spare-7", state="terminated"),  # gone: not live
    ]
    roster = (
        "alice,A,L,a@example.org,ws-alice,,i-0000000a,us-west-2,\n"
        "bob,B,O,b@example.org,ws-bob,,i-0000000b,us-west-2,\n"
        "carol,C,A,c@example.org,ws-carol,203.0.113.3,,us-west-2,\n"
        "dave,D,A,d@example.org,ws-dave,203.0.113.4,,us-west-2,\n"
        "erin,E,R,e@example.org,,,,,\n"
        "frank,F,R,f@example.org,ws-frank,,i-00000099,us-west-2,\n"
        "hank,H,A,h@example.org,,,,,\n"
        "ivy,I,V,i@example.org,ws-ivy,203.0.113.9,,us-west-2,\n"
        "judy,J,U,j@example.org,ws-judy,,i-00000014,us-west-2,\n"
        "kim,K,I,k@example.org,ws-kim,203.0.113.10,,us-west-2,\n"
    )
    env = stage(tmp_path, world, roster)
    done = run_step(LISTING, env)
    assert done.returncode == 0, done.stderr
    lines = [line.split(" ", 3) for line in done.stdout.splitlines()]
    assert all(line[2] == "2026-12-01T10:00:00+00:00" for line in lines)
    assert {line[0]: (line[1], line[3]) for line in lines} == {
        "i-0000000a": ("running", "alice row alice (by instance)"),
        "i-0000000b": ("running", "zab-spare-1 row bob (by instance)"),
        "i-0000000c": ("stopped", "carol row carol (by ip)"),
        "i-0000000d": (
            "running",
            "zab-spare-2 UNPLACED: the row dave names it by ip 203.0.113.4, but it is tagged "
            "zab-spare-2",
        ),
        "i-0000000e": ("running", "erin UNPLACED: the row erin names no live VM"),
        "i-0000000f": ("running", "frank UNPLACED: the row frank names no live VM"),
        "i-00000010": ("running", "alice UNPLACED: a second VM tagged alice"),
        "i-00000011": ("running", "gina UNPLACED: no row gina"),
        "i-00000012": ("running", "zab-spare-3 UNPLACED: a spare no row names"),
        "i-00000013": (
            "running",
            "hank UNPLACED: the row ivy names it by ip 203.0.113.9, but it is tagged hank",
        ),
        "i-00000014": ("running", "judy UNPLACED: named by the rows judy and kim"),
    }
    # one read-only call, filtered to the scope and the live VMs with a participant tag
    [call] = logged(env, "aws")
    assert call[:2] == ["ec2", "describe-instances"] and "Name=tag:workshop,Values=ws1" in call
    assert "Name=tag-key,Values=participant" in call and "--profile" in call


@pytest.mark.parametrize(
    ("given", "said"),
    [
        ("i-0000000e", "stopping"),  # an UNPLACED line's instance: read again, then stopped
        ("i-0000000x", "stop: 'i-0000000x' is no instance ID: nothing stopped"),
        ("i-12345678", "stop: EC2's read failed, above: nothing stopped"),  # NotFound
        ("expired", "stop: EC2's read failed, above: nothing stopped"),  # ExpiredToken (B2)
        ("i-0000000f", "stop: 'i-0000000f' is no VM of the workshop's scope"),  # another scope's
        ("i-00000011", "stop: 'i-00000011' is no VM of the workshop's scope"),  # no participant
        ("i-00000012", "stop: 'i-00000012' is no VM of the workshop's scope"),  # a blank tag
        ("i-00000013", "stop: 'i-00000013' is no VM of the workshop's scope"),  # tagged zab-admin
        ("i-00000014", "stop: 'i-00000014' is no VM of the workshop's scope"),  # in another case
        ("", "stop: '' is no instance ID: nothing stopped"),  # none
        ("'i-0000000e '", "stop: 'i-0000000e ' is no instance ID: nothing stopped"),  # a blank
        ("I-0000000E", "stop: 'I-0000000E' is no instance ID: nothing stopped"),
    ],
)
def test_the_guarded_stop_stops_only_a_vm_of_the_scope(tmp_path, given, said):
    """The review 7617884495's C5: after a compromise, an `UNPLACED` VM is stopped by the
    instance the listing printed, read again in EC2 within the scope and with a `participant`
    tag, and stopped only if that read gives it back. A malformed ID, or none, and an ID of
    another scope, or of a VM that `aws_common.has_participant` refuses as the listing does (no
    `participant` tag, a blank one, or a `zab-admin` tag: #1488), are refused; a read that fails,
    for an unknown ID or an expired session, says so, never that the VM is out of the scope (the
    re-review 7618900525's B2). Nothing is stopped then."""
    other = vm("i-0000000f", "frank")
    other["Tags"][0]["Value"] = "another-workshop"
    world = [vm("i-0000000e", "erin"), other, vm("i-00000011", None), vm("i-00000012", " ")]
    for iid, key in (("i-00000013", "zab-admin"), ("i-00000014", "Zab-Admin")):
        world.append(vm(iid, "erin"))
        world[-1]["Tags"].append({"Key": key, "Value": "x"})
    env = stage(tmp_path, world)
    if given == "expired":
        given, env["AWS_FAIL"] = "i-0000000e", "ExpiredToken"
    lines = STOP.splitlines()
    assert lines[0].startswith("VM=i-…")
    done = run_step("\n".join([f"VM={given}", *lines[1:]]) + "\n", env)
    assert said in done.stdout, done.stdout + done.stderr
    stops = [c for c in logged(env, "aws") if c[1] == "stop-instances"]
    if said == "stopping":
        query = ["--query", "StoppingInstances[0].CurrentState.Name", "--output", "text"]
        where = ["--profile", "p", "--region", "us-west-2", "--instance-ids", "i-0000000e"]
        assert stops == [["ec2", "stop-instances", *where, *query]]
    else:
        assert stops == []


def test_protection_and_a_rows_stop_use_options_each_script_takes(tmp_path):
    """The review 7617884495's C3 and C5: every VM of the scope protected, with no `--only`
    (`protect.py` then selects every VM with a `participant` tag), its dry run first; and a
    row's stop by its slug, with the backup's roster. Each command's options are its script's
    own."""
    env = stage(tmp_path, [])
    assert run_step(PROTECT, env).returncode == 0
    assert run_step(STOP_ROW, env).returncode == 0
    protect, stop = logged(env, "uv")
    assert_options("aws/protect.py", protect)
    assert "--only" not in protect and "--off" not in protect and protect[-1] == "--dry-run"
    assert protect[protect.index("--tag") + 1] == "workshop=ws1"
    assert_options("aws/power.py", stop)
    assert stop[stop.index("--roster") + 1] == f"{env['HOME']}/w/ws/ws1/roster.csv"
    assert "--stop" in stop and stop[stop.index("--only") + 1] == "alice"


def test_step_5_quotes_protects_dry_run_and_names_every_scope_tag():
    """#1488: the dry run's line in both its forms, as `protect.py` prints them for a VM that EC2
    shows unprotected and for one it shows protected; and each block that takes the scope as
    `--tag` or as filters says to add one for each other tag of `[global] tags`."""

    class Ec2:
        def find_instances(self, tags, states):
            return [vm("i-0000000a", "alice"), vm("i-0000000b", "alice")]

        def protection(self, iid):
            return iid == "i-0000000b", "stop"

    said: list[str] = []
    assert protect.protect(Ec2(), {"workshop": "ws1"}, dry_run=True, log=said.append) == 0
    text = section_text("13")
    assert len(said) == 3 and said[0] != said[1].replace("0b", "0a")
    for line in said:
        assert f"`{re.sub('i-[0-9a-f]+', 'i-…', line)}`" in text, line
    for block in (PROTECT, LISTING, STOP, STOP_ROW):
        first = block.splitlines()[0]
        before = text[: text.index(first)].rstrip().removesuffix("```sh").rstrip()
        assert re.search(r"[Aa]dd a .{1,40} for each other tag of `\[global\] tags`:$", before), (
            first
        )


def test_step_7_removes_spares_json_before_the_new_bots_start():
    """The review 7617884495's C6: the restored `spares.json` goes between the restore's `tar`
    and its `systemctl enable --now`, so that the new server offers, starts, adopts and ends no
    spare from before; the path whole, never under a `cd` or a glob."""
    restore = (ROOT / "workshop" / "adminserver" / "README.md").read_text(encoding="utf-8")
    assert restore.index("sudo tar -xzpf") < restore.index(
        "sudo systemctl enable --now zab-admin-bot.service zab-waker.service"
    )
    step7 = section_text("13")[section_text("13").index("7. **A replacement server.**") :]
    said = step7[: step7.index(SPARES_GONE.splitlines()[0])]
    assert said.rstrip().endswith("Between its `sudo tar -xzpf` and its `sudo systemctl "
                                  "enable --now`, on the server, remove each workshop's restored "
                                  "`spares.json`, the path whole, with `WS` set there to each "
                                  "workshop's name in turn:\n\n     ```sh")  # fmt: skip
    assert SPARES_GONE == 'sudo rm /var/lib/zab-admin/ws/"$WS"/out/spares.json\n'


def restore_units() -> list[str]:
    """The `systemctl` commands of the adminserver README's restore block, in order."""
    text = (ROOT / "workshop" / "adminserver" / "README.md").read_text(encoding="utf-8")
    [block] = [body for _, _, body in ANY_FENCE.findall(text) if "sudo tar -xzpf" in body]
    return [ln.split("  #")[0].rstrip() for ln in block.splitlines() if "systemctl" in ln]


def test_the_restore_leaves_no_unit_that_a_reboot_would_start():
    """#1488: from before the restore's `tar` to its last line, both units are stopped and
    disabled, so that a reboot in between starts neither on a restored roster, whose rows may
    reach a VM with the old key; the last line enables and starts them."""
    units = {"zab-admin-bot.service", "zab-waker.service"}
    off, on = (shlex.split(line) for line in restore_units())
    assert off[:4] == ["sudo", "systemctl", "disable", "--now"] and set(off[4:]) == units
    assert on[:4] == ["sudo", "systemctl", "enable", "--now"] and set(on[4:]) == units
    text = (ROOT / "workshop" / "adminserver" / "README.md").read_text(encoding="utf-8")
    assert text.index(shlex.join(off)) < text.index("sudo tar -xzpf") < text.index(shlex.join(on))
    assert "audit verify" in text[text.index("sudo tar -xzpf") : text.index(shlex.join(on))]


def test_after_a_compromise_the_bots_wait_while_a_rows_key_may_be_on_its_vm():
    """The re-review 7618900525's B1: no rule for the organizers keeps a start off a row's VM
    (`all` reaches every row, and protection, the hold and the waker stop no start), so after
    a compromise the new bots don't start while a row's line in step 5's run is other than `ok`
    or one that names no live VM. The sentence sits in step 7 between the `spares.json` line
    and the restore's last step, before the `systemctl enable --now` it holds back; step 5 notes
    the rows for it (#1488). The bots are disabled while they wait, so that a reboot starts
    neither, and started later with `enable --now` (the re-review 7619536452's B4)."""
    text = section_text("13")
    step7 = text[text.index("7. **A replacement server.**") :]
    wait = (
        "**After a compromise, the new bots start only if step 5 left no row, in any workshop "
        "of this server, whose line in main's run is other than `ok` or one that names no live "
        "VM.**"
    )
    assert step7.count(wait) == 1
    gone = step7.index(SPARES_GONE.splitlines()[0])
    assert gone < step7.index(wait) < step7.index("The restore's last step gives the VMs")
    assert "So otherwise stop here, before the restore's `sudo systemctl enable --now`" in step7
    # the re-review 7619536452's B4: disabled, so that a reboot starts neither unit while it
    # waits; started later with `enable --now`. Both are the restore's own lines (#1488)
    disable, enable = (f"`{line}`" for line in restore_units())
    assert step7.count(disable) == 1 and step7.count(enable) == 1
    last = step7.index("The restore's last step gives the VMs")
    assert step7.index(wait) < step7.index(disable) < step7.index(enable) < last
    check = "`systemctl is-enabled zab-admin-bot.service zab-waker.service` says "
    assert check + "`disabled` twice" in step7
    assert (
        "After a lost server no VM was stopped, and the bots start with that line at once." in step7
    )
    step5 = text[
        text.index("5. **Take the key off the VMs,**") : text.index("6. **The participant")
    ]
    assert (
        "and, after a compromise, the workshop and slug of each row whose line in main's run is "
        "left other than `ok` or one that names no live VM (above): if there is one, step 7 stops "
        "before the new bots start, and its wait is for those rows."
    ) in step5
    # the lines that name no live VM, as main's run prints them (admin_common.Addresses)
    for line in ("is not a live VM of the workshop's scope", "skip: no VM in the roster"):
        assert line in step5
    assert "no VM of the workshop's scope has its address … in EC2" in step5


#: The roster columns `test_admin_provision`'s rosters have; `FakeAdmin` knows alice as user 101,
#: bob as 102, and an impostor, 105, at `impostor@example.org`.
PROVISION_HEAD = "github,first_name,last_name,email,repo,github_id,host,ip,zulip_user_id,notes\n"
REGENERATE = ROOT / "workshop" / "admin" / "regenerate_bots.py"


def step(section: str, first: str, end: str) -> str:
    """The text of `section` from the line that starts with `first` to the one with `end`."""
    text = section_text(section)
    return text[text.index(first) : text.index(end)]


def step_13_6() -> str:
    return step("13", "6. **The participant bots' keys,", "7. **A replacement server.**")


def step_17_7() -> str:
    return step("17", "7. **The participant bots' keys,", "8. **The other secrets:**")


#: A placeholder of a quoted output line: what it stands for, as a pattern.
PLACEHOLDERS = re.compile(r"<<e-mail>>|<its user ID>|<[a-z …]+>|…|\b[NAF]\b")


def output_pattern(quoted: str) -> re.Pattern[str]:
    """A line of the runbook's, `<placeholders>`, `…` and the counts N, A and F read as any
    text, as a pattern for a line the script prints."""
    parts, last = [], 0
    for found in PLACEHOLDERS.finditer(quoted):
        parts.append(re.escape(quoted[last : found.start()]))
        held = found[0]
        if held == "<<e-mail>>":
            parts.append("<[^<>]+>")
        elif held in ("<its user ID>", "N", "A", "F"):
            parts.append("[0-9]+")
        else:
            parts.append(".+")
        last = found.end()
    return re.compile("".join([*parts, re.escape(quoted[last:])]))


def test_step_6_gives_every_bot_of_the_provisioners_a_new_key_but_the_admin_bots(tmp_path):
    """#1489, rule (a), decided on the review 7641327307: after a compromise, step 6 is
    `regenerate_bots.py`, once for the server, with step 3's new provisioner key and step 3's
    admin bots' files in `$S/secrets`; no roster, no name. Its commands, in §13.3's step 6 and
    §17's step 7, use options its `--help` gives. Every output line step 6 quotes is a line the
    script prints, run against `MemberRealm` as `test_regenerate_bots` runs it: a dry run, a run,
    a run with a failure. Step 6 says what a refused row loses, and that no subscription changes
    (the review's note), and quotes no `zulip_provision.py` any more."""
    from .test_regenerate_bots import BOTS, KEY_P, OLD, PROVISIONER, zuliprc

    every, valued, _ = help_options([sys.executable, "-I", str(REGENERATE)])
    assert {"--zuliprc", "--admin-secrets", "--dry-run"} <= every
    calls = [args for args, fenced in invocations(ends_with("regenerate_bots.py")) if fenced]
    assert len(calls) == 2, calls  # §13.3's step 6 and §17's step 7, a dry run each
    for args in calls:
        assert check_options(args, every, valued, eq=True) == []
        assert {"--zuliprc", "--admin-secrets", "--dry-run"} == {a for a in args if a[:2] == "--"}
    six, seven = step_13_6(), step_17_7()
    assert '--zuliprc "$S/secrets/provisioner.zuliprc" --admin-secrets "$S/secrets"' in six
    assert "--admin-secrets /etc/zab-admin/secrets" in seven
    assert "zulip_provision.py" not in six and "--regenerate-keys" not in six
    # what a refused row loses, and what the pass doesn't undo
    assert "its agents stay silent until a deployer rebinds it (ADMIN §2.5) and rolls out" in six
    assert (
        "It changes no subscription: a user whom the old provisioner key subscribed to a sandbox, "
        "which `zab-provisioner` may add subscribers to, stays subscribed (#1489)."
    ) in six
    # ADMIN §1.7 says the same, and no longer that a roster run stops every copy (N3)
    threat = (ROOT / "docs" / "ADMIN.md").read_text(encoding="utf-8")
    assert "`regenerate_bots.py` gives a new key to every bot that `GET /bots` lists" in threat
    assert "so that the copies the server held stop working" not in threat
    # Codex 2 on #1507: the pass changes no subscription; the new server's plan subscribes
    assert "keeps none of the new keys, and changes no subscription" in threat
    assert "as any provisioning run, it subscribes each row's bots to its sandbox again" in threat
    assert "Neither run changes a subscription" not in threat
    # Codex 1 on #1507: a bot to look at is deactivated, if at all, after the run alone
    assert "Deactivate one that is nobody's only after the run" in six
    assert "It may still be zab's, renamed, or listed without its type" in six
    # Codex 7643985014's P1: an admin bot under another name ends no pass, in either cause
    assert "Or it is an admin bot under another name: give it back its name" in six
    # #1513: no line of the pass says that a bot isn't the one provisioning made, since a bot's
    # owner can change its name and its e-mail (the verification log, 2026-12-12)
    assert "is named like a participant's bot" not in six
    assert "is named like a participant's bot" not in REGENERATE.read_text(encoding="utf-8")
    # every output line quoted, as the script prints it
    realm = MemberRealm()
    realm.human(PROVISIONER, "zab-provisioner", "prov@example.org", role=MODERATOR, api_key=KEY_P)
    for uid, name, email, owner, kind, active in BOTS:
        realm.bot(
            uid, name, email, owner, api_key=OLD, **({} if kind is None else {"bot_type": kind})
        )
        realm.users[uid]["is_active"] = active
    realm.users[901]["full_name"] = "Codex · renamed"  # a left bot not named like one (N1)
    secrets = tmp_path / "secrets"
    zuliprc(secrets / "provisioner.zuliprc", "prov@example.org", KEY_P)
    zuliprc(secrets / "global.zuliprc", "workshop-admin-bot@org", "G" * 32)
    zuliprc(secrets / "bots" / "ws1.zuliprc", "ws1-admin-bot@org", "W" * 32)
    zuliprc(secrets / "bots" / "ws3.zuliprc", "ws3-admin-bot@org", "X" * 32)
    argv = ["--zuliprc", str(secrets / "provisioner.zuliprc"), "--admin-secrets", str(secrets)]

    def failing(request):
        if request.method == "POST" and request.url.path.endswith("/bots/303/api_key/regenerate"):
            raise httpx.ReadTimeout("no answer", request=request)
        return realm.handler(request)

    printed = []
    for more, transport in (
        (["--dry-run"], realm.transport()),
        ([], realm.transport()),
        ([], httpx.MockTransport(failing)),
    ):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            regenerate_bots.main([*argv, *more], transport=transport)
        printed += out.getvalue().splitlines()
    quoted = [
        span
        for span in re.findall(r"`([^`\n]+)`", six)
        if span.split(":")[0].split(" ")[0]
        in ("as", "left", "would", "regenerated", "WARNING", "look", "note", "FAILED", ";")
    ]
    assert len(quoted) >= 12, quoted
    for span in quoted:
        pattern = output_pattern(span.removeprefix("; "))
        assert any(pattern.search(line) for line in printed), span


def test_step_6s_pass_has_ended_on_a_runs_exit_0_or_its_failures_regenerated_by_hand(tmp_path):
    """The review of #1513 (#1489's line 7; Codex 7649759724): step 6's pass has ended once a
    run without `--dry-run` exits 0, or once a run printed its last line with `; F FAILED: run
    it again` and no `WARNING: … The pass exits 1 until then`, each bot it failed on then given
    a new key by hand. Held to the script by a run with each kind of line: it exits 0 exactly
    when it prints its last line, no `FAILED:` line and no warning that ends `The pass exits 1
    until then`, so `look at:`, `note:` and the warning of a bot named like an admin bot that no
    file holds end it all the same; its exit 1 with its last line printed and no such warning
    is its `FAILED:` lines alone; every bot it lists that no file names, whatever its name,
    gets a new key or a `FAILED:` line; a failed listing prints no last line and changes no
    key. A bot renamed to another row's bot's name keeps none from ending (§17 step 7's limit).
    Five runs of the script on `MemberRealm`, a few milliseconds each."""
    from .test_regenerate_bots import BOTS, KEY_P, OLD, PROVISIONER, zuliprc

    six = step_13_6()
    rule = (
        "The pass has ended once a run without `--dry-run` exits 0, or once a run has printed "
        "its last line, `regenerated … bots; left A admin bots; F FAILED: run it again`, and no "
        "`WARNING: … The pass exits 1 until then`, and each bot of its `FAILED:` lines has had "
        "a new key by hand since."
    )
    assert six.count(rule) == 1
    assert "isn't named like one`." not in six  # #1513's Codex P1: met with a bot renamed
    assert six.count("no name decides which bot gets a new key") == 1
    assert "no name decides what it does" not in six
    secrets = tmp_path / "secrets"
    zuliprc(secrets / "provisioner.zuliprc", "prov@example.org", KEY_P)
    zuliprc(secrets / "global.zuliprc", "workshop-admin-bot@org", "G" * 32)
    zuliprc(secrets / "bots" / "ws1.zuliprc", "ws1-admin-bot@org", "W" * 32)
    zuliprc(secrets / "bots" / "ws3.zuliprc", "ws3-admin-bot@org", "X" * 32)  # a `note:`
    files = {"workshop-admin-bot@org", "ws1-admin-bot@org"}
    argv = ["--zuliprc", str(secrets / "provisioner.zuliprc"), "--admin-secrets", str(secrets)]
    last = re.compile(
        r"regenerated [0-9]+ of [0-9]+ bots; left [0-9]+ admin bots(; [0-9]+ FAILED: run it again)?"
    )
    # (what the run shows, a bot renamed, the path Zulip refuses, its exit status)
    cases = [
        ("look at:, note: and an admin-named bot no file holds", None, None, 0),
        ("a left bot not named like an admin bot", (901, "Codex · renamed"), None, 1),
        ("a bot renamed to another row's bot's name", (304, "Claude · bob"), None, 0),
        ("a bot it fails on", None, "/bots/303/api_key/regenerate", 1),
        ("a failed listing", None, "/api/v1/bots", 1),
    ]
    for what, renamed, refused, status in cases:
        realm = MemberRealm()
        realm.human(
            PROVISIONER, "zab-provisioner", "prov@example.org", role=MODERATOR, api_key=KEY_P
        )
        for uid, name, email, owner, kind, active in BOTS:
            extra = {} if kind is None else {"bot_type": kind}
            realm.bot(uid, name, email, owner, api_key=OLD, **extra)
            realm.users[uid]["is_active"] = active
        if renamed:
            realm.users[renamed[0]]["full_name"] = renamed[1]

        def refusing(request: httpx.Request, realm=realm, refused=refused) -> httpx.Response:
            if refused and request.url.path.endswith(refused):
                return realm.error(400, "BAD_REQUEST", "Insufficient permission")
            return realm.handler(request)

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = regenerate_bots.main(argv, transport=httpx.MockTransport(refusing))
        lines = out.getvalue().splitlines()
        printed_last = bool(lines) and last.fullmatch(lines[-1]) is not None
        held = [
            line
            for line in lines
            if line.startswith("WARNING: ") and line.endswith("The pass exits 1 until then")
        ]
        failed = [line for line in lines if line.startswith("FAILED: ")]
        assert code == status, what
        assert (code == 0) is (printed_last and not held and not failed), what
        if printed_last and code and not held:  # the second branch: its failures alone
            assert failed and lines[-1].endswith(f"; {len(failed)} FAILED: run it again"), what
        if not printed_last:  # a failed listing: run it again
            assert err.getvalue().startswith(
                "regenerate_bots.py: the listing failed, no key changed: "
            ), what
            assert all(u.get("api_key") in (OLD, KEY_P) for u in realm.users.values()), what
            continue
        if not code:  # none of these keeps the pass from ending
            for start in ("look at: ", "note: ", "WARNING: "):
                assert any(line.startswith(start) for line in lines), (what, start)
            assert "is named like an admin bot, but no zuliprc" in " ".join(lines), what
        for uid, _, email, owner, _, active in BOTS:  # no name decides which bot
            if owner != PROVISIONER or not active or email in files:
                continue
            label = f"{realm.users[uid]['full_name']} <{email}>"
            new = realm.users[uid]["api_key"] != OLD
            assert new is not any(line.startswith(f"FAILED: {label}:") for line in failed), (
                what,
                label,
            )


def test_section_17s_plan_after_the_pass_writes_the_keys_and_regenerates_nothing(
    tmp_path, monkeypatch, capsys
):
    """#1489, Codex 7642533167 and 7643411683 on #1507, and the reviews of them: after the pass
    over every bot, §17's step 7 has each workshop's bot write the bots' current keys to `out/`
    with its own `!provision zulip all` (`hold all` while held), which regenerates nothing. The
    roster run by hand it replaces took every row with a slug, a retired row's included, whose
    bots can't be made again, so "run it again until it exits 0" never ended. The plan passes
    `--no-rebind`, never `--regenerate-keys`, and names only the rows `all` keeps: not one a
    `!retire` ended, nor one excluded (`actions._targets`, `Fleet.in_all`). Its one step has a
    dry run, which the runner must see exit 0 (`Ran.ok`) or it refuses the plan whole
    (`Runner._live`): a refused row is skipped there, `hold` or not, and by the apply, which
    writes the other rows' keys and exits 1. After a key
    changes, provisioning without `--regenerate-keys` reports the bot `reused` and writes the
    key `GET /bots` gives now, and a bot it makes `created`, the two words §17 quotes; a
    refused row gets no bot call and no key. §13.3's step 6 and last bullet, and ADMIN §1.7,
    say the same, and the pass runs once (Codex 1 of 7642141426)."""
    from dataclasses import replace

    from admin.test_admin_actions import FLEET, command, fake_wheel
    from zab.admin.actions import Layout, build
    from zab.admin.runner import Ran

    seven = step_17_7()
    assert "zulip_provision.py" not in seven and "--regenerate-keys" not in seven
    order = [
        seven.index(s)
        for s in (
            "regenerate_bots.py",
            "`!provision zulip all`",
            "`!waker on all`",
            "a `!rollout` of the release it runs to `all`",  # the later rows' come before
        )
    ]
    assert order == sorted(order)
    for said in (
        "It regenerates nothing. `all` leaves out the rows a `!retire` ended and those excluded",
        "it skips: the plan names such rows first, `refused, and skipped by the apply too (1): "
        "carol`, each with its reason under `notes`",
        "its apply does the other rows, never those, then ends `❌`, `exited 1`, for them",
        "or a refusal of every row, makes the dry run fail and the bot refuse the plan whole",
        "each bot its result shows `reused` or `created` has its key in `out/`",
        "a row it refused waits for a rebind by hand, its agents silent until then: ADMIN "
        "§2.5's steps give it its keys, its `!waker on` and its rollout",
        "then takes the same three plans for itself alone: `!provision zulip`, `!waker on` "
        "where the waker is on, and `!rollout`, since a rollout gives new keys only to a row's "
        "waker that is on already",
    ):
        assert seven.count(said) == 1, said
    thirteen = section_text("13")
    last = thirteen[thirteen.index("   - **After a compromise,** once the new bots start") :]
    assert last.startswith(
        "   - **After a compromise,** once the new bots start (above), the restored `out/` holds "
        "the participant bots' keys of before step 6, which no longer work: on the new server, "
        "run §17's step 7 without its pass over every bot, which step 6 made: `!start all`, then "
        "in each workshop `!provision zulip all`"
    )
    assert (
        "each workshop's bot writes the rows' keys to `out/` with `!provision zulip all` (§17's"
        in step_13_6()
    )
    threat = (ROOT / "docs" / "ADMIN.md").read_text(encoding="utf-8")
    assert "The bots' keys are regenerated once, at once," in threat
    assert "regenerated twice" not in threat and "run again until it exits 0" not in threat
    assert "to `out/` for the rollout, regenerating nothing" in threat
    assert "A row it refuses is skipped, and the plan says so (§2.4). It gets no key," in threat
    # the plan: `--no-rebind`, no `--regenerate-keys`, and the rows `all` keeps only
    rows = (*FLEET.rows[:2], replace(FLEET.rows[2], excluded=True), *FLEET.rows[3:])
    fleet = replace(FLEET, rows=rows, retired={"bob": "P-50 at 2026-10-29 14:02 UTC"})
    for message, hold in (("!provision zulip all", False), ("!provision zulip hold all", True)):
        (step,) = build(command(message, fleet), fleet, layout=Layout()).steps
        assert "--no-rebind" in step.argv and "--regenerate-keys" not in step.argv, message
        assert ("--hold" in step.argv) is hold, message
        only = [step.argv[i + 1] for i, word in enumerate(step.argv) if word == "--only"]
        assert only == ["alice", "dave"], message  # not bob, retired, nor carol, excluded
    # Codex 7643985014's P2, then #1489: a rollout refreshes the waker's copies of the keys of a
    # row whose waker is on (`push_waker.py --refresh`), and opts no other row in
    fake_wheel(tmp_path / "zulip_agent_bridge-0.2.2-py3-none-any.whl")
    wheels = Layout(wheels=str(tmp_path), waker=str(tmp_path))
    entry = "".join(
        f'[[workshop.bots]]\nname = "{kind}-alice"\ninstance_id = "i-0123456789abcdef0"\n'
        for kind in ("codex", "claude")
    )
    (tmp_path / "config.toml").write_text(f'[[workshop]]\nname = "{FLEET.workshop.name}"\n{entry}')
    for message, how in (("!rollout v0.2.2 alice", "--refresh"), ("!rollout v0.2.2 bob", None),
                         ("!waker on alice", "--config-dir")):  # fmt: skip
        steps = build(command(message, FLEET), FLEET, layout=wheels).steps
        waker = [s for s in steps if any(a.endswith("admin/push_waker.py") for a in s.argv)]
        assert bool(waker) is (how is not None), message
        assert all(how in s.argv for s in waker), message
    admin_md = (ROOT / "docs" / "ADMIN.md").read_text(encoding="utf-8")
    rebind = admin_md[admin_md.index("5. **The waker,** if the workshop's waker is on") :]
    assert "`!waker on <slug>`" in rebind[: rebind.index("6. **The bridges,**")]
    # after the pass: `reused` with the key `GET /bots` gives now; `created`; a refused row
    admin = FakeAdmin()  # `Codex · alice` (201) with KEY_A; no `Claude · alice` yet
    admin.regenerate_key(201)  # the pass: `GET /bots` gives KEY_NEW from now on
    admin.calls.clear()
    roster = tmp_path / "roster.csv"
    alice = "alice,Alice,Smith,alice@example.org,a/x,1,,,101,\n"
    bob = "bob,Bob,Jones,impostor@example.org,b/x,2,,,102,\n"  # 105's address now: refused
    roster.write_text(PROVISION_HEAD + alice + bob)
    mine, bobs = zulip_provision.provision(
        zulip_provision.read_roster(str(roster)),
        admin,
        bot_client=admin.bot_client,
        out_dir=tmp_path / "out",
        dry_run=False,
        regenerate=False,
        no_rebind=True,
    )
    assert not [call for call in admin.calls if call[1].endswith("/api_key/regenerate")]
    assert mine.bots == {"codex": "reused", "claude": "created"}
    codex = (tmp_path / "out" / "alice" / "codex.zuliprc").read_text(encoding="utf-8")
    assert f"key={KEY_NEW}\n" in codex and KEY_A not in codex
    assert bobs.blocked and bobs.bots == {} and not (tmp_path / "out" / "bob").exists()
    # cells 10 and 11 of the review 7644535509, reachable (the verification log, 2026-12-12: a
    # Moderator owner may rename a bot): a row's bots are found by name, so a bot renamed to a
    # row's bot's name is taken for that row's, its key written to that row's `out/`; and a
    # bot's owner can change its e-mail too (#1513), so nothing tells a bot changed or made to
    # pass for a row's (below, both)
    limit = (
        "detects a bot that the old provisioner key changed, or made, to pass for a row's, an "
        "admin bot aside, known by its file: such a bot could be taken for that row's. Only its "
        "user ID says which bot it is (#1489)."
    )
    lead = (
        "a bot's owner can change its name and its e-mail (the verification log, 2026-12-12), so "
    )
    assert seven.count(lead + "nothing in the pass or the plans " + limit) == 1
    assert threat.count(lead + "nothing in `regenerate_bots.py` or that plan " + limit) == 1
    assert "a rename changes no e-mail" not in seven + threat
    assert "Nothing detects that yet" not in seven and "nothing detects that yet" not in threat
    renamed = FakeAdmin()
    renamed._bots[0]["full_name"] = "Codex · bob"  # alice's Codex bot (201), renamed
    roster.write_text(PROVISION_HEAD + "bob,Bob,Jones,bob@example.org,b/x,2,,,102,\n")
    (theirs,) = zulip_provision.provision(
        zulip_provision.read_roster(str(roster)),
        renamed,
        bot_client=renamed.bot_client,
        out_dir=tmp_path / "renamed",
        dry_run=False,
        regenerate=False,
        no_rebind=True,
    )
    assert theirs.bots["codex"] == "reused"
    written = (tmp_path / "renamed" / "bob" / "codex.zuliprc").read_text(encoding="utf-8")
    assert "email=codex-alice-bot@org\n" in written  # alice's bot, in bob's `out/`
    # nothing in the pass tells it: its dry run passes the renamed bot
    said: list[str] = []
    assert regenerate_bots.regenerate(renamed, {}, "secrets", dry_run=True, say=said.append) == 0
    assert not [line for line in said if line.startswith("WARNING: ")]
    # nor a bot made with bob's own e-mail before bob's bots existed, which bob's plan takes
    made = FakeAdmin()
    made._bots.append(
        {"username": "codex-bob-bot@org", "full_name": "Codex · bob", "api_key": KEY_NEW}
    )
    bob_bot = {"user_id": 250, "email": "codex-bob-bot@org", "full_name": "Codex · bob"}
    made._users.append({**bob_bot, "is_bot": True, "bot_type": 1, "profile_data": {}})
    said.clear()
    assert regenerate_bots.regenerate(made, {}, "secrets", dry_run=True, say=said.append) == 0
    assert not [line for line in said if line.startswith(("WARNING: ", "look at: "))]
    (taken,) = zulip_provision.provision(
        zulip_provision.read_roster(str(roster)),
        made,
        bot_client=made.bot_client,
        out_dir=tmp_path / "made",
        dry_run=False,
        regenerate=False,
        no_rebind=True,
    )
    assert taken.bots["codex"] == "reused"
    made_rc = (tmp_path / "made" / "bob" / "codex.zuliprc").read_text(encoding="utf-8")
    assert "email=codex-bob-bot@org\n" in made_rc
    # Codex 7643411683: the plan's own dry run and apply, with a refused row in `all`
    rc = tmp_path / "provisioner.zuliprc"
    rc.write_text("[api]\nemail=drew@org\nkey=" + "Z" * 32 + "\nsite=https://org.zulipchat.com\n")
    three = replace(FLEET, rows=FLEET.rows[:3])
    rows_csv = (
        PROVISION_HEAD
        + "alice,Alice,Smith,alice@example.org,a/x,1,,,101,\n"
        + "bob,Bob,Jones,bob@example.org,b/x,2,,,102,\n"  # 105 claims bob's login: a warning
        + "carol,Carol,Lee,impostor@example.org,c/x,3,,,103,\n"  # 105's address now: refused
    )

    def plan(message: str, *, dry: bool) -> tuple[int, str, Path]:
        """The plan's step, its dry run or its apply, run as the runner runs it, on
        `FakeAdmin`, with its paths moved under `tmp_path`: (exit, stdout, out dir)."""
        (step,) = build(command(message, three), three, layout=Layout(), plan="P-7").steps
        argv = list(step.dry_run if dry else step.argv)
        argv = argv[next(i for i, a in enumerate(argv) if a.endswith("zulip_provision.py")) + 1 :]
        where = tmp_path / message.replace("!", "").replace(" ", "-")
        where.mkdir(exist_ok=True)
        (where / "roster.csv").write_text(rows_csv)
        for flag, value in (("--roster", where / "roster.csv"), ("--zuliprc", rc),
                            ("--out-dir", where / "out"),
                            ("--refused", where / "zulip-refused.json")):  # fmt: skip
            argv[argv.index(flag) + 1] = str(value)
        org = FakeAdmin()
        monkeypatch.setattr(zulip_provision, "ZulipAdmin", lambda site, email, key: org)
        code = zulip_provision.main(argv)
        return code, capsys.readouterr().out, where / "out"

    for hold in ("", "hold "):
        code, out, _ = plan(f"!provision zulip {hold}all", dry=True)
        assert Ran("admin/zulip_provision.py", code).ok, hold  # a plan, not a refusal
        lines = out.splitlines()
        assert lines[0] == "refused, and skipped by the apply too (1): carol"
        head = next(i for i, line in enumerate(lines) if line.startswith("participant"))
        at = lines[head].index("notes")
        body = lines[head + 2 : lines.index("", head) if "" in lines[head:] else None]
        cells = {line.split()[0]: line[at:].strip() for line in body}
        assert cells["carol"].startswith("binding changed: refused"), cells
        assert cells["bob"].startswith("warning: ") and cells["alice"] == "", cells
        code, _, written = plan(f"!provision zulip {hold}all", dry=False)
        assert code == 1 and sorted(p.parent.name for p in written.glob("*/codex.zuliprc")) == [
            "alice",
            "bob",
        ]


def test_no_13_command_enters_the_state_directory_outside_sudo():
    """Codex 4 on #1487 (the review 7617884495's F2): the server's `ws/` is `zab-admin`'s, 0700
    (`tmpfiles.conf`), so a command of §13 that `cd`s into, or globs under,
    `/var/lib/zab-admin` in the deployer's own shell fails there. Every such path is an
    argument of `sudo` or of a command it runs, whole."""
    units = (ROOT / "workshop" / "adminserver" / "tmpfiles.conf").read_text(encoding="utf-8")
    assert re.search(r"^d\s+/var/lib/zab-admin/ws\s+0700 zab-admin", units, re.M)
    for indent, _, body in ANY_FENCE.findall(section_text("13")):
        for line in re.sub(rf"^{indent}", "", body, flags=re.M).replace("\\\n", " ").splitlines():
            for part in re.split(r"&&|\|\||;|\|", line):
                if "/var/lib/zab-admin" not in part:
                    continue
                assert not enters_state(part), part


#: A `cd` or `pushd` into the state directory, and a glob under it.
ENTERS = re.compile(r"\b(?:cd|pushd)\s+(?:-\S*\s+)*[\"']?/var/lib/zab-admin")
GLOBS = re.compile(r"/var/lib/zab-admin\S*[*?\[]")
#: `sudo … sh -c '…'` to its closing quote, or to the part's end where a split cut the quote off.
ROOT_SHELL = re.compile(r"^\s*sudo\s(?:-\S+\s+(?:[a-z-]+\s+)?)*(?:ba)?sh\s+-c\s+'[^']*(?:'|$)")


def enters_state(part: str) -> bool:
    """Whether the command `part` enters, or globs under, the state directory in the deployer's
    own shell. `sudo` alone changes neither: `cd` is the shell's, and the shell expands the glob
    before `sudo` runs. Only a shell that `sudo` starts does either as root, and only what its
    quotes hold, `sudo … sh -c '…'`: what follows them is the deployer's shell's again."""
    own = ROOT_SHELL.sub("", part)
    return bool(ENTERS.search(own) or GLOBS.search(own))


@pytest.mark.parametrize(
    ("part", "enters"),
    [
        ("cd /var/lib/zab-admin/ws", True),
        ("sudo cd /var/lib/zab-admin/ws", True),  # `cd` is no command `sudo` can run
        ('cd "/var/lib/zab-admin/ws" # then sudo', True),
        ("sudo rm /var/lib/zab-admin/ws/*/out/spares.json", True),  # the deployer's shell's glob
        ('sudo rm /var/lib/zab-admin/ws/"$WS"/out/spares.json', False),
        ("sudo sh -c 'cd /var/lib/zab-admin/ws", False),  # as root, its `&&` split off
        ("sudo -u zab-admin bash -c 'ls /var/lib/zab-admin/ws/*'", False),
        ("sudo sh -c 'ls \"$@\"' sh /var/lib/zab-admin/ws/*", True),  # after the closing quote
    ],
)
def test_sudo_alone_lets_no_cd_or_glob_into_the_state_directory(part, enters):
    """#1488: the rule of the test above, which passed any part that contained `sudo`."""
    assert enters_state(part) is enters


def test_the_blocks_assign_no_variable_13_or_14_reads():
    """#1451's property, kept by #1461: the blocks step 5 and step 7 add assign no shell
    variable that another block of §13 or §14 sets or reads (`VM` is used nowhere else there)."""
    text = section_text("13") + section_text("14")
    bodies = [re.sub(rf"^{indent}", "", body, flags=re.M)
              for indent, _, body in ANY_FENCE.findall(text)]  # fmt: skip
    others = [body for body in bodies if body not in NEW_BLOCKS]
    assert len(bodies) - len(others) == len(NEW_BLOCKS)
    for block, names in NEW_BLOCKS.items():
        assigned = set(re.findall(r"(?:^|[\s;(])([A-Za-z_][A-Za-z0-9_]*)=", block))
        assigned = {n for n in assigned if not n.islower()} - {"Name", "Values", "AWS_PROFILE"}
        assert assigned == set(names), (block.splitlines()[0], assigned)
        for name in names:
            used = re.compile(rf"\$\{{?{name}\b|(?:^|[\s;(]){name}=")
            assert not [b for b in others if used.search(b)], name
