"""The files host's update helper's units, tmpfiles.d and Caddy path (#993, slice 5; design §3,
§1's status): what root runs, its sandbox against what the helper writes, the timer, and where
Caddy serves the status from. Static: no systemd, no rig."""

import configparser
import json
import shlex
import sys

from workshop.test_adminserver_deploy import ROOT
from workshop.test_adminserver_files_update import hostmod, upd

HERE = ROOT / "workshop" / "adminserver" / "files-host"
SERVICE, TIMER = HERE / "zab-files-update.service", HERE / "zab-files-update.timer"
TMPFILES = HERE / "zab-files-update.conf"
#: Each capability the helper uses, and what uses it (#1120's re-review, n2). systemctl's
#: daemon-reload, restart and stop go to PID 1 over D-Bus as uid 0: no capability.
CAPABILITIES = {
    "CAP_SETUID": "System.run(user=): the import check, the selftest, the share probe, the copy",
    "CAP_SETGID": "System.run(group=, extra_groups=[]): the same, setgroups",
    "CAP_KILL": "subprocess's timeout: a selftest of zab-files-selftest's ended",
    "CAP_CHOWN": "staged.probing: os.chown of the probe's files to zab-files-selftest",
    "CAP_DAC_READ_SEARCH": "staged.gone_check: os.listdir of zab-files' 0700 cache; the key",
}


def unit(path) -> dict[str, list[str]]:
    """A unit's settings, each key with every value it is given, in order."""
    values: dict[str, list[str]] = {}
    for line in path.read_text().splitlines():
        if line and not line.startswith(("#", "[")):
            key, _, value = line.partition("=")
            values.setdefault(key, []).append(value)
    return values


def test_the_service_runs_the_launcher_with_the_system_python():
    """What root runs: /usr/bin/python3 -I -B -S, update.LAUNCHER, /opt."""
    (start,) = unit(SERVICE)["ExecStart"]
    assert shlex.split(start) == ["/usr/bin/python3", "-I", "-B", "-S", "-c", upd.LAUNCHER, "/opt"]
    assert not {"%", "$", '"', "\\"} & set(upd.LAUNCHER)  # nothing systemd would expand or quote
    assert unit(SERVICE)["Type"] == ["oneshot"]


def test_the_sandbox_lets_the_helper_write_what_it_writes_and_no_more():
    """Every path the helper writes in production (host.Paths) is under ReadWritePaths or its
    StateDirectory; the token and the service's own data are hidden; the sandbox's settings."""
    values = unit(SERVICE)
    writable = [p.lstrip("-") for line in values["ReadWritePaths"] for p in line.split()]
    assert values["StateDirectory"] == ["zab-files-update"]
    assert values["StateDirectoryMode"] == ["0711"]  # Caddy reaches status/ alone
    writable.append("/var/lib/zab-files-update")
    paths = hostmod.Paths()
    for name in ("running", "staged", "old", "failed", "units", "runtime_units", "staged_cache",
                 "staged_shares", "state"):  # fmt: skip
        path = getattr(paths, name)
        assert any(path == w or path.startswith(w + "/") for w in writable), (name, path)
    assert sorted(writable) == sorted({"/opt", "/etc/systemd/system", "/run/systemd/system",
                                       "/var/cache/zab-files-staged", "/var/lib/zab-files-staged",
                                       "/var/lib/zab-files-update"})  # fmt: skip
    hidden = values["InaccessiblePaths"][0].split()
    assert "-/etc/zab-files/github-token" in hidden and "-/var/lib/zab-files" in hidden
    assert "-/run/credentials" in hidden  # the token's LoadCredential copies (#1123's review)
    for setting in ("NoNewPrivileges=true", "ProtectSystem=strict", "PrivateTmp=true",
                    "ProtectHome=true", "UMask=0077", "RestrictSUIDSGID=true"):  # fmt: skip
        key, value = setting.split("=")
        assert values[key] == [value], setting
    assert set(values["CapabilityBoundingSet"][0].split()) == set(CAPABILITIES)


def test_the_staged_servers_directories_exist_before_the_helper_starts():
    """A directory made after the helper starts would be read-only in its sandbox: the
    tmpfiles.d makes both, zab-files' 0700, and the helper empties them, never removes them."""
    lines = [line.split() for line in TMPFILES.read_text().splitlines()
             if line and not line.startswith("#")]  # fmt: skip
    paths = hostmod.Paths()
    assert lines == [["d", paths.staged_cache, "0700", "zab-files", "zab-files", "-"],
                     ["d", paths.staged_shares, "0700", "zab-files", "zab-files", "-"]]  # fmt: skip


def test_the_timer_starts_the_service_every_minute():
    parser = configparser.ConfigParser(strict=False)
    parser.read_string(TIMER.read_text())
    assert parser["Timer"]["OnUnitInactiveSec"] == "60s"
    assert parser["Timer"]["OnBootSec"] == "2min"  # the first run, with no run before
    assert "RemainAfterExit" not in unit(SERVICE)  # an active oneshot would stop the timer
    assert parser["Install"]["WantedBy"] == "timers.target"
    assert "Unit" not in parser["Timer"]  # the service of its own name


def test_caddy_serves_the_status_from_where_the_helper_writes_it():
    """The status's path, before the proxy, from the helper's status directory, no-store."""
    text = (ROOT / "workshop/files/Caddyfile").read_text()
    status = text.index("handle /_zab/update/status.json {")
    assert status < text.index("reverse_proxy 127.0.0.1:8080")
    block = text[status : text.index("}", status)]
    assert f"root * {hostmod.Paths().state}/status\n" in block
    assert "rewrite * /status.json" in block and 'header Cache-Control "no-store"' in block


def test_a_host_just_bootstrapped_says_it_is_ready(tmp_path):
    """With no request and no status yet, the status: `ready`, with what runs."""
    paths = hostmod.Paths(prefix=str(tmp_path))
    (tmp_path / "var/lib/zab-files-update").mkdir(parents=True)
    running = tmp_path / "opt/zab-files"
    (running / "src/zab").mkdir(parents=True)
    (running / "src/zab/__init__.py").write_text('__version__ = "0.3.0"\n')
    (running / "REVISION").write_text("a" * 40 + "\n")
    upd.ready(paths, hostmod.System(paths))
    said = json.loads((tmp_path / "var/lib/zab-files-update/status/status.json").read_text())
    assert (said["phase"], said["plan"], said["running"]["release"]) == ("ready", "", "v0.3.0")
    assert said["running"]["commit"] == "a" * 40
    assert sys.modules["switch"].last(paths) == ("", "ready")


def test_ready_never_takes_a_runs_outcomes_place(tmp_path):
    """#1123's review, N1: a status already there, a plan's outcome, stays as it is."""
    paths = hostmod.Paths(prefix=str(tmp_path))
    status = tmp_path / "var/lib/zab-files-update/status"
    status.mkdir(parents=True)
    (status / "status.json").write_text('{"version": 1, "plan": "P-7", "phase": "done"}')
    upd.ready(paths, hostmod.System(paths))
    assert sys.modules["switch"].last(paths) == ("P-7", "done")


def test_main_says_ready_when_no_request_is_served(tmp_path, monkeypatch):
    """#1123's review, N2: main, with no request, writes `ready` on a host with no status."""
    paths = hostmod.Paths(prefix=str(tmp_path))
    (tmp_path / "var/lib/zab-files-update").mkdir(parents=True)
    (tmp_path / "opt/zab-files/src/zab").mkdir(parents=True)
    (tmp_path / "opt/zab-files/src/zab/__init__.py").write_text('__version__ = "0.3.0"\n')
    monkeypatch.setattr(upd, "Paths", lambda: paths)
    monkeypatch.setattr(upd, "read_request", lambda url: None)
    monkeypatch.setattr(upd, "settings", lambda paths: type("S", (), {"request": "x"})())
    assert upd.main([]) == 0
    assert sys.modules["switch"].last(paths) == ("", "ready")


def test_an_admin_server_that_doesnt_answer_still_leaves_a_ready_status(tmp_path, monkeypatch):
    """#1124's review, N5: the bootstrap's first run needs no admin server: no request read
    is no request, and a host with no status says `ready`, though the run fails."""
    paths = hostmod.Paths(prefix=str(tmp_path))
    (tmp_path / "var/lib/zab-files-update").mkdir(parents=True)
    (tmp_path / "opt/zab-files/src/zab").mkdir(parents=True)
    (tmp_path / "opt/zab-files/src/zab/__init__.py").write_text('__version__ = "0.3.0"\n')
    monkeypatch.setattr(upd, "Paths", lambda: paths)
    monkeypatch.setattr(upd, "settings", lambda paths: type("S", (), {"request": "x"})())

    def unanswered(url):
        raise hostmod.Refused("the request's URL answered 502")

    monkeypatch.setattr(upd, "read_request", unanswered)
    assert upd.main([]) == 1
    assert sys.modules["switch"].last(paths) == ("", "ready")


def test_an_update_toml_refused_leaves_no_ready_status(tmp_path, monkeypatch):
    """#1124's re-review, N4: a host whose update.toml is refused is never shown as ready,
    unlike one whose admin server doesn't answer."""
    paths = hostmod.Paths(prefix=str(tmp_path))
    (tmp_path / "var/lib/zab-files-update").mkdir(parents=True)
    (tmp_path / "opt/zab-files/src/zab").mkdir(parents=True)
    (tmp_path / "opt/zab-files/src/zab/__init__.py").write_text('__version__ = "0.3.0"\n')
    monkeypatch.setattr(upd, "Paths", lambda: paths)

    def refused(paths):
        raise hostmod.Refused("update.toml: request: expected an https URL")

    monkeypatch.setattr(upd, "settings", refused)
    assert upd.main([]) == 1
    assert sys.modules["switch"].last(paths) == ("", "")
