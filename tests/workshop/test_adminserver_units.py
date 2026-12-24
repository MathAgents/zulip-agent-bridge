"""The admin server's users, units, IMDS rule and Caddyfile (docs/ADMIN.md §1.2, §1.3, §4.3;
issue #324). The checks that need systemd-analyze, systemd-sysusers, a user systemd manager,
nft, unshare or shellcheck skip where the tool is missing; the nftables ones also where nft
can't load an inet `reject` in a user namespace, but fail instead with `ZAB_REQUIRE_NFT=1`,
which CI sets (#785)."""

import functools
import io
import os
import pathlib
import pwd
import re
import shutil
import subprocess
import sys
import tarfile
import uuid

import archive_check
import collect_exports
import pytest

from . import usermanager
from .checker import instance_slice

SERVER = pathlib.Path(__file__).resolve().parents[2] / "workshop" / "adminserver"
UNITS = sorted(SERVER.glob("*.service"))
SOCKETS = sorted(SERVER.glob("*.socket"))
PATHS = sorted(SERVER.glob("*.path"))
CADDY = SERVER / "caddy.service.d" / "zab-admin.conf"
NFTABLES = SERVER / "nftables.service.d" / "zab-admin-imds.conf"
PYTHON = "/opt/zab-admin/current/.venv/bin/python"
LOAD = "/usr/sbin/nft -f /etc/zab-admin/imds.nft"
#: nftables.service's start/reload and stop: each flush and the rule in one transaction
FLUSH_AND_LOAD = "/usr/sbin/nft -f /etc/zab-admin/nftables-imds.nft"
FLUSH_STOP = "/usr/sbin/nft -f /etc/zab-admin/nftables-stop-imds.nft"
IMDS = "169.254.169.254 fd00:ec2::254"
#: §1.2: every unit's hardening. The IMDS loader and Caddy keep one capability each.
HARDENING = {
    "ProtectSystem": "strict",
    "ProtectHome": "true",
    "PrivateTmp": "true",
    "NoNewPrivileges": "true",
    "UMask": "0077",
}
CAPABILITIES = {
    "zab-admin-imds.service": "CAP_NET_ADMIN",
    "zab-admin.conf": "CAP_NET_BIND_SERVICE",
    # #418: read and delete the request in zab-admin's 0700 directory, give the key its group
    "zab-admin-config.service": "CAP_CHOWN CAP_DAC_OVERRIDE",
    # #569: read and delete the request in zab-admin's 0700 directory, as the config helper does
    "zab-admin-upgrade-plan.service": "CAP_DAC_OVERRIDE",
}
IMDS_USERS = {"root", "zab-admin", "zab-starter"}


def settings(path: pathlib.Path) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.startswith(("#", "[")):
            key, _, value = line.partition("=")
            found.setdefault(key, []).append(value)
    return found


def run(*argv: str, **options) -> subprocess.CompletedProcess:
    """A fixed argument list, the tool by its full path."""
    tool = shutil.which(argv[0])
    assert tool, argv[0]
    return subprocess.run([tool, *argv[1:]], capture_output=True, text=True, **options)  # noqa: S603


def users() -> set[str]:
    lines = (SERVER / "sysusers.conf").read_text().splitlines()
    return {line.split()[1] for line in lines if line.startswith("u ")}


def test_the_units_are_the_ones_of_section_1_2():
    assert [u.name for u in UNITS] == [
        "zab-admin-bot.service",
        "zab-admin-collector.service",
        "zab-admin-config.service",
        "zab-admin-imds.service",
        "zab-admin-restart.service",
        "zab-admin-starter.service",
        "zab-admin-upgrade-plan.service",
        "zab-admin-upgrade.service",
        "zab-archive-check@.service",
        "zab-console.service",
        "zab-waker.service",
    ]
    assert [s.name for s in SOCKETS] == ["zab-admin-starter.socket", "zab-archive-check.socket"]
    assert [p.name for p in PATHS] == [
        "zab-admin-config.path", "zab-admin-restart.path", "zab-admin-upgrade-plan.path",
        "zab-admin-upgrade.path",
    ]  # fmt: skip


#: The config helper's command (#437): the system interpreter deploy.sh builds the venv from,
#: never the venv's, which zab-build makes while third-party code runs (review of #438); without
#: site processing, so no `.pth` line runs as root; the release's src/ the only path beyond the
#: stdlib.
HELPER_PYTHON = "/usr/bin/python3"
HELPER_LAUNCH = (
    "import os, sys; sys.path.append(os.path.realpath('/opt/zab-admin/current/src')); "
    "from zab.admin.confighelper import main; sys.exit(main())"
)


def test_the_config_helper_starts_on_a_request_and_writes_only_its_paths():
    """#418, §2.9: the bot's request starts the root helper, which writes admin.toml, the key,
    the request's directory (to delete it) and its own state, and has no network. #437: the
    files root loads from /etc/zab-admin are read-only to it, the other secrets and the bot's
    state hidden (the deploy tests check these sets against what a bootstrap installs)."""
    watch = settings(SERVER / "zab-admin-config.path")
    assert watch["PathExists"] == ["/var/lib/zab-admin-config/requests/request.json"]
    assert watch["Unit"] == ["zab-admin-config.service"]
    helper = settings(SERVER / "zab-admin-config.service")
    assert helper["Type"] == ["oneshot"]
    assert helper["ExecStart"] == [f'{HELPER_PYTHON} -I -B -S -c "{HELPER_LAUNCH}"']
    deploy = (SERVER / "deploy.sh").read_text()
    assert re.search(rf"^  UV=\$OPT/uv/uv PYTHON={HELPER_PYTHON}$", deploy, re.M)  # the venvs'
    # no path the bot could swap (review of #421): requests/ lies in root's state directory
    assert helper["ReadWritePaths"] == ["/etc/zab-admin /var/lib/zab-admin-config"]
    assert "StateDirectory" not in helper  # tmpfiles.conf makes it, and requests/ inside
    read_only = [path for line in helper["ReadOnlyPaths"] for path in line.split()]
    etc = "/etc/zab-admin"
    assert read_only == [f"{etc}/{name}" for name in (
        "allowed_signers", "backup_recipients", "break-glass",  # the trust files
        "imds.nft", "nftables-imds.nft", "nftables-stop-imds.nft",  # what nftables loads
    )]  # fmt: skip
    assert helper["TemporaryFileSystem"] == [f"{etc}/secrets:ro"]  # every secret, hidden
    assert helper["BindPaths"] == [f"{etc}/secrets/bots"]  # but the bots' keys: the new one
    assert helper["InaccessiblePaths"] == ["-/var/lib/zab-admin"]  # the fleet key, ws/, …
    bot = settings(SERVER / "zab-admin-bot.service")
    requests = "-/var/lib/zab-admin-config/requests -/var/lib/zab-admin-upgrade/requests"
    requests += " -/var/lib/zab-files-request"  # !upgrade-files' (#993)
    assert bot["ReadWritePaths"] == [f"/var/lib/zab-admin {requests}"]
    assert helper["PrivateNetwork"] == ["true"] and helper["IPAddressDeny"] == ["any"]
    assert helper["RestrictAddressFamilies"] == ["none"]  # no socket at all (#896)
    assert helper["SystemCallFilter"] == [
        "@system-service",
        "~@aio:EPERM",
        "~socketpair:EPERM",
    ]  # nor io_uring, nor socketpair
    assert "Restart" not in helper  # a request's run, then nothing: it restarts no unit


UPGRADE_LAUNCH = (
    "import os, sys; sys.path.append(os.path.realpath('/opt/zab-admin/current/src')); "
    "from zab.admin.upgradehelper import main; sys.exit(main(['{}']))"
)


def test_the_upgrade_plan_helper_starts_on_a_request_in_its_sandbox():
    """#569, §1.6: `!upgrade-server`'s dry run starts the plan helper, which a deployer's request
    starts before any approval: it runs as the config helper does (the system interpreter, -I -B
    -S), writes only its own state, sees the deploy key and no other secret, nor the bot's state,
    and reaches the network (GitHub) but not IMDS."""
    watch = settings(SERVER / "zab-admin-upgrade-plan.path")
    assert watch["PathExists"] == ["/var/lib/zab-admin-upgrade/requests/plan.json"]
    assert watch["Unit"] == ["zab-admin-upgrade-plan.service"]
    plan = settings(SERVER / "zab-admin-upgrade-plan.service")
    assert plan["Type"] == ["oneshot"]
    assert plan["ExecStart"] == [f'{HELPER_PYTHON} -I -B -S -c "{UPGRADE_LAUNCH.format("plan")}"']
    assert plan["ReadWritePaths"] == ["/var/lib/zab-admin-upgrade"]  # requests/ is inside, root's
    assert plan["TemporaryFileSystem"] == ["/etc/zab-admin/secrets:ro"]
    assert plan["BindReadOnlyPaths"] == ["-/etc/zab-admin/secrets/release-key"]  # made by hand
    hidden = "-/var/lib/zab-admin -/var/lib/zab-console -/var/lib/caddy -/etc/ssh -/etc/shadow"
    assert plan["InaccessiblePaths"] == [f"{hidden} -/etc/gshadow"]
    assert plan["IPAddressDeny"] == [IMDS] and "PrivateNetwork" not in plan
    from zab.admin.upgradehelper import GIT_SECONDS, REVIEW_SECONDS

    # review of #893, B1: systemd never stops it before its own limits, so it always answers
    assert int(plan["TimeoutStartSec"][0]) >= GIT_SECONDS + REVIEW_SECONDS + 240
    assert plan["RestrictAddressFamilies"] == ["AF_INET AF_INET6"]  # no AF_UNIX (#896)
    assert plan["SystemCallFilter"] == [
        "@system-service",
        "~@aio:EPERM",
        "~socketpair:EPERM",
    ]  # nor io_uring, nor socketpair
    assert "Restart" not in plan and "StateDirectory" not in plan
    tmpfiles = (SERVER / "tmpfiles.conf").read_text()
    for line in ("/var/lib/zab-admin-upgrade 0755 root root",
                 "/var/lib/zab-admin-upgrade/requests 0700 zab-admin zab-admin",
                 "/var/lib/zab-admin-upgrade/results 0755 root root"):  # fmt: skip
        assert re.search(r"^d +" + r" +".join(map(re.escape, line.split())) + " ", tmpfiles, re.M)


#: The units that are the deploy itself, with root's system as `sudo bash deploy.sh --server`
#: over SSH has (#569): `test_every_unit_is_hardened` leaves them out, and the next test says
#: what they keep.
DEPLOYING = {"zab-admin-upgrade.service"}
#: Root's sandboxed units that may make an AF_UNIX socket: the IMDS loader, which runs nft on
#: root's own file at boot, and the bots' restart of the other units, one fixed `systemctl
#: try-restart`, whose purpose is PID 1's private socket (#1186). As root, such a socket reaches
#: PID 1's private one, the system bus and the starter's, and a socketpair()'s datagram end any
#: datagram socket by its path, which no read-only mount stops, so the helpers make none: neither
#: by socket(), nor socketpair(), nor io_uring, whose operations make one past
#: RestrictAddressFamilies (#896, review of #982, B1).
ROOT_UNIX = {"zab-admin-imds.service", "zab-admin-restart.service"}


def test_the_upgrade_apply_helper_is_the_deploy():
    """#569, §1.6: an approved `!upgrade-server`'s apply starts the apply helper, which runs the
    release's deploy.sh --server: it installs users, units, tmpfiles entries, Caddy's
    configuration and the release under /opt, so it has root's system and every capability,
    as the SSH path's root has. It keeps no new privileges, its own /tmp, no home directories,
    /usr and /boot read-only, UMask=0077, and a start timeout above deploy.sh's own limit."""
    watch = settings(SERVER / "zab-admin-upgrade.path")
    assert watch["PathExists"] == ["/var/lib/zab-admin-upgrade/requests/apply.json"]
    assert watch["Unit"] == ["zab-admin-upgrade.service"]
    apply = settings(SERVER / "zab-admin-upgrade.service")
    assert apply["Type"] == ["oneshot"]
    assert apply["ExecStart"] == [f'{HELPER_PYTHON} -I -B -S -c "{UPGRADE_LAUNCH.format("apply")}"']
    kept = {"NoNewPrivileges": "true", "PrivateTmp": "true", "ProtectHome": "true"}
    kept |= {"ProtectSystem": "true", "UMask": "0077"}
    assert {key: apply[key] for key in kept} == {key: [value] for key, value in kept.items()}
    assert "User" not in apply and "CapabilityBoundingSet" not in apply  # root, as over SSH
    from zab.admin.upgradehelper import DEPLOY_SECONDS, WHEEL_SECONDS

    # it writes its outcome before systemd would stop it: the wheel's run and the upgrade's (#569)
    assert int(apply["TimeoutStartSec"][0]) > WHEEL_SECONDS + DEPLOY_SECONDS + 60
    assert "Restart" not in apply


def test_the_bots_restart_of_the_others_is_one_fixed_command():
    """#1186, §1.9: the bot's rewrite of its request starts a oneshot that runs one fixed
    `systemctl try-restart` of the units that hold no plan, as `librestart` reads them back, and
    nothing else: no capability, no network, AF_UNIX alone (PID 1's private socket), neither
    io_uring nor socketpair. Root never reads the request, which tmpfiles makes, the bot's own."""
    from zab.admin.librestart import OTHERS, REQUEST

    watch = settings(SERVER / "zab-admin-restart.path")
    assert watch["PathChanged"] == [f"/var/lib/zab-admin/{REQUEST}"]
    assert watch["Unit"] == ["zab-admin-restart.service"] and len(watch) == 5  # and three more
    # needrestart.conf's condition, on both (Codex round 3 on #1211): nothing after a downgrade
    (dropped,) = re.findall(r"if -e '([^']+)';", (SERVER / "needrestart.conf").read_text())
    condition = [dropped]
    oneshot = settings(SERVER / "zab-admin-restart.service")
    assert watch["ConditionPathExists"] == oneshot["ConditionPathExists"] == condition
    assert oneshot["Type"] == ["oneshot"] and "Restart" not in oneshot
    assert oneshot["ExecStart"] == [f"/usr/bin/systemctl try-restart {' '.join(OTHERS)}"]
    assert "User" not in oneshot and oneshot["CapabilityBoundingSet"] == [""]
    assert not {"ReadWritePaths", "ExecStartPre", "ExecStartPost", "Environment"} & oneshot.keys()
    assert oneshot["PrivateNetwork"] == ["true"] and oneshot["IPAddressDeny"] == ["any"]
    assert oneshot["RestrictAddressFamilies"] == ["AF_UNIX"]
    assert oneshot["SystemCallFilter"] == ["@system-service", "~@aio:EPERM", "~socketpair:EPERM"]
    tmpfiles = (SERVER / "tmpfiles.conf").read_text()
    assert re.search(rf"^f +/var/lib/zab-admin/{REQUEST} +0600 +zab-admin +zab-admin +- *$",
                     tmpfiles, re.M)  # fmt: skip


@pytest.mark.skipif(not shutil.which("systemd-run"), reason="no systemd-run")
def test_the_restart_runs_under_its_units_filters(tmp_path):
    """#1186: the oneshot's own command, `systemctl try-restart`, under its unit's settings as a
    user manager applies them (`systemd-run --user`, its paths and capability bound left out),
    restarts a running unit of that manager: a new InvocationID. So its system call filter and
    socket families leave systemctl what it needs."""
    if usermanager.lacks():
        pytest.skip(usermanager.lacks())
    target = f"zab-test-target-{uuid.uuid4().hex[:12]}"
    run("systemd-run", "--user", f"--unit={target}", "/usr/bin/sleep", "300", check=True)
    show = ("systemctl", "--user", "show", "-p", "InvocationID", "--value", f"{target}.service")
    try:
        before = run(*show).stdout.strip()
        skipped = {
            "ExecStart",
            "Type",
            "CapabilityBoundingSet",
            "TimeoutStartSec",
            "Description",
            "ConditionPathExists",
        }  # the release's path, absent here
        props = []
        for key, values in settings(SERVER / "zab-admin-restart.service").items():
            for value in values if key not in skipped else ():
                props += ["-p", f"{key}={'read-only' if key == 'ProtectHome' else value}"]
        done = usermanager.run_transient(*props, "--", "/usr/bin/systemctl", "--user",
                                         "try-restart", f"{target}.service")  # fmt: skip
        assert done.returncode == 0, done.stderr
        assert run(*show).stdout.strip() not in ("", before)
    finally:
        usermanager.systemctl("stop", f"{target}.service")


#: needrestart 3.6's own steps (Ubuntu 24.04's /usr/sbin/needrestart): needrestart.conf's loop
#: over conf.d/*.conf, which evaluates each file in its scope, after a default `override_rc`;
#: then, for each service to restart in its automatic mode, the default (`!$nrconf{defno}`, 1)
#: and the first `override_rc` pattern that matches. It prints each service's choice, then the
#: keys of `%nrconf` and the number of `override_rc` patterns.
NEEDRESTART_LOOP = r"""
use strict;
use warnings;
our %nrconf = (override_rc => {qr(^dbus) => 0, qr(^network) => 0});
my $fn = shift @ARGV;
eval do { local(@ARGV, $/) = $fn; <> };
die "Error parsing $fn: $@" if($@);
foreach my $rc (@ARGV) {
    my $restart = 1;
    foreach my $re (keys %{$nrconf{override_rc}}) {
        next unless($rc =~ /$re/);
        $restart = $nrconf{override_rc}->{$re};
        last;
    }
    print "$rc $restart\n";
}
print join(",", sort keys %nrconf), " ", scalar(keys %{$nrconf{override_rc}}), "\n";
"""


@pytest.mark.skipif(not shutil.which("perl"), reason="no perl")
@pytest.mark.parametrize("running", [True, False], ids=["round", "downgraded"])
def test_needrestart_restarts_no_zab_unit_and_every_other_as_before(tmp_path, running):
    """#1186, §1.9: needrestart.conf, evaluated as needrestart evaluates a conf.d file, adds one
    `override_rc` pattern, 0 for every zab service (an archive check's instance and the files
    host's included), and sets nothing else: the defaults stay, and a service not zab's is
    restarted as before. Only while the running release has librestart.py: after a downgrade
    to one without it, nothing is added, and needrestart restarts the zab units again (the
    review of #1211, N1). The release's path, here a test's own."""
    from zab.admin.librestart import __file__ as module

    current = "/opt/zab-admin/current/src/zab/admin/librestart.py"
    assert pathlib.Path(module).as_posix().endswith(current.split("current/", 1)[1])  # its own path
    text = (SERVER / "needrestart.conf").read_text()
    assert text.count(f"if -e '{current}';") == 1
    stand_in = tmp_path / "librestart.py"
    if running:
        stand_in.write_text("")
    conf = tmp_path / "zab.conf"
    conf.write_text(text.replace(current, str(stand_in)))
    services = ["zab-admin-bot.service", "zab-waker.service", "zab-archive-check@3-1-0.service",
                "zab-files.service", "zab-files-update.service", "ssh.service",
                "dbus.service", "not-zab-admin.service", "zab-.service"]  # fmt: skip
    done = run("perl", "-e", NEEDRESTART_LOOP, str(conf), *services)
    assert done.returncode == 0 and done.stderr == "", done.stderr
    *choices, last = done.stdout.splitlines()
    zab = "0" if running else "1"
    assert dict(line.split() for line in choices) == {
        "zab-admin-bot.service": zab, "zab-waker.service": zab,
        "zab-archive-check@3-1-0.service": zab, "zab-files.service": zab,
        "zab-files-update.service": zab, "ssh.service": "1", "dbus.service": "0",
        "not-zab-admin.service": "1", "zab-.service": "1",
    }  # fmt: skip
    assert last == ("override_rc 3" if running else "override_rc 2")
    deploy = (SERVER / "deploy.sh").read_text()
    install = 'install -D -m 0644 "$src/needrestart.conf" "$PREFIX/etc/needrestart/conf.d/zab.conf"'
    # with the units, after the switch (Codex round 1 on #1211), never before it
    units = deploy.split("\ninstall_units() {", 1)[1].split("\n}\n", 1)[0]
    assert deploy.count(install) == 1 and f"  {install} || return 1" in units


@pytest.mark.parametrize(
    "path", [*(u for u in UNITS if u.name not in DEPLOYING), CADDY], ids=lambda p: p.name
)
def test_every_unit_is_hardened(path):
    found = settings(path)
    for key, value in HARDENING.items():
        assert found.get(key) == [value], key
    assert found["CapabilityBoundingSet"] == [CAPABILITIES.get(path.name, "")]
    assert "AmbientCapabilities" not in found or found["AmbientCapabilities"][-1] in (
        "",
        CAPABILITIES[path.name],
    )
    root = found.get("User", ["root"]) == ["root"] and path != CADDY  # Caddy's unit names its own
    if root and path.name not in ROOT_UNIX:  # #896
        (families,) = found["RestrictAddressFamilies"]
        assert "AF_UNIX" not in families.split() and not families.startswith("~"), families
        assert {"~@aio:EPERM", "~socketpair:EPERM"} <= set(found["SystemCallFilter"])


def test_who_runs_what_and_who_reaches_imds():
    """§1.2: only root, zab-admin and zab-starter reach IMDS. The console, Caddy and the waker
    can't, each by the rule and by its own IP filter; the archive check has no network at all,
    and a user of its own per instance (#374)."""
    run_as = {u.name: settings(u).get("User", ["root"])[0] for u in UNITS}
    assert run_as == {
        "zab-admin-bot.service": "zab-admin",
        "zab-admin-collector.service": "zab-admin",
        "zab-admin-config.service": "root",
        "zab-admin-imds.service": "root",
        "zab-admin-restart.service": "root",
        "zab-admin-starter.service": "zab-starter",
        "zab-admin-upgrade-plan.service": "root",
        "zab-admin-upgrade.service": "root",
        "zab-archive-check@.service": "zab-ac-%i",
        "zab-console.service": "zab-console",
        "zab-waker.service": "zab-waker",
    }
    dynamic = {u.name for u in UNITS if settings(u).get("DynamicUser") == ["yes"]}
    assert dynamic == {"zab-archive-check@.service"}
    assert {run_as[u.name] for u in UNITS if u.name not in dynamic} - {"root"} <= users()
    rule = (SERVER / "imds.nft").read_text()
    sets = re.findall(r"daddr (\S+) meta skuid != \{ ([^}]*) \} counter reject", rule)
    assert [a for a, _ in sets] == IMDS.split()
    assert all({u.strip(' "') for u in s.split(",")} == IMDS_USERS for _, s in sets)
    console = settings(SERVER / "zab-console.service")
    assert (console["IPAddressDeny"], console["IPAddressAllow"]) == (["any"], ["localhost"])
    assert settings(SERVER / "zab-waker.service")["IPAddressDeny"] == [IMDS]
    caddy = settings(CADDY)
    assert caddy["IPAddressDeny"] == [IMDS]
    assert caddy["Requires"] == caddy["After"] == ["zab-admin-imds.service"]
    loader = settings(SERVER / "zab-admin-imds.service")
    assert loader["ExecStart"] == [LOAD] and "ExecStop" not in loader  # stopping keeps it
    assert "PartOf" not in loader  # nftables.service's drop-in reloads the rule instead
    assert settings(NFTABLES) == {
        "ExecStart": ["", FLUSH_AND_LOAD],
        "ExecReload": ["", FLUSH_AND_LOAD],
        "ExecStop": ["", FLUSH_STOP],
    }
    assert nft_lines("nftables-imds.nft") == [
        'include "/etc/nftables.conf"',
        'include "/etc/zab-admin/imds.nft"',
    ]
    assert nft_lines("nftables-stop-imds.nft") == [
        "flush ruleset",
        'include "/etc/zab-admin/imds.nft"',
    ]


def nft_lines(name: str) -> list[str]:
    lines = (SERVER / name).read_text().splitlines()
    return [line for line in lines if line and not line.startswith("#")]


def test_the_bot_stops_its_own_scripts():
    """PR 10: systemd's SIGTERM goes to the bot alone, which stops each running script's process
    group and records the apply as interrupted; SIGKILL still reaches whatever is left."""
    bot = settings(SERVER / "zab-admin-bot.service")
    assert bot["KillMode"] == ["mixed"] and bot["Restart"] == ["always"]
    assert int(bot["TimeoutStopSec"][0]) >= 30  # the runner's stop takes ~10 s


def test_each_process_sees_only_its_directory():
    for name, own in (("zab-console", "console"), ("zab-waker", "waker")):
        found = settings(SERVER / f"{name}.service")
        assert found["TemporaryFileSystem"] == ["/var/lib/zab-admin:ro"]
        assert found["BindReadOnlyPaths"] == [f"/var/lib/zab-admin/{own}"]
        assert found["InaccessiblePaths"] == ["-/etc/zab-admin/secrets"]
    console = settings(SERVER / "zab-console.service")
    assert console["BindPaths"] == ["/var/lib/zab-admin/console/tokens"]
    assert "ReadWritePaths" not in console
    starter = settings(SERVER / "zab-admin-starter.service")
    assert starter["StateDirectory"] == ["zab-starter"]
    assert starter["InaccessiblePaths"] == ["-/var/lib/zab-admin -/etc/zab-admin/secrets"]
    assert not {"ReadWritePaths", "BindPaths", "BindReadOnlyPaths"} & set(starter)
    assert settings(SERVER / "zab-admin-collector.service")["ReadWritePaths"] == [
        "/var/lib/zab-admin/console /var/lib/zab-admin/collector"
    ]


def test_the_starter_is_no_key_holders_user():
    """A process may read another of its uid's files through /proc/<pid>/root, whatever its own
    mounts hide (review on #329), so the starter, which takes the waker's input, must not share
    a uid with any process that holds a key, nor with the waker or the console."""
    holders = {"zab-admin-bot.service", "zab-admin-collector.service"}
    run_as = {u.name: settings(u)["User"][0] for u in UNITS if "User" in settings(u)}
    starter = run_as.pop("zab-admin-starter.service")
    assert starter == "zab-starter" and starter not in run_as.values()
    assert {run_as[name] for name in holders} == {"zab-admin"}
    assert settings(SERVER / "zab-admin-starter.service")["Group"] == ["zab-starter"]
    assert "zab-starter" in users()


def test_the_waker_writes_only_its_state_and_reaches_the_socket():
    """connect() needs no writable mount, so the waker gets none outside its own state."""
    waker = settings(SERVER / "zab-waker.service")
    assert not {"ReadWritePaths", "BindPaths"} & set(waker)
    assert waker["LimitNOFILE"] == ["4096"]  # over 1,000 connections at 500 participants (#918)
    socket = settings(SERVER / "zab-admin-starter.socket")
    assert socket["ListenStream"] == ["/run/zab-admin-starter/start.sock"]
    assert (socket["SocketUser"], socket["SocketGroup"], socket["SocketMode"]) == (
        ["root"],
        ["zab-waker"],
        ["0660"],
    )
    assert socket["DirectoryMode"] == ["0755"]  # root's: the waker can create nothing there
    assert settings(SERVER / "zab-admin-starter.service")["Requires"] == [
        "zab-admin-starter.socket"
    ]


def test_the_caddyfile_proxies_to_the_console():
    caddyfile = (SERVER / "Caddyfile").read_text()
    assert "admin off" in caddyfile and "<CONSOLE_HOST> {" in caddyfile
    # Caddy, not the console, holds a slow client (the review of #496, R2-1): the whole body
    # read before the request is passed on (Caddy 2.6's `buffer_requests`; 2.6.2 refuses the
    # newer `request_buffers`), and 10 s for its headers and its body
    proxy = re.search(r"^\t\treverse_proxy 127\.0\.0\.1:8090 \{\n\t\t\tbuffer_requests\n\t\t\}$",
                      caddyfile, re.M)  # fmt: skip
    assert proxy and "request_buffers" not in caddyfile
    timeouts = re.search(r"^\tservers \{\n\t\ttimeouts \{\n\t\t\tread_header 10s\n"
                         r"\t\t\tread_body 10s\n\t\t\}\n\t\}$", caddyfile, re.M)  # fmt: skip
    assert timeouts and "max_size 16KB" in caddyfile


def test_the_caddyfile_serves_the_files_hosts_request_from_where_the_bot_writes_it():
    """#993: !upgrade-files' request, before the console's proxy, from the directory tmpfiles.d
    gives the bot and its unit lets it write, outside /var/lib/zab-admin, which Caddy can't
    reach; no-store."""
    caddyfile = (SERVER / "Caddyfile").read_text()
    start = caddyfile.index("handle /_zab/files-host/request.json {")
    assert start < caddyfile.index("reverse_proxy 127.0.0.1:8090")
    block = caddyfile[start : caddyfile.index("}", start)]
    assert "root * /var/lib/zab-files-request\n" in block and 'Cache-Control "no-store"' in block
    tmpfiles = (SERVER / "tmpfiles.conf").read_text().split()
    at = tmpfiles.index("/var/lib/zab-files-request")
    assert tmpfiles[at - 1 : at + 4] == ["d", "/var/lib/zab-files-request", "0755", "zab-admin",
                                         "zab-admin"]  # fmt: skip
    drop_in = (SERVER / "caddy.service.d" / "zab-admin.conf").read_text()
    assert "/var/lib/zab-files-request" not in drop_in  # Caddy reaches it


def test_tmpfiles_owners_exist_and_reader_directories_are_setgid():
    entries = [
        line.split()
        for line in (SERVER / "tmpfiles.conf").read_text().splitlines()
        if line and not line.startswith("#")
    ]
    known = users() | {"root", "-"}
    assert all(e[3] in known and e[4] in known for e in entries)
    modes = {e[1]: (e[0], e[2], e[3], e[4]) for e in entries if e[0] in "df"}
    assert modes["/var/lib/zab-admin"] == ("d", "0711", "zab-admin", "zab-admin")
    assert modes["/var/lib/zab-admin/console"] == ("d", "2750", "zab-admin", "zab-console")
    assert modes["/var/lib/zab-admin/console/tokens"] == ("d", "2770", "zab-admin", "zab-console")
    # the collector's own state (#489): the bot writes its !status reads there too
    assert modes["/var/lib/zab-admin/collector"] == ("d", "0700", "zab-admin", "zab-admin")
    assert modes["/var/lib/zab-admin/waker"] == ("d", "2750", "zab-admin", "zab-waker")
    # the waker's status file for the collector (PR 21): its state traversable, status/ setgid
    # zab-admin, the parent listed first and as the unit makes it, so systemd never re-chowns it
    assert modes["/var/lib/zab-waker"] == ("d", "0711", "zab-waker", "zab-waker")
    assert modes["/var/lib/zab-waker/status"] == ("d", "2750", "zab-waker", "zab-admin")
    paths = [e[1] for e in entries]
    assert paths.index("/var/lib/zab-waker") < paths.index("/var/lib/zab-waker/status")
    waker = settings(SERVER / "zab-waker.service")
    assert (waker["StateDirectory"], waker["StateDirectoryMode"]) == (["zab-waker"], ["0711"])
    assert " run --wait-for-config --config " in waker["ExecStart"][0]  # a fresh server idles
    # the starter's start log (#359), the same way: the bots' group reads it, and only the
    # starter writes it; the waker's user is in no group but its own (sysusers.conf)
    assert modes["/var/lib/zab-starter"] == ("d", "0711", "zab-starter", "zab-starter")
    assert modes["/var/lib/zab-starter/log"] == ("d", "2750", "zab-starter", "zab-admin")
    assert paths.index("/var/lib/zab-starter") < paths.index("/var/lib/zab-starter/log")
    starter = settings(SERVER / "zab-admin-starter.service")
    assert (starter["StateDirectory"], starter["StateDirectoryMode"]) == (["zab-starter"], ["0711"])
    lines = (SERVER / "sysusers.conf").read_text().splitlines()
    assert not [line for line in lines if line.split()[:1] in (["m"], ["g"])]
    assert modes["/etc/zab-admin/secrets"] == ("d", "0750", "root", "zab-admin")
    assert modes["/etc/zab-admin/secrets/bots"] == ("d", "0750", "root", "zab-admin")
    # roster_import.py --retired fails closed on a missing file (#317); `f` never truncates
    assert modes["/var/lib/zab-admin/retired-slugs.txt"] == ("f", "0600", "zab-admin", "zab-admin")
    # !new-workshop's request: the bot's alone, in the root helper's state (#418, #421)
    assert modes["/var/lib/zab-admin-config"] == ("d", "0755", "root", "root")
    assert modes["/var/lib/zab-admin-config/requests"] == ("d", "0700", "zab-admin", "zab-admin")
    assert paths.index("/var/lib/zab-admin-config") < paths.index(
        "/var/lib/zab-admin-config/requests"
    )
    assert ["h", "/var/lib/zab-admin/audit.jsonl", "-", "-", "-", "-", "+a"] in entries


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="no systemd-analyze")
def test_systemd_analyze_verify(tmp_path):
    """Each unit, with the drop-ins on stand-ins for Caddy's and nftables' units, verifies
    without a warning. Executables that exist only on the server become ones that exist here."""
    true = shutil.which("true")
    for unit in [*UNITS, *SOCKETS, *PATHS]:
        text = unit.read_text().replace(PYTHON, sys.executable)
        (tmp_path / unit.name).write_text(text.replace("/usr/sbin/nft", true))
    for drop_in in (CADDY, NFTABLES):
        stand_in = drop_in.parent.name.removesuffix(".d")
        (tmp_path / stand_in).write_text(
            f"[Unit]\nDescription=stand-in\n[Service]\nType=oneshot\nExecStart={true}\n"
        )
        (tmp_path / drop_in.parent.name).mkdir()
        text = drop_in.read_text().replace("/usr/sbin/nft", true)
        (tmp_path / drop_in.parent.name / drop_in.name).write_text(text)
    units = sorted(str(p) for p in tmp_path.iterdir() if p.is_file())
    result = run("systemd-analyze", "verify", "--man=no", *units)
    ours = [line for line in result.stderr.splitlines() if str(tmp_path) in line]
    assert result.returncode == 0 and not ours, result.stderr


def _user_manager() -> bool:
    if not (shutil.which("systemctl") and os.environ.get("XDG_RUNTIME_DIR")):
        return False
    return run("systemctl", "--user", "show-environment").returncode == 0


@pytest.mark.skipif(not _user_manager(), reason="no user systemd manager")
def test_nftables_start_reload_restart_and_stop_run_only_ours(tmp_path):
    """The drop-in on a user unit shaped like Ubuntu's nftables.service, whose own commands each
    flush alone (they write `flush`). Ours flush and load in one (`flush+imds`), or, to stop,
    keep the rule alone (`imds`). Every action must run ours and none of the stock commands."""
    state = tmp_path / "ruleset"
    write = lambda text: f"/bin/sh -c 'echo {text} >> {state}'"  # noqa: E731
    name = f"zab-test-{uuid.uuid4().hex[:12]}-nftables.service"
    units = pathlib.Path(os.environ["XDG_RUNTIME_DIR"]) / "systemd" / "user"
    unit, drop_ins = units / name, units / f"{name}.d"
    units.mkdir(parents=True, exist_ok=True)
    flush = write("flush")
    unit.write_text(
        "[Unit]\nDescription=zab test: nftables.service's shape\n[Service]\nType=oneshot\n"
        f"RemainAfterExit=yes\nExecStart={flush}\nExecReload={flush}\nExecStop={flush}\n"
    )
    drop_ins.mkdir()
    ours = NFTABLES.read_text().replace(FLUSH_AND_LOAD, write("flush+imds"))
    (drop_ins / NFTABLES.name).write_text(ours.replace(FLUSH_STOP, write("imds")))
    try:
        usermanager.systemctl("daemon-reload", check=True)
        for action, want in (
            ("start", ["flush+imds"]),
            ("reload", ["flush+imds"]),
            ("restart", ["imds", "flush+imds"]),
            ("stop", ["imds"]),
        ):
            state.write_text("")
            usermanager.systemctl(action, name, check=True, timeout=30)
            assert state.read_text().split() == want, action
    finally:
        usermanager.systemctl("stop", name)
        shutil.rmtree(drop_ins, ignore_errors=True)
        unit.unlink(missing_ok=True)
        usermanager.systemctl("daemon-reload")


@pytest.mark.skipif(not shutil.which("systemd-sysusers"), reason="no systemd-sysusers")
def test_sysusers_and_tmpfiles_parse(tmp_path, monkeypatch):
    (tmp_path / "etc").mkdir()
    run("systemd-sysusers", f"--root={tmp_path}", str(SERVER / "sysusers.conf"), check=True)
    assert {line.split(":")[0] for line in (tmp_path / "etc/passwd").read_text().splitlines()} == (
        users()
    )
    result = run(
        "systemd-tmpfiles", f"--root={tmp_path}", "--create", str(SERVER / "tmpfiles.conf")
    )
    # Unprivileged, only the chown and the chattr fail; any parse error or unknown user shows.
    if os.geteuid() != 0:
        errors = [line for line in result.stderr.splitlines() if line]
        assert errors and all("Operation not permitted" in line for line in errors), errors
    else:
        assert result.returncode == 0, result.stderr
    assert (tmp_path / "var/lib/zab-admin/console/tokens").is_dir()
    assert (tmp_path / "var/lib/zab-admin/retired-slugs.txt").read_text() == ""
    assert (tmp_path / "var/lib/zab-waker/status").is_dir()
    assert (tmp_path / "var/lib/zab-starter/log").is_dir()
    # the waker's bootstrap config: starter mode with no workshop, which the waker idles on
    from zab.waker import __main__ as waker

    config = tmp_path / "var/lib/zab-admin/waker/config.toml"
    info = config.stat()
    monkeypatch.setattr(waker.pwd, "getpwnam", lambda _: type("U", (), {"pw_uid": info.st_uid}))
    monkeypatch.setattr(waker.grp, "getgrnam", lambda _: type("G", (), {"gr_gid": info.st_gid}))
    loaded, entries = waker.load(config)
    assert (loaded["starter"], loaded["fleets"], entries) == (
        "/run/zab-admin-starter/start.sock",
        [],
        [],
    )
    assert loaded["status_file"] == "/var/lib/zab-waker/status/waker.json"


#: What an IPv6 case does first in its namespace (`NFT_PROBE`), and so `_ipv6_unusable` too
IPV6_ADDR = ("ip", "-6", "addr", "add", "fd00:ec2::254/128", "dev", "lo", "nodad")
NFT_PROBE = f"""
import socket, subprocess, sys
rule, ip = sys.argv[1], sys.argv[2]
run = lambda *a: subprocess.run(a, check=True)
run("ip", "link", "set", "lo", "up")
if ":" in ip:  # the family under test alone: a host without IPv6 runs the IPv4 cases (#805)
    run(*{IPV6_ADDR!r})
else:
    run("ip", "addr", "add", "169.254.169.254/32", "dev", "lo")
server = socket.socket(socket.AF_INET6 if ":" in ip else socket.AF_INET)
server.bind((ip, 80)); server.listen()
run("nft", "-f", rule)
try:
    socket.create_connection((ip, 80), timeout=5).close()
    print("open")
except ConnectionRefusedError:
    print("refused")
"""


#: The shipped rule's kinds of match and verdict, in a table of its own: an `ip` and an `ip6`
#: line, each with a set of two users (nft makes a real set of two, where it folds one into a
#: comparison; numbers, so that no name is looked up), a counter and a `reject` (#805). An
#: `inet` table's `reject` needs the kernel module nft_reject_inet: on a host where the
#: namespace's nft doesn't get it, the rule fails at its `reject` with ENOENT (#785).
NFT_REJECT = """table inet zab_probe {
\tchain output {
\t\ttype filter hook output priority filter; policy accept;
\t\tip daddr 169.254.169.254 meta skuid != { 0, 1 } counter reject
\t\tip6 daddr fd00:ec2::254 meta skuid != { 0, 1 } counter reject
\t}
}
"""
NO_REJECT = (
    "nft can't load an inet `reject` rule in an unprivileged network namespace ({error}). "
    "That `reject` needs the kernel module nft_reject_inet: loading it on the host "
    "(`sudo modprobe nft_reject_inet`) may let these tests run here. CI runs them (#785)"
)


def _nft_unusable(run=run, which=shutil.which) -> str:
    """Why the rule's tests can't run nft here, or "" (#785): a tool missing, no unprivileged
    network namespace, or one in which nft can't load `NFT_REJECT`."""
    if missing := [tool for tool in ("nft", "unshare", "ip") if not which(tool)]:
        return "no " + ", ".join(missing)
    if (listed := run("unshare", "-rn", "nft", "list", "ruleset")).returncode:
        return f"no unprivileged network namespace for nft ({_said(listed)})"
    loaded = run("unshare", "-rn", "nft", "-f", "-", input=NFT_REJECT)
    return NO_REJECT.format(error=_said(loaded)) if loaded.returncode else ""


def _ipv6_unusable(run=run) -> str:
    """Why the IPv6 cases can't run here, or "" (#805): the address they add, refused in a new
    network namespace, as on a host booted with IPv6 disabled (`ipv6.disable=1`). The probe of
    `_nft_unusable` passes there, and the IPv4 cases run."""
    added = run("unshare", "-rn", *IPV6_ADDR)
    if not added.returncode:
        return ""
    return f"no IPv6 in a network namespace here ({_said(added)}). CI runs these tests (#805)"


def _said(result: subprocess.CompletedProcess) -> str:
    """A failed command's error, for a skip's reason: what follows nft's `Error: `, without
    its file and position, else the first line of its stderr, else its exit code."""
    lines = result.stderr.splitlines()
    error = next((x.split("Error: ", 1)[1] for x in lines if "Error: " in x), None)
    return (error or (lines or [f"exit {result.returncode}"])[0]).strip()


def need_nft(why: str, required: bool) -> None:
    """Skip a test that runs nft where it can't run (`why`), as the other tests do for a tool
    that is missing, but fail it where it must run: `ZAB_REQUIRE_NFT=1`, which CI sets (#785)."""
    if why and required:
        pytest.fail(f"ZAB_REQUIRE_NFT=1, but {why}", pytrace=False)
    if why:
        pytest.skip(why)


@functools.cache
def _nft_here() -> str:
    return _nft_unusable()


@functools.cache
def _ipv6_here() -> str:
    return _ipv6_unusable()


def _required() -> bool:
    return os.environ.get("ZAB_REQUIRE_NFT") == "1"


@pytest.fixture
def nft() -> None:
    need_nft(_nft_here(), _required())


def fake_run(listed: int, loaded: int, stderr: str = ""):
    """A `run` whose `nft list ruleset` and `nft -f -` exit with these codes; its calls."""
    calls = []

    def fake(*argv, **options):
        calls.append((argv, options))
        code = loaded if argv[-2:] == ("-f", "-") else listed
        return subprocess.CompletedProcess(argv, code, "", stderr if code else "")

    return fake, calls


#: nft's error for the shipped rule on a host without nft_reject_inet (#785: kernel 7.2.6,
#: nftables 1.0.9), its first line as printed there
ENOENT = "imds.nft:17:81-86: Error: Could not process rule: No such file or directory\n"
EPERM = "unshare: unshare failed: Operation not permitted\n"  # a made-up refusal


def test_without_an_inet_reject_the_nftables_tests_skip_but_not_on_ci():
    """#785: the probe's decision, with its result injected. A namespace where the table with
    a `reject` doesn't load skips the tests, naming the module; with `ZAB_REQUIRE_NFT=1` it
    fails them instead. Where it loads, they run."""
    fake, calls = fake_run(0, 1, ENOENT)
    why = _nft_unusable(fake, which=lambda tool: f"/usr/bin/{tool}")
    assert why == NO_REJECT.format(error="Could not process rule: No such file or directory")
    assert "sudo modprobe nft_reject_inet" in why and "CI runs them" in why
    (_, (argv, options)) = calls
    assert argv == ("unshare", "-rn", "nft", "-f", "-") and options == {"input": NFT_REJECT}
    rules = [line.strip() for line in NFT_REJECT.splitlines() if "daddr" in line]
    assert NFT_REJECT.startswith("table inet ") and [r.split()[0] for r in rules] == ["ip", "ip6"]
    assert all(r.endswith("meta skuid != { 0, 1 } counter reject") for r in rules)
    with pytest.raises(pytest.skip.Exception, match="nft_reject_inet"):
        need_nft(why, required=False)
    with pytest.raises(pytest.fail.Exception, match=r"^ZAB_REQUIRE_NFT=1, but nft can't load"):
        need_nft(why, required=True)
    fake, calls = fake_run(0, 0)
    assert _nft_unusable(fake, which=lambda tool: f"/usr/bin/{tool}") == "" and len(calls) == 2
    need_nft("", required=True)  # runs


@pytest.mark.parametrize(
    ("which", "listed", "why"),
    [
        (lambda tool: None if tool == "ip" else tool, 0, "no ip"),
        (lambda tool: tool, 1, f"no unprivileged network namespace for nft ({EPERM.strip()})"),
    ],
)
def test_the_nft_probe_stops_at_the_first_lack(which, listed, why):
    fake, calls = fake_run(listed, 0, EPERM)
    assert _nft_unusable(fake, which=which) == why
    assert all(argv[-2:] != ("-f", "-") for argv, _ in calls)  # no table loaded


def test_without_ipv6_the_ipv6_cases_skip_but_not_on_ci():
    """#805: on a host without IPv6, the IPv6 cases skip with the reason, or fail with
    `ZAB_REQUIRE_NFT=1`; the probe adds the very address they add."""
    calls = []

    def refused(*argv, **_):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 2, "", "RTNETLINK answers: a made-up refusal\n")

    why = _ipv6_unusable(refused)
    assert why == (
        "no IPv6 in a network namespace here (RTNETLINK answers: a made-up refusal). "
        "CI runs these tests (#805)"
    )
    assert calls == [("unshare", "-rn", *IPV6_ADDR)] and f"run(*{IPV6_ADDR!r})" in NFT_PROBE
    with pytest.raises(pytest.skip.Exception, match=r"^no IPv6"):
        need_nft(why, required=False)
    with pytest.raises(pytest.fail.Exception, match=r"^ZAB_REQUIRE_NFT=1, but no IPv6"):
        need_nft(why, required=True)
    assert _ipv6_unusable(lambda *argv, **_: subprocess.CompletedProcess(argv, 0, "", "")) == ""


@pytest.mark.usefixtures("nft")
@pytest.mark.parametrize("ip", IMDS.split())
@pytest.mark.parametrize(("allowed", "want"), [("root", "open"), ("bin", "refused")])
def test_the_imds_rule_refuses_other_users(tmp_path, ip, allowed, want):
    """In a private network namespace, where this test is root: the rule as shipped, with
    zab-admin swapped for a user that exists here, lets root through, and refuses it once root
    is swapped out of the set too. The IPv6 cases need IPv6 (#805)."""
    if ":" in ip:
        need_nft(_ipv6_here(), _required())
    rule = (
        (SERVER / "imds.nft")
        .read_text()
        .replace('"zab-admin"', '"nobody"')
        .replace('"zab-starter"', '"daemon"')
    )
    (tmp_path / "imds.nft").write_text(rule.replace('"root"', f'"{allowed}"'))
    rule_file = str(tmp_path / "imds.nft")
    result = run("unshare", "-rn", sys.executable, "-c", NFT_PROBE, rule_file, ip, timeout=30)
    assert result.stdout.strip() == want, result.stderr


TRANSACTIONS = """
import pathlib, subprocess, sys
d = pathlib.Path(sys.argv[1])
nft = lambda f: subprocess.run(["nft", "-f", str(d / f)], capture_output=True).returncode
tables = lambda: subprocess.run(["nft", "list", "tables"], capture_output=True, text=True).stdout
for step, f in (("boot", "imds.nft"), ("start", "start.nft"), ("reload", "start.nft"),
                ("stop", "stop.nft"), ("start", "start.nft"), ("broken", "start.nft")):
    if step == "broken":
        (d / "nftables.conf").write_text((d / "nftables.conf").read_text() + "garbage {")
    print(step, nft(f), " ".join(tables().split()))
"""


@pytest.mark.usefixtures("nft")
def test_each_nftables_transaction_keeps_the_rule(tmp_path):
    """The two files nftables.service now loads, with their includes pointed here, and a stand-in
    for /etc/nftables.conf that flushes and adds its own table: start and reload keep both
    tables, stop keeps ours alone, and a broken nftables.conf is refused whole, ours kept."""
    rule = (
        (SERVER / "imds.nft")
        .read_text()
        .replace('"zab-admin"', '"nobody"')
        .replace('"zab-starter"', '"daemon"')
    )
    (tmp_path / "imds.nft").write_text(rule)
    (tmp_path / "nftables.conf").write_text(
        "flush ruleset\ntable inet filter {\n"
        " chain input { type filter hook input priority 0; }\n}\n"
    )
    for name, out in (("nftables-imds.nft", "start.nft"), ("nftables-stop-imds.nft", "stop.nft")):
        text = (
            (SERVER / name)
            .read_text()
            .replace("/etc/nftables.conf", str(tmp_path / "nftables.conf"))
        )
        (tmp_path / out).write_text(
            text.replace("/etc/zab-admin/imds.nft", str(tmp_path / "imds.nft"))
        )
    result = run("unshare", "-rn", sys.executable, "-c", TRANSACTIONS, str(tmp_path), timeout=30)
    both, ours = "table inet filter table inet zab_imds", "table inet zab_imds"
    assert result.stdout.splitlines() == [
        f"boot 0 {ours}",
        f"start 0 {both}",
        f"reload 0 {both}",
        f"stop 0 {ours}",
        f"start 0 {both}",
        f"broken 1 {both}",
    ], result.stderr


@pytest.mark.skipif(not shutil.which("shellcheck"), reason="no shellcheck")
@pytest.mark.parametrize("script", sorted(SERVER.rglob("*.sh")), ids=lambda p: p.name)
def test_shellcheck(script):
    result = run("shellcheck", str(script))
    assert result.returncode == 0, result.stdout + result.stderr


# ---------------------------------------------------------- #374: the archive check's sandbox

CHECK, CHECK_SOCKET = SERVER / "zab-archive-check@.service", SERVER / "zab-archive-check.socket"
CHECKER = "/opt/zab-admin/current/workshop/admin/archive_check.py"


def test_the_archive_check_is_a_sandbox_per_connection():
    """#374: an instance per connection, as a user of its own, with no network, no access to
    the server's keys or state, nothing writable, and archive_check.py's own limits."""
    socket = settings(CHECK_SOCKET)
    assert socket["ListenStream"] == [collect_exports.CHECKER_SOCKET]
    assert (socket["SocketUser"], socket["SocketGroup"], socket["SocketMode"]) == (
        ["root"],
        ["zab-admin"],
        ["0660"],
    )
    assert socket["DirectoryMode"] == ["0755"] and socket["Accept"] == ["yes"]
    unit = settings(CHECK)
    assert unit["ExecStart"] == [f"{PYTHON} -I -S -B {CHECKER} serve --peer zab-admin"]
    assert (unit["DynamicUser"], unit["User"]) == (["yes"], ["zab-ac-%i"])
    assert unit["PrivateNetwork"] == ["true"] and unit["IPAddressDeny"] == ["any"]
    assert unit["RestrictAddressFamilies"] == ["none"]
    hidden = {"-/etc/zab-admin", "-/var/lib/zab-admin", "-/dev/shm", "-/run/dbus"}
    hidden |= {"-/run/systemd/resolve", "-/run/systemd/userdb", "-/run/zab-admin-starter"}
    assert hidden <= set(" ".join(unit["InaccessiblePaths"]).split())
    assert unit["ReadOnlyPaths"] == ["/tmp /var/tmp"]  # noqa: S108 - PrivateTmp's, read-only
    writable = {"ReadWritePaths", "BindPaths", "StateDirectory", "RuntimeDirectory"}
    assert not (writable | {"CacheDirectory", "LogsDirectory"}) & set(unit)
    assert unit["LimitAS"] == unit["MemoryMax"] == [f"{archive_check.MEMORY >> 20}M"]
    assert unit["LimitCPU"] == [str(archive_check.CPU_SECONDS)]
    assert unit["LimitNOFILE"] == [str(archive_check.OPEN_FILES)]
    assert unit["LimitFSIZE"] == unit["LimitCORE"] == ["0"]
    assert unit["CPUQuota"] == ["100%"]
    assert float(unit["RuntimeMaxSec"][0]) > collect_exports.CHECK_TIMEOUT
    filters = unit["SystemCallFilter"]
    assert filters[0] == "@system-service" and all(f.startswith("~") for f in filters[1:])
    denied = set(" ".join(filters[1:]).replace("~", "").split())
    assert {"@privileged", "@process", "@debug", "socket", "connect", "process_vm_readv"} <= denied
    assert {"@aio", "userfaultfd"} <= denied  # io_uring, past the socket ban (review of #384)
    socket = settings(CHECK_SOCKET)
    assert socket["MaxConnections"] == [str(collect_exports.MAX_CHECKS)]
    bot = settings(SERVER / "zab-admin-bot.service")
    assert "zab-archive-check.socket" in bot["Wants"][0].split()
    assert "zab-archive-check.socket" in bot["After"][0].split()


def _offline_security() -> bool:
    if not shutil.which("systemd-analyze"):
        return False
    return "--offline" in run("systemd-analyze", "--help").stdout


@pytest.mark.skipif(not _offline_security(), reason="no systemd-analyze security --offline")
def test_the_archive_checks_exposure_is_at_most_one(tmp_path):
    """`systemd-analyze security`, offline, on an instance: 0.4, "SAFE", on systemd 255. What
    remains is PrivateUsers= (it would show zab-admin to SO_PEERCRED as nobody), the host's root
    directory and the RTC device. At most 1.0, so that a lost setting shows."""
    (tmp_path / CHECK.name).write_text(CHECK.read_text().replace(PYTHON, sys.executable))
    (tmp_path / CHECK_SOCKET.name).write_text(CHECK_SOCKET.read_text())
    instance = str(tmp_path / "zab-archive-check@0-1234-998.service")
    args = ("security", "--offline=true", "--threshold=10", "--no-pager", instance)
    result = run("systemd-analyze", *args)
    exposure = re.search(r"Overall exposure level for \S+: (\d+\.\d+)", result.stdout)
    assert exposure and float(exposure[1]) <= 1.0, result.stdout[-3000:] + result.stderr
    assert result.returncode == 0, result.stderr


#: An instance in the checker's place, under the unit's sandbox: it answers, as its refusal,
#: what each attempt got (an errno's name, or "allowed").
PROBE = """
import errno, os, socket
def tried(call):
    try:
        call()
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))
    return "allowed"
def fork():
    if os.fork() == 0:
        os._exit(0)
def write(path):
    with open(path, "wb") as file:
        file.write(b"x")
def io_uring():  # io_uring_setup (425 on x86_64 and aarch64): sockets without socket()
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.syscall(425, 1, ctypes.create_string_buffer(120)) < 0:
        raise OSError(ctypes.get_errno(), "io_uring_setup")
seen = [
    tried(lambda: socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)),
    tried(lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM)),
    tried(fork),
    tried(lambda: write("/tmp/zab-probe")),
    tried(lambda: write("/var/tmp/zab-probe")),
    tried(lambda: write("/dev/shm/zab-probe")),
    tried(io_uring),
    tried(lambda: os.stat("/run/dbus/system_bus_socket")),
]
text = " ".join(seen).encode()
os.write(3, b"R" + len(text).to_bytes(4, "big") + text)
"""


def user_mode_service() -> list[str]:
    """The [Service] settings of zab-archive-check@.service as a user manager can run them: no
    DynamicUser or User (PrivateUsers instead, which a user manager needs for the namespaces),
    and ProtectHome=read-only, so that a checkout under /home is reachable."""
    lines = CHECK.read_text().split("[Service]\n", 1)[1].splitlines()
    kept = [
        line.replace("ProtectHome=true", "ProtectHome=read-only")
        for line in lines
        if line and not line.startswith(("#", "DynamicUser=", "User=", "ExecStart="))
    ]
    return [*kept, "PrivateUsers=yes"]


#: What the unit asks of the kernel that a user manager may not give: namespaces, mounts and
#: filters, each on /bin/true. A fixed list, never the unit's own settings, so that a unit that
#: runs nothing fails the test, not skips it (the review of #384).
FEATURES = [
    *("PrivateTmp=yes", "PrivateDevices=yes", "PrivateNetwork=yes", "PrivateIPC=yes"),
    *("ProtectSystem=strict", "ProtectHome=read-only", "ProtectProc=invisible", "ProcSubset=pid"),
    *("ProtectKernelTunables=yes", "ProtectKernelModules=yes", "ProtectKernelLogs=yes"),
    *("ProtectControlGroups=yes", "ProtectClock=yes", "ProtectHostname=yes"),
    *("RestrictNamespaces=yes", "LockPersonality=yes", "MemoryDenyWriteExecute=yes"),
    *("RestrictRealtime=yes", "SystemCallArchitectures=native", "SystemCallFilter=@system-service"),
    *("InaccessiblePaths=-/run", "ReadOnlyPaths=/tmp", "BindReadOnlyPaths=/usr"),
]


def _true_runs(*cases: tuple[str, ...]) -> list[bool]:
    """Whether this user manager runs /bin/true with PrivateUsers and each case's settings, a
    unit for each: all loaded by one `daemon-reload`, which takes up to a second (#473)."""
    units = pathlib.Path(os.environ["XDG_RUNTIME_DIR"]) / "systemd" / "user"
    units.mkdir(parents=True, exist_ok=True)
    names = [f"zab-test-{uuid.uuid4().hex[:12]}-precheck.service" for _ in cases]
    for name, settings in zip(names, cases, strict=True):
        lines = ["[Service]", "Type=oneshot", "ExecStart=/bin/true", "PrivateUsers=yes", *settings]
        (units / name).write_text("\n".join(lines) + "\n")
    try:
        usermanager.systemctl("daemon-reload", check=True)
        return [usermanager.systemctl("start", n, timeout=60).returncode == 0 for n in names]
    finally:
        for name in names:
            usermanager.systemctl("reset-failed", name)
            (units / name).unlink(missing_ok=True)
        usermanager.systemctl("daemon-reload")


@functools.cache
def _no_sandbox_here() -> str:
    """Why this user manager can't build the unit's sandbox at all, or "": then the checker's
    test under the unit proves nothing, and is skipped with the features it lacks. (GitHub's
    Ubuntu 24.04 runners restrict unprivileged user namespaces.)"""
    if not _user_manager():
        return "no user systemd manager"
    if _true_runs(tuple(FEATURES)) == [True]:
        return ""
    if _true_runs(()) == [False]:
        return "this user manager can't make a user namespace (PrivateUsers=yes)"
    ran = _true_runs(*((feature,) for feature in FEATURES))
    lacking = [feature for feature, ok in zip(FEATURES, ran, strict=True) if not ok]
    return "this user manager can't build: " + (" ".join(lacking) or "all of them at once")


@pytest.mark.parametrize("what", ["re-pack", "probe"])
def test_the_archive_check_runs_in_its_sandbox(tmp_path, what):
    """The units as shipped, under this user's systemd manager, but for what only PID 1 can do:
    no DynamicUser or socket owner (PrivateUsers instead, which a user manager needs for the
    namespaces), and this checkout, under /home, readable (ProtectHome=read-only). A re-pack
    runs under the system call filter, RestrictAddressFamilies=none, MemoryDenyWriteExecute
    and the limits; a probe in the checker's place makes no socket, no process, no file."""
    if why := _no_sandbox_here():
        pytest.skip(why)
    name = f"zab-test-{uuid.uuid4().hex[:12]}-check"
    runtime = pathlib.Path(os.environ["XDG_RUNTIME_DIR"])
    units, here = runtime / "systemd" / "user", runtime / name
    units.mkdir(parents=True, exist_ok=True)
    here.mkdir()
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "probe.py").write_text(PROBE)
    me = pwd.getpwuid(os.getuid()).pw_name
    python = os.path.realpath(sys.executable)
    command = f"{python} -I -S -B {archive_check.__file__} serve --peer {me}"
    if what == "probe":
        command = f"{python} -I -S -B {probe / 'probe.py'}"
    # this checkout and interpreter may be under /tmp, which PrivateTmp hides, or /run: bound
    # read-only into the unit, in the tests only, so that they run from anywhere
    shown = [os.path.realpath(sys.base_prefix), str(pathlib.Path(archive_check.__file__).parent)]
    bind = "BindReadOnlyPaths=" + " ".join([*shown, str(probe)])
    unit = CHECK.read_text().split("[Service]\n", 1)[0].replace("zab-archive-check", name)
    service = "\n".join(
        [unit + "[Service]", f"ExecStart={command}", *user_mode_service(), bind, ""]
    )
    socket = CHECK_SOCKET.read_text().replace(collect_exports.CHECKER_SOCKET, str(here / "s"))
    socket = "\n".join(
        line for line in socket.splitlines() if not line.startswith(("SocketUser", "SocketGroup"))
    )
    (units / f"{name}@.service").write_text(service)
    (units / f"{name}.socket").write_text(socket.replace("SocketMode=0660", "SocketMode=0600"))
    source = tmp_path / "x.tar.gz"
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for member, body in (("work/a.md", b"alpha"), ("work/noise", os.urandom(3 << 20))):
            info = tarfile.TarInfo(member)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    source.write_bytes(data.getvalue())
    try:
        usermanager.systemctl("daemon-reload", check=True)
        usermanager.systemctl("start", f"{name}.socket", check=True)
        with source.open("rb") as archive, (tmp_path / "new.tar.gz").open("wb") as dest:
            got = collect_exports.repack_file(archive, dest, checker=str(here / "s"))
        journal = run("journalctl", "--user", "--no-pager", "-o", "cat", "-u", f"{name}@*").stdout
    finally:
        usermanager.systemctl("stop", f"{name}.socket", instance_slice(name))
        (units / f"{name}@.service").unlink(missing_ok=True)
        (units / f"{name}.socket").unlink(missing_ok=True)
        usermanager.systemctl("daemon-reload")
        shutil.rmtree(here, ignore_errors=True)
    want = ("EPERM EPERM EPERM EROFS EROFS EACCES EPERM EACCES: deleted", "")
    if got != (want if what == "probe" else ("", "")):
        pytest.fail(f"{got}\nthe instance's journal:\n{journal}")
    if what == "probe":
        return
    with tarfile.open(tmp_path / "new.tar.gz") as tar:
        assert tar.getnames() == ["work/a.md", "work/noise"]


def test_the_archive_check_never_hides_run_or_run_systemd_whole():
    """A19 on the rig (#392): with InaccessiblePaths=-/run, every instance exited
    226/NAMESPACE under PID 1 (systemd 255.4, arm64), and so did -/run/systemd: PID 1 needs
    /run/systemd to set the unit up. A user manager runs such a unit regardless, so the
    sandbox test can't see it; this one can. Only paths below /run/systemd may be hidden."""
    unit = settings(CHECK)
    paths = {p.lstrip("-+") for p in " ".join(unit["InaccessiblePaths"]).split()}
    paths |= {
        p.split(":")[0].lstrip("-+") for p in " ".join(unit.get("TemporaryFileSystem", [])).split()
    }
    for whole in ("/", "/run", "/run/", "/run/systemd", "/run/systemd/"):
        assert whole not in paths, whole
    assert {"/run/dbus", "/run/systemd/resolve"} <= paths  # the sockets still hidden
