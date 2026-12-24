"""The setup end to end, offline with fakes (issue #356): the dry run's plan, then a first run
(bootstrap) and a second (upgrade) in the order §7 needs, and the runner's teardown."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from pathlib import Path

import pytest

from e2e.admin import run as admin_run
from e2e.admin.fakes import FakeEc2, FakeIam, FakeZulip
from e2e.admin.harness import deploy_keys, upgrade
from e2e.admin.harness import release as release_module
from e2e.admin.harness import rig as rigs
from e2e.admin.harness.aws_rig import AwsRig, fingerprint
from e2e.admin.harness.gate import Aws, Gate, NotTestInfrastructure
from e2e.admin.harness.release import KEPT_NAMES, Deployed, Releases, local
from e2e.admin.harness.server import NotRead
from e2e.admin.harness.setup import Setup
from e2e.admin.harness.zulip_rig import stage_secrets
from e2e.admin.test_harness_aws import KEY
from e2e.harness import report
from e2e.harness.config import CHECKOUT
from e2e.harness.secret_files import SecretFileError
from e2e.harness.startup import Timeline
from e2e.harness.vm import RemoteError, Result

SHA = "0123456789abcdef0123456789abcdef01234567"


class FakeReleases(Releases):
    """git answers from this checkout; deploy.sh and the tags are recorded, not run."""

    def __init__(self, rig, events):
        super().__init__(rig, run=self.answer)
        self.events = events

    def answer(self, argv, **kw):
        if argv[0] == "git" and "rev-parse" in argv:
            return Result(0, SHA + "\n", "")
        if argv[0] == "git" and argv[3] == "show":
            path = argv[4].split(":", 1)[1]
            text = (
                'version = "0.2.3"\n' if path == "pyproject.toml" else (CHECKOUT / path).read_text()
            )
            return Result(0, text, "")
        return local(argv, **kw)  # ssh-keygen, render_policy.py

    def ensure_repo(self):
        self.events.append("repo")

    def has_tag(self, version):
        return False

    def release(self, base, version, signer="signing"):
        self.events.append(f"tag {version}")
        return "c" * 40

    def deploy(self, script, version, *flags, out, log=None, confirm=None):
        assert script.read_text().startswith("#!/usr/bin/env bash")  # the commit's own deploy.sh
        self.events.append(" ".join(["deploy", *flags, version]))
        return Deployed(Result(0, "", ""), "d" * 64)


class FakeServer:
    """The server as the setup reaches it. `now`: the release `current` names; `unread`: why
    a read of it fails (#1468); `kept`, `built`: the names under its `releases/` and `built/`
    (#1464)."""

    def __init__(self, events, running=None):
        self.events, self.now, self.secrets, self.kept, self.built = events, running, {}, [], []
        self.unread = ""
        self.stuck = ""  # why the reset fails (#1430)
        self.etc = {"admin.toml": "old", "allowed_signers": "", "backup_recipients": ""}

    def __call__(self, ip, rig):
        self.events.append(f"ssh {ip}")
        self.rig = rig
        return self

    def probe(self):
        return Result(0, "", "")

    def sweep_deploy_dirs(self):  # deploy.sh's leftovers in /tmp (#804)
        self.events.append("sweep")
        return []

    def run(self, argv, check=True, timeout=None):
        if argv == ["bash", "-c", KEPT_NAMES]:  # `kept_releases`: a fixed listing (#1464)
            self.events.append("releases")
            return Result(0, "".join(f"{name}\n" for name in self.kept + self.built), "")
        assert argv == ["cloud-init", "status", "--wait"] and not check  # (#804)
        return Result(0, "status: done\n", "")

    def running(self):
        return self.now

    def current(self):  # `Server.current`, read only on a server the run found (#1468)
        self.events.append("read")
        if self.unread:
            raise NotRead(self.unread)
        return self.now

    def bot(self, action):
        self.events.append(f"bot {action}")

    def reset_workshops(self):
        self.events.append("reset")
        self.reset_at = time.time()
        if self.stuck:
            raise RemoteError(["reset"], Result(1, "", self.stuck))
        return "e2e-records-20261223T070000Z"

    def read(self, path):
        return self.etc[Path(path).name]

    def install_etc(self, name, text):
        self.events.append(f"install {name}")

    def secret_sha256(self, name):
        """What the bootstrap installed: the rig's staged secret then, unless set since."""
        staged = hashlib.sha256((self.rig.secrets / name).read_bytes()).hexdigest()
        return self.secrets.get(name, staged)

    def install_secret(self, name, text):
        self.events.append(f"install secret {name}")


def inputs(tmp_path) -> rigs.AdminRig:
    rig = rigs.load({"HOME": str(tmp_path)})
    rig.ssh_key.parent.mkdir(parents=True)
    rig.ssh_key.write_text("private\n")
    rig.ssh_key.with_name("id_ed25519.pub").write_text("ssh-ed25519 AAAA deployer\n")
    rig.tester_zuliprc.parent.mkdir(parents=True)
    rig.tester_zuliprc.write_text("[api]\nemail=t@zulip.example\nkey=k\nsite=https://z.example\n")
    rig.tester2_zuliprc.write_text("[api]\nemail=u@zulip.example\nkey=k\nsite=https://z.example\n")
    return rig


#: The one `--jq` filter of a listing `FakeGh` answers: `deploy_keys.page_filter`'s
#: (`test_the_prune_s_filter_is_jq_s` runs the real jq on it)
PAGE_FILTER = re.compile(
    r'"page \\\(length\)", \(\.\[\] \| select\(\.title == ("(?:[^"\\]|\\.)*")\) \| \.id\)'
)


class FakeGh:
    """`gh`, as `deploy_keys.prune` runs it (#1352): each repository read as GitHub names it
    (`names`, itself by default), private unless in `public`; its keys from `keys` (`id`,
    title), 100 a page and the first page alone without `--paginate`, through the `--jq` filter
    page by page. `refuse` answers a call whose path ends so with its stderr, exit 1;
    `unrunnable` raises there, as a `gh` that can't be run. A DELETE takes the key away. Every
    call's environment is kept (`envs`), and each DELETE goes to `events`. Never the network."""

    def __init__(self, keys=None, *, names=None, public=(), refuse=None, unrunnable="-",
                 events=None):  # fmt: skip
        self.keys = {repo: list(held) for repo, held in (keys or {}).items()}
        self.names, self.public, self.refuse = names or {}, set(public), refuse or {}
        self.unrunnable, self.events = unrunnable, events if events is not None else []
        self.calls: list[list[str]] = []
        self.envs: list[dict[str, str]] = []

    def __call__(self, argv, *, env=None, timeout=None, **kw):
        self.calls.append(list(argv))
        self.envs.append(dict(env))
        assert argv[:4] == ["gh", "api", "--hostname", "github.com"], argv
        path = next(arg for arg in argv if arg.startswith("repos/"))
        if path.endswith(self.unrunnable):
            raise PermissionError(13, "Permission denied", "gh")
        for end, stderr in self.refuse.items():
            if path.endswith(end):
                return Result(1, "", stderr)
        repo, _, rest = path.removeprefix("repos/").partition("/keys")
        if "DELETE" in argv:
            self.events.append(path)
            self.keys[repo] = [k for k in self.keys[repo] if f"/{k[0]}" != rest]
            return Result(0, "", "")
        if not rest:
            private = "false" if repo in self.public else "true"
            return Result(0, f"{self.names.get(repo, repo)}\t{private}\n", "")
        title = json.loads(PAGE_FILTER.fullmatch(argv[argv.index("--jq") + 1]).group(1))
        held = self.keys.get(repo, [])
        pages = [held[n : n + 100] for n in range(0, len(held), 100)] or [[]]
        said = ""
        for page in pages if "--paginate" in argv else pages[:1]:
            said += f"page {len(page)}\n" + "".join(f"{i}\n" for i, t in page if t == title)
        return Result(0, said, "")

    def listed(self) -> list[str]:
        return [path for c in self.calls for path in c if "/keys?" in path]

    def deleted(self) -> list[str]:
        return [c[-1] for c in self.calls if "DELETE" in c]


def make_setup(tmp_path, rig, *, dry, ec2, iam, zulip, server, events, github=None):
    lines: list[str] = []
    gate = Gate(dry_run=dry, out=lines.append)
    ec2.console = f"-----BEGIN SSH HOST KEY FINGERPRINTS-----\n256 {fingerprint(KEY)} r (ED25519)\n"
    ec2.console += "-----END SSH HOST KEY FINGERPRINTS-----\n"
    scan = lambda ip: f"{ip} {KEY}\n"  # noqa: E731 - never the network, in a test
    aws = AwsRig(Aws(gate, ec2, iam), rig, scan=scan, sleep=lambda s: None)
    out = tmp_path / ("dry" if dry else f"run{len(events)}")
    out.mkdir(exist_ok=True)
    setup = Setup(rig, gate, aws, FakeReleases(rig, events),
                  zulip_clients=lambda: (zulip, FakeZulip(12)), server=server, out=out,
                  timeline=Timeline(log=lambda line: None),
                  github=github if github is not None else FakeGh())  # fmt: skip
    return setup, gate, lines, out


def test_the_dry_run_reads_and_plans_but_changes_nothing(tmp_path):
    rig = inputs(tmp_path)
    ec2, iam, events = FakeEc2(), FakeIam(), []
    zulip = FakeZulip(11, users=[{"user_id": 11, "email": "t@zulip.example"}])
    setup, gate, lines, out = make_setup(tmp_path, rig, dry=True, ec2=ec2, iam=iam, zulip=zulip,
                                         server=FakeServer(events), events=events)  # fmt: skip
    setup.run(SHA)
    assert ec2.writes() == [] and iam.writes() == [] and zulip.posts() == []
    assert not rig.dir.exists() and events == []  # no key, secret, clone, deploy or ssh
    plan = "\n".join(gate.writes)
    assert "zulip POST bots" in plan and "ec2 run_instances" in plan and "put_role_policy" in plan
    assert "local deploy.sh --bootstrap" in plan
    policy = json.loads((out / "policy" / "zab-admin-1.json").read_text())
    assert any(st["Effect"] == "Deny" for st in policy["Statement"])
    assert any("would write" in line and "admin.toml" in line for line in lines)


def test_a_first_run_bootstraps_and_a_second_upgrades(tmp_path):
    rig = inputs(tmp_path)
    rig.dir.mkdir(parents=True)
    rig.host_key.write_text("ssh-ed25519 AAAA old-server\n")  # a server since replaced
    ec2, iam, events = FakeEc2(), FakeIam(), []
    zulip = FakeZulip(11, users=[{"user_id": 11, "email": "t@zulip.example"}])
    server = FakeServer(events)
    stale = {
        "MathAgents/zab-test-a": [(7, "zab ws-zab-test-a"), (8, "a hand's key")],
        "MathAgents/zab-test-d": [(9, "zab ws-zab-test-d"), (10, "zab ws-zab-test-a")],
        # not on the list: a participant's repository and the participant rig's
        "MathAgents/alice": [(11, "zab ws-alice"), (12, "zab ws-zab-test-a")],
        "MathAgents/zab-test": [(13, "zab ws-zab-test"), (14, "zab ws-zab-test-a")],
    }
    gh = FakeGh(stale)
    setup, *_ = make_setup(tmp_path, rig, dry=False, ec2=ec2, iam=iam, zulip=zulip,
                           server=server, events=events, github=gh)  # fmt: skip
    first = setup.run(SHA)
    assert gh.calls == []  # a placeholder token: no GitHub at all
    assert events == [
        "ssh 198.51.100.10", "sweep", "repo", "tag v0.2.4rc1", "deploy --bootstrap v0.2.4rc1",
        "bot stop", "reset", "bot start", "deploy --wheel v0.2.4rc1", "sweep",
    ]  # fmt: skip
    assert first.release == "v0.2.4rc1" and first.wheel.endswith("0.2.4rc1-py3-none-any.whl")
    assert (rig.etc / "admin.toml").exists() and (rig.etc / "break-glass" / "deployer.pub").exists()
    assert (rig.secrets / "provisioner.zuliprc").exists()
    assert rig.known_hosts.read_text() == f"198.51.100.10 {KEY}\n"  # from the new console
    events.clear()
    server.now = "v0.2.4rc1"
    # rc2 kept by a deploy refused after its build (A10's), which deploy.sh never builds again
    # and refuses at a new commit, and rc3's marker alone, its tree removed by hand, which it
    # refuses too: the next run takes rc4 (#1464's review, N1; its Codex on c803f863)
    server.kept = ["v0.2.4rc1", "v0.2.4rc2"]
    server.built = ["v0.2.4rc1", "v0.2.4rc2", "v0.2.4rc3"]
    for name in ("github-token", "provisioner.zuliprc"):  # the placeholders
        server.secrets[name] = server.secret_sha256(name)
    rig.github_token.write_text("github_pat_from_drew\n")  # Q9 answered, for the token only
    second = setup.run(SHA)
    assert events == [
        "ssh 198.51.100.10", "read", "sweep", "releases", "repo", "tag v0.2.4rc1",
        "tag v0.2.4rc4", "install admin.toml", "install allowed_signers",
        "install backup_recipients", "deploy v0.2.4rc4", "install secret github-token",
        "bot stop", "reset", "bot start", "deploy --wheel v0.2.4rc4", "sweep",
    ]  # fmt: skip
    assert second.github_token is True and first.github_token is False
    # #1352: earlier runs' keys on the test repositories, each `zab ws-<its slug>`, deleted,
    # every listing read whole; no other key, nor any other repository
    listed = gh.listed()
    assert listed == [f"repos/MathAgents/{s}/keys?per_page=100" for s in deploy_keys.SLUGS]
    assert gh.deleted() == [
        "repos/MathAgents/zab-test-a/keys/7",
        "repos/MathAgents/zab-test-d/keys/9",
    ]
    assert {env["GH_TOKEN"] for env in gh.envs} == {"github_pat_from_drew"}
    # each repository's line in the report's *Start-up* too (#1430): one left alone shows there
    told = [line.split(": ", 1)[1] for line in setup.timeline.lines if "deploy keys" in line]
    assert [line.split(": ")[0] for line in told] == [f"MathAgents/{s}" for s in deploy_keys.SLUGS]
    assert told[0].endswith("titled zab ws-zab-test-a: 1, deleted: 1")
    assert second.provisioner is False and first.provisioner is False  # no yes from Drew yet
    assert second.server == first.server
    assert [op for op, _ in ec2.calls].count("run_instances") == 1


def prune(gh, token="pat", *, dry=False):  # noqa: S107 - a decoy
    """`deploy_keys.prune` over `gh`: what it said, and every line of its log."""
    lines: list[str] = []
    said = deploy_keys.prune(Gate(dry_run=dry, out=lines.append), upgrade.Token(token), gh)
    return said, lines


def every_row(held):
    """`held(slug)`'s keys on each of the four repositories."""
    return {f"MathAgents/{slug}": held(slug) for slug in deploy_keys.SLUGS}


@pytest.mark.parametrize("left", [False, True])
def test_the_prune_follows_the_end_of_every_scenario_vm(tmp_path, left):
    """GitHub doesn't say which VM a key is of: the setup prunes only once it has terminated
    every VM of the test workshops, and a VM it can't end stops it with no call to GitHub."""

    class Ec2(FakeEc2):
        def terminate_instances(self, **p):
            if left:
                raise RuntimeError("UnauthorizedOperation")
            super().terminate_instances(**p)
            events.append("terminated")

    ec2, events = Ec2(), []
    ec2.add_instance("i-old", {**rigs.E2E.tags, "participant": "zab-test-a"})
    gh = FakeGh(every_row(lambda s: [(1, f"zab ws-{s}")]), events=events)
    rig = inputs(tmp_path)
    rig.dir.mkdir(parents=True, exist_ok=True)
    rig.github_token.write_text("github_pat_from_drew\n", encoding="utf-8")
    zulip = FakeZulip(11, users=[{"user_id": 11, "email": "t@zulip.example"}])
    setup, *_ = make_setup(tmp_path, rig, dry=False, ec2=ec2, iam=FakeIam(), zulip=zulip,
                           server=FakeServer(events), events=events, github=gh)  # fmt: skip
    if left:
        with pytest.raises(RuntimeError, match="not all torn down: i-old"):
            setup.run(SHA)
        assert gh.calls == [] and events == []
        return
    setup.run(SHA)
    deletes = [f"repos/MathAgents/{slug}/keys/1" for slug in deploy_keys.SLUGS]
    assert events[:5] == ["terminated", *deletes]


def test_the_prune_reads_every_page_and_a_dry_run_deletes_nothing():
    """#1352: 101 old keys, a hand's one in front, so two on the second page; then nothing."""
    a = "zab ws-zab-test-a"
    gh = FakeGh({"MathAgents/zab-test-a": [(1, "a hand's"), *((n, a) for n in range(2, 103))]})
    said, lines = prune(gh, dry=True)
    assert gh.deleted() == [] and len(gh.listed()) == len(deploy_keys.SLUGS)
    read = "MathAgents/zab-test-a: deploy keys read: 102, pages: 2; titled zab ws-zab-test-a: 101"
    assert said[0] == f"{read}, deleted: none (dry run)"
    assert any("would github DELETE repos/MathAgents/zab-test-a/keys/102" in x for x in lines)
    said, lines = prune(gh, "github_pat_from_drew")
    assert said[0] == f"{read}, deleted: 101"
    assert gh.keys["MathAgents/zab-test-a"] == [(1, "a hand's")]
    assert "github_pat_from_drew" not in "\n".join(lines)
    said, _ = prune(gh)
    left = {"zab-test-a": 1}
    assert said == [
        f"MathAgents/{s}: deploy keys read: {left.get(s, 0)}, pages: 1; titled zab ws-{s}: 0, "
        "deleted: 0"
        for s in deploy_keys.SLUGS
    ]


def test_the_prune_takes_the_exact_title_alone_with_the_rig_s_token_alone(monkeypatch):
    """A title one character off, or with anything after it, is another key's (#1353's Codex: a
    line separator too); no host and no token but the rig's comes from the environment."""
    elsewhere = {"GH_HOST": "ghe.example", "GITHUB_TOKEN": "operator's",
                 "GH_ENTERPRISE_TOKEN": "e", "GITHUB_ENTERPRISE_TOKEN": "e",
                 "GH_DEBUG": "api"}  # fmt: skip
    for name, value in elsewhere.items():
        monkeypatch.setenv(name, value)
    a = "zab ws-zab-test-a"
    near = [a[:-1], a[:-1] + "b", a + "2", a.upper(), " " + a, a + " ", a + "\nx", a + "\u2028x"]
    # an id that is no number never reaches a DELETE's path
    gh = FakeGh({"MathAgents/zab-test-a": [(1, a), ("1/../2", a), *enumerate(near, 2)]})
    prune(gh)
    assert gh.deleted() == ["repos/MathAgents/zab-test-a/keys/1"]
    assert {env["GH_TOKEN"] for env in gh.envs} == {"pat"}
    assert not any(elsewhere.keys() & env.keys() for env in gh.envs)


B = "MathAgents/zab-test-b"
NOT_FOUND = "gh: Not Found (HTTP 404)"
NO_ACCESS = "gh: Resource not accessible by personal access token (HTTP 403)"


@pytest.mark.parametrize(
    ("answers", "why", "tried"),
    [
        ({"refuse": {f"{B}/keys/1": ""}}, "exit 1", 1),
        ({"refuse": {f"{B}/keys/2": NO_ACCESS}}, NO_ACCESS, 2),
        ({"names": {B: f"{B}-moved"}}, f"GitHub names it {B}-moved", 0),
        ({"public": {B}}, "it isn't private", 0),
    ],
)
def test_the_prune_stops_the_run_at_a_refused_deletion_or_a_wrong_list(answers, why, tried):
    """In GitHub's own words, with nothing deleted after it, on that repository or the next; a
    repository GitHub names otherwise or shows public is not the list's (#1353's Codex)."""
    gh = FakeGh(every_row(lambda s: [(n, f"zab ws-{s}") for n in (1, 2, 3)]), **answers)
    with pytest.raises(deploy_keys.NotPruned) as stopped:
        prune(gh)
    gone = max(tried - 1, 0)
    assert str(stopped.value) == f"{B}: deploy keys not pruned: {why} (deleted: {gone})"
    first = [f"repos/MathAgents/zab-test-a/keys/{n}" for n in (1, 2, 3)]
    assert gh.deleted() == first + [f"repos/{B}/keys/{n}" for n in (1, 2, 3)[:tried]]


@pytest.mark.parametrize(
    ("end", "stderr", "why"),
    [
        (B, NOT_FOUND, NOT_FOUND),  # one that A5 or A20 is still to create, say
        (B, "", "exit 1"),  # with nothing said (Codex round 2 on #1353)
        (f"{B}/keys?per_page=100", NO_ACCESS, NO_ACCESS),
    ],
)
def test_a_repository_that_cant_be_read_is_noted_and_left_alone(end, stderr, why):
    """In GitHub's own words, none of its keys deleted; the others are pruned, and the setup
    goes on: a run may not need that repository, or may be the one that creates it."""
    gh = FakeGh(every_row(lambda s: [(1, f"zab ws-{s}")]), refuse={end: stderr})
    said, _ = prune(gh)
    assert said[1] == f"{B}: deploy keys not read, none deleted: {why}" and len(said) == 4
    assert gh.deleted() == [f"repos/MathAgents/zab-test-{x}/keys/1" for x in "adr"]


@pytest.mark.parametrize("slug", ["alice", "zab-test", "zab-testy", "../alice/zab-test-a"])
def test_a_list_that_names_another_repository_is_refused_before_any_call(monkeypatch, slug):
    assert [r for r, _ in deploy_keys.repositories(deploy_keys.SLUGS)] == [
        f"MathAgents/zab-test-{x}" for x in "abdr"
    ]
    monkeypatch.setattr(deploy_keys, "SLUGS", ("zab-test-a", slug))
    gh = FakeGh({"MathAgents/zab-test-a": [(1, "zab ws-zab-test-a")]})
    with pytest.raises(deploy_keys.NotPruned, match="not one of the admin rig's"):
        prune(gh)
    assert gh.calls == []


def test_the_prune_s_filter_is_jq_s():
    """`page_filter` run by the real jq (gh's `--jq` is gojq, which reads it alike): the page's
    count, then the exact title's id alone. Skipped without jq; `FakeGh` reads the filter."""
    jq = shutil.which("jq")
    if jq is None:
        pytest.skip("no jq on the PATH")
    a = "zab ws-zab-test-a"
    titles = [a, a + "\u2028backup", a + "\nbackup", a + " ", "zab ws-zab-test-b", "page 7"]
    page = [{"id": n, "title": title} for n, title in enumerate(titles, 1)]
    wanted = deploy_keys.page_filter(a)
    out = local([jq, "-r", wanted], input=json.dumps(page) + "[]", timeout=30)
    assert out.ok and out.stdout == "page 6\n1\npage 0\n"
    assert PAGE_FILTER.fullmatch(wanted)


def test_the_prune_asks_nothing_without_a_token_or_gh_and_the_setup_goes_on(monkeypatch):
    """#1353's Codex: an empty token never lets `gh` fall back on its own login or another
    variable's; no `gh` on the PATH, or one that can't be run, at a read or at a DELETE, is said
    and the setup goes on."""
    gh = FakeGh()
    said, _ = prune(gh, "")
    assert said == ["deploy keys: not pruned, the rig's GitHub token is empty"]
    assert gh.calls == []
    keys = {"MathAgents/zab-test-a": [(n, "zab ws-zab-test-a") for n in (1, 2, 3)]}
    for where, gone in (("zab-test-a", 0), ("/keys/2", 1)):
        said, _ = prune(gh := FakeGh(keys, unrunnable=where))
        assert said == [
            "MathAgents/zab-test-a: deploy keys not pruned, nor any after it: `gh` can't be run "
            f"(PermissionError) (deleted: {gone})"
        ]
        assert len(gh.events) == gone

    def never(*args, **kwargs):
        raise AssertionError("no process without gh on the PATH")

    monkeypatch.setattr(deploy_keys.shutil, "which", lambda name: None)
    monkeypatch.setattr(release_module.subprocess, "run", never)
    said, _ = prune(local)
    assert said == ["deploy keys: not pruned, no `gh` on the PATH"]


def reset_rig(tmp_path, stuck=""):
    events: list[str] = []
    server = FakeServer(events)
    server.stuck = stuck
    zulip = FakeZulip(11, users=[{"user_id": 11, "email": "t@zulip.example"}])
    setup, *_ = make_setup(tmp_path, inputs(tmp_path), dry=False, ec2=FakeEc2(), iam=FakeIam(),
                           zulip=zulip, server=server, events=events)  # fmt: skip
    return setup, server, events


def test_the_start_up_names_the_records_set_aside_and_the_run_begins_there(tmp_path):
    """#1430: one line of the Start-up. What the bots posted before the reset (a plan of an
    earlier session that expired, say) names a chain head that only the old log has, and A12
    checks every head posted since `started` against the new one."""
    setup, server, _ = reset_rig(tmp_path)
    rigged = setup.run(SHA)
    said = [line.split(": ", 1)[1] for line in setup.timeline.lines if "records" in line]
    name = "e2e-records-20261223T070000Z"
    assert said == [f"the bots' earlier records set aside on the server as {name}"]
    assert rigged.started >= server.reset_at > 0


def test_records_not_set_aside_end_the_setup(tmp_path):
    """The session never goes on against old records: the bot isn't started, no wheel placed."""
    setup, _, events = reset_rig(tmp_path, stuck="mv: cannot move: Operation not permitted")
    with pytest.raises(RemoteError, match="Operation not permitted"):
        setup.run(SHA)
    assert events[-2:] == ["bot stop", "reset"]


# ------------------------------------------------------------------------------ the runner


class FakeAws:
    def __init__(self, *, left=(), dry=False, eips=(), stuck=False, enis=(), up=()):
        self.up = up  # the test instances up at the start (#1444), or why they can't be read
        self.calls, self.left, self.dry = [], list(left), dry
        self.eips, self.stuck, self.enis = list(eips), stuck, list(enis)

    def test_instances(self):
        if isinstance(self.up, Exception):
            raise self.up
        return list(self.up)

    def terminate_participants(self):
        self.calls.append("terminate")

    def drop_probe_interfaces(self):
        self.calls.append("eni")

    def drop_throwaway_key_pairs(self):  # A16's (#418)
        self.calls.append("key-pairs")

    def probe_interfaces(self):
        return [{"NetworkInterfaceId": e} for e in self.enis]

    def fleet(self):
        return [{"InstanceId": i} for i in self.left]

    def volumes(self):
        return []

    def volumes_settled(self, *, gone=False):
        return []

    def until(self, read, wanted, **_):  # this EC2 shows every change at once
        return read()

    def addresses(self):
        return [{"AllocationId": a} for a in self.eips]

    def server(self):
        stopped = "stop" in self.calls and not self.stuck
        return {"InstanceId": "i-s", "State": {"Name": "stopped" if stopped else "running"}}

    def stop(self, inst):
        self.calls.append("stop")


class FakeSetup:
    def __init__(self, fail=False, replaced="", server="i-s"):
        self.fail, self.releases, self.replaced, self.server = fail, self, replaced, server
        self.fresh: list[bool] = []  # each run's `fresh_server`

    def commit_of(self, rev):
        return SHA

    def run(self, sha, *, fresh_server=False):
        self.fresh.append(fresh_server)
        if self.fail:
            raise RuntimeError("deploy.sh v0.2.4rc1: refused")
        from e2e.admin.harness.setup import Rigged

        return Rigged(sha, "v0.2.4rc1", "c" * 40, self.server, "198.51.100.10", wheel="z.whl",
                      replaced=self.replaced)  # fmt: skip


@pytest.fixture
def env(tmp_path, monkeypatch):
    inputs(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ZAB_LIVE", "admin-e2e")
    for var in ("ZAB_E2E_TESTER_ZULIPRC", "ZAB_E2E_TESTER2_ZULIPRC", "ZAB_ADMIN_E2E_DIR"):
        monkeypatch.delenv(var, raising=False)
    return tmp_path


def run_main(argv, *, aws, setup, outcome="passed", rc=0, logged="1 passed\n", notes=()):
    def pytest_cmd(argv, *, cwd, env, timeout, grace, log):
        log.write_text(logged)  # `command` writes pytest's whole output there (#517)
        rows = [report.ScenarioResult(10, "Deploy gate", outcome, label="A10",
                                      notes=list(notes))]  # fmt: skip
        report.Report(results=rows).write(Path(env["ZAB_ADMIN_E2E_REPORT_JSON"]))
        assert Path(env["ZAB_ADMIN_E2E_STATE"]).is_file() and env["ZAB_LIVE"] == "admin-e2e"
        return Result(rc, "", "")

    def make(rig, gate, out):
        return admin_run.Parts(gate, aws, setup, pytest=pytest_cmd)

    return admin_run.main(argv, make=make)


def reports(tmp_path):
    return sorted((tmp_path / ".local" / "state" / "zab-admin-e2e").glob("*/report.json"))


def test_a_passing_run_tears_down_and_reports(env):
    aws = FakeAws()
    assert run_main(["--scenarios", "A10"], aws=aws, setup=FakeSetup()) == 0
    assert aws.calls == ["terminate", "eni", "key-pairs", "stop"]
    (path,) = reports(env)
    assert path.parent.name.endswith(SHA[:8])
    done = report.Report.read(path)
    assert done.verdict == "PASS" and done.title == "Admin end-to-end"
    assert done.vm == {"server": "i-s", "ip": "198.51.100.10", "release": "v0.2.4rc1"}
    assert (path.parent / "summary.md").read_text().startswith("## Admin end-to-end: PASS")
    assert (path.parent / "pytest.log").read_text() == "1 passed\n"


def test_the_summary_shows_no_address_and_no_instance(env, capsys):
    """#1430: summary.md goes on a pull request. Its header showed the server's address and ID;
    A18's note, its VM's address; the *Start-up*, the server's; a files host's name is its address
    dashed; AWS's name for a VM too. A value read is shown by its `repr`, whose `\\n` ends in a
    letter, right before an ID; A36 words an address's owner, an account. A hash's digits stay.
    report.json beside it, and what the run prints, keep them all for whoever runs the rig."""
    vm, name, sha = "i-0123456789abcdef0", "203-0-113-5.sslip.io", "2" * 12
    setup = FakeSetup(server=vm)
    setup.timeline = Timeline(log=lambda line: None)
    setup.timeline.note("EC2 running at 198.51.100.10")
    notes = [
        "before the join: unreachable (ubuntu@198.51.100.7: Permission denied (publickey).)",
        f"the test files host {name} took v0.2.4rc1",
        f"no reply matching {re.escape(f'https://{name}/')!r} within 120 s",
        f"still {f'zab-test-a:{chr(10)}{vm} running'!r}",
        "sudo: unable to resolve host ip-198-51-100-7",
        "not authorized: arn:aws:iam::123456789012:role/zab-test-admin",
        "its address's owner: 123456789012 (an Elastic IP shows the account)",
        f"zab 0.2.4rc1+{sha}, `{sha}`, commit {sha}, e2e-lean-{sha}, a{sha}, {sha}c, "
        "certifi 2026.7.22, ami-0fedcba9876543210",
    ]
    argv = ["--scenarios", "A10"]
    assert run_main(argv, aws=FakeAws(left=[vm]), setup=setup, notes=notes) == 1
    (path,) = reports(env)
    summary, printed = path.with_name("summary.md").read_text(), capsys.readouterr().out
    for shown in ("198.51.100.", "198-51-100-7", "203-0-113-5", vm, "123456789012"):
        assert shown not in summary and shown in path.read_text() and shown in printed, shown
    assert "server <instance>, ip <address>, release v0.2.4rc1\n" in summary
    assert "unreachable (ubuntu@<address>: Permission denied (publickey).)" in summary
    assert "the test files host <address>.sslip.io took v0.2.4rc1" in summary
    assert r"no reply matching 'https://<address>\\.sslip\\.io/' within 120 s" in summary
    assert "**Run problem:** teardown check: instances not terminated: <instance>\n" in summary
    assert "EC2 running at <address>\n" in summary and notes[-1] in summary


def test_a_rig_secret_in_pytests_output_is_redacted_and_a_run_problem(env):
    """Reviewer on #518: a traceback prints its frames' arguments; A12 scans the run's files
    from inside pytest, before pytest.log exists, so the runner sweeps it afterwards."""
    secrets = rigs.load({"HOME": str(env)}).secrets
    secrets.mkdir(parents=True)
    (secrets / "github-token").write_text("github_pat_DECOY123\n")
    logged = "E   input = 'token=github_pat_DECOY123'\n"
    assert run_main(["--scenarios", "A10"], aws=FakeAws(), setup=FakeSetup(), logged=logged) == 1
    (path,) = reports(env)
    assert report.Report.read(path).problems == [
        "pytest.log held rig secrets, now redacted: github-token"
    ]
    assert (path.parent / "pytest.log").read_text() == "E   input = 'token=<github-token>'\n"


def test_a10bs_token_in_pytests_output_is_redacted_too(env, monkeypatch):
    """#902's re-review, B1: A10b's token for the test release repository is no rig secret, so
    the sweep reads it from its file as well, and labels it by its variable."""
    token = env / "release-token"
    token.write_text("github_pat_DECOY902\n")
    token.chmod(0o600)
    monkeypatch.setenv(upgrade.TOKEN_ENV, str(token))
    logged = "E   token = 'github_pat_DECOY902'\n"
    assert run_main(["--scenarios", "A10"], aws=FakeAws(), setup=FakeSetup(), logged=logged) == 1
    (path,) = reports(env)
    assert report.Report.read(path).problems == [
        f"pytest.log held rig secrets, now redacted: ${upgrade.TOKEN_ENV}"
    ]
    assert (path.parent / "pytest.log").read_text() == f"E   token = '<${upgrade.TOKEN_ENV}>'\n"


@pytest.mark.parametrize(
    ("text", "mode", "why"),
    [("github_pat_DECOY902_0123\n", 0o644, "mode 0600"),
     ("github_pat_DECOY902_0123 github_pat_OTHER902_4567\n", 0o600, "holds no single token")],
)  # fmt: skip
def test_a_refused_token_file_is_named_and_still_swept(env, monkeypatch, text, mode, why):
    """#902's Codex round 2: a token file `release_token` refuses is a run problem, named and
    never quoted, and pytest.log is swept all the same, for each long word of the file: a
    traceback of that refusal could have printed them."""
    token = env / "release-token"
    token.write_text(text)
    token.chmod(mode)
    monkeypatch.setenv(upgrade.TOKEN_ENV, str(token))
    logged = "E   text = 'github_pat_DECOY902_0123'\n"
    argv = ["--scenarios", "A10,A10b"]
    assert run_main(argv, aws=FakeAws(), setup=FakeSetup(), logged=logged) == 1
    (path,) = reports(env)
    refused, redacted = report.Report.read(path).problems
    assert refused.startswith("A10b's token file was refused: ") and why in refused
    assert "DECOY902" not in refused
    label = f"${upgrade.TOKEN_ENV} (word 1)"
    assert redacted == f"pytest.log held rig secrets, now redacted: {label}"
    assert (path.parent / "pytest.log").read_text() == f"E   text = '<{label}>'\n"


def test_a_refused_token_file_fails_only_a_run_that_selects_a10b(env, monkeypatch):
    """#902's review, N3: without A10b, the refusal is no run problem; the sweep is the same."""
    token = env / "release-token"
    token.write_text("github_pat_DECOY902_0123\n")
    token.chmod(0o644)
    monkeypatch.setenv(upgrade.TOKEN_ENV, str(token))
    logged = "E   text = 'github_pat_DECOY902_0123'\n"
    assert run_main(["--scenarios", "A10"], aws=FakeAws(), setup=FakeSetup(), logged=logged) == 1
    (path,) = reports(env)
    label = f"${upgrade.TOKEN_ENV} (word 1)"
    assert report.Report.read(path).problems == [
        f"pytest.log held rig secrets, now redacted: {label}"
    ]
    clean = run_main(["--scenarios", "A10"], aws=FakeAws(), setup=FakeSetup())
    assert clean == 0  # no problem at all: the run passes


def test_a_token_put_in_the_variable_itself_is_never_reported(env, monkeypatch):
    """#902's review, B1: the token set as the variable's value, not a file's path: the
    refusal says it is no path, quoting nothing, and the sweep takes the value itself."""
    given = "github_pat_ENVVALUE902_0123456789"
    monkeypatch.setenv(upgrade.TOKEN_ENV, given)
    logged = f"E   GH_TOKEN = '{given}'\n"
    argv = ["--scenarios", "A10,A10b"]
    assert run_main(argv, aws=FakeAws(), setup=FakeSetup(), logged=logged) == 1
    (path,) = reports(env)
    refused, redacted = report.Report.read(path).problems
    assert refused.startswith(f"A10b's token file was refused: ValueError: {upgrade.TOKEN_ENV}")
    assert "(not a path)" in refused
    label = f"${upgrade.TOKEN_ENV} (its value)"
    assert redacted == f"pytest.log held rig secrets, now redacted: {label}"
    for name in ("pytest.log", "report.json", "summary.md"):
        assert given not in (path.parent / name).read_text(), name


def test_a_directory_as_the_token_file_leaves_the_rigs_sweep_on(env, monkeypatch):
    """#902's review, B2: a directory opens, and reading it raised IsADirectoryError, which
    turned off the whole sweep. Now it is refused as no regular file, and the rig's own secrets
    are swept whatever the token file is."""
    secrets = rigs.load({"HOME": str(env)}).secrets
    secrets.mkdir(parents=True)
    (secrets / "github-token").write_text("github_pat_DECOY123\n")
    folder = env / "token-dir"
    folder.mkdir(mode=0o700)
    monkeypatch.setenv(upgrade.TOKEN_ENV, str(folder))
    logged = "E   input = 'token=github_pat_DECOY123'\n"
    argv = ["--scenarios", "A10,A10b"]
    assert run_main(argv, aws=FakeAws(), setup=FakeSetup(), logged=logged) == 1
    (path,) = reports(env)
    refused, redacted = report.Report.read(path).problems
    assert refused.startswith("A10b's token file was refused: ") and "regular file" in refused
    assert redacted == "pytest.log held rig secrets, now redacted: github-token"
    assert (path.parent / "pytest.log").read_text() == "E   input = 'token=<github-token>'\n"


class StagingSetup(FakeSetup):
    """A setup that reads the rig's inputs as `Setup.run` does after Zulip: `stage_secrets`."""

    def run(self, sha, *, fresh_server=False):
        stage_secrets(Gate(dry_run=False), rigs.load(), "https://z.example",
                      frozenset({"t@zulip.example"}))  # fmt: skip
        return super().run(sha, fresh_server=fresh_server)


DECOY = "DECOY-SECRET-519"  # a decoy, never a real key


@pytest.mark.parametrize("dry", [False, True])
def test_a_malformed_secrets_file_is_named_never_quoted(env, capsys, dry):
    """#519: configparser quotes the offending line in its message, and the run problems went
    to summary.md, which is posted on PRs. Now they name the file (its path in the rig's
    directory) and the exception's type: setup's parse of the placed provisioner zuliprc, and
    the pytest.log sweep's of the rig's secrets."""
    rig = rigs.load({"HOME": str(env)})
    rig.dir.mkdir(parents=True)
    rig.provisioner_zuliprc.write_text(f"key={DECOY}\n")  # no [api] header
    (rig.secrets / "bots").mkdir(parents=True)
    (rig.secrets / "bots" / "zab-admin-e2e.zuliprc").write_text(f"[api]\n{DECOY}\n")  # no `=`
    argv = ["--scenarios", "A10", *(["--dry-run"] if dry else [])]
    assert run_main(argv, aws=FakeAws(), setup=StagingSetup()) == 1
    problems = [
        "aborted: SecretFileError: provisioner.zuliprc: MissingSectionHeaderError",
        "pytest.log not swept for secrets: SecretFileError: "
        "secrets/bots/zab-admin-e2e.zuliprc: ParsingError",
    ]
    printed = capsys.readouterr()
    assert DECOY not in printed.out + printed.err
    if dry:  # printed, not reported
        assert [f"admin-e2e: {p}" for p in problems] == printed.out.splitlines()[-2:]
        return
    (path,) = reports(env)
    assert report.Report.read(path).problems == problems
    summary = (path.parent / "summary.md").read_text()
    assert all(f"**Run problem:** {p}" in summary for p in problems)
    assert DECOY not in path.read_text() + summary


def test_a_staged_secret_that_cant_be_decoded_is_named_never_quoted(tmp_path):
    """Reviewer on #522: `_sync_secrets` reads the staged secrets through `read_secret` too."""
    rig = inputs(tmp_path)
    rig.secrets.mkdir(parents=True)
    (rig.secrets / "github-token").write_bytes(b"\xff" + DECOY.encode())  # not UTF-8
    (rig.secrets / "provisioner.zuliprc").write_text("[api]\n")
    gate = Gate(dry_run=False, out=lambda line: None)
    setup = Setup(rig, gate, None, None, zulip_clients=None, out=tmp_path)
    events: list[str] = []
    server = FakeServer(events)("198.51.100.10", rig)
    server.secrets["github-token"] = "0" * 64  # the server's differs: it is installed
    with pytest.raises(SecretFileError) as caught:
        setup._sync_secrets(server)
    assert str(caught.value) == "secrets/github-token: UnicodeDecodeError"
    assert events == ["ssh 198.51.100.10"]  # nothing installed


def test_a_failed_setup_or_scenario_still_tears_down(env):
    aws = FakeAws()
    assert run_main(["--scenarios", "A10"], aws=aws, setup=FakeSetup(fail=True)) == 1
    assert aws.calls == ["terminate", "eni", "key-pairs", "stop"]
    assert any("aborted: RuntimeError" in p for p in report.Report.read(reports(env)[0]).problems)
    aws = FakeAws()
    assert run_main(["--scenarios", "A10"], aws=aws, setup=FakeSetup(), outcome="failed",
                    rc=1) == 1  # fmt: skip
    assert aws.calls == ["terminate", "eni", "key-pairs", "stop"]


def test_the_teardown_check_fails_a_run_that_left_a_participant(env):
    aws = FakeAws(left=["i-left"])
    assert run_main(["--scenarios", "A10"], aws=aws, setup=FakeSetup()) == 1
    problems = report.Report.read(reports(env)[0]).problems
    assert problems == ["teardown check: instances not terminated: i-left"]


def test_the_teardown_check_fails_a_run_that_left_a13s_probe_interface(env):
    aws = FakeAws(enis=["eni-left"])
    assert run_main(["--scenarios", "A10"], aws=aws, setup=FakeSetup()) == 1
    problems = report.Report.read(reports(env)[0]).problems
    assert problems == ["teardown check: A13's probe interface not deleted: eni-left"]


def test_the_teardown_check_fails_a_kept_address_or_a_running_server(env):
    aws = FakeAws(eips=["eipalloc-1"], stuck=True)
    assert run_main(["--scenarios", "A10"], aws=aws, setup=FakeSetup()) == 1
    problems = report.Report.read(reports(env)[0]).problems
    assert problems == [
        "teardown check: Elastic IPs not released: eipalloc-1",
        "teardown check: the server is running, not stopped",
    ]
    aws = FakeAws(stuck=True)
    assert run_main(["--scenarios", "A10", "--keep-server"], aws=aws, setup=FakeSetup()) == 0
    assert aws.calls == ["terminate", "eni", "key-pairs"]  # asked to keep it running: not a problem


def test_a_scenario_without_a_row_fails(env):
    assert run_main(["--scenarios", "A10,A12"], aws=FakeAws(), setup=FakeSetup()) == 1
    rows = report.Report.read(reports(env)[0]).results
    assert [(r.shown, r.outcome, r.reason) for r in rows] == [
        ("A10", "passed", ""), ("A12", "failed", "no result")
    ]  # fmt: skip


def test_the_dry_run_and_the_guards(env, capsys):
    aws = FakeAws(dry=True)
    assert run_main(["--dry-run"], aws=aws, setup=FakeSetup()) == 0
    assert aws.calls == ["terminate", "eni", "key-pairs", "stop"]
    assert reports(env) == []  # printed, not made
    assert "dry run" in capsys.readouterr().out
    assert run_main(["--scenarios", "A99"], aws=aws, setup=FakeSetup()) == 2
    import os

    os.environ.pop("ZAB_LIVE")
    assert run_main([], aws=aws, setup=FakeSetup()) == 2


def test_a_renderer_that_grants_everything_is_refused_before_any_iam_write(tmp_path, monkeypatch):
    """Review of #363, item 1: whatever `--commit` renders, the document put is checked."""
    rig = inputs(tmp_path)
    ec2, iam, events = FakeEc2(), FakeIam(), []
    zulip = FakeZulip(11, users=[{"user_id": 11, "email": "t@zulip.example"}])
    setup, *_ = make_setup(tmp_path, rig, dry=False, ec2=ec2, iam=iam, zulip=zulip,
                           server=FakeServer(events), events=events)  # fmt: skip
    everything = {"Version": "2012-10-17",
                  "Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}]}  # fmt: skip
    monkeypatch.setattr(Setup, "_policies", lambda self, commit, toml: [everything])
    with pytest.raises(NotTestInfrastructure):
        setup.run(SHA)
    assert iam.writes() == [] and "run_instances" not in ec2.writes() and events == []


def test_a_half_made_server_is_not_resumed(tmp_path):
    """The first live --setup-only died right after the launch: the next run finds the server
    running, never bootstrapped, its host key unpinned. It pins the key from the first boot's
    console and launches nothing; but a bootstrap goes only on a server the run launched
    (#1468), so it stops there, deleting no key pair, and says `--fresh-server` replaces it.
    Until #1468 it bootstrapped such a server, which could also be one whose first deploy was
    cut, a process of which may still run from its release (#1464's third path)."""
    rig = inputs(tmp_path)
    ec2, iam, events = FakeEc2(), FakeIam(), []
    ec2.add_instance("i-half", dict(rigs.SERVER_TAGS))  # running, from the aborted run
    ec2.key_pairs = [{"KeyPairId": "key-1", "KeyName": rigs.E2E.key_name,
                      "Tags": [{"Key": "zab-role", "Value": "test"}]}]  # fmt: skip
    zulip = FakeZulip(11, users=[{"user_id": 11, "email": "t@zulip.example"}])
    setup, *_ = make_setup(tmp_path, rig, dry=False, ec2=ec2, iam=iam, zulip=zulip,
                           server=FakeServer(events), events=events)  # fmt: skip
    with pytest.raises(RuntimeError, match=r"i-half runs no release .*--fresh-server replaces"):
        setup.run(SHA)
    assert "run_instances" not in ec2.writes() and "delete_key_pair" not in ec2.writes()
    assert events == ["ssh 198.51.100.9", "read"]  # nothing deployed
    assert rig.known_hosts.read_text() == f"198.51.100.9 {KEY}\n"  # from its console
