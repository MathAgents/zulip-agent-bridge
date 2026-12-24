"""The rig, made or refreshed, and the commit under test deployed (docs/ADMIN.md §7; #356).

`Setup.run` goes through every step in order, each idempotent, so a second run reuses what is
there and a run that died part-way is completed by the next, but for a server it launched and
never bootstrapped: the next run stops there (step 3), and `--fresh-server` replaces it:

1. the rig's keys (`release.ensure_keys`) and Zulip: the admin bots, their channels, the
   zuliprcs (`zulip_rig`); the provisioner's key and the GitHub token, staged as secrets;
2. AWS: the groups, the test AMI's scope tag, admin.toml (`admin_toml`), the role's policy as
   the commit under test's `render_policy.py` renders it, the role and instance profile, the
   server (launched once, started, its host key pinned), SSH from it to the fake participants;
   any fake participant an aborted run left is terminated, and then, with a real GitHub token,
   the deploy keys earlier runs' VMs were given on the test repositories deleted
   (`deploy_keys.prune`, #1352);
3. the server: a new signed rc of the commit under test (`release`), deployed with that
   commit's `deploy.sh` (#1468): `--bootstrap` only on a server this run launched (it found
   none, or `run.py --fresh-server` replaced it: `AwsRig.replace_server`), after deleting an
   earlier server's key pairs; on a server it found, an upgrade, if `current` names a release
   (`Server.current`, read as deploy.sh reads it), with the server's key pairs tagged with the
   rig's scope (#422) and the rig's admin.toml, allowed_signers and backup_recipients
   installed first if the server's differ. A found server whose `current` names none, or
   whose read fails, stops the setup before any key pair is deleted or anything deployed (an
   aborted run's fake participants are terminated before, as by every setup): no read ever
   leads to a deletion of key pairs, and nothing is bootstrapped over a server a cut deploy
   may still run from (#1464's third path). SSH must first answer steadily
   (`startup.steady_ssh`), and a deploy.sh that could not connect runs again (#804): the run's
   *Start-up* lists each step. Then, the bot stopped, the test workshops' rosters and `out/`
   emptied (each run starts from no roster: A2) and the bots' earlier records, the audit log
   and the start log, set aside on the server (`Server.reset_workshops`, #1430: a run on a kept
   server starts with no setting on record, as on a new one), which the *Start-up* says; the
   bot started; and the release's fleet wheel placed with `deploy.sh --wheel` (A6's rollout).

In a dry run (`Gate(dry_run=True)`) every lookup is made and every change only printed; the
server is not started, so its steps are printed as the commands deploy.sh would run.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from e2e.admin.harness import admin_toml, deploy_keys
from e2e.admin.harness.aws_rig import AwsRig
from e2e.admin.harness.gate import Gate
from e2e.admin.harness.release import (
    Deployed,
    Local,
    Releases,
    connect_failed,
    ensure_keys,
    kept_releases,
    local,
    next_version,
    write_ssh,
)
from e2e.admin.harness.rig import E2E, E2E2, SERVER_GROUP, SERVER_TAGS, AdminRig
from e2e.admin.harness.server import CURRENT, NotRead, Server
from e2e.admin.harness.upgrade import Token
from e2e.admin.harness.zulip_rig import ZulipIds, ZulipRig, private_dir, stage_secrets
from e2e.harness.secret_files import label_of, read_secret
from e2e.harness.startup import DEPLOY_PAUSES_S, Timeline, steady_ssh

ETC_FILES = ("admin.toml", "allowed_signers", "backup_recipients")
#: The secrets a later setup installs when they change: Q9's, placeholders until Drew's.
SYNCED = ("github-token", "provisioner.zuliprc")


@dataclass
class Rigged:
    """What the scenarios need from the setup (`run.py` passes it as JSON): IDs and names,
    never a secret."""

    commit: str  # the commit under test
    release: str  # the test release of it the server runs (`v0.2.4rc1`)
    release_commit: str  # that release's version commit
    server: str = ""  # instance ID
    ip: str = ""
    ami: str = ""
    groups: dict[str, str] = field(default_factory=dict)  # workshop → its participants' group
    zulip: dict[str, Any] = field(default_factory=dict)  # `ZulipIds`, as a dict
    github_token: bool = False  # Drew's (Q9), or a placeholder
    provisioner: bool = False  # zab-tester's key, once Drew agrees (Q9), or a placeholder
    wheel: str = ""
    deploys: list[str] = field(default_factory=list)  # one line per deploy.sh run
    #: When the bots' records were set aside (epoch): what the bots posted in this run is newer,
    #: and what they posted before names chain heads that this run's audit log lacks (A12)
    started: float = 0.0
    replaced: str = ""  # the server `--fresh-server` terminated: `i-… (stopped, launched …)`

    def write(self, path: Path) -> None:
        path.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")

    @classmethod
    def read(cls, path: Path) -> Rigged:
        return cls(**json.loads(path.read_text(encoding="utf-8")))

    def ids(self) -> ZulipIds:
        return ZulipIds(**self.zulip)


class Setup:
    def __init__(
        self,
        rig: AdminRig,
        gate: Gate,
        aws: AwsRig,
        releases: Releases,
        *,
        zulip_clients: Any,  # () -> (zab-tester's client, zab-tester2's)
        server: Any = Server,  # (ip, rig) -> Server
        out: Path,
        timeline: Timeline | None = None,
        github: Local = local,  # `gh`, for `deploy_keys.prune`
    ) -> None:
        self.rig, self.gate, self.aws, self.releases = rig, gate, aws, releases
        self.zulip_clients, self.make_server, self.out = zulip_clients, server, out
        self.github = github
        #: The server's start-up, for the report (#804)
        self.timeline = timeline or Timeline()

    async def _zulip(self) -> tuple[ZulipIds, frozenset[str]]:
        tester, tester2 = self.zulip_clients()
        try:
            zrig = ZulipRig(self.gate, tester, tester2, self.rig)
            return await zrig.ensure(), zrig.tester_emails
        finally:
            await tester.close()
            await tester2.close()

    def run(self, commit: str, *, fresh_server: bool = False) -> Rigged:
        """The rig set up and `commit` deployed; with `fresh_server`, on a new server, which
        replaces the rig's (`run.py --fresh-server`, #1468)."""
        rig, gate, aws = self.rig, self.gate, self.aws
        if not gate.dry_run:
            for directory in (rig.dir, rig.keys, rig.secrets):
                private_dir(directory)
        gate.note("keys and Zulip")
        ensure_keys(gate, rig, self.releases.run)
        ids, tester_emails = asyncio.run(self._zulip())
        real_token, real_provisioner = stage_secrets(gate, rig, ids.site, tester_emails)
        gate.note("AWS")
        vpc = aws.vpc()
        server_tags = {k: v for k, v in SERVER_TAGS.items() if k != "Name"}
        server_group = aws.ensure_group(SERVER_GROUP, server_tags, vpc, aws.ssh_sources(vpc))
        groups = {ws.name: aws.ensure_group(ws.group, ws.tags, vpc) for ws in (E2E, E2E2)}
        aws.fleet_group(vpc)  # the region set up, for A16's !new-workshop (#418)
        image = aws.test_image()
        toml = admin_toml.render(ids, region=rig.region, ami=image["ImageId"], groups=groups)
        self._write_etc(toml)
        aws.ensure_role(self._policies(commit, toml))
        inst, replaced = aws.server(), ""
        if inst is not None and inst["State"]["Name"] == "shutting-down":
            # a replacement cut after EC2 took its terminate: gone once EC2 says so, so that the
            # new one never runs beside it (Codex round 2 on #1479)
            gate.note(f"the rig's server {inst['InstanceId']} is ending: a new one is launched")
            if not gate.dry_run:
                aws.wait(inst["InstanceId"], "terminated")
            inst = None
        if fresh_server and inst is None:
            gate.note("--fresh-server: the rig has no server to replace; a new one is launched")
        elif fresh_server:  # gone, and shown so, before the new one is launched
            replaced = aws.replace_server(inst)
            done = "would be terminated" if gate.dry_run else "terminated"
            gate.note(f"--fresh-server: the rig's server {replaced} {done}; a new one is launched")
            if not gate.dry_run:
                self.timeline.note(f"--fresh-server: {replaced} terminated")
            inst = None
        elif inst is not None and aws.unprotected(inst):  # said, never changed (#1479)
            line = aws.unprotected_line(inst["InstanceId"], "it reads so")
            if gate.dry_run:
                gate.note(line)
            else:
                self.timeline.note(line)
        fresh = inst is None
        if inst is None:
            if not gate.dry_run:  # an earlier server's: never this one's
                rig.host_key.unlink(missing_ok=True)
            inst = aws.launch_server(server_group)
        if not gate.dry_run:
            self.timeline.note(f"EC2 {inst['State']['Name']}")
        ip = aws.start(inst)
        if not gate.dry_run:
            self.timeline.note(f"EC2 running at {ip}")
        rigged = Rigged(commit, "", "", inst["InstanceId"], ip, image["ImageId"], groups)
        rigged.zulip, rigged.github_token = asdict(ids), real_token
        rigged.provisioner = real_provisioner
        rigged.replaced = replaced
        aws.pin_host_key(inst, ip)
        if not gate.dry_run:
            write_ssh(rig, ip)
        aws.allow_server(vpc, ip if not gate.dry_run else "<server address>")
        aws.terminate_participants()  # what an aborted run left
        if real_token:  # the keys of earlier runs' VMs, all of them ended now (#1352)
            token = Token(read_secret(label_of(rig.github_token, rig.dir), _utf8,
                                      rig.github_token).strip())  # fmt: skip
            pruned = deploy_keys.prune(gate, token, self.github)
            if not gate.dry_run:  # in the report too: a repository left alone, say (#1430)
                for line in pruned:
                    self.timeline.note(line)
        gate.note("the server")
        self._deploy(rigged, fresh)
        return rigged

    def _write_etc(self, toml: str) -> None:
        rig = self.rig
        if self.gate.dry_run:
            self.gate.note(f"would write {rig.etc}/admin.toml:\n{toml}")
            return
        (rig.etc / "break-glass").mkdir(mode=0o700, parents=True, exist_ok=True)
        (rig.etc / "admin.toml").write_text(toml, encoding="utf-8")
        signing = (rig.keys / "signing.pub").read_text(encoding="utf-8")
        (rig.etc / "allowed_signers").write_text(admin_toml.allowed_signers(signing), "utf-8")
        backup = (rig.keys / "backup.pub").read_text(encoding="utf-8")
        (rig.etc / "backup_recipients").write_text(backup, encoding="utf-8")
        deployer = rig.ssh_key.with_name(rig.ssh_key.name + ".pub").read_text(encoding="utf-8")
        (rig.etc / "break-glass" / Path(admin_toml.BREAK_GLASS).name).write_text(deployer, "utf-8")

    def _policies(self, commit: str, toml: str) -> list[dict[str, Any]]:
        """The role's policy for the test admin.toml, from the commit under test's renderer
        (§5: `render_policy.py`), split as IAM needs it, and kept in the run's directory. It
        reads no bot ID, so a dry run's placeholders render the same policy."""
        script = self.releases.extract(commit, "workshop/adminserver/render_policy.py",
                                       self.out / "render_policy.py")  # fmt: skip
        config = self.out / "admin.toml"
        config.write_text(toml, encoding="utf-8")
        argv = [sys.executable, "-I", str(script), "--config", str(config)]
        done = self.releases.run([*argv, "--out-dir", str(self.out / "policy")])
        if not done.ok:
            raise RuntimeError(f"render_policy.py: {done.stderr.strip()[:300]}")
        docs = sorted((self.out / "policy").glob("zab-admin-*.json"), key=lambda p: p.stem)
        self.gate.note(f"the role's policy: {', '.join(str(p) for p in docs)}")
        return [json.loads(p.read_text(encoding="utf-8")) for p in docs]

    def _deploy(self, rigged: Rigged, fresh: bool) -> None:
        gate, rel = self.gate, self.releases
        commit = rigged.commit
        script = rel.extract(commit, "workshop/adminserver/deploy.sh", self.out / "deploy.sh")
        if gate.dry_run:
            if fresh:
                self.aws.drop_key_pairs()
            else:
                self.aws.scope_key_pairs()
            how = "--bootstrap" if fresh else "(an upgrade, or a stop if it runs no release)"
            gate.write(f"local deploy.sh {how} <next rc of {commit[:12]}>, then --wheel")
            gate.write("ssh: stop the bot, empty the test workshops' rosters and out/, set the "
                       "bots' earlier records aside, start it")  # fmt: skip
            return
        server = self.make_server(rigged.ip, self.rig)
        steady_ssh(server, rigged.ip, self.timeline, self.aws.sleep)  # #804, as #690
        if fresh:  # #1468: only EC2 says so; no read of the server
            self.gate.note("the server was launched by this run: a bootstrap")
        running = None if fresh else self._running(server, rigged.server)  # stops, or a release
        self._sweep(server)  # what an earlier run's deploy.sh left
        # past every release the server keeps, a refused rc's among them: deploy.sh never builds
        # one again, and refuses its name at a new commit (#1464). None on a server this run
        # launched, which nothing has deployed to
        kept = () if fresh else kept_releases(server)
        version = next_version(rel.base_version(commit), running, kept)
        rel.ensure_repo()
        if running and not rel.has_tag(running):
            rel.release(commit, running)  # the diff's base: deploy.sh verifies it
        rigged.release, rigged.release_commit = version, rel.release(commit, version)
        log = self.out / "deploy.log"
        if fresh:
            self.aws.drop_key_pairs()
            done = self._deploy_sh(script, version, "--bootstrap", ip=rigged.ip, log=log)
        else:
            self.aws.scope_key_pairs()  # imported by an earlier bootstrap, maybe unscoped
            self._sync_etc(server)
            done = self._deploy_sh(script, version, ip=rigged.ip, log=log)
        self._sync_secrets(server)
        rigged.deploys.append(f"{version}: {'ok' if done.ok else done.why()}")
        if not done.ok:
            raise RuntimeError(f"deploy.sh {version}: {done.why()} (log: {log})")
        server.bot("stop")
        aside = server.reset_workshops()
        rigged.started = time.time()  # the old bot's last post is before, the new one's first after
        self.timeline.note(f"the bots' earlier records set aside on the server as {aside}")
        server.bot("start")
        wheel = self._deploy_sh(script, version, "--wheel", ip=rigged.ip, log=log)
        rigged.deploys.append(f"{version} --wheel: {'ok' if wheel.ok else wheel.why()}")
        if not wheel.ok:
            raise RuntimeError(f"deploy.sh --wheel {version}: {wheel.why()} (log: {log})")
        rigged.wheel = f"zulip_agent_bridge-{version[1:]}-py3-none-any.whl"
        self._sweep(server)  # what this run's tries that couldn't connect left

    def _running(self, server: Server, instance: str) -> str:
        """The release a server this run found runs, for an upgrade. A `current` that names
        none (a server an aborted run launched and never bootstrapped, or whose first deploy
        was cut), and a read that failed, stop the setup, each saying which it was (#1468): a
        bootstrap goes only on a server this run launched, never over one a cut deploy may
        still run from (#1464's third path). No key pair is deleted and nothing deployed
        before."""
        stop = "so the setup stops here: no key pair deleted, nothing deployed"
        fresh = "--fresh-server replaces the server"
        try:
            running = server.current()
        except NotRead as exc:
            raise NotRead(f"{exc}. What {instance} runs is unknown, {stop}. {fresh}") from None
        if running is None:
            raise RuntimeError(
                f"{instance} runs no release ({CURRENT} names none), and a bootstrap goes only on "
                f"a server this run launched, {stop}. {fresh}"
            )
        self.gate.note(f"the server runs {running}: an upgrade")
        return running

    def _sweep(self, server: Server) -> None:
        """deploy.sh's payload directories that a run which couldn't connect left in the
        server's /tmp (`Server.sweep_deploy_dirs`), removed at the next connection that
        succeeds: a bootstrap's holds the rig's etc/ and secrets/ (#804, review N2). None are
        removed while a deploy runs there (#1430): the Start-up says so, and this run's own
        deploy.sh then refuses by the same lock."""
        gone = server.sweep_deploy_dirs()
        if gone is None:
            self.timeline.note("a deploy is running on the server: its /tmp left as it is")
        elif gone:
            self.timeline.note(f"removed what deploy.sh left: {' '.join(gone)}")

    def _deploy_sh(self, script: Path, version: str, *flags: str, ip: str, log: Path) -> Deployed:
        """deploy.sh, run again DEPLOY_PAUSES_S later when it failed only because it never
        connected to the server (`release.connect_failed`): its `remote()` never retries a
        connect, and in a run that never connected, no step of its server half ran (#804, as
        #690 for push_config). Any other failure is returned at once. A run that copied its
        payload before a connect failed may leave it in /tmp, which `_sweep` removes."""
        pauses = list(DEPLOY_PAUSES_S)
        while True:
            began = self.timeline.mark()
            done = self.releases.deploy(script, version, *flags, out=self.out, log=log)
            cause = connect_failed(done.result, ip)
            if not cause:
                return done
            then = f"deploy.sh again in {pauses[0]:g} s" if pauses else "no tries left"
            took = self.timeline.clock() - began[0]
            what = " ".join(["deploy.sh", *flags, version])
            self.timeline.note(f"{what} failed after {took:.1f} s: {cause}; {then}", began)
            if not pauses:
                return done
            self.aws.sleep(pauses.pop(0))

    def _sync_etc(self, server: Server) -> None:
        """The rig's trust files on the server, where they differ (a new AMI, a new key): the
        bootstrap installs them, and deploy.sh only shows a difference after that."""
        for name in ETC_FILES:
            mine = (self.rig.etc / name).read_text(encoding="utf-8")
            if server.read(f"/etc/zab-admin/{name}") != mine and self.gate.write(
                f"ssh: install /etc/zab-admin/{name} from {self.rig.etc}"
            ):
                server.install_etc(name, mine)

    def _sync_secrets(self, server: Server) -> None:
        """The GitHub token and the provisioner's key, once Drew provides them (Q9): the
        bootstrap installed the placeholders, and only the bootstrap installs secrets.
        Compared by SHA-256 only; the bot restarts with the reset that follows. Each is read
        through `read_secret` (#519), and its text is held by no frame of this one."""
        for name in SYNCED:
            path = self.rig.secrets / name
            label = label_of(path, self.rig.dir)
            if server.secret_sha256(name) != read_secret(label, _sha256, path):
                if self.gate.write(f"ssh: install /etc/zab-admin/secrets/{name}"):
                    server.install_secret(name, read_secret(label, _utf8, path))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _utf8(path: Path) -> str:
    return path.read_bytes().decode("utf-8")
