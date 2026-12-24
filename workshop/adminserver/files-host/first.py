"""The first install (#1139): this release, installed by its own helper on a files host whose
running release has none, at the one-time bootstrap (workshop/files/README.md, *The in-band
update's bootstrap (once)*). After it, the host updates as `update.py`'s module doc says.

The bootstrap's block runs it as root, in the deployer's SSH session:
`/usr/bin/python3 -I -B -S <copy>/workshop/adminserver/files-host/first.py vX.Y.Z <tag>`, from
a copy of this directory, the tag checks and GitHub's host keys, which the block took from the
release's tag once it had fetched that tag and verified its signature itself, with git, against
its own `ALLOWED`. `<tag>` is the ID of the tag object it verified. The host has no request to
take, so the deployer names the release, and nothing is read from the admin server, which
need not answer yet, nor know this host.

**In a unit of its own** (#1148). So run, this file installs nothing itself (`launch`). It
starts the install as a transient unit, `zab-files-first-install.service`, whose command is
this file again, with `--in-unit`, and whose settings are every `[Service]` setting of this
release's `zab-files-update.service` but its command (`limits`): that unit's sandbox,
capabilities, umask and deadline, read from the file the bootstrap installs as the update
unit, with no list of them here. So the install runs as an in-band update does. What runs in
that unit, the install and every command it starts (the import check as `zab-files`, the
selftest as `zab-files-selftest`), reaches neither the live share store and cache, nor
`/run/credentials`, nor a writable `/etc/zab-files`. The staged server is no command of the
install's: PID 1 starts it, in a unit of its own, with that unit's rights, as in an in-band
update (Codex's review, round 5). The probe's directory is in the install unit's private
`/tmp`, which goes with the unit. `--in-unit` installs in the system manager's unit alone
(`confined`).

Before it starts the unit, it makes the staged server's two directories with this release's
tmpfiles.d (`zab-files-update.conf`), as the bootstrap does before the update unit's first run:
one made after the unit started would be read-only in its sandbox. Then it relays the
install's lines from the journal as they come, and ends with the install's own exit:
`systemd-run --wait`'s 0, or, for an install that failed, the exit systemd recorded for the
unit (`ended`), since a oneshot's failed start ends systemd-run with 1 whatever the exit was.
The failed unit, left loaded for that (no `--collect`), goes then (`reset-failed`).

**A lost session,** or Ctrl-C, ends that relay alone: the unit is PID 1's, outside the
session, and goes on to its end by itself, switched and checked, or rolled back. The block's
next paste finds it at work, and changes nothing (its step 1); once it has ended, a paste comes
here again: `runs already`, or the install anew. A Ctrl-C's line says to paste again, and no
more: the launcher can't tell whether the install still runs or has just ended. A kill of the
install itself, or a stop of its unit, at the switch is a cut, which nothing puts right before
the next paste, since the host has no timer yet.

**The install** (`--in-unit`) is `update.install`, an in-band update's own:
- **Checks 1 to 4** (`update.py`'s module doc) are the request's: none here.
- **Checks 5 to 7**, as for a request: `update.toml`'s `release` pattern; newer than the running
  release, which its `src/zab/__init__.py` names; this helper's own anonymous fetch of that one
  tag; `tagcheck.verify` against `/etc/zab-files/allowed_signers`.
- **Check 8:** the tag verified here is the object the block verified, so that the helper that
  installs is the release it installs. Its commit and `files_tree` are that tag's, recorded as
  an in-band update records them (`REVISION`, `FILES_TREE`, the status).
- **Then** the staging, every staged check (Helper II), the switch, the checks after it and the
  rollback by itself (Helper III), with the status, under plan `""`, and a line of the record.

Under the helper's lock, and after its recovery (`update.settle`): a first install cut at its
switch is put right by the next one, from its own copy, since the release put back has no
helper to do it. A run that finds the release in place already, as this helper installs it,
its service passing its checks and its key pushing (`as_installed`), says so, and changes
nothing.

**Asked first,** which an in-band update needn't ask:
- the running release is `FLOOR` or later;
- the selftest's key pushes to the scratch repository (`push_check`): the bootstrap has just
  made that key, and the deployer adds it on GitHub.

`first.py --floor /opt/zab-files` asks the first of these alone, of this very code, and
changes nothing: the block runs it as `ubuntu`, from a copy in a temporary directory, before
its own first change (#1146). So does `first.py --unit`, which prints the unit's name: a
release whose `first.py` doesn't (a candidate of 0.2.24 from before #1148, whose first install
runs in the session, outside the update unit's limits) is refused there, with nothing changed,
and the name is the one the block's step 1 asks after.

The install's exit: 0, the release runs; `NO_PUSH`, the key can't push yet, and nothing was
tried; 1, refused, rolled back or broken, as its last line says (after a broken end, `BROKEN`
says where the repair is). The launcher's is the install's; or 1, with systemd-run's own words,
when the unit didn't start; or 1, with a line that says how, when the unit ended otherwise (a
kill, a stop, its deadline), or systemd-run ended before it.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import os
import sys
import tempfile
from typing import Any

sys.path.append(os.path.dirname(os.path.realpath(__file__)))  # -I: the siblings, by this path
import staged
import switch
import update  # which puts this release's src/ on the path, for the tag checks
from host import Paths, Refused, System

from zab.admin import tagcheck

#: The first release whose server says the organization it serves (#693). A rollback checks the
#: release it put back by that line (`switch.check_service`), so one to an earlier release
#: would end `broken` with that release serving.
FLOOR = "v0.2.18"
NO_PUSH = 3
SAID = "zab-files-update: first install:"
#: Said after a `broken` end, this run's or one before's that the recovery couldn't mend: the
#: release before may not be serving. The helper's next run puts right what it can (a switch
#: stopped at a rename; a rollback that didn't start, or didn't end, which gets three tries in
#: all), so a paste again comes first, with no promise of what it mends. The README says what
#: is then repaired by hand, in which exact state, and what is left alone (#1146).
BROKEN = (
    "broken: zab-files may not be serving. Paste again: the helper puts right what it can at "
    "its next run. For what it can't, and before any repair by hand: workshop/files/README.md, "
    "The in-band update's bootstrap, `broken`"
)
#: The helper, in a release that has one: part of what "runs already" asks (`as_installed`).
HELPER = "workshop/adminserver/files-host/update.py"
#: This file, in the copy of this release's helper the block took, beside the update unit and
#: its tmpfiles.d.
SELF = os.path.realpath(__file__)
HERE = os.path.dirname(SELF)
#: The install's own unit (module doc, *In a unit of its own*), and what it is made from.
UNIT = "zab-files-first-install"
UPDATE_UNIT, TMPFILES_CONF = "zab-files-update.service", "zab-files-update.conf"
#: What the launcher runs, as root, outside the unit; the unit's interpreter is the update
#: unit's, with its flags.
SYSTEMD_RUN, JOURNALCTL = "/usr/bin/systemd-run", "/usr/bin/journalctl"
SYSTEMCTL = "/usr/bin/systemctl"
TMPFILES, PYTHON = "/usr/bin/systemd-tmpfiles", "/usr/bin/python3"
#: Where a process reads its own cgroup: in the unit, the unit's (`confined`).
CGROUP = "/proc/self/cgroup"
#: Seconds between two reads of the unit's journal; reads after its end, at most; tries more
#: of its record, after a read of it that failed.
POLL, DRAIN, READS = 1.0, 10, 3


#: What ssh says when GitHub refuses the key itself: seen in a live trial for a key GitHub
#: doesn't know (docs/DECISIONS.md, the verification log, 2026-11-29), and the one refusal
#: `NoPush` is for. A deploy key without write access wasn't tried, and GitHub's documentation
#: gives no text for it: it is an ordinary refusal here, with git's own words in its line.
KEY_REFUSED = "Permission denied (publickey)"


class NoPush(Refused):
    """The selftest's key can't push to the scratch repository yet: nothing was tried."""


class _Stderr:
    """This run's lines, best effort and unbuffered: this file's, the helper's own
    (`update.settle`) and argparse's, to the deployer's terminal (the launcher's) or the unit's
    journal stream (the install's). A stream that went away (a terminal, or journald restarted)
    changes no outcome, and no exit status: a stream that kept what it couldn't write would
    fail Python's flush at exit, which then ends 120 whatever `main` returned (#1144's Codex
    review).

    By a descriptor of its own, a copy of 2 taken at the start, never the number 2: started
    with no stderr at all (`2>&-`), the next file this run opens takes that number, the
    helper's lock, and the lines would be written into it (the fresh review of #1144, N6)."""

    def __init__(self) -> None:
        try:
            self.fd = os.dup(2)
        except OSError:  # no stderr to write to: nothing is written
            self.fd = -1

    def write(self, text: str) -> int:
        if self.fd >= 0:
            with contextlib.suppress(OSError):
                os.write(self.fd, text.encode("utf-8", "replace"))
        return len(text)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        if self.fd >= 0:
            with contextlib.suppress(OSError):
                os.close(self.fd)
            self.fd = -1


def limits(text: str) -> list[str]:
    """The update unit's `[Service]` settings, each `Key=Value`, in order, but its one
    `ExecStart`: the first install's unit's properties (module doc). A unit file that isn't one
    these are made from (a continued line, a line that is no setting, another number of
    commands) is refused: no unit is started from it."""
    found, section, commands = [], "", 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            section = line
            continue
        key, eq, value = line.partition("=")
        # A specifier (%t, %h) is expanded in a unit file, never in a transient property (the
        # review of #1148, N4): a setting with one would not be the update unit's
        if not eq or line.endswith("\\") or not key.strip() or "%" in line:
            raise Refused(f"{UPDATE_UNIT}: {line[:60]!r} is no setting a first install takes")
        if section != "[Service]":
            continue
        if key.strip() == "ExecStart":
            commands += 1
        else:
            found.append(f"{key.strip()}={value.strip()}")
    if commands != 1:
        raise Refused(f"{UPDATE_UNIT} has {commands} ExecStart lines, not one")
    return found


def confined() -> bool:
    """Whether this process runs in the first install's unit, the system manager's, by its
    whole cgroup (Ubuntu 24.04's is the unified one): the install runs nowhere else, so that
    none runs outside the update unit's limits (#1148), in a user manager's unit of that name
    included (Codex's review, round 2)."""
    try:
        with open(CGROUP, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return False
    return f"0::/system.slice/{UNIT}.service" in lines


def ended(system: System) -> dict[str, str]:
    """The unit as systemd records it: read before the start, when it must be gone, and once
    `systemd-run --wait` has returned otherwise than 0, for the end it recorded: its state,
    its result, and how its main process ended (`ExecMainCode`,
    1 for an exit, 2 for a signal; `ExecMainStatus`, that exit's code or that signal's
    number). A oneshot's failed start job ends systemd-run with 1, whatever the install's exit
    was, 3 included (Codex's review, round 2); a failed unit stays loaded until reset-failed,
    which `launch` runs after. {} when it can't be read."""
    keys = ("LoadState", "ActiveState", "Result", "ExecMainCode", "ExecMainStatus")
    argv = [SYSTEMCTL, "show", *(f"--property={k}" for k in keys), f"{UNIT}.service"]
    try:
        out = system.run(argv, "the first install's unit", timeout=60)
    except Refused:
        return {}
    return {k: v for k, _, v in (line.partition("=") for line in out.splitlines()) if k in keys}


def tail(system: System) -> str:
    """The journal's last entry's cursor, before the unit starts: its lines come after it."""
    argv = [JOURNALCTL, "-n", "1", "-o", "json", "--output-fields=__CURSOR", "--no-pager"]
    out = system.run(argv, "the journal's last entry", timeout=60)
    try:
        cursor = json.loads(out.splitlines()[-1])["__CURSOR"]
    except (IndexError, ValueError, KeyError, TypeError):
        cursor = None
    if not isinstance(cursor, str) or not cursor:
        raise Refused("the journal has no entry to start the install's lines after")
    return cursor


def relay(system: System, cursor: str) -> str | None:
    """The unit's lines after `cursor`, each said as the install wrote it, as printable text
    alone; the cursor of the last, or None for a read that failed, which says nothing: the
    next one reads from the same place, and the launcher's exit is the install's, whatever its
    relay saw."""
    argv = [JOURNALCTL, f"_SYSTEMD_UNIT={UNIT}.service", f"--after-cursor={cursor}", "-o", "json",
            "--all", "--output-fields=MESSAGE", "--no-pager"]  # fmt: skip
    try:
        out = system.run(argv, "the first install's journal", timeout=60)
    except Refused:
        return None
    for line in out.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or not isinstance(entry.get("__CURSOR"), str):
            continue
        message = entry.get("MESSAGE")
        if isinstance(message, list):  # journald's form of a line that isn't text
            message = bytes(b for b in message if type(b) is int and 0 <= b < 256).decode(
                "utf-8", "replace"
            )
        if isinstance(message, str):
            text = "".join(c if c.isprintable() or c == "\t" else "?" for c in message)
            print(text, file=sys.stderr, flush=True)
        cursor = entry["__CURSOR"]
    return cursor


def follow(system: System, run: Any, cursor: str) -> None:
    """The unit's lines as they come, while `run`, its `systemd-run --wait`, hasn't returned;
    then what the journal takes in after its end, until two reads that worked bring nothing: a
    read that failed counts for none (Codex's review, round 4). Out of reads before that, it
    says where the rest is, which may be the install's last line, a `broken` one included."""
    while run.poll() is None:
        cursor = relay(system, cursor) or cursor
        system.sleep(POLL)
    with contextlib.suppress(Refused):  # what the unit wrote before its end, on disk
        system.run([JOURNALCTL, "--sync"], "the journal's sync", timeout=60)
    empty = 0
    for _ in range(DRAIN):
        later = relay(system, cursor)
        if later is not None:
            empty, cursor = (0 if later != cursor else empty + 1), later
            if empty == 2:
                return
        system.sleep(POLL)
    print(f"{SAID} the journal couldn't be read to the install's end: sudo journalctl -u {UNIT} "
          "-o cat says all it wrote", file=sys.stderr)  # fmt: skip


def launch(system: System, release: str, tag_id: str) -> int:
    """The block's command (module doc, *In a unit of its own*): the install started in its
    unit, its lines relayed, and its exit."""
    try:
        with open(f"{HERE}/{UPDATE_UNIT}", encoding="utf-8") as f:
            settings = limits(f.read())
        system.systemctl("reset-failed", f"{UNIT}.service")  # a failed run before, if one is left
        # and gone: a record left would be read as this run's, an exit 3 of a run before
        # with it (Codex's review, round 3), where systemd-run refuses the name
        left = ended(system).get("LoadState")
        if left != "not-found":
            said = (f"{UNIT}.service is {left}, not gone" if left
                    else f"systemctl couldn't say whether {UNIT}.service is gone")  # fmt: skip
            raise Refused(
                f"{said}: sudo systemctl reset-failed {UNIT}, then paste again (sudo journalctl "
                f"-u {UNIT} says what ran)"
            )
        conf = f"{HERE}/{TMPFILES_CONF}"
        system.run([TMPFILES, "--create", conf], "the staged server's directories (tmpfiles.d)")
        cursor = tail(system)
    except Refused as exc:
        print(f"{SAID} {exc}: nothing was started", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"{SAID} {exc.filename or 'a file'}: {exc.strerror}: nothing was started",
              file=sys.stderr)  # fmt: skip
        return 1
    argv = [SYSTEMD_RUN, f"--unit={UNIT}", "--description=zab files host first install (#1148)",
            "--wait", "--quiet", *(f"--property={s}" for s in settings), "--",
            PYTHON, "-I", "-B", "-S", SELF, "--in-unit", release, tag_id]  # fmt: skip
    with tempfile.TemporaryFile() as said:
        try:
            run = system.spawn(argv, said)
        except OSError as exc:  # no systemd-run (the review of #1148, N6)
            print(f"{SAID} {SYSTEMD_RUN} didn't start: {exc.strerror}: nothing was started",
                  file=sys.stderr)  # fmt: skip
            return 1
        try:
            follow(system, run, cursor)
        except KeyboardInterrupt:  # Ctrl-C, which reaches systemd-run too, and not the unit
            # Whether the install still runs is not known here: systemd-run may have returned
            # for the install's end just before, or for this very Ctrl-C (Codex's reviews of
            # #1154, P3, and of #1162). The next paste's step 1 asks systemd
            print(f"{SAID} interrupted: the printing of the install's lines, not the install, "
                  "which may be at work still in its unit. Paste again: its step 1 says whether "
                  f"it is (sudo journalctl -u {UNIT} -o cat says all it wrote)",
                  file=sys.stderr)  # fmt: skip
            return 130
        said.seek(0)
        words = said.read().decode("utf-8", "replace")
    for line in words.splitlines():  # systemd-run's own, of a unit that didn't start
        if line.strip():
            print(f"{SAID} systemd-run: {line.strip()[:300]}", file=sys.stderr)
    code = run.returncode
    if code == 0:  # the unit's result was success: the install ended 0
        return 0
    end = ended(system) if code > 0 else {}
    for _ in range(READS):  # a show that failed, asked again before anything is unloaded
        if end or code < 0:
            break
        system.sleep(POLL)
        end = ended(system)
    if code > 0 and not end:  # left as it is: its record may hold the 3 that prints the key
        print(f"{SAID} its unit's record can't be read: the install may have run, or be at "
              f"work still, and its unit is left as it is (sudo systemctl status {UNIT} says "
              "which). Paste again: its step 1 says whether it is at work",
              file=sys.stderr)  # fmt: skip
        return 1
    if code < 0 or end.get("ActiveState") in ("activating", "active", "deactivating", "reloading"):
        how = f"by signal {-code}" if code < 0 else f"with {code}, its unit still at work"
        print(f"{SAID} systemd-run ended {how}, and the install may be at work still, in its "
              "unit: the next paste says (its step 1)", file=sys.stderr)  # fmt: skip
        return 1
    system.systemctl("reset-failed", f"{UNIT}.service")  # read: the failed unit goes
    if end.get("LoadState") != "loaded":  # never started: systemd-run's words, above, say why
        return code
    status = end.get("ExecMainStatus", "")
    if end.get("Result") == "exit-code" and end.get("ExecMainCode") == "1" and status.isdigit():
        if int(status) in (1, NO_PUSH):
            return int(status)  # the install's own exit, which its last line explains
    how = {"1": f"exit {status}", "2": f"signal {status}", "3": f"core dumped, signal {status}"}
    said = how.get(end.get("ExecMainCode", ""), "no exit")
    print(f"{SAID} its unit ended otherwise than by the install's own exit ({end.get('Result')}, "
          f"{said}; sudo journalctl -u {UNIT} -n 20 says how: a kill, a stop, a command it "
          "couldn't start). A paste again puts right a switch it may have cut",
          file=sys.stderr)  # fmt: skip
    return 1


def key_loads(paths: Paths, system: System) -> None:
    """The selftest's user loads its own key, with no prompt: asked before a refusal is laid
    to GitHub. An ssh that can't load the key (its mode, its owner, a passphrase, a file that
    is no key) offers none, and ends with the same `Permission denied (publickey)` as for a key
    GitHub doesn't know: the fault is this host's then, and the key GitHub holds may be the
    right one (#1144's Codex review, round 7). Refused, with ssh-keygen's own words.

    `ssh-keygen -y` derives the public half from the private file, with an empty passphrase
    given so that it never asks. Its output goes nowhere: its exit and what it says of a file
    it can't load are all that is read. That half is the key ssh offers, whatever an
    `id_ed25519.pub` beside the file holds, so exit 3 is right about it; the block prints the
    same derivation as the key to add, never that file (#1144).
    Within 30 s: a load takes well under one, and a hang ends there."""
    key = staged.selftest_key(paths)  # the file ssh is given
    load = ["/usr/bin/ssh-keygen", "-y", "-P", "", "-f", key]
    try:
        system.run(load, "loading the selftest's key", user=staged.SELFTEST_USER, timeout=30)
    except Refused as exc:
        raise Refused(
            f"{staged.SELFTEST_USER} can't load its own key, {key}, without a prompt: {exc}. "
            "Nothing was tried, and that is no key to add on GitHub until it loads"
        ) from None


def push_check(paths: Paths, system: System, scratch: str) -> None:
    """The selftest's key pushes to the scratch repository: asked with a push that sends
    nothing (`--dry-run`: git still connects, and asks the remote for `git-receive-pack`, the
    service of a push), as `zab-files-selftest`, with the ssh command, the host keys and the
    probe commit of the staged checks' own pushes (`staged.probing`). To a ref named by that
    commit, whose nonce is new each time: no ref the repository holds can make git refuse it
    for another reason than the key (#1144's Codex review).

    What GitHub answers, as far as it was seen (docs/DECISIONS.md, the verification log,
    2026-11-29): a key it doesn't know is refused, `Permission denied (publickey)`, and one
    with write access passes. A deploy key without write access was not tried. A key that
    passed this and still couldn't push would fail the staged selftest's push, before the
    switch.

    `NoPush`, at which the block prints the key to add, is for that one refusal of the key
    (`KEY_REFUSED`), of a key that its user can load (`key_loads`): ssh says the same words
    when it had no key to offer. A push that failed otherwise (a name that doesn't resolve, a
    timeout, a host key that isn't GitHub's, a repository that isn't there, a key GitHub knows
    and gives no write access) says nothing of a key to add: an ordinary refusal, with git's
    own words, and nothing was tried either way (#1144's Codex review, rounds 6 and 7)."""
    with staged.probing(paths, scratch, update.RELEASE) as probe:
        sha = staged.probe_commit(system, probe)
        push = ("push", "--dry-run", "-q", staged.push_url(paths, probe))
        try:
            staged.probe_git(system, probe, *push, f"{sha}:refs/zab/shares/probe-{sha}")
        except Refused as exc:
            where = f"{probe.org}/{probe.scratch}"
            if KEY_REFUSED in str(exc):
                key_loads(paths, system)  # or the refusal is this host's own, never NoPush
                raise NoPush(f"the selftest's key can't push to {where} yet: {exc}") from None
            raise Refused(
                f"the selftest's key couldn't be tried on {where}: {exc}. Nothing was tried, "
                "and nothing changed"
            ) from None


def floor_check(running: str) -> None:
    """Asked first (module doc): `running` is FLOOR or later, as the tag checks order releases
    (`tagcheck.vkey`: a candidate of FLOOR comes before FLOOR)."""
    if tagcheck.vkey(running) < tagcheck.vkey(FLOOR):  # FLOOR itself is taken
        raise Refused(
            f"{running} runs, a release before {FLOOR}, whose rollback the helper can't "
            "check: update this host by hand first (README, Updating a running server)"
        )


def floor_only(tree: str) -> int:
    """`--floor TREE`: the floor alone, of the release in TREE, read and no more, as any user.
    The block asks it before it changes anything, of this code rather than of a comparison of
    its own in shell, which would have to keep a candidate's suffix (#1146). 0 for a release a
    first install takes; 1, with why, for one before FLOOR, and for a tree that names no
    release, or whose version file this user can't read: none a first install takes. And 0
    for no directory at all, which only a first install cut between its switch's renames
    leaves (the block stops before the floor at no directory with no first install's mark):
    root's first install puts the release back first, then asks again, and says."""
    try:
        running = update.version_of(tree)
        floor_check(running)
    except Refused as exc:
        if not os.path.isdir(tree):  # between a cut switch's renames: root's recovery's
            return 0
        print(f"{SAID} {exc}", file=sys.stderr)
        return 1
    return 0


def the_blocks(tag: tagcheck.Tag, tag_id: str) -> None:
    """Check 8 (module doc): the tag verified here is the object the block verified."""
    if tag.object != tag_id:
        raise Refused(f"{tag.name} is tag {tag.object}, not {tag_id}, which the block verified")


def as_installed(
    paths: Paths, system: System, config: update.Settings, release: str, tag_id: str
) -> dict[str, Any]:
    """`release`'s version is in place already: nothing to do when it is there as this helper
    installs it, which is how a first install cut in its last wait leaves it, and it works
    now. Each is asked afresh, never taken from what an earlier run left on disk:
    - the tag, fetched and verified as for an install (checks 6 to 8); what is in place must
      hold the helper, and be that tag's commit and files_tree, as staging recorded them
      (`REVISION`, `FILES_TREE`). A tree of that version staged by hand, from another commit
      or without the helper, is refused: the bootstrap's later steps would find no helper;
    - the service, as it is now (`switch.answering`: its unit active, `files.css` on its
      port): a boot since, at which it failed to start, is no release that runs (#1144's
      Codex review, round 4). Not its journal's line of its start, which a switch reads just
      after a restart: journald may have dropped it from a service long up, which is healthy
      all the same (round 5);
    - the selftest's key, by the push check: the block then says that key is on GitHub."""
    _repo, tag, _listed, tree = update.verified(paths, config, release)
    the_blocks(tag, tag_id)
    runs = switch.running_facts(paths, release)
    recorded = (runs["commit"], runs["files_tree"]) == (tag.commit, tree)
    if not (recorded and os.path.isfile(f"{paths.running}/{HELPER}")):
        # Two outcomes, and no third: this helper installs a release, or it refuses and
        # changes nothing. It never decides that someone installed this one by hand, which
        # would take a checkout it can't hold to the tag for the verified release (#1145).
        # What a maintainer who did update by hand does is the README's, and his own act.
        raise Refused(
            f"{release} runs here, but not as its helper installs it (no helper there, or a "
            f"REVISION or FILES_TREE that isn't {tag.name}'s): it isn't recorded as this helper "
            "records a release it installs, and this helper installs nothing over a release of "
            "its own version. Nothing was changed. "
            "After an update by hand: workshop/files/README.md, The in-band update's "
            "bootstrap, `After an update by hand`"
        )
    try:
        switch.answering(system)
    except Refused as exc:
        raise Refused(
            f"{release} is installed here, but zab-files doesn't pass its checks ({exc}): it "
            "is left as it is. See why (sudo journalctl -u zab-files -n 30 --no-pager), start "
            "it (sudo systemctl restart zab-files), then paste again"
        ) from None
    push_check(paths, system, config.scratch)
    return {"ok": True, "message": f"{release} runs already"}


def first(
    paths: Paths, system: System, config: update.Settings, release: str, tag_id: str,
    now: datetime.datetime,
) -> dict[str, Any]:  # fmt: skip
    """The first install of `release` (module doc): its outcome, as `update.run`'s. NoPush,
    Refused or TagRefused for what stops it before anything is tried: the lock, a recovery
    that is broken, that version running otherwise than as installed, the floor, a probe that
    can't be made."""

    def phase(name: str) -> None:  # in the status first: `main`'s stderr never fails
        update.report(paths, system, "", name)
        print(f"{SAID} {name}", file=sys.stderr, flush=True)

    def named(tag: tagcheck.Tag, tree: str) -> None:
        the_blocks(tag, tag_id)

    # The helper's state directory, which the update unit makes at its first start
    # (`StateDirectory=`), as the first install's unit does too. Root's, and 0711 whatever
    # the umask, as that unit's: Caddy reaches `status/` through it (#1144's Codex review).
    os.makedirs(paths.state, mode=0o711, exist_ok=True)
    os.chmod(paths.state, 0o711)  # noqa: S103 - searched, never listed: what is in it is 0600
    with update.locked(paths):
        update.settle(paths, system, now)  # a first install cut before: put right, and said
        running = update.running(paths)
        if running == release:
            return as_installed(paths, system, config, release, tag_id)
        floor_check(running)
        push_check(paths, system, config.scratch)
        outcome = update.outcome_of(
            lambda: update.install(paths, system, config, release, phase, named)
        )
        update.finish(paths, system, {"plan": "", "nonce": ""}, outcome, now)
        return outcome


def main(argv: list[str] | None = None) -> int:
    """The block's command, and its unit's (module doc): every line of either through
    `_Stderr`, and the stream before put back at the end."""
    stream = _Stderr()
    previous, sys.stderr = sys.stderr, stream
    try:
        return _main(argv)
    finally:
        sys.stderr = previous
        stream.close()


def _main(argv: list[str] | None) -> int:
    p = argparse.ArgumentParser(prog="zab-files-first-install")
    p.add_argument("release", nargs="?", default="", help="the release to install, vX.Y.Z[rcN]")
    p.add_argument("tag", nargs="?", default="", help="its tag object's ID, as the block verified")
    asks = "ask only whether the release in TREE (/opt/zab-files) is one a first install takes"
    p.add_argument("--floor", metavar="TREE", help=f"{asks}: nothing is installed, or changed")
    alone = f"the install itself, in {UNIT}.service alone, which this file starts"
    p.add_argument("--in-unit", action="store_true", help=alone)
    p.add_argument("--unit", action="store_true", help=f"print the install's unit, {UNIT}")
    args = p.parse_args(argv)
    if args.unit:  # read-only: the block's question, before its first change (module doc)
        if args.release or args.tag or args.floor is not None or args.in_unit:
            p.error("--unit alone")
        print(UNIT)
        return 0
    if args.floor is not None and not (args.release or args.tag or args.in_unit):
        return floor_only(args.floor)
    named = tagcheck.VERSION_RE.fullmatch(args.release) and tagcheck.COMMIT_RE.fullmatch(args.tag)
    if args.floor is not None or not named:
        p.error("a release's name and its tag object's ID, or --floor TREE alone")
    if not args.in_unit:
        return launch(System(Paths()), args.release, args.tag)
    if not confined():
        print(f"{SAID} --in-unit installs in {UNIT}.service alone, which this file starts "
              "without it: nothing was done", file=sys.stderr)  # fmt: skip
        return 1
    os.umask(0o077)  # the update unit's UMask, which the unit has too
    paths = Paths()
    now = datetime.datetime.now(datetime.UTC)
    try:
        found = first(paths, System(paths), update.settings(paths), args.release, args.tag, now)
    except (Refused, tagcheck.TagRefused) as exc:  # nothing was tried
        print(f"{SAID} {exc}", file=sys.stderr)
        if isinstance(exc, switch.Broken):
            print(f"{SAID} {BROKEN}", file=sys.stderr)
        return NO_PUSH if isinstance(exc, NoPush) else 1
    except OSError as exc:  # the lock: no state directory, a link
        print(f"{SAID} {exc.filename or 'a file'}: {exc.strerror}", file=sys.stderr)
        return 1
    except Exception as exc:  # one line, never a traceback, as the helper's own run ends
        # Not "nothing was changed": this can come after the recovery put a cut switch right,
        # or after an install whose record couldn't be written. What holds wherever it comes
        # from is that nothing more is done, and that the next paste starts from what the
        # host holds (the recovery, then `runs already` or the install).
        print(f"{SAID} internal error: {type(exc).__name__}: it stopped there, and a paste "
              "again starts from what the host holds now", file=sys.stderr)  # fmt: skip
        return 1
    print(f"{SAID} {found['message']}", file=sys.stderr)
    if found.get("phase") == "broken":
        print(f"{SAID} {BROKEN}", file=sys.stderr)
    for line in found.get("first_checks", []):  # the service's own, 5½ minutes on (README 7)
        print(f"{SAID} first check: {line}", file=sys.stderr)
    return 0 if found["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
