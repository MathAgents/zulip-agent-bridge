"""The files host's service takes a library update up itself (#1186; workshop/files/README.md,
*Library updates*): what it counts as replaced in its own mappings, when the update helper is
under way, and its stop, at a quiet moment, with EX_TEMPFAIL, for systemd's restart."""

import ast
import importlib.util
import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location(
    "snapshot_server_refresh", ROOT / "workshop/files/server.py"
)
server = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = server
spec.loader.exec_module(server)
HELPER = ROOT / "workshop/adminserver/files-host"

#: /proc/self/maps as Linux writes it: address, permissions, offset, device, inode, path.
MAPS = """\
55d0c0000000-55d0c0100000 r-xp 00000000 103:02 1311 /usr/bin/python3.12
7f0000000000-7f0000100000 r-xp 00000000 103:02 2001 /usr/lib/x86_64-linux-gnu/libssl.so.3 (deleted)
7f0000200000-7f0000300000 r--p 00000000 103:02 2001 /usr/lib/x86_64-linux-gnu/libssl.so.3 (deleted)
7f0000400000-7f0000500000 rw-p 00000000 103:02 2002 /usr/lib/x86_64-linux-gnu/libz.so.1 (deleted)
7f0000600000-7f0000700000 r-xp 00000000 00:01 4096 /memfd:libffi (deleted)
7f0000800000-7f0000900000 r-xp 00000000 00:00 0 [vdso]
7f0000a00000-7f0000b00000 r-xp 00000000 103:02 2003 /usr/lib/x86_64-linux-gnu/libc.so.6
7f0000c00000-7f0000d00000 r-xp 00000000 103:02 2004 /opt/zab-files/venv/x.so (deleted)
7f0000e00000-7f0000f00000 r-xp 00000000 103:02 2001 /usr/lib/x86_64-linux-gnu/libssl.so.3 (deleted)
7f0001000000-7f0001100000 r-xp 00000000 103:02 3001 /tmp/ffiAbC123 (deleted)
7f0001200000-7f0001300000 r-xp 00000000 103:02 3002 /var/tmp/x.so (deleted)
7f0001400000-7f0001500000 r-xp 00000000 00:19 3003 /run/user/1000/x.so (deleted)
7f0001600000-7f0001700000 r-xp 00000000 00:19 3004 /var/run/x.so (deleted)
7f0001800000-7f0001900000 r-xp 00000000 103:02 3005 /usr/lib/jna1234.tmp (deleted)
7f0001a00000-7f0001b00000 r-xp 00000000 103:02 3006 /home/u/.cache/orcexec.Ab12 (deleted)
7f0001c00000-7f0001d00000 r-xp 00000000 103:02 3007 /usr/lib/x/#123 (deleted)
7f0001e00000-7f0001f00000 r-xp 00000000 00:05 3008 /dev/zero (deleted)
7f0002000000-7f0002100000 r-xp 00000000 00:05 3009 /SYSV00000000 (deleted)
7f0002200000-7f0002300000 r-xp 00000000 00:05 3010 /[aio] (deleted)
7f0002400000-7f0002500000 r-xp 00000000 103:02 3011 /usr/lib/tmp/runner.so (deleted)
"""


def test_replaced_counts_what_needrestart_counts(tmp_path):
    """Executable mappings of a deleted file, each once, and the interpreter itself; not a
    mapping that isn't executable, one of no inode, a file still there, nor one of the eight
    patterns of needrestart's blacklist_mappings (the review of #1205, B1): a memfd, /tmp,
    /var/tmp, /run and /var/run, JNA, ORC, a plasmashell `#…`, a device, SysV, aio. Only these:
    a `tmp` deeper in a path is a file like any."""
    maps, exe = tmp_path / "maps", tmp_path / "exe"
    maps.write_text(MAPS)
    exe.symlink_to("/usr/bin/python3.12")
    assert server.replaced(maps, exe) == [
        "/usr/lib/x86_64-linux-gnu/libssl.so.3", "/opt/zab-files/venv/x.so",
        "/usr/lib/tmp/runner.so",
    ]  # fmt: skip
    assert len(server.NOT_FILES) == 8  # needrestart.conf's, all of them
    exe.unlink()
    exe.symlink_to("/usr/bin/python3.12 (deleted)")
    maps.write_text(MAPS.splitlines()[0] + "\n")
    assert server.replaced(maps, exe) == ["/usr/bin/python3.12"]
    assert server.replaced(tmp_path / "none", tmp_path / "none") == []  # can't tell: nothing
    exe.unlink()
    exe.symlink_to("/usr/bin/python3.12")
    maps.write_text("".join(line + "\n" for line in MAPS.splitlines() if "(deleted)" not in line))
    assert server.replaced(maps, exe) == []  # every file still there


def test_the_helper_is_updating_while_marked_or_in_a_phase_of_a_run(tmp_path):
    state = tmp_path / "state"
    assert not server.updating(state)  # a host without the helper
    (state / "status").mkdir(parents=True)
    for phase, under_way in [*((p, True) for p in server.UPDATING), ("ready", False),
                             ("rolled back", False)]:  # fmt: skip
        (state / "status" / "status.json").write_text(json.dumps({"phase": phase}))
        assert server.updating(state) is under_way, phase
    for marker in server.MARKERS:
        (state / marker).write_text("{}")
        assert server.updating(state)
        (state / marker).unlink()
    (state / "status" / "status.json").write_text("{")
    assert not server.updating(state)


def test_the_phases_are_the_helpers_own():
    """server.py can't import the helper's modules (another tree, root's): its copy of the
    phases of a run under way, and the markers' names, are switch.py's."""
    tree = ast.parse((HELPER / "switch.py").read_text())
    phases = next(
        ast.literal_eval(node.value) for node in tree.body
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "IN_PROGRESS"
    )  # fmt: skip
    checked = next(
        ast.literal_eval(node.value) for node in tree.body
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "CHECKED"
    )  # fmt: skip
    assert server.UPDATING == (*phases, checked)  # Codex round 1 on #1205: its wait too
    text = (HELPER / "switch.py").read_text()
    for marker in server.MARKERS:
        assert f'f"{{paths.state}}/{marker}"' in text


class FakeServer:
    def __init__(self) -> None:
        self.stopped = threading.Event()

    def shutdown(self) -> None:
        self.stopped.set()


def test_a_replaced_file_stops_the_server_once_the_helper_is_done(tmp_path, monkeypatch):
    found: list[str] = []
    monkeypatch.setattr(server, "replaced", lambda: list(found))
    state = tmp_path / "state"
    state.mkdir()
    fake = FakeServer()
    refresh = server.Refresh(fake, interval=0.01, state=state)
    refresh.start()
    time.sleep(0.1)
    assert not fake.stopped.is_set()  # nothing replaced
    (state / "switch-pending").write_text("{}")
    found.append("/usr/lib/x86_64-linux-gnu/libssl.so.3")
    time.sleep(0.1)
    assert not fake.stopped.is_set() and refresh.code == 0  # a switch's checks under way
    (state / "switch-pending").unlink()
    assert fake.stopped.wait(5) and refresh.code == server.EX_TEMPFAIL == 75
    refresh.join(5)
    assert not refresh.is_alive()


def test_no_second_restart_within_the_hour_for_the_same_files(tmp_path, monkeypatch):
    """The review of #1205, B1: an exit keeps its files and time in the service's state; a new
    process that finds the same files replaced within the hour doesn't exit again for them,
    and says so once; another file, or the same past the hour, exits."""
    found = ["/usr/lib/x86_64-linux-gnu/libffi.so.8"]
    monkeypatch.setattr(server, "replaced", lambda: list(found))
    mark, state = tmp_path / "refreshed.json", tmp_path / "state"
    state.mkdir()

    def stops(within: float = 0.3) -> bool:
        fake = FakeServer()
        refresh = server.Refresh(fake, interval=0.01, state=state, mark=mark)
        refresh.start()
        stopped = fake.stopped.wait(within)
        refresh.stopped.set()
        refresh.join(5)
        return stopped

    assert stops(5)
    kept = json.loads(mark.read_text())
    assert kept["files"] == found and abs(kept["at"] - time.time()) < 60
    assert not stops()  # the same file, within the hour
    found.append("/usr/lib/x86_64-linux-gnu/libssl.so.3")
    assert stops(5)  # another
    mark.write_text(json.dumps({"at": time.time() - server.FRESH_AGAIN - 1, "files": found}))
    assert stops(5)  # past the hour


def test_the_drain_waits_for_the_requests_in_flight(tmp_path):
    """Once the server takes no request: until every admission is back, or the time is up."""
    for ends in (False, True):
        srv = server.Server(("127.0.0.1", 0), server.Store(tmp_path / f"cache-{ends}"))
        try:
            srv.admission.acquire()  # a request in flight
            if ends:
                threading.Timer(0.1, srv.admission.release).start()  # which ends
            assert srv.drain(5.0 if ends else 0.2) is ends
        finally:
            srv.server_close()


def test_the_drop_in_spares_the_files_services_units_alone():
    """Codex round 1 on #1205: the files host's drop-in matches the files service's units, its
    update helper's, the staged server's and a first install's, not a direct-mode waker's, which
    takes no update up itself (its pattern read with Python's re, which reads it as Perl does)."""
    import re

    (line,) = [x for x in (HELPER / "needrestart.conf").read_text().splitlines()
               if not x.startswith("#")]  # fmt: skip
    pattern = re.fullmatch(r"\$nrconf\{override_rc\}\{qr\((.+)\)\} = 0;", line)[1]
    spared = [u for u in ("zab-files.service", "zab-files-update.service",
                          "zab-files-staged.service", "zab-files-first-install.service",
                          "zab-waker.service", "zab-filesx.service", "zab-files.socket")
              if re.search(pattern, u)]  # fmt: skip
    assert spared == ["zab-files.service", "zab-files-update.service",
                      "zab-files-staged.service", "zab-files-first-install.service"]  # fmt: skip


def test_the_service_exits_for_a_restart_and_systemd_restarts_it():
    """EX_TEMPFAIL is a failure to `Restart=on-failure`, and not one its unit keeps from
    restarting (RestartPreventExitStatus, EX_CONFIG's)."""
    unit = (HELPER / "zab-files.service").read_text()
    assert "\nRestart=on-failure\n" in unit
    assert "\nRestartPreventExitStatus=78\n" in unit and server.EX_CONFIG == 78
    assert server.EX_TEMPFAIL not in (0, server.EX_CONFIG)
    assert os.EX_TEMPFAIL == server.EX_TEMPFAIL
