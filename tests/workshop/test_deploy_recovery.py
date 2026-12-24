"""`deploy.sh`'s recovery lines after the switch (docs/ADMIN.md §2.4 step 6; #1422 items 1 and 4,
and the review points N1 and N4 of #1380, its Codex's in-band P2): what a signal, a unit that
fails, or a record that fails leaves the deployer to run. Each test runs deploy.sh's own functions
in bash, as `test_deploy_plans.test_a_signal_right_after_the_bots_restart_never_names_it` does,
over stand-ins for what they call, in milliseconds: no deploy build (#1380's review, N7). Bash
alone, deploy.sh's server half: `deploy_rig` (AGENTS.md §4.4)."""

import fcntl
import hashlib
import json
import os
import pathlib
import re
import shutil
import signal as signal_module
import subprocess
import time
from types import SimpleNamespace

import pytest

from zab.admin import bot, kept, upgradehelper

pytestmark = pytest.mark.deploy_rig
DEPLOY = pathlib.Path(__file__).resolve().parents[2] / "workshop" / "adminserver" / "deploy.sh"
TEXT = DEPLOY.read_text()
KEPT = "0123456789abcdef"
#: The last line while a hold is kept, and with --interrupt-plans (`kept_note`), as printed
CHECK = (
    "sudo -u zab-admin {opt}/current/.venv/bin/python -I -B -m zab.admin.inflight --hold{also} "
    "--wait 900 >/dev/null && sudo systemctl restart zab-admin-bot.service"
)


def function(name: str) -> str:
    """deploy.sh's function `name`, on one line or several (its first may end in a comment)."""
    (body,) = re.findall(rf"^{name}\(\) \{{(?: [^\n]*\}}\n|[^\n]*\n.*?^\}}\n)", TEXT, re.S | re.M)
    return body


def units() -> str:
    """deploy.sh's own `SERVICES` and `PER_CONNECTION`, which `restart` and the lines name."""
    (services,) = re.findall(r"^SERVICES=\(.*?\)\n", TEXT, re.S | re.M)
    (each,) = re.findall(r"^PER_CONNECTION=.*\n", TEXT, re.M)
    return services + each


SERVICES = re.findall(r"^SERVICES=\((.*?)\)\n", TEXT, re.S | re.M)[0].split()


STUBS = """set -euo pipefail
shopt -s nullglob
note() { builtin printf '%s\\n' "$*"; }
inflight() { echo "inflight $*"; }
end_build_processes() { :; }
imds_active() { :; }
rm() { echo "rm $*"; }  # named, never run
"""


def run(tmp_path, names, setup: str, call: str, path: str = "/usr/bin:/bin", pass_fds=(),
        timeout: float = 60):  # fmt: skip
    """deploy.sh's functions `names` after `setup`, then `call`, in bash: its output. `pass_fds`:
    descriptors bash and its children inherit, a pipe's read end, say."""
    script = STUBS + units() + setup + "".join(function(n) for n in names) + call
    return subprocess.run(  # noqa: S603 - a fixed script, its values from this test
        ["/bin/bash", "-c", script], env={"PATH": path}, cwd=tmp_path, pass_fds=pass_fds,
        capture_output=True, text=True, check=False, timeout=timeout,
    )  # fmt: skip


def switched(tmp_path) -> str:
    """A server whose `current` names v0.3.1, REL, as from the switch on."""
    rel = tmp_path / "releases" / "v0.3.1"
    rel.mkdir(parents=True)
    (tmp_path / "current").symlink_to(rel)
    return (f"OPT={tmp_path} REL={rel} V=v0.3.1 HELD='' KEPT={KEPT} HELD_BY=0 IN_BAND='' "
            "CONSOLE_HOST='' BUILDING='' WHEEL_BUILD='' WORK='' PHASE='' LEFT=()\n")  # fmt: skip


def kept_line(tmp_path) -> str:
    """`kept_note`'s line for this deploy's hold, `KEPT`, as deploy.sh itself prints it: these
    tests never name its form, which #1452 sets (#1422)."""
    done = run(tmp_path, ["kept_note"], f"OPT={tmp_path} KEPT={KEPT} HELD_BY=0\n", "kept_note\n")
    (line,) = done.stdout.splitlines()
    assert line.startswith("The bots' restart is left to you (this deploy's hold"), line
    return line


RESTART = ["restart", "restarted_bot", "restart_notes", "but_the_bot", "stops_service",
           "server_cleanup", "kept_note"]  # fmt: skip


def checked_only(said: str) -> None:
    """No line gives the bot's restart without the check before it (#1380's review, round 1)."""
    for line in said.splitlines():
        if re.search(r"sudo systemctl restart\b.*\bzab-admin-bot\.service", line):
            assert 0 <= line.find("-m zab.admin.inflight --hold ") < line.index("systemctl"), line


@pytest.mark.parametrize("cut", ["zab-admin-starter.socket", "zab-admin-collector.service"])
def test_a_signal_during_the_restart_names_what_failed_and_does_what_restart_does(tmp_path, cut):
    """Items 1a and 1b: a signal during a unit's restart, here the starter's socket (before the
    bot's) or the collector (after it), the IMDS rule's restart having failed. The lines name the
    rule too, where `LEFT` began at the unit cut; and they enable each unit but the rule, restart
    each but the bot while the hold is kept, and stop the socket's service, as `restart` does.
    Before the bot's restart, the last line restarts it after its check, and a line says so."""
    stub = (
        'unit_ctl() { case "$*" in "restart zab-admin-imds.service") return 1 ;;\n'
        f'  "restart {cut}") kill -TERM $$ ;; esac; }}\n'
    )  # fmt: skip
    done = run(tmp_path, RESTART, switched(tmp_path) + stub, "trap server_cleanup EXIT\nrestart\n")
    said = done.stdout.splitlines()
    head = said.index(
        f"v0.3.1 is installed and {tmp_path}/current points to it, but its units' restart was "
        "cut: run on the server:"
    )  # fmt: skip
    lines = said[head + 1 :]
    if cut == "zab-admin-starter.socket":
        left = [cut, "zab-archive-check.socket", "zab-admin-config.path",
                "zab-admin-upgrade-plan.path", "zab-admin-upgrade.path",
                "zab-admin-restart.path"]  # fmt: skip
        after = ["zab-admin-collector.service", "zab-console.service", "zab-waker.service"]
        assert lines == [
            f"  sudo systemctl enable {' '.join([*left, 'zab-admin-bot.service', *after])}",
            f"  sudo systemctl restart {' '.join(['zab-admin-imds.service', *left, *after])}",
            "  sudo systemctl stop zab-admin-starter.service",
            "The last line below restarts zab-admin-bot.service, after its check.",
            kept_line(tmp_path),
            "rm -rf -- /nonexistent",
        ], done.stdout  # fmt: skip
    else:  # the bot restarted: its hold withdrawn, and named no more
        assert lines == [
            "  sudo systemctl enable zab-admin-collector.service zab-console.service "
            "zab-waker.service",
            "  sudo systemctl restart zab-admin-imds.service zab-admin-collector.service "
            "zab-console.service zab-waker.service",
            "rm -rf -- /nonexistent",
        ], done.stdout
        assert f"inflight --withdraw {KEPT}" in said[:head]
    checked_only(done.stdout)


def test_the_bot_alone_failed_says_its_restart_is_the_last_line(tmp_path):
    """Item 4: only the bot's restart failed, and the hold is kept: the lines after `Find the
    cause` give its enable, say that the last line restarts it, and the last line does, after
    its check. Before, `run on the server:` was followed by nothing."""
    stub = 'unit_ctl() { [ "$*" != "restart zab-admin-bot.service" ]; }\n'
    done = run(tmp_path, RESTART, switched(tmp_path) + stub, "trap server_cleanup EXIT\nrestart\n")
    said = done.stdout.splitlines()
    head = said.index("Find the cause (journalctl -u zab-admin-bot.service), fix it, then run on "
                      "the server:")  # fmt: skip
    assert said[head - 1].endswith("but these units did not start: zab-admin-bot.service")
    assert said[head + 1 : head + 3] == [
        "  sudo systemctl enable zab-admin-bot.service",
        "The last line below restarts zab-admin-bot.service, after its check.",
    ], done.stdout
    assert said[-2] == kept_line(tmp_path), said[-2]
    checked_only(done.stdout)


RECORD = ["record_line", "record", "record_notes"]
RECORDED = (
    f"V=v0.3.1 COMMIT={'a' * 40} MANIFEST=def FILES_TREE=ghi SUDO_USER=alice "
    "RECORD='' RECORD_OF=''\n"
)


def test_a_wheels_record_that_fails_names_no_switch_and_no_append(tmp_path):
    """Item 1d, and #1462 item 24: `place_wheel`'s record fails (here `deploys.jsonl` is a
    directory). `record` prints none of a deploy's lines for it: never that `$V is current`,
    which no switch made, and no append to run by hand, since the wheel is recorded before it is
    placed, and a record that fails stops the run before the rename: `place_wheel` then says the
    wheel was not placed and to run it again (`test_deploy_wheel_record`). Before, the wheel was
    placed first, and the lines said so and gave the append again under the deploy lock. A
    deploy's own record that fails still gives its append (`test_deploy_plans`)."""
    (tmp_path / "deploys.jsonl").mkdir()
    setup = f"OPT={tmp_path} PREFIX={tmp_path} " + RECORDED
    done = run(tmp_path, RECORD, setup, 'record wheel \',"wheel":"x.whl"\' || echo failed\n')
    assert done.stdout == "failed\n", done.stdout
    assert "Is a directory" in done.stderr, done.stderr


#: A stand-in's wait for bash to be asleep waiting for it (its state S, in `/proc/$PPID/stat`),
#: then the SIGTERM: bash, asleep in `wait4`, is interrupted and acts on the signal at once. One
#: that lands before bash waits, between its fork and its `wait4`, is handled there and acted on
#: only once the child has ended (#1466, measured on bash 5.2.21). From the fork to `wait4` bash
#: only changes its signal mask, so S is its wait. It gives up after 300 tries of 0.01 s.
SIGNAL_ONCE_WAITED = (
    'i=0\nuntil read -r _ _ s _ <"/proc/$PPID/stat" && [ "$s" = S ]; do\n'
    '  [ $i -lt 300 ] || {{ : >"{never}"; exit 3; }}\n  sleep 0.01; i=$((i + 1))\ndone\n'
    'kill -TERM "$PPID"\n'
)


@pytest.mark.parametrize("renamed", [False, True], ids=["before-the-rename", "after-the-rename"])
def test_a_signal_during_the_switchs_rename_keeps_the_release_and_the_hold(tmp_path, renamed):
    """N1: SIGTERM to the server half alone during the switch's `mv`. From the switch's start
    the clean-up keeps the release and the hold. Before, it took the deploy for one stopped
    before the switch: it withdrew the hold and removed the release that `current` then named.

    bash 5.2 acts on the signal at once when it is asleep waiting for the `mv`, and the clean-up
    can then read `current` before the rename, which completes after the shell has ended
    (`before-the-rename`): its lines say that `current` may name either release, how to tell,
    and what to run for each. The way to tell reads `current` under the deploy lock, which the
    `mv` holds too: it waits for the rename, which a plain `readlink` could come before; and
    where the switch didn't happen, the hold is withdrawn by the target's own check, never the
    last line's from the old `current` (#1456's Codex, rounds 1 and 2). A signal that lands
    before bash waits for the `mv` is acted on only once the `mv` has ended (#1466: it failed
    main's run at 0431e60b): the clean-up then reads the rename done, as it does when the signal
    comes after it (`after-the-rename`), and gives the switched state's lines, the record's and
    the units', then the kept line. The stand-in signals only once bash waits for it
    (`SIGNAL_ONCE_WAITED`), so that each case has the order it names on any runner."""
    old, rel = tmp_path / "releases" / "v0.3.0", tmp_path / "releases" / "v0.3.1"
    old.mkdir(parents=True)
    rel.mkdir()
    (tmp_path / "current").symlink_to(old)
    stub = tmp_path / "bin" / "mv"
    stub.parent.mkdir()
    never = tmp_path / "never-waited"
    signal = SIGNAL_ONCE_WAITED.format(never=never)
    real = shutil.which("mv")
    # the gate: a pipe whose write end the test alone holds. The rename waits for its end of
    # file, which comes only once the test has read `current` and closed it: no timer that a
    # paused runner could outlast (#1467's Codex, round 1). Its read end is inherited, from the
    # fork on, as a descriptor above any the script uses (its lock is 9), and read by bash: dash
    # takes no descriptor above 9 in a redirection
    readable, opened = os.pipe()
    gate = fcntl.fcntl(readable, fcntl.F_DUPFD_CLOEXEC, 100)
    os.close(readable)
    if renamed:
        body = f'{real} "$@" || exit 2\n{signal}exit 0\n'
    else:
        body = f'{signal}cat <&{gate} >/dev/null\nexec {real} "$@"\n'
    # its output never holds the test's pipe: it can outlive the shell
    stub.write_text(f"#!/bin/bash\nexec >/dev/null 2>&1\n{body}")
    stub.chmod(0o755)
    (tmp_path / "run").mkdir()
    lock = tmp_path / "run" / "zab-admin-deploy.lock"
    setup = (
        f"OPT={tmp_path} PREFIX={tmp_path} REL={rel} V=v0.3.1 HELD={KEPT} KEPT='' HELD_BY=0 "
        "IN_BAND='' CONSOLE_HOST='' BUILDING={rel} WHEEL_BUILD='' WORK='' PHASE='' LEFT=()\n"
        'record_notes() { echo "record_notes"; }\nunits_notes() { echo "units_notes $1"; }\n'
    ).replace("{rel}", str(rel))
    rm = 'rm() { if [ "$1" = -f ]; then command rm "$@"; else echo "rm $*"; fi; }\n'
    call = (rm + 'exec 9>"$PREFIX/run/zab-admin-deploy.lock"\nflock -n 9\n'  # as server_main
            "trap server_cleanup EXIT\nswitch \"$REL\"\nPHASE=record\n"
            "KEPT=$HELD HELD=\n")  # fmt: skip
    names = ["switch", "switch_notes", "server_cleanup", "kept_note"]
    try:
        try:  # a shell the signal didn't end waits on the gate: 10 s, never more
            done = run(tmp_path, names, setup, call, path=f"{stub.parent}:/usr/bin:/bin",
                       pass_fds=(gate,), timeout=10)  # fmt: skip
        finally:
            os.close(gate)
        moved = (tmp_path / "current").readlink()
    finally:
        os.close(opened)  # the gate opens: a rename still to come goes, whatever failed
    assert not never.exists(), "bash was never seen waiting for the stand-in `mv`"
    # the signal ended the shell, after its trap: never a run of `switch` to its end and an
    # exit (#1467's Codex, round 1)
    assert done.returncode == -signal_module.SIGTERM, (done.returncode, done.stdout)
    said = done.stdout.splitlines()
    assert not [x for x in said if x.startswith("inflight ")], done.stdout  # no withdrawal run
    assert f"rm -rf -- {rel}" not in done.stdout and rel.is_dir()
    kept = [line for line in said if line.startswith("The bots' restart is left to you")]
    assert kept == [kept_line(tmp_path)], done.stdout
    if renamed:  # the clean-up read the switch done: no word of a cut rename
        assert moved == rel
        assert [x for x in said if not x.startswith("rm -rf -- ")] == [
            "record_notes", f"units_notes {rel}/workshop/adminserver", kept_line(tmp_path),
        ], done.stdout  # fmt: skip
        return
    assert moved == old  # the shell ended, the rename still to come, after the gate
    told = subprocess.run(  # noqa: S603 - the line's own command, the lock the `mv` holds too
        [shutil.which("flock") or "flock", str(lock), "readlink", str(tmp_path / "current")],
        capture_output=True, text=True, check=True, timeout=30,
    )  # fmt: skip
    assert told.stdout.strip() == str(rel)  # (#1456's Codex, round 1)
    assert said[:5] == [
        f"The switch of {tmp_path}/current to v0.3.1 was cut by a signal, and may have gone or "
        "not: see which on the server, once the cut run has ended: sudo flock "
        f"{lock} readlink {tmp_path}/current",
        f"If it names {rel}, finish the deploy with the lines below, the last one included.",
        f"Otherwise {tmp_path}/current did not switch, and v0.3.1 is not current (the steps "
        "before the switch have run, the server's system files and Caddyfile, and at a "
        "bootstrap its secrets and fleet key, as deploying it again runs them): run this "
        "alone, not the lines below, to end this deploy's hold, then deploy v0.3.1 again: sudo "
        f"-u zab-admin {rel}/.venv/bin/python -I -B -m zab.admin.inflight --withdraw {KEPT}",
        "record_notes",
        f"units_notes {rel}/workshop/adminserver",
    ], done.stdout


def test_an_mv_that_fails_after_its_rename_keeps_the_rest_of_the_deploy(tmp_path):
    """#1456's review, N1 (its Codex, round 5): an `mv` that renamed `current`, then failed (one
    killed alone, by its PID or the OOM killer: a signal to the group runs no `||` branch). Its
    failure cleared the phase, and the clean-up, finding `current` switched, printed neither the
    record's lines nor the units', only the kept line. `switch()` now clears it only where
    `current` doesn't name REL: the release and the hold are kept, and the lines give the
    record, the units, and the kept line last. The `mv` that fails before its rename is the
    `mv` case of the test below."""
    old, rel = tmp_path / "releases" / "v0.3.0", tmp_path / "releases" / "v0.3.1"
    old.mkdir(parents=True)
    rel.mkdir()
    (tmp_path / "current").symlink_to(old)
    stub = tmp_path / "bin" / "mv"
    stub.parent.mkdir()
    stub.write_text(f'#!/bin/sh\n{shutil.which("mv")} "$@" || exit 2\nexit 1\n')  # renamed
    stub.chmod(0o755)
    setup = (
        f"OPT={tmp_path} PREFIX={tmp_path} REL={rel} V=v0.3.1 HELD={KEPT} KEPT='' HELD_BY=0 "
        f"IN_BAND='' CONSOLE_HOST='' BUILDING={rel} WHEEL_BUILD='' WORK='' PHASE='' LEFT=()\n"
        'record_notes() { echo "record_notes"; }\nunits_notes() { echo "units_notes $1"; }\n'
    )
    rm = 'rm() { if [ "$1" = -f ]; then command rm "$@"; else echo "rm $*"; fi; }\n'
    call = rm + 'trap server_cleanup EXIT\nswitch "$REL"\nPHASE=record\nKEPT=$HELD HELD=\n'
    names = ["switch", "switch_notes", "server_cleanup", "kept_note"]
    done = run(tmp_path, names, setup, call, path=f"{stub.parent}:/usr/bin:/bin")
    assert done.returncode != 0 and (tmp_path / "current").readlink() == rel and rel.is_dir()
    said = [line for line in done.stdout.splitlines() if not line.startswith("rm -rf -- ")]
    assert said == ["record_notes", f"units_notes {rel}/workshop/adminserver",
                    kept_line(tmp_path)], done.stdout  # fmt: skip
    lines = done.stdout.splitlines()
    assert not [x for x in lines if x.startswith(("inflight ", f"rm -rf -- {rel}"))], done.stdout


@pytest.mark.parametrize("fails", ["ln", "mv"])
def test_a_switch_that_fails_before_or_at_its_rename_is_a_failure_before_it(tmp_path, fails):
    """#1456's Codex, round 4: `PHASE=switch` is the rename's alone. A `ln -s` that fails, or an
    `mv` that returns a failure (no rename), is an ordinary failure before the switch: the
    release is removed and the hold withdrawn, as before #1422, and no line says `current` may
    name either release. Only a rename cut by a signal does (the test above). The phase is set
    in one place, `switch()`, just before its `mv`, which server_main no longer sets before it."""
    assert re.findall(r"^\s*PHASE=switch$", TEXT, re.M) == ["  PHASE=switch"]
    assert re.search(r"^  PHASE=switch\n  mv -T ", function("switch"), re.M)
    old, rel = tmp_path / "releases" / "v0.3.0", tmp_path / "releases" / "v0.3.1"
    old.mkdir(parents=True)
    rel.mkdir()
    (tmp_path / "current").symlink_to(old)
    stub = tmp_path / "bin" / fails
    stub.parent.mkdir()
    stub.write_text("#!/bin/sh\nexit 1\n")
    stub.chmod(0o755)
    setup = (
        f"OPT={tmp_path} PREFIX={tmp_path} REL={rel} V=v0.3.1 HELD={KEPT} KEPT='' HELD_BY=0 "
        f"IN_BAND='' CONSOLE_HOST='' BUILDING={rel} WHEEL_BUILD='' WORK='' PHASE='' LEFT=()\n"
    )
    rm = 'rm() { if [ "$1" = -f ]; then command rm "$@"; else echo "rm $*"; fi; }\n'
    call = rm + 'trap server_cleanup EXIT\nswitch "$REL"\nPHASE=record\nKEPT=$HELD HELD=\n'
    names = ["switch", "switch_notes", "server_cleanup", "kept_note"]
    done = run(tmp_path, names, setup, call, path=f"{stub.parent}:/usr/bin:/bin")
    assert done.returncode != 0 and (tmp_path / "current").readlink() == old
    assert done.stdout.splitlines() == [
        f"inflight --withdraw {KEPT}",
        f"rm -rf -- {rel} /nonexistent",
        "rm -rf -- /nonexistent",
    ], done.stdout


def test_a_bootstraps_lines_start_the_bot_never_restart_it(tmp_path):
    """#1456's Codex, round 4: at a bootstrap no hold is kept, and a signal can land after
    systemd has accepted the bot's start, before the run took it for restarted: its lines give
    `systemctl start` for the bot, which starts one that is down and leaves one that runs alone,
    never a restart, which would cut what it has taken since."""
    setup = switched(tmp_path).replace(f"KEPT={KEPT}", "KEPT=''") + "PHASE=restart BOOTING=1\n"
    setup += "LEFT=(zab-admin-config.path zab-admin-bot.service zab-admin-collector.service)\n"
    done = run(tmp_path, RESTART, setup, "server_cleanup\n")
    said = done.stdout.splitlines()
    assert said[1:4] == [
        "  sudo systemctl enable zab-admin-config.path zab-admin-bot.service "
        "zab-admin-collector.service",
        "  sudo systemctl restart zab-admin-config.path zab-admin-collector.service",
        "  sudo systemctl start zab-admin-bot.service",
    ], done.stdout
    checked_only(done.stdout)


def test_with_interrupt_plans_the_bot_is_left_to_a_checked_last_line(tmp_path):
    """N4: `--interrupt-plans` holds nothing (HELD "-", KEPT "-" from the switch on), but its
    lines leave the bot's restart to a last line all the same, the check and the restart: a
    restart of the bot made later would cut what was approved since the deploy, which its reason
    never named. No withdrawal, and no hold to take over."""
    assert re.search(r'\[ -z "\$interrupt" \] \|\| \{ how=\(--report\) && HELD=-; \}', TEXT)
    setup = switched(tmp_path).replace(f"KEPT={KEPT}", "KEPT=-") + "PHASE=restart\n"
    setup += "LEFT=(zab-admin-bot.service zab-admin-collector.service)\n"
    done = run(tmp_path, RESTART, setup, "server_cleanup\n")
    said = done.stdout.splitlines()
    assert said[1:] == [
        "  sudo systemctl enable zab-admin-bot.service zab-admin-collector.service",
        "  sudo systemctl restart zab-admin-collector.service",
        "The last line below restarts zab-admin-bot.service, after its check.",
        "The bots' restart is left to you: once the deploy is finished as the lines above say, "
        "run on the server: " + CHECK.format(opt=tmp_path, also=""),
        "rm -rf -- /nonexistent",
    ], done.stdout
    assert "inflight" not in done.stdout.replace("zab.admin.inflight", "")
    checked_only(done.stdout)


def test_in_band_units_installed_by_hand_end_with_the_checked_restart(tmp_path):
    """#1380's Codex at e32bbabd (P2): in-band, the bot restarts itself once it has posted the
    result, before the deployer installs the units by hand, so it runs on its old unit's
    settings, which `daemon-reload` alone doesn't change. The lines then end with its restart,
    after the reload, and after the check."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "zab-admin-bot.service").write_text("")
    setup = (
        switched(tmp_path).replace(f"KEPT={KEPT}", "KEPT=''").replace("IN_BAND=''", "IN_BAND=P-1")
    )
    setup += f"SYSTEMD={tmp_path}/systemd\n"
    names = ["units_notes", "restart_notes", "but_the_bot", "stops_service"]
    done = run(tmp_path, names, setup, f"units_notes {src}\n")
    said = done.stdout.splitlines()
    reload = said.index("  sudo systemctl daemon-reload")
    but_the_bot = [s for s in SERVICES if s != "zab-admin-bot.service"]
    assert said[reload + 1 :] == [
        f"  sudo systemctl enable {' '.join(SERVICES)}",
        f"  sudo systemctl restart zab-admin-imds.service {' '.join(but_the_bot)}",
        "  sudo systemctl stop zab-admin-starter.service",
        "  " + CHECK.format(opt=tmp_path, also=""),
    ], done.stdout
    checked_only(done.stdout)


#: A record cut mid-way by a full disk, as `record`'s append leaves it: no newline at its end
CUT = '{"ts":"2026-12-09T10:00:00Z","event":"upgrade","version":"v0.3.0","commit":"ab'
OLD = json.dumps({"event": "bootstrap", "version": "v0.2.9", "commit": "c" * 40}) + "\n"


def readers(record: pathlib.Path) -> dict:
    """What each reader of `deploys.jsonl` takes from it: the commit `upgradehelper.deployed`
    names for v0.3.1 (deploy.sh's `base_is_running` reads it the same way), the SHA-256 that
    `kept.recorded_sha256` gives the wheel `x.whl`, and what `bot.copy_deploys` copies into the
    audit log, by digest, once each: a line it can't read as `unreadable`."""
    paths = SimpleNamespace(opt=str(record.parent))
    copied, seen = [], set()
    for _, line in bot._read_lines(str(record)):
        digest = hashlib.sha256(line).hexdigest()
        if digest not in seen:  # as `copy_deploys` checks the ledger's digests
            seen.add(digest)
            copied.append(bot._deploy_value(line))
    kept_at = kept.DEPLOYS
    kept.DEPLOYS = str(record)
    try:
        wheel = kept.recorded_sha256("x.whl")
    finally:
        kept.DEPLOYS = kept_at
    return {"commit": upgradehelper.deployed(paths, "v0.3.1"), "wheel": wheel, "copied": copied}


def test_an_append_after_a_cut_one_ends_its_line_first(tmp_path):
    """Item 1c, by its changed criterion (7567389182): a file whose last record was cut
    mid-way (a full disk), then `record`'s append: the cut bytes stay one line, which every
    reader skips (the bot copies it once, as `unreadable`), and the record is a line of its own,
    which every reader takes. Before, the record joined the cut line, and no reader took it."""
    record = tmp_path / "deploys.jsonl"
    record.write_text(OLD + CUT)
    setup = f"OPT={tmp_path} PREFIX={tmp_path} " + RECORDED
    done = run(tmp_path, RECORD, setup,
               'record_line upgrade \',"from":"v0.3.0"\'\nrecord\necho "$RECORD"\n')  # fmt: skip
    assert done.returncode == 0, done.stderr
    full = done.stdout.splitlines()[-1]
    assert record.read_text() == OLD + CUT + "\n" + full + "\n"
    found = readers(record)
    assert found["commit"] == "a" * 40 and found["wheel"] is None
    assert found["copied"][1] == {"unreadable": CUT}
    assert found["copied"][2] == json.loads(full)


def repair(tmp_path, record: pathlib.Path, wheel: bool = False) -> list[str]:
    """`record_notes`' repair line for a record that failed to append, as deploy.sh prints it,
    and the record: `sudo` dropped, the deploy lock under `tmp_path`, as a test runs it."""
    (tmp_path / "run").mkdir(exist_ok=True)
    setup = f"OPT={tmp_path} PREFIX={tmp_path} " + RECORDED
    kind = "wheel ',\"wheel\":\"x.whl\",\"sha256\":\"" + "e" * 64 + "\"'" if wheel else (
        "upgrade ',\"from\":\"v0.3.0\"'")  # fmt: skip
    done = run(tmp_path, RECORD, setup, f'record_line {kind}\nrecord_notes\necho "$RECORD"\n')
    said = done.stdout.splitlines()
    assert said[1].startswith("  sudo flock "), done.stdout
    return [said[1].removeprefix("  ").replace("sudo ", ""), said[-1]]


def test_the_repair_pasted_twice_adds_the_record_twice_which_readers_take_once(tmp_path):
    """Item 1c (7567389182): the repair is the append again, under the deploy lock, ending a
    cut line first, and it truncates nothing. Pasted twice, it adds the record twice: the two
    lines are the same bytes, so `copy_deploys` copies one (by digest), and the others take the
    last of a version's or a wheel's records, the same both times."""
    record = tmp_path / "deploys.jsonl"
    record.write_text(OLD + CUT)
    line, full = repair(tmp_path, record, wheel=True)
    for _ in range(2):
        subprocess.run(["/bin/bash", "-c", line], check=True, cwd=tmp_path)  # noqa: S603
    assert record.read_text() == OLD + CUT + "\n" + full + "\n" + full + "\n"
    found = readers(record)
    assert found["wheel"] == "e" * 64
    assert found["copied"] == [json.loads(OLD), {"unreadable": CUT}, json.loads(full)]


def test_the_repair_waits_for_an_append_under_the_lock(tmp_path):
    """Item 1c (7567389182): a repair pasted while a deploy appends holds back until that
    deploy's lock is free, then ends whatever line the deploy left, a cut one here, and adds its
    record: never written into the middle of the other's append."""
    record = tmp_path / "deploys.jsonl"
    record.write_text(OLD)
    line, full = repair(tmp_path, record)
    lock = (tmp_path / "run" / "zab-admin-deploy.lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX)  # a deploy's server half, which holds it (fd 9)
    pasted = subprocess.Popen(["/bin/bash", "-c", line], cwd=tmp_path)  # noqa: S603
    try:
        time.sleep(0.3)  # long enough for an append that didn't wait to be seen
        assert pasted.poll() is None and record.read_text() == OLD
        with record.open("a") as f:  # the deploy's own append, cut
            f.write(CUT)
    finally:
        lock.close()  # the deploy ends
    assert pasted.wait(timeout=30) == 0
    assert record.read_text() == OLD + CUT + "\n" + full + "\n"


def test_base_signers_reads_whole_records_alone(tmp_path):
    """#1460's Codex, rounds 1 and 2: deploy.sh's own reader, `base_is_running`
    (`--base-signers`), takes the commit of the last bootstrap or upgrade record of the running
    release, each line read as JSON on its own. A record of it cut before its commit's closing
    quote, after a whole one, is skipped, as the bot's readers skip it, where `grep | tail -n 1`
    took it and refused the base ("names no commit"); and so is one an older deploy joined to a
    later record (a wheel's of another release), from whose second half `grep` took the commit,
    which the base check could then accept."""
    record = tmp_path / "deploys.jsonl"
    whole = json.dumps({"ts": "t", "event": "upgrade", "version": "v0.3.1", "commit": "a" * 40},
                       separators=(",", ":"))  # fmt: skip
    cut = '{"ts":"u","event":"upgrade","version":"v0.3.1","commit":"ab'
    wheel = json.dumps({"event": "wheel", "version": "v0.3.1", "wheel": "x.whl"})
    joined = cut + json.dumps({"event": "wheel", "version": "v0.3.2", "commit": "b" * 40},
                              separators=(",", ":"))  # fmt: skip
    record.write_text(OLD + whole + "\n" + joined + "\n" + cut + "\n" + wheel + "\n")
    (hex_re,) = re.findall(r"^HEX_RE=.*\n", TEXT, re.M)
    (program,) = re.findall(r"^RECORDED_PY='.*?'\n", TEXT, re.S | re.M)
    setup = (hex_re + program + f"HOST=admin.test RP='' RECORDS={record}\n"
             'remote() { cat "$RECORDS"; }\ndie() { echo "deploy.sh: $*"; exit 1; }\n')  # fmt: skip
    done = run(tmp_path, ["base_is_running"], setup, f"base_is_running v0.3.1 {'a' * 40} v0.3.1\n")
    assert done.returncode == 0 and done.stdout == (
        f"--base-signers: the base, v0.3.1, is {'a' * 40}, the commit admin.test's deploy record "
        "names for it.\n"
    ), done.stdout + done.stderr


def test_a_last_byte_that_cant_be_read_ends_the_line_all_the_same(tmp_path):
    """#1460's Codex, round 1: where `tail` can't read the file's last byte, `record` writes a
    newline before the record all the same, never nothing, which would join it to a cut line.
    On a file that ended whole, that is one blank line, which every reader skips."""
    record = tmp_path / "deploys.jsonl"
    record.write_text(OLD)
    stub = tmp_path / "bin" / "tail"
    stub.parent.mkdir()
    stub.write_text("#!/bin/sh\nexit 1\n")  # a read that fails, and says nothing
    stub.chmod(0o755)
    setup = f"OPT={tmp_path} PREFIX={tmp_path} " + RECORDED
    done = run(tmp_path, RECORD, setup,
               'record_line upgrade \',"from":"v0.3.0"\'\nrecord\necho "$RECORD"\n',
               path=f"{stub.parent}:/usr/bin:/bin")  # fmt: skip
    assert done.returncode == 0, done.stderr
    full = done.stdout.splitlines()[-1]
    assert record.read_text() == OLD + "\n" + full + "\n"
    found = readers(record)
    assert found["commit"] == "a" * 40
    assert found["copied"] == [json.loads(OLD), json.loads(full)]


#: main's `base_is_running` reader before #1460 (as of 4a1358e3), for the comparison below
MAIN_READER = (
    """grep -E '"event":"(bootstrap|upgrade)"' | grep -F "\\"version\\":\\"$1\\"" | """
    """tail -n 1 | sed -n 's/.*"commit":"\\([0-9a-f]*\\)".*/\\1/p'"""
)


def test_base_signers_refuses_a_forged_commit_as_main_did(tmp_path):
    """#1460's Codex, round 3: a record whose `commit` is 40 hex digits and an escaped newline.
    RECORDED_PY decodes it, and bash's command substitution would strip the newline, so the
    commit is checked on the decoded string first: refused, "names no commit", as main's `sed`
    refused it (its closing quote isn't right after the digits). The check is never weaker than
    main's."""
    record = tmp_path / "deploys.jsonl"
    forged = '{"ts":"t","event":"upgrade","version":"v0.3.1","commit":"' + "a" * 40 + '\\n"}'
    record.write_text(OLD + forged + "\n")
    assert json.loads(forged)["commit"] == "a" * 40 + "\n"
    (hex_re,) = re.findall(r"^HEX_RE=.*\n", TEXT, re.M)
    (program,) = re.findall(r"^RECORDED_PY='.*?'\n", TEXT, re.S | re.M)
    setup = (hex_re + program + f"HOST=admin.test RP='' RECORDS={record}\n"
             'remote() { cat "$RECORDS"; }\ndie() { echo "deploy.sh: $*"; exit 1; }\n')  # fmt: skip
    done = run(tmp_path, ["base_is_running"], setup, f"base_is_running v0.3.1 {'a' * 40} v0.3.1\n")
    assert done.returncode == 1 and done.stdout == (
        "deploy.sh: --base-signers: admin.test's deploy record names no commit for v0.3.1\n"
    ), done.stdout + done.stderr
    main = subprocess.run(  # noqa: S603 - main's pipeline, this test's text
        ["/bin/bash", "-c", f"set -o pipefail; {MAIN_READER} || true", "bash", "v0.3.1"],
        input=record.read_text(), capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert main.stdout == "", main.stdout  # no commit there either


def test_a_last_line_that_ends_in_nul_is_ended_first(tmp_path):
    """#1460's Codex, round 3: a damaged last line that ends in a NUL byte (a file's tail left
    zero-filled after a crash), which bash's command substitution drops and so read as a
    newline: the last byte is compared by its value, so `record` and the repair each write a
    newline before the record, which is then a line of its own, and every JSON reader takes it."""
    record = tmp_path / "deploys.jsonl"
    record.write_bytes((OLD + CUT).encode() + b"\0")
    setup = f"OPT={tmp_path} PREFIX={tmp_path} " + RECORDED
    done = run(tmp_path, RECORD, setup,
               'record_line upgrade \',"from":"v0.3.0"\'\nrecord\necho "$RECORD"\n')  # fmt: skip
    assert done.returncode == 0, done.stderr
    full = done.stdout.splitlines()[-1]
    assert record.read_bytes() == (OLD + CUT).encode() + b"\0\n" + full.encode() + b"\n"
    found = readers(record)
    assert found["commit"] == "a" * 40 and found["copied"][-1] == json.loads(full)
    record.write_bytes((OLD + CUT).encode() + b"\0")  # the repair the same
    line, full = repair(tmp_path, record)
    subprocess.run(["/bin/bash", "-c", line], check=True, cwd=tmp_path)  # noqa: S603
    assert record.read_bytes() == (OLD + CUT).encode() + b"\0\n" + full.encode() + b"\n"


def test_base_signers_reads_the_records_bytes_whole(tmp_path):
    """#1460's Codex, round 4: a record that a NUL after its closing brace damaged doesn't read
    as JSON, but bash drops a NUL from a variable, and the record then read: so the deploy
    record goes to `RECORDED_PY` through a pipe, its bytes whole. A whole record of the release
    naming commit A, then one naming B with a NUL after it: A is the commit, B is refused."""
    a, b = "a" * 40, "b" * 40
    whole = json.dumps({"ts": "t", "event": "upgrade", "version": "v0.3.1", "commit": a},
                       separators=(",", ":"))  # fmt: skip
    damaged = json.dumps({"ts": "u", "event": "upgrade", "version": "v0.3.1", "commit": b},
                         separators=(",", ":"))  # fmt: skip
    record = tmp_path / "deploys.jsonl"
    record.write_bytes((OLD + whole + "\n" + damaged).encode() + b"\0\n")
    (hex_re,) = re.findall(r"^HEX_RE=.*\n", TEXT, re.M)
    (program,) = re.findall(r"^RECORDED_PY='.*?'\n", TEXT, re.S | re.M)
    setup = (hex_re + program + f"HOST=admin.test RP='' RECORDS={record}\n"
             'remote() { cat "$RECORDS"; }\ndie() { echo "deploy.sh: $*"; exit 1; }\n')  # fmt: skip
    for base, ok in ((a, True), (b, False)):
        done = run(tmp_path, ["base_is_running"], setup, f"base_is_running v0.3.1 {base} v0.3.1\n")
        assert (done.returncode == 0) is ok, done.stdout + done.stderr
        assert (f"is {base}, the commit" in done.stdout) is ok, done.stdout
        assert ok or f"v0.3.1 is {b} here, {a} in admin.test's deploy record" in done.stdout
