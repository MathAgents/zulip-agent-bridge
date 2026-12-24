"""`deploy.sh`'s `place_wheel` records a fleet wheel before it places it (#1462 item 24; ADMIN
§1.6, §2.6). Before, it renamed the wheel into place and then appended its `wheel` record, so a
run cut between the two (a signal, a `kill -9`, a power loss) or a full disk that cut the record
left a wheel that no record names. `!rollout` took such a wheel without its SHA-256 check, and
every documented next step found it "already there" and recorded nothing; since #1462's last part
the readers' `not_as_placed` refuses it, and names the one command that places and records it
(`test_the_refusals_command_places_the_wheel_from_each_state`). Now the record goes first, on
disk (`sync`) before the rename, and a record that fails stops the run before it: what a cut
leaves is a record without its wheel, which `!rollout` refuses as no wheel and the same run again
places.

Each test runs deploy.sh's own functions in bash, as `test_deploy_recovery` does, over a
stand-in for one command that signals the shell (TERM, or KILL) at a point of the run, in
milliseconds: no deploy build. Then the same run again, the paste, and both readers of the
record (`kept.recorded_sha256`, `push_config.recorded_sha256`) on what is left. Bash alone,
deploy.sh's server half: `deploy_rig` (AGENTS.md §4.4). The last tests hold the read-only
command that lists a server's wheels no record names with their own SHA-256 (the PR's live
checks), against each state a run can leave."""

import ast
import hashlib
import io
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
from contextlib import redirect_stdout

import push_config as pc
import pytest

from zab.admin import kept, upgradehelper

pytestmark = pytest.mark.deploy_rig
DEPLOY = pathlib.Path(__file__).resolve().parents[2] / "workshop" / "adminserver" / "deploy.sh"
TEXT = DEPLOY.read_text()
SHA_RE = re.search(r"^SHA_RE=.*$", TEXT, re.M)[0]  # deploy.sh's own, for place_wheel
WHEEL_MAX = re.search(r"^WHEEL_MAX=\S+ \* \S+ \* \S+", TEXT, re.M)[0]  # and for wheel_there
NAME = "zulip_agent_bridge-0.3.1-py3-none-any.whl"
BYTES = b"PK\x03\x04 the fleet wheel's bytes, for its SHA-256 alone\n" * 4
SHA = hashlib.sha256(BYTES).hexdigest()
#: What `place_wheel` says when the wheel's record fails, as deploy.sh's `die` prints it.
UNPLACED = (
    f"deploy.sh: {NAME} was not placed: its record, the SHA-256 that !rollout takes for v0.3.1's "
    "fleet wheel, failed (above). Once its cause is fixed, run the same deploy.sh --wheel, or "
    "!upgrade-server, again: it records the wheel, then places it"
)
#: What `record` says when the RECORD made for a wheel isn't a whole one (#1462 item 35).
UNMADE = "The record of v0.3.1's fleet wheel could not be made whole, so none was added.\n"
#: Lines of a deploy's record recovery (`record_notes`, `record`), none of which a wheel's run
#: prints: its wheel is not placed when its record fails, and there is nothing to add by hand.
DEPLOYS_LINES = ("add it on the server", "sudo flock", "sudo chmod", "is current", "is placed for")


def function(name: str) -> str:
    """deploy.sh's function `name`, on one line or several (its first may end in a comment)."""
    (body,) = re.findall(rf"^{name}\(\) \{{(?: [^\n]*\}}\n|[^\n]*\n.*?^\}}\n)", TEXT, re.S | re.M)
    return body


#: deploy.sh's own, but the steps a wheel run's clean-up reaches only on a real server
FUNCTIONS = ["die", "note", "as_user", "record_line", "record", "record_notes", "server_cleanup",
             "sha256", "wheel_there", "place_wheel"]  # fmt: skip
PRELUDE = """set -euo pipefail
umask 077
shopt -s nullglob
end_build_processes() { :; }
inflight() { echo "inflight $*" >&2; }
kept_note() { echo kept_note >&2; }
"""


def script(t: pathlib.Path, extra: str = "") -> str:
    """A wheel run of `place_wheel`, as the server half's `--wheel` makes it, with its EXIT trap
    and under ZAB_DEPLOY_PREFIX's `as_user`, the shell's PID in `t/bash.pid` for a stand-in."""
    setup = (
        f"PREFIX={t} OPT={t}/opt VAR={t}/var V=v0.3.1 COMMIT={'a' * 40} MANIFEST={'b' * 64} "
        f"FILES_TREE={'c' * 64} SUDO_USER=alice RECORD='' RECORD_OF='' REL='' PHASE='' HELD='' "
        f"KEPT='' BUILDING='' WHEEL_BUILD='' WORK='' HELD_BY=0\nPASS=() LEFT=()\n{SHA_RE}\n"
        f"{WHEEL_MAX}\n"
    )
    return (PRELUDE + setup + "".join(function(n) for n in FUNCTIONS) + extra
            + f"echo $$ >{t}/bash.pid\ntrap server_cleanup EXIT\n"
            + f"place_wheel {NAME} {t}/payload/{NAME} {SHA}\n")  # fmt: skip


def run(t: pathlib.Path, extra: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - a fixed script, its values from this test
        ["/bin/bash", "-c", script(t, extra)], env={"PATH": f"{t}/bin:/usr/bin:/bin"}, cwd=t,
        capture_output=True, text=True, check=False, timeout=60,
    )  # fmt: skip


def server(t: pathlib.Path, records: str | None = "") -> None:
    """The server's directories, the payload's wheel, and `deploys.jsonl` holding `records`
    (None: no file yet, as before a first record)."""
    for d in ("opt", "var/releases/wheels", "run", "payload", "bin"):
        (t / d).mkdir(parents=True)
    (t / "payload" / NAME).write_bytes(BYTES)
    if records is not None:
        (t / "opt" / "deploys.jsonl").write_text(records)
        (t / "opt" / "deploys.jsonl").chmod(0o644)


#: A stand-in for COMMAND whose arguments hold MATCH: once (it removes `armed`), before or after
#: the real command, it waits for the shell to be asleep waiting for it (its state S), signals
#: it, then waits for it to have ended, so that each case has the order it names on any runner (a
#: TERM that lands as bash forks is acted on only once the child has ended, #1466). Each wait
#: gives up after 500 tries of 0.01 s. Its output never holds the test's pipes.
STUB = """#!/bin/bash
if [ -e {t}/armed ] && [[ "$*" == *"{match}"* ]]; then
  rm -f {t}/armed
  exec >/dev/null 2>&1
  {before}
  pid=$(cat {t}/bash.pid)
  i=0
  until [ $i -ge 500 ] || [ "$(cut -d' ' -f3 /proc/$pid/stat 2>/dev/null)" = S ]; do
    sleep 0.01; i=$((i + 1))
  done
  kill -{sig} "$pid"
  i=0
  while [ $i -lt 500 ] && s=$(cut -d' ' -f3 /proc/$pid/stat 2>/dev/null) && [ "$s" != Z ]; do
    sleep 0.01; i=$((i + 1))
  done
  exit 0
fi
exec {real} "$@"
"""


def stub(t: pathlib.Path, command: str, match: str, when: str, sig: str) -> None:
    real = next(p for p in (f"/usr/bin/{command}", f"/bin/{command}") if os.path.exists(p))
    before = "" if when == "before" else f'{real} "$@" || exit $?'
    path = t / "bin" / command
    path.write_text(STUB.format(t=t, match=match, before=before, sig=sig, real=real))
    path.chmod(0o755)
    (t / "armed").touch()


def readers(t: pathlib.Path, monkeypatch) -> tuple[object, object]:
    """What both readers take as the wheel's recorded SHA-256 (None: no record names it)."""
    monkeypatch.setattr(kept, "DEPLOYS", str(t / "opt" / "deploys.jsonl"))
    monkeypatch.setattr(pc, "DEPLOYS", t / "opt" / "deploys.jsonl")
    return kept.recorded_sha256(NAME), pc.recorded_sha256(NAME)


def wheel(t: pathlib.Path) -> pathlib.Path:
    return t / "var" / "releases" / "wheels" / NAME


def lines(t: pathlib.Path) -> list[bytes]:
    return (t / "opt" / "deploys.jsonl").read_bytes().splitlines()


def mode(t: pathlib.Path) -> int:
    return (t / "opt" / "deploys.jsonl").stat().st_mode & 0o777


def pasted(t: pathlib.Path, monkeypatch) -> subprocess.CompletedProcess:
    """The same run again, as the paste makes it: it places and records, or finds the wheel."""
    again = run(t)
    assert again.returncode == 0, again.stderr
    assert wheel(t).read_bytes() == BYTES
    assert readers(t, monkeypatch) == (SHA, SHA)
    assert mode(t) == 0o644
    return again


@pytest.mark.parametrize("sig", ["TERM", "KILL"])
def test_a_cut_after_the_rename_leaves_the_wheel_recorded(tmp_path, monkeypatch, sig):
    """A4: a signal or a kill right after the rename. Before, the wheel was then placed and no
    record named it: both readers found none, so `!rollout` took it unchecked, and the paste said
    `… is already there` and recorded nothing. Now its record is there already."""
    server(tmp_path)
    stub(tmp_path, "mv", f"{NAME}.new", "after", sig)
    done = run(tmp_path)
    assert not (tmp_path / "armed").exists(), done.stderr  # it signalled
    assert done.returncode != 0 and done.stderr == "", done.stderr  # the clean-up says nothing
    assert wheel(tmp_path).read_bytes() == BYTES
    assert readers(tmp_path, monkeypatch) == (SHA, SHA)
    again = pasted(tmp_path, monkeypatch)
    assert again.stderr == f"{NAME} is already there: SHA-256 {SHA}.\n"
    assert len(lines(tmp_path)) == 1


@pytest.mark.parametrize("sig", ["TERM", "KILL"])
def test_a_cut_between_the_record_and_the_rename_leaves_no_wheel(tmp_path, monkeypatch, sig):
    """A4 prime: a signal or a kill once the record is on disk, before the rename. No wheel is
    placed, so `!rollout` refuses it as no wheel (`actions.wheel_of`); the paste places it and
    records it again, the same SHA-256, which both readers take (the last line naming it)."""
    server(tmp_path)
    stub(tmp_path, "sync", "deploys.jsonl", "after", sig)
    done = run(tmp_path)
    assert not (tmp_path / "armed").exists(), done.stderr  # it signalled, at the `sync`
    assert done.returncode != 0 and done.stderr == "", done.stderr
    assert not wheel(tmp_path).exists() and wheel(tmp_path).with_name(f"{NAME}.new").exists()
    assert readers(tmp_path, monkeypatch) == (SHA, SHA)
    again = pasted(tmp_path, monkeypatch)
    assert again.stderr == f"Placed {NAME} for !rollout: SHA-256 {SHA}.\n"
    assert len(lines(tmp_path)) == 2


@pytest.mark.parametrize("sig", ["TERM", "KILL"])
@pytest.mark.parametrize("created", [False, True], ids=["file-there", "file-created"])
def test_a_cut_before_the_records_mode_leaves_no_wheel(tmp_path, monkeypatch, sig, created):
    """A6: a signal or a kill after the append, before its `chmod 0644`. Where this append made
    `deploys.jsonl` (no record before it, as after a first bootstrap cut before its own), the
    file is 0600 under the server half's `umask 077`, which the bot, `zab-admin`, can't read.
    Before, the wheel was then placed, and the paste said `… is already there` and left the
    mode as it was, so every `!rollout` of it was refused until a `chmod` by hand. Now no wheel
    is placed, and the paste records it again, which sets the mode, then places it."""
    server(tmp_path, None if created else "")
    stub(tmp_path, "chmod", "0644", "before", sig)
    done = run(tmp_path)
    assert not (tmp_path / "armed").exists(), done.stderr
    assert done.returncode != 0 and done.stderr == "", done.stderr
    assert not wheel(tmp_path).exists()
    assert mode(tmp_path) == (0o600 if created else 0o644)
    assert readers(tmp_path, monkeypatch) == (SHA, SHA)
    again = pasted(tmp_path, monkeypatch)
    assert again.stderr == f"Placed {NAME} for !rollout: SHA-256 {SHA}.\n"


def test_a_full_disk_that_cuts_the_record_places_no_wheel(tmp_path, monkeypatch):
    """A5: the record's append cut short, as by a full disk (here `ulimit -f`, its `SIGXFSZ`
    ignored, so that the write fails as `ENOSPC` would). Before, the wheel was placed with a cut
    line that no reader parses, and the run gave an append to run by hand, which the paste
    didn't. Now no wheel is placed, the run says to run it again, and the paste records it on a
    line of its own, after the cut one (`record`'s end first, #1460), then places it."""
    older = json.dumps({"ts": "2026-12-01T00:00:00Z", "event": "upgrade", "pad": "p" * 800})
    server(tmp_path, older + "\n")
    done = run(tmp_path, "trap '' XFSZ\nulimit -f 1\n")
    assert done.returncode == 1, done.stderr
    assert done.stderr.endswith(UNPLACED + "\n"), done.stderr
    assert not any(line in done.stderr for line in DEPLOYS_LINES), done.stderr
    assert not wheel(tmp_path).exists()
    cut = lines(tmp_path)[-1]
    assert cut.startswith(b'{"ts":') and not cut.endswith(b"}")  # cut, unparsed
    assert readers(tmp_path, monkeypatch) == (None, None)
    pasted(tmp_path, monkeypatch)
    assert lines(tmp_path)[-2] == cut and json.loads(lines(tmp_path)[-1])["sha256"] == SHA


@pytest.mark.parametrize("fails", ["append", "mode", "sync"])
def test_a_record_that_fails_says_the_wheel_was_not_placed(tmp_path, monkeypatch, fails):
    """A record that fails, not cut: its append (`deploys.jsonl` a directory), its `chmod 0644`,
    or its `sync`. The run stops before the rename, so its line says the wheel was not placed and
    to run it again, which records it anew. Before, the wheel was placed first, and the lines
    said it was placed and gave the append, or the `chmod`, to run by hand (`record_notes`)."""
    server(tmp_path, None if fails == "append" else "")
    if fails == "append":
        (tmp_path / "opt" / "deploys.jsonl").mkdir()
    else:
        command, match = ("chmod", "0644") if fails == "mode" else ("sync", "deploys.jsonl")
        failing = tmp_path / "bin" / command
        failing.write_text(f'#!/bin/sh\ncase "$*" in *"{match}"*) exit 1 ;; esac\n'
                           f'exec /usr/bin/{command} "$@"\n')  # fmt: skip
        failing.chmod(0o755)
    done = run(tmp_path)
    assert done.returncode == 1
    assert done.stderr.endswith(UNPLACED + "\n"), done.stderr
    assert not any(line in done.stderr for line in DEPLOYS_LINES), done.stderr
    assert not wheel(tmp_path).exists()


#: A stand-in for COMMAND whose arguments hold MATCH: once, it fails (`fails`, exit 1, nothing
#: printed), kills itself (`self-…`), or kills its parent, the command substitution it runs in
#: (`subshell-…`), and not the shell.
TREE_STUB = """#!/bin/bash
if [ -e {t}/armed ] && [[ "$*" == *"{match}"* ]]; then
  rm -f {t}/armed
  exec 2>/dev/null
  {act}
fi
exec {real} "$@"
"""
ACTS = {"fails": "exit 1", "self-KILL": "kill -KILL $$", "self-TERM": "kill -TERM $$",
        "subshell-KILL": 'kill -KILL "$PPID"; exit 0',
        "subshell-TERM": 'kill -TERM "$PPID"; exit 0'}  # fmt: skip
#: Each command `record` and `record_line` run for a wheel, which `place_wheel` calls in
#: `{ record … && sync …; } ||`, where errexit is off (#1514's Codex, round 2), and the ways each
#: ends: `date` inside the `$(printf …)` that makes RECORD, whose subshell it can end; the
#: record's `chmod 0644` and the `sync`, run by the shell itself. The append, bash's own
#: `printf`, fails only as `test_a_record_that_fails_says_the_wheel_was_not_placed[append]` has it.
TREE = [
    *((("date", "+%Y"), act) for act in ACTS),
    *((("chmod", "0644"), act) for act in ("fails", "self-KILL", "self-TERM")),
    *((("sync", "deploys.jsonl"), act) for act in ("fails", "self-KILL", "self-TERM")),
]


def tree_stub(t: pathlib.Path, command: str, match: str, act: str) -> None:
    real = next(p for p in (f"/usr/bin/{command}", f"/bin/{command}") if os.path.exists(p))
    path = t / "bin" / command
    path.write_text(TREE_STUB.format(t=t, match=match, act=ACTS[act], real=real))
    path.chmod(0o755)
    (t / "armed").touch()


@pytest.mark.parametrize(("step", "act"), TREE, ids=[f"{s[0]}-{a}" for s, a in TREE])
def test_a_step_of_the_record_that_ends_stops_before_the_rename(tmp_path, monkeypatch, step, act):
    """Each step of a wheel's record failing, killed alone, or ending the substitution it runs
    in, and not the shell: the run stops before the rename, says the wheel was not placed, and
    leaves `deploys.jsonl` holding no blank or cut line, nothing at all where RECORD wasn't made
    (`date`), the whole record where only its mode or its `sync` failed. The same run again
    places and records the wheel. At 3ed5026f errexit was off in that call, unchecked: a
    `$(printf …)` ended alone left RECORD empty, and the run appended a blank line, placed the
    wheel and said `Placed …`; a `date` that failed gave a record with no time, appended."""
    command, match = step
    server(tmp_path)
    tree_stub(tmp_path, command, match, act)
    done = run(tmp_path)
    assert not (tmp_path / "armed").exists(), done.stderr  # it acted
    assert done.returncode == 1, done.stderr
    assert done.stderr.endswith(UNPLACED + "\n"), done.stderr
    assert not any(line in done.stderr for line in DEPLOYS_LINES), done.stderr
    assert not wheel(tmp_path).exists()
    kept_lines = lines(tmp_path)
    if command == "date":  # said: a substitution killed alone prints nothing itself (item 35)
        assert kept_lines == [], kept_lines
        assert UNMADE + UNPLACED in done.stderr, done.stderr
    else:
        (only,) = kept_lines
        assert json.loads(only)["sha256"] == SHA, kept_lines
    again = pasted(tmp_path, monkeypatch)
    assert again.stderr == f"Placed {NAME} for !rollout: SHA-256 {SHA}.\n"


@pytest.mark.parametrize("command", ["tail", "od"])
@pytest.mark.parametrize("act", list(ACTS))
def test_a_failed_read_of_the_records_end_still_appends_it_whole(
    tmp_path, monkeypatch, command, act
):
    """The read of `deploys.jsonl`'s last byte (`tail | od`, in an `if` condition, where errexit
    never applies, on main either) failing, killed, or its substitution ended: by #1460's design
    the record then goes after a newline, on a line of its own, a blank one before it at worst,
    which the readers skip. The run goes on and places the wheel, recorded: no hole, and not
    changed here (#1514's Codex, round 2)."""
    older = json.dumps({"ts": "2026-12-01T00:00:00Z", "event": "upgrade", "version": "v0.3.0"})
    server(tmp_path, older + "\n")
    tree_stub(tmp_path, command, "" if command == "od" else "deploys.jsonl", act)
    done = run(tmp_path)
    assert not (tmp_path / "armed").exists(), done.stderr
    assert done.returncode == 0, done.stderr
    assert wheel(tmp_path).read_bytes() == BYTES
    assert readers(tmp_path, monkeypatch) == (SHA, SHA)
    kept_lines = lines(tmp_path)
    assert kept_lines[0] == older.encode() and json.loads(kept_lines[-1])["sha256"] == SHA
    assert kept_lines[1:-1] in ([], [b""]), kept_lines


#: What `place_wheel` says when the SHA-256 it is given isn't one (#1514's review, round 2).
UNREAD = (
    f"deploy.sh: {NAME} was not placed: its SHA-256 was not read, so nothing was recorded. Once "
    "the cause is fixed, run the same deploy.sh --wheel, or !upgrade-server, again: it records "
    "the wheel, then places it"
)


def build_script(t: pathlib.Path) -> str:
    """The server half's `--build-wheel` branch (`!upgrade-server`'s), verbatim from deploy.sh,
    as a function: the wheel built, here a copy of the payload's, into WORK, then placed with
    `$(sha256 <…)` for its SHA-256, an argument's substitution, which errexit never sees."""
    start = '  if [ "$build_wheel" = 1 ]; then'
    i = TEXT.index(start)
    body = TEXT[i : TEXT.index("\n  fi\n", i) + len("\n  fi\n")]
    assert TEXT.count(start) == 1 and "place_wheel" in body, body
    extra = (
        f"build_wheel=1 wheel='' PAYLOAD={t}/payload WORK={t}/work\n"
        "install_uv() { :; }\nimds_active() { :; }\n"
        'server_wheel() { cp -- "$PAYLOAD/$1" "$WORK/$1"; }\n'
    )
    extra += "build() {\n" + body + "}\n"
    placed = f"place_wheel {NAME} {t}/payload/{NAME} {SHA}\n"
    return script(t, extra).replace(placed, f"mkdir -p {t}/work\nbuild\n")


def run_text(t: pathlib.Path, text: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - a fixed script, its values from this test
        ["/bin/bash", "-c", text], env={"PATH": f"{t}/bin:/usr/bin:/bin"}, cwd=t,
        capture_output=True, text=True, check=False, timeout=60,
    )  # fmt: skip


@pytest.mark.parametrize("command", ["sha256sum", "cut"])
@pytest.mark.parametrize("act", ["fails", "self-KILL", "subshell-KILL"])
def test_a_build_whose_sha256_is_not_read_places_nothing(tmp_path, monkeypatch, command, act):
    """`--build-wheel` gives `place_wheel` the SHA-256 of the wheel it built as an argument,
    `$(sha256 <…)`, whose failure errexit never sees: a `sha256sum` or `cut` that fails or is
    killed, or their substitution ended, gives an empty one. Before, the run then recorded
    `"sha256":""`, placed the wheel and said `Placed …`, exit 0: a record that names no bytes,
    which `!rollout` refuses until the wheel is moved aside, and which the next
    `!upgrade-server` finds there and keeps. Now `place_wheel` stops before the copy, writing
    nothing, and the same run again places the wheel and records it (#1514's review, round 2)."""
    server(tmp_path)
    tree_stub(tmp_path, command, "-f1" if command == "cut" else "", act)
    done = run_text(tmp_path, build_script(tmp_path))
    assert not (tmp_path / "armed").exists(), done.stderr  # it acted
    assert done.returncode == 1, done.stderr
    assert done.stderr.endswith(UNREAD + "\n"), done.stderr
    assert not wheel(tmp_path).exists(), done.stderr
    assert not wheel(tmp_path).with_name(f"{NAME}.new").exists()
    assert lines(tmp_path) == []
    (tmp_path / "bin" / command).unlink()
    again = run_text(tmp_path, build_script(tmp_path))
    assert again.returncode == 0, again.stderr
    assert again.stderr == f"Placed {NAME} for !rollout: SHA-256 {SHA}.\n"
    assert readers(tmp_path, monkeypatch) == (SHA, SHA)


#: Values that are not a SHA-256 as `sha256` prints one, none of them empty (#1462 item 39).
NOT_SHAS = [SHA[:-1], SHA + "0", SHA[:-1] + "g", SHA.upper(), SHA + "\r", SHA + "\n",
            SHA + " ", " " + SHA, "\n" + SHA, f"{SHA}\n{SHA}", SHA[:32], SHA + SHA,
            f"{SHA}  {NAME}", "sha256:" + SHA, SHA[:-1] + '"', SHA[:-1] + "\\", "-",
            "0"]  # fmt: skip


def test_a_value_that_is_no_sha256_places_nothing(tmp_path):
    """#1462 item 39: `place_wheel` takes 64 lower-case hex digits alone. With its pattern
    weakened to "not empty", every other test here passed, and some of these were placed and
    recorded, exit 0. Each stops before the copy, writing nothing."""
    server(tmp_path)
    text = script(tmp_path)
    call = f"place_wheel {NAME} {tmp_path}/payload/{NAME} {SHA}\n"
    assert text.count(call) == 1
    for bad in NOT_SHAS:
        bad_call = call.replace(f"{SHA}\n", shlex.quote(bad) + "\n")
        done = run_text(tmp_path, text.replace(call, bad_call))
        assert (done.returncode, done.stderr) == (1, UNREAD + "\n"), bad
        assert lines(tmp_path) == [] and list(wheel(tmp_path).parent.iterdir()) == [], bad


@pytest.mark.parametrize("act", list(ACTS))
def test_a_look_for_the_wheel_that_fails_replaces_nothing(tmp_path, act):
    """#1462 item 38: a look for a wheel of that name that fails or is killed stops the run.
    Before, two `test`s asked, and both failing read as "not there": the run then recorded the
    wheel and `mv -f` replaced the one in place, which a version's wheel never is."""
    server(tmp_path)
    wheel(tmp_path).write_bytes(b"the wheel there\n")
    tree_stub(tmp_path, "find", NAME, act)
    done = run(tmp_path)
    assert not (tmp_path / "armed").exists(), done.stderr  # it acted
    assert done.returncode == 1, done.stderr
    assert done.stderr.endswith(
        f"deploy.sh: whether {NAME} is there could not be read, so nothing was placed or "
        "recorded. Once the cause is fixed, run the same deploy.sh --wheel, or !upgrade-server, "
        "again\n"
    ), done.stderr
    assert wheel(tmp_path).read_bytes() == b"the wheel there\n" and lines(tmp_path) == []


#: What `place_wheel` says when it can't read the wheel there (#1462 item 38).
UNCOMPARED = (
    f"deploy.sh: {NAME} is there, but its SHA-256 could not be read, so it was not compared with "
    "this build and nothing was changed. Once the cause is fixed, run the same deploy.sh --wheel, "
    "or !upgrade-server, again\n"
)


@pytest.mark.parametrize("branch", ["--wheel", "--build-wheel"])
def test_a_name_there_that_is_no_regular_file_is_never_read_or_replaced(tmp_path, branch):
    """`wheel_there` finds a name of any kind, as `test -e` or `test -L` did, and either run
    stops at one that isn't a regular file, unread: a link to `/dev/zero`, or a FIFO, has no end,
    and the read would hold the deploy lock for ever (#1642's Codex, round 2). Nor is a file over
    64 MiB read, `kept.WHEEL_MAX`, which holds the lock for as long as it takes: here a sparse
    one, a byte too long. One of exactly 64 MiB is read. The line says what to do next (#1462)."""
    server(tmp_path)
    text = script(tmp_path) if branch == "--wheel" else build_script(tmp_path)
    there = wheel(tmp_path)

    def sparse(size: int) -> None:
        there.touch()
        os.truncate(there, size)

    most = kept.WHEEL_MAX
    odd = "is not a regular file"
    large = f"is {most + 1} bytes, over the {most} a check of a wheel reads"
    for make, why in ((lambda: there.symlink_to("nowhere"), odd),
                      (lambda: there.symlink_to("/dev/zero"), odd),
                      (lambda: os.mkfifo(there), odd),
                      (lambda: sparse(most + 1), large)):  # fmt: skip
        make()
        kind = there.lstat().st_mode
        done = run_text(tmp_path, text)
        assert (done.returncode, done.stderr) == (
            1, f"deploy.sh: {NAME} is there, and {why}, so it was not read and nothing was "
            f"changed. Move it aside, out of {tmp_path}/var/releases/wheels/, then run the same "
            "deploy.sh --wheel, or !upgrade-server, again\n")  # fmt: skip
        assert there.lstat().st_mode == kind and lines(tmp_path) == []
        there.unlink()
    sparse(most)
    done = run_text(tmp_path, text)
    assert ("there with other content" if branch == "--wheel" else "already there") in done.stderr


def test_only_a_comparison_that_ended_says_other_content(tmp_path):
    """#1462 item 38: "other content" only once the wheel there was read. A read that fails, with
    exit 1 too (`runuser`'s, before its command starts), or is killed compared nothing, and is
    said so (#1642's Codex, round 1). Before, each read as other bytes, as `cmp`'s exit. Each
    stops the run and changes nothing."""
    server(tmp_path)
    wheel(tmp_path).write_bytes(BYTES)
    for command, act in (("cat", "fails"), ("cat", "self-KILL"), ("sha256sum", "fails")):
        tree_stub(tmp_path, command, NAME if command == "cat" else "", act)
        cut = run(tmp_path)
        assert not (tmp_path / "armed").exists(), cut.stderr
        assert cut.returncode == 1 and cut.stderr.endswith(UNCOMPARED), cut.stderr
        assert "other content" not in cut.stderr and lines(tmp_path) == []
        (tmp_path / "bin" / command).unlink()
    wheel(tmp_path).write_bytes(b"other bytes\n")
    other = run(tmp_path)
    assert (other.returncode, other.stderr) == (
        1, f"deploy.sh: {NAME} is there with other content\n")  # fmt: skip
    assert wheel(tmp_path).read_bytes() == b"other bytes\n" and lines(tmp_path) == []


@pytest.mark.parametrize("command", ["cat", "sha256sum"])
def test_a_wheel_there_whose_sha256_is_not_read_is_never_given_another(tmp_path, command):
    """#1462 item 37: `--build-wheel` finds the wheel there and says its SHA-256, which the
    upgrade's result then gives the deployer to compare (`_WHEEL_SHA`). Before, the read was in
    the note's own argument, whose failure errexit never sees: a failed `cat` gave the SHA-256
    of no bytes, a failed `sha256sum` `SHA-256 .`, and the upgrade went on. Now it stops."""
    server(tmp_path)
    wheel(tmp_path).write_bytes(BYTES)
    tree_stub(tmp_path, command, NAME if command == "cat" else "", "fails")
    done = run_text(tmp_path, build_script(tmp_path))
    assert not (tmp_path / "armed").exists(), done.stderr
    assert (done.returncode, done.stderr) == (
        1, f"deploy.sh: {NAME} is there, but its SHA-256 could not be read, so nothing was built "
        "or changed\n")  # fmt: skip
    again = run_text(tmp_path, build_script(tmp_path))
    assert (again.returncode, again.stderr) == (
        0, f"{NAME} is already there, not built again: SHA-256 {SHA}.\n")  # fmt: skip


def test_old_and_new_wheel_records_read_alike(tmp_path, monkeypatch):
    """A server upgraded across this change holds `wheel` records placed before it (the wheel
    renamed first) and after it (recorded first). The record's bytes are the same: only when it
    is written changed. Both readers take each wheel's own SHA-256 from one file holding both,
    the readers of bootstrap and upgrade records skip both, and the apply helper's note of the
    placed SHA-256 (`_WHEEL_SHA`) reads `Placed …` and `… already there`, never the line of a
    wheel that was not placed."""
    old_name = "zulip_agent_bridge-0.3.0-py3-none-any.whl"
    old_sha = "d" * 64
    old = (  # as `record_line` wrote it before this change, for v0.3.0's wheel
        f'{{"ts":"2026-12-01T00:00:00Z","event":"wheel","version":"v0.3.0","commit":"{"e" * 40}",'
        f'"tree":"{"b" * 64}","files_tree":"{"c" * 64}","deployer":"alice","wheel":"{old_name}",'
        f'"sha256":"{old_sha}"}}'
    )
    boot = json.dumps({"ts": "2026-11-30T00:00:00Z", "event": "bootstrap", "version": "v0.3.0",
                       "commit": "e" * 40})  # fmt: skip
    server(tmp_path, f"{boot}\n{old}\n")
    placed = run(tmp_path)
    assert placed.returncode == 0, placed.stderr
    new = json.loads(lines(tmp_path)[-1])
    assert list(new) == list(json.loads(old)), new  # the same fields, in the same order
    assert readers(tmp_path, monkeypatch) == (SHA, SHA)
    assert kept.recorded_sha256(old_name) == pc.recorded_sha256(old_name) == old_sha
    paths = upgradehelper.Paths(opt=str(tmp_path / "opt"))
    assert upgradehelper.deployed(paths, "v0.3.0") == "e" * 40
    assert upgradehelper.deployed(paths, "v0.3.1") == ""  # a wheel record is no deploy's

    def noted(stderr: str) -> list[str]:
        return [
            m[1] for line in stderr.splitlines() if (m := upgradehelper._WHEEL_SHA.search(line))
        ]

    assert noted(placed.stderr) == [SHA]
    assert noted(run(tmp_path).stderr) == [SHA]  # `… is already there: SHA-256 …`
    assert not upgradehelper._WHEEL_SHA.search(UNPLACED)


# ------------------------------------------------------ the way out of a refusal (kept._again)

#: What `ssh`, `sudo` and the release's own `deploy.sh` are in the refusal's command here: the
#: remote words run in a shell of their own, as sshd's does; `sudo`, for zab-admin or the lock
#: alone, as this user;
#: and a `--wheel` run whose server half is `place_wheel`, as every release's is.
SSH = '#!/bin/sh\n[ "$1 $2" = "-t host" ] || exit 9\nshift 2\nexec sh -c "$*"\n'
SUDO = """#!/bin/sh
case "$1 $2" in "-u zab-admin") shift 2 ;; "flock "*) ;; *) exit 9 ;; esac
exec "$@"
"""
RELEASES_OWN = """#!/bin/bash
[ "$*" = "--host host --etc $HOME/zab-admin/etc --wheel v0.3.1" ] || exit 9
exec /bin/bash {t}/place.sh
"""
#: v0.2.26's `record` and `place_wheel`, as its tag has them and every earlier release's in this:
#: the wheel renamed first, then its record appended to the file as it stands.
OLDER = """record() {
  local who=${SUDO_USER:-root}
  [[ $who =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || who=unknown
  printf '{"ts":"%s","event":"%s","version":"%s","commit":"%s","tree":"%s","files_tree":"%s","deployer":"%s"%s}\\n' \\
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$V" "$COMMIT" "$MANIFEST" "$FILES_TREE" "$who" "$2" >>"$OPT/deploys.jsonl"
  chmod 0644 "$OPT/deploys.jsonl"
}
place_wheel() {
  local name=$1 file=$2 sha=$3 f=$VAR/releases/wheels/$1
  if as_user zab-admin test -e "$f" || as_user zab-admin test -L "$f"; then
    as_user zab-admin cmp -s - "$f" <"$file" || die "$name is there with other content"
    note "$name is already there: SHA-256 $sha."
    return
  fi
  as_user zab-admin tee "$f.new" <"$file" >/dev/null
  as_user zab-admin chmod 0640 "$f.new"
  as_user zab-admin mv -f -T -- "$f.new" "$f"
  record wheel ",\\"wheel\\":\\"$name\\",\\"sha256\\":\\"$sha\\""
  note "Placed $name for !rollout: SHA-256 $sha."
}
"""  # noqa: E501 - its lines
OTHER = b"a copy by hand"
#: The states in which both readers refuse a wheel that is there, each `(the wheel's bytes, the
#: record, None for no file)`, what the refusal says before its command, and the server half that
#: the command then runs, the release's own: today's, or for the line that an older one's full
#: disk cut short, that older one's.
REFUSED = {
    "by-hand": (BYTES, "", "doesn't name it: ", ""),
    "by-hand-other-bytes": (OTHER, "", "doesn't name it: ", ""),
    "no-record-file": (BYTES, None, "doesn't name it: ", ""),
    "cut-record": (BYTES, f'{{"event":"wheel","wheel":"{NAME}","sha', "doesn't name it: ", OLDER),
    "other-bytes": (OTHER, "SHA", "as it placed it): ", ""),
    "no-sha256": (BYTES, "null", "holds no SHA-256: ", ""),
}


@pytest.mark.parametrize("state", list(REFUSED))
def test_the_refusals_command_places_the_wheel_from_each_state(tmp_path, monkeypatch, state):
    """#1462's last part: an upgraded server must not refuse a wheel it already serves without a
    way out. In each state, `deploy.sh --wheel` alone leaves the refusal as it was (it says the
    wheel is there already, or there with other content, and records nothing), and the one command
    the refusal names, run as it is printed, moves the wheel aside, whatever is there from an
    earlier try, then has the release's own `deploy.sh` place and record it: both readers then
    take it. Without the release's worktree it stops before it moves anything. The server half is
    the release's own too: v0.2.26's appends its record onto a line cut short, which the command
    ends first (Codex round 1 on #1724: else the wheel was placed and still refused), and where
    that fails (a full disk) it moves nothing either, so that the move leaves `--wheel` alone to
    do (round 2)."""
    content, records, why, own_place = REFUSED[state]
    records = {"SHA": record(), "null": record().replace(f'"{SHA}"', "null")}.get(records, records)
    server(tmp_path, records)
    wheel(tmp_path).write_bytes(content)
    aside = tmp_path / "var" / "releases" / NAME
    aside.write_bytes(b"an earlier try's")
    wheels = wheel(tmp_path).parent
    monkeypatch.setattr(pc, "SERVER_WHEELS", wheels)

    def refusals() -> tuple[str, str]:
        readers(tmp_path, monkeypatch)  # the record's path, in both
        bot = kept.not_as_placed(str(wheel(tmp_path)))
        try:
            pc.not_as_placed(str(wheel(tmp_path)))
        except pc.WheelRefused as exc:
            return bot, str(exc)
        return bot, ""

    bot, hand = refusals()
    assert why in bot and bot.replace("/var/lib/zab-admin", str(tmp_path / "var")) == hand, bot
    alone = run(tmp_path, own_place)
    assert alone.returncode == (content == OTHER), alone.stderr
    assert refusals() == (bot, hand)

    command = hand[hand.index("`") + 1 : -1]
    assert hand.endswith("`") and "`" not in command
    for real, here in (("/opt/zab-admin/", "opt/"), ("/run/", "run/")):
        assert command.count(real) == 1
        command = command.replace(real, f"{tmp_path}/{here}")
    home = tmp_path / "home"
    own = home / "zab-v0.3.1" / "workshop" / "adminserver" / "deploy.sh"
    home.mkdir()
    (tmp_path / "place.sh").write_text(script(tmp_path, own_place))
    env = {"PATH": f"{tmp_path}/bin:/usr/bin:/bin", "HOME": str(home), "HOST": "host"}

    def paste() -> subprocess.CompletedProcess:
        return subprocess.run(["/bin/bash", "-c", command], env=env, cwd=home,  # noqa: S603
                              capture_output=True, text=True, check=False, timeout=60)  # fmt: skip

    for path, text in (("bin/ssh", SSH), ("bin/sudo", SUDO)):
        (tmp_path / path).write_text(text)
        (tmp_path / path).chmod(0o755)
    assert paste().returncode != 0 and wheel(tmp_path).read_bytes() == content  # no worktree
    own.parent.mkdir(parents=True)
    own.write_text(RELEASES_OWN.format(t=tmp_path))
    own.chmod(0o755)
    tee = tmp_path / "bin" / "tee"  # the record's append fails, as on a full disk
    tee.write_text('#!/bin/sh\n[ "$1" != -a ] || exit 1\nexec /usr/bin/tee "$@"\n')
    tee.chmod(0o755)
    assert paste().returncode != 0 and wheel(tmp_path).read_bytes() == content
    tee.unlink()
    done = paste()
    assert (done.returncode, done.stderr) == (0, f"Placed {NAME} for !rollout: SHA-256 {SHA}.\n")
    assert wheel(tmp_path).read_bytes() == BYTES and refusals() == ("", "")
    assert aside.with_name(f"{NAME}.~1~").read_bytes() == b"an earlier try's"
    assert aside.read_bytes() == content  # kept, never over an earlier one
    assert mode(tmp_path) == 0o644


# ---------------------------------------------- the read-only list of the wheels no record names

#: The PR's live check (#1462 item 24): run on a server as the bot's user, with the installed
#: release's Python (0.2.27 or later, whose readers check a wheel against its record), as
#:   sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -c '<LIST>' \
#:     /var/lib/zab-admin/releases/wheels
#: it prints the name of each file there that no whole `wheel` record names with that file's
#: own SHA-256, through the readers' own `kept.recorded_sha256` (the last whole record naming
#: it), and nothing else: none on a server where every wheel is checked. Each name is quoted, as
#: Python's `ascii` shows it, so that no byte of one reaches a terminal raw (#1462 item 31). A
#: record it can't read stops it before any name, with its error, as the readers refuse every
#: wheel then. Only a regular file, or a link to one, is read, a chunk at a time: anything else
#: there is named unread, never a FIFO's wait. It is opened without blocking, and what was opened
#: is what is looked at, so nothing put in its place between a look and the open is read (item 31).
LIST = """import hashlib, os, stat, sys
from zab.admin import kept
d = sys.argv[1]
kept.recorded_sha256("")  # the record read whole first: an error stops it before any name
for n in sorted(os.listdir(d)):
    p, sha = os.path.join(d, n), None
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                with open(fd, "rb", closefd=False) as f:
                    sha = hashlib.file_digest(f, "sha256").hexdigest()
        finally:
            os.close(fd)
    except OSError:
        pass
    if sha is None or kept.recorded_sha256(n) != sha:
        print(ascii(n))
"""


def listed(t: pathlib.Path, monkeypatch) -> list[str]:
    """LIST's output for the server in `t`, its record `kept.DEPLOYS` as the readers' is."""
    monkeypatch.setattr(kept, "DEPLOYS", str(t / "opt" / "deploys.jsonl"))
    monkeypatch.setattr(sys, "argv", ["-c", str(t / "var" / "releases" / "wheels")])
    out = io.StringIO()
    with redirect_stdout(out):
        exec(compile(LIST, "<LIST>", "exec"), {"__name__": "__main__"})  # noqa: S102 - LIST
    return [ast.literal_eval(line) for line in out.getvalue().splitlines()]


def record(sha: str = SHA, name: str = NAME) -> str:
    return json.dumps({"ts": "2026-12-01T00:00:00Z", "event": "wheel", "version": "v0.3.1",
                       "wheel": name, "sha256": sha}) + "\n"  # fmt: skip


def test_the_list_names_each_wheel_no_record_names_with_its_sha256(tmp_path, monkeypatch):
    """LIST against each state a wheel run can leave (the PR's table, S1 to S7), on the rig's
    own runs where this order leaves the state, by hand where only an older `deploy.sh`, a
    damage or a hand leaves it. A wheel checked against its record is never listed; a wheel
    the readers refuse, unrecorded (S2, S3) or as damaged (S5, S6's last record), is; so is
    a staged `.new` a cut left, which `!rollout` never reads; S7 stops it."""
    states: dict[str, list[str]] = {}

    def case(name: str, records: str | None = "") -> pathlib.Path:
        t = tmp_path / name
        t.mkdir()
        server(t, records)
        return t

    t = case("placed")  # a whole run: the wheel and its record
    assert run(t).returncode == 0
    states["placed"] = listed(t, monkeypatch)
    t = case("S1")  # cut after its `tee`: a staged copy alone
    stub(t, "tee", f"{NAME}.new", "after", "KILL")
    run(t)
    states["S1"] = listed(t, monkeypatch)
    t = case("S2")  # a wheel and no record (an older deploy.sh cut after its rename; by hand)
    wheel(t).write_bytes(BYTES)
    states["S2"] = listed(t, monkeypatch)
    t = case("S3", '{"ts":"2026-12-01T00:00:00Z","event":"wheel","wheel":"' + NAME + '","sha')
    wheel(t).write_bytes(BYTES)  # a cut line, the older order's full disk
    states["S3"] = listed(t, monkeypatch)
    t = case("S4")  # cut between the record and the rename: a record, no wheel
    stub(t, "sync", "deploys.jsonl", "after", "KILL")
    run(t)
    states["S4"] = listed(t, monkeypatch)
    (t / "bin" / "sync").unlink()
    assert run(t).returncode == 0  # the paste after it: S6, two records of the same bytes
    assert len(lines(t)) == 2
    states["S6"] = listed(t, monkeypatch)
    t = case("S5", record("0" * 64))  # a record of other bytes: a damaged or replaced copy
    wheel(t).write_bytes(BYTES)
    states["S5"] = listed(t, monkeypatch)
    t = case("S6-last-other", record() + record("0" * 64))
    wheel(t).write_bytes(BYTES)
    states["S6-last-other"] = listed(t, monkeypatch)
    t = case("S6-first-other", record("0" * 64) + record())
    wheel(t).write_bytes(BYTES)
    states["S6-first-other"] = listed(t, monkeypatch)
    t = case("another", record(name="zulip_agent_bridge-0.3.0-py3-none-any.whl"))
    wheel(t).write_bytes(BYTES)  # recorded, but under another name only
    (wheel(t).parent / "zulip_agent_bridge-0.3.0-py3-none-any.whl").write_bytes(BYTES)
    states["another"] = listed(t, monkeypatch)
    t = case("not-files", record())  # a FIFO, never opened (no wait), and a directory, recorded
    os.mkfifo(wheel(t))
    (wheel(t).parent / "a-directory").mkdir()
    states["not-files"] = listed(t, monkeypatch)
    assert states == {
        "placed": [],
        "S1": [f"{NAME}.new"],
        "S2": [NAME],
        "S3": [NAME],
        "S4": [f"{NAME}.new"],
        "S6": [],
        "S5": [NAME],
        "S6-last-other": [NAME],
        "S6-first-other": [],
        "another": [NAME],
        "not-files": ["a-directory", NAME],
    }, states


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file of mode 000")
def test_the_list_stops_on_a_record_it_cant_read(tmp_path, monkeypatch):
    """S7: a record the bot's user can't read (0600, root's, after an append that made it and a
    cut before its `chmod`; here mode 000), which every reader refuses for every wheel. LIST
    stops with its error before it names any file."""
    server(tmp_path, record())
    wheel(tmp_path).write_bytes(b"other bytes")
    (tmp_path / "opt" / "deploys.jsonl").chmod(0)
    out = io.StringIO()
    with pytest.raises(PermissionError), redirect_stdout(out):
        monkeypatch.setattr(kept, "DEPLOYS", str(tmp_path / "opt" / "deploys.jsonl"))
        monkeypatch.setattr(sys, "argv", ["-c", str(tmp_path / "var" / "releases" / "wheels")])
        exec(compile(LIST, "<LIST>", "exec"), {"__name__": "__main__"})  # noqa: S102 - LIST
    assert out.getvalue() == ""


def test_the_list_runs_as_given_under_python_isolated(tmp_path):
    """LIST as the live check gives it: `python -I -B -c LIST DIR`, which imports the release
    from its venv alone. Here no server record exists (`kept.DEPLOYS`, /opt/zab-admin, isn't
    there), so no record names any file, and each is listed, by name alone: a name that holds a
    newline or an escape on one line, as `ascii` shows it, and a FIFO without a wait (#1462
    item 31)."""
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    (wheels / NAME).write_bytes(BYTES)
    (wheels / "a\nb\x1b[2J").write_bytes(BYTES)
    os.mkfifo(wheels / "fifo")
    if os.path.exists(kept.DEPLOYS):
        pytest.skip(f"{kept.DEPLOYS} is there: an admin server's")
    done = subprocess.run(  # noqa: S603 - a fixed program
        [sys.executable, "-I", "-B", "-c", LIST, str(wheels)],
        capture_output=True, text=True, check=False, timeout=60,
    )  # fmt: skip
    assert (done.returncode, done.stdout, done.stderr) == (
        0, f"'a\\nb\\x1b[2J'\n'fifo'\n'{NAME}'\n", "")  # fmt: skip
