"""Helper III: the switch, the checks after it, the rollback, the recovery, the record and the
status (#993; the design's §4 steps 1 and 4 to 7; README *Updating a running server*, steps 6
and 7, and *Rollback*, unattended). Root runs it through `host.System`, once Helper II's staged
checks have passed.

1. **Recover** (step 1), at the start of every run, with or without a request: a switch cut
   between its renames (`.old` and `.new`, no `/opt/zab-files`) is undone, `.old` back in place,
   since the unit and the service weren't changed yet; a rollback cut between its renames
   (`.failed` and `.old`) is finished from its second rename. Each has the service it put back
   answer, or is `broken`; one found with no marker (a cut by hand, say) has the marker its own
   would have written first, so that a cut in that wait is the next run's too (#1376). Anything
   else without `/opt/zab-files` is `broken`, the one case left for break-glass SSH.
2. **Switch** (step 6): the running unit saved beside the running code
   (`zab-files.service.installed`); `/opt/zab-files` renamed to `.old` and `.new` to
   `/opt/zab-files`, the release before's `.old` and an earlier `.failed` removed first; the new
   unit installed; one restart. Participants' links get Caddy's 502 for a second or two.
3. **Check** (step 7): the unit active; `files.css` on the service's port; the journal of its
   new invocation with no `rendering off` or `Traceback`, and naming the organization; the
   selftest of the new release against `https://<host>`. Anything that fails once the
   directories moved, an error installing the unit or a hung systemctl included, rolls back.
4. **Roll back by itself** (*Rollback*) when a check of 3 fails: `/opt/zab-files` renamed to
   `.failed` and `.old` back, its saved unit installed, one restart, then the unit, `files.css`
   and the journal checked again. A rollback that fails is `broken`. A `rollback-pending` marker,
   written before its first rename and removed only once the release put back passed its
   checks, lets the next run's recovery finish a rollback cut anywhere, the recovery's own
   included (#1121's Codex review, round 4). A `switch-pending` marker does the same for a
   switch: written before its first rename, removed once the new release passed its checks; a
   switch cut before that is rolled back, or undone, by the next run (round 5).

   **The markers are a contract between releases** (#1121's review, N3): a cut after a switch's
   second rename is recovered by the new release's helper, one between a rollback's renames by
   the release before's (the launcher runs whichever is `/opt/zab-files`, or `.old`). So their
   names, `switch-pending` and `rollback-pending` in the state directory, and their content,
   JSON with `"version": 1` (a rollback's also `check` and `attempts`), keep their meaning in
   every later release; a marker of a version a release doesn't know is `broken`, never guessed
   at. Recovery acts on what the directories show, the marker saying only that a switch or a
   rollback was under way: a switch starts only once `.old` and `.failed` are gone, so that
   `/opt/zab-files`, `.new` and `.old` tell its steps apart (#1121's review, B1).

   **So is the helper's sandbox** (#1123's review, N8): its units ship with the bootstrap alone
   (`zab-files-update.service`), while its code comes from whichever release runs, so every
   later release's helper writes only what that unit lets it write, with its capabilities.
5. **The first gone and share checks** of the new release, 5½ minutes after its restart, are
   reported, never rolled back: README step 7 reads them as the token's problems.
6. **Record** a line in `deploys.jsonl` (root's, beside the requests taken; its `ts` is the
   second its run began, the same in each line one run writes, a recovery's and then its own
   end, where the status's `updated` is the second it was written), and write
   `status/status.json` (0644, for the host's Caddy to serve, slice 5): the running release,
   commit and files_tree, and the last plan's phase in fixed words. No snapshot SHA, repository
   name, token, or any text a server or GitHub printed.
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
from collections.abc import Callable
from typing import Any

import staged
from host import Paths, Refused, System

UNIT = "zab-files"
LOOPBACK = "http://127.0.0.1:8080"  # the service's own port
INSTALLED = "zab-files.service.installed"
ACTIVE_SECONDS, FIRST_CHECKS = 30, 330  # README step 7: `sleep 5; is-active`, `sleep 330`
#: A rollback that couldn't finish is tried this many times, by the runs after, then left
#: `broken` with no more restarts of the service (#1121's review, N1).
ATTEMPTS = 3
MARKER_VERSION = 1
#: The phase a switch that passed says before its first checks' wait: a run cut there switched
#: and checked its release (#1121's review, N4).
CHECKED = "checked; the first checks pending"
#: The journal lines README step 7 reads after the first checks, which are reported.
REPORTED = ("gone check:", "share check:")


class Broken(Refused):
    """`/opt/zab-files` can't be put right by the helper: break-glass SSH (design §4, step 6)."""


def _unit_path(paths: Paths) -> str:
    return f"{paths.units}/{UNIT}.service"


def _install(source: str, target: str) -> None:
    """`source` as `target`, 0644, by a rename: systemd never reads half a unit."""
    new = f"{target}.new"
    shutil.copyfile(source, new)
    os.chmod(new, 0o644)
    os.replace(new, target)
    _sync(os.path.dirname(target))


def _sync(directory: str) -> None:
    """A directory's entries on disk: a marker, an unlink, a rename (#1121's review, N2)."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _rename(source: str, target: str) -> None:
    os.rename(source, target)
    _sync(os.path.dirname(target))


#: The phases a run says as it goes (update.check its first, update.install the others): one
#: found in the status at a run's start is a run that died there, whose plan the status still
#: names.
IN_PROGRESS = ("checking the request", "staging", "testing the staged release", "switching")


def _marker(paths: Paths) -> str:
    return f"{paths.state}/rollback-pending"


def _switching(paths: Paths) -> str:
    """The switch's marker (#1121's Codex review, round 5): written before its first rename,
    removed once the new release passed its checks, or by the rollback that replaced it."""
    return f"{paths.state}/switch-pending"


def _mark(path: str, data: dict[str, Any]) -> None:
    """A marker (module doc, 4), versioned, written whole beside it, then renamed over it: a cut
    leaves the marker before or the marker after, never a torn one (#1121's Codex review,
    round 6); its directory's entry on disk."""
    new = f"{path}.new"
    if os.path.lexists(new):
        os.unlink(new)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(new, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"version": MARKER_VERSION, **data}, f, ensure_ascii=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(new, path)
    _sync(os.path.dirname(path))


def _unmark(path: str) -> None:
    if os.path.lexists(path):
        os.unlink(path)
        _sync(os.path.dirname(path))


def _read_marker(path: str) -> dict[str, Any]:
    """A marker's content; Broken for one of another version, which this release can't read."""
    try:
        with open(path, encoding="utf-8") as f:
            found = json.load(f)
    except (OSError, ValueError):
        found = {}  # unreadable: the steps are the directories', the attempts none yet
    if not isinstance(found, dict):
        found = {}
    if found.get("version", MARKER_VERSION) != MARKER_VERSION:
        raise Broken(f"{path} is of version {found.get('version')!r}, not {MARKER_VERSION}")
    return found


def pending(paths: Paths) -> str:
    """The check a rollback still pending rolled back for ("" when none is): the marker's."""
    if not os.path.lexists(_marker(paths)):
        return ""
    check = _read_marker(_marker(paths)).get("check")
    return check if isinstance(check, str) and check else "unknown"


def recover(paths: Paths, system: System) -> tuple[str, str]:
    """Step 1 (module doc): the status's phase for what was put right, and its words; empty
    when nothing needed it."""
    check = pending(paths)
    if check:  # a rollback cut anywhere, before its renames, between them or after them
        finish_rollback(paths, system)
        return f"rolled back: {check}", "a rollback cut before it was done was finished"
    if os.path.lexists(_switching(paths)):  # a switch cut before its checks passed
        _read_marker(_switching(paths))  # one of a version this release reads
        running, new, old = (os.path.isdir(p) for p in (paths.running, paths.staged, paths.old))
        if running and old and not new:  # both renames made: .new became /opt/zab-files
            rollback(paths, system, "cut")
            return "rolled back: cut", "a switch cut before its checks passed was rolled back"
        if not running and old and new:  # the first alone
            _rename(paths.old, paths.running)  # the unit and the service weren't changed yet
            _started(system)
            answering(system)  # as below, the marker kept until it answers (#1376)
            _unmark(_switching(paths))
            return "rolled back: cut", "a switch cut between its renames was undone"
        if running and new and not old:  # before its first rename, or put back: nothing to move
            _started(system)  # one down and not retrying: an exit 78, a stop (#1336, #1363)
            answering(system)  # a start that exits at once is `broken` (Codex round 1, #1363)
            _unmark(_switching(paths))  # once it answers: until then, each run asks again
            return "rolled back: cut", "a switch cut before its renames changed nothing"
        raise Broken(
            f"a switch was under way, and {paths.running}, .new and .old don't say which of its "
            "steps it made: nothing was moved"
        )
    if os.path.isdir(paths.running):
        return "", ""
    if os.path.isdir(paths.failed) and os.path.isdir(paths.old):  # the rollback's, cut
        rollback(paths, system, "cut")  # its marker first, then its checks (#1376, Codex round 1)
        return "rolled back: cut", "a rollback cut between its renames was finished"
    if os.path.isdir(paths.old) and os.path.isdir(paths.staged):  # the switch's, cut
        _mark(_switching(paths), {"step": "renames"})  # as its own: kept until it answers (#1376)
        return recover(paths, system)  # the switch cut between its renames, above, marked
    raise Broken(f"{paths.running} is missing, and no cut switch or rollback explains it")


def started(system: System) -> None:
    """`_started`, for `update.settle`'s clearing of a broken status (#1124's re-review, M1)."""
    _started(system)


def _started(system: System) -> None:
    """The service running once its release is back in place, where it was down and not
    retrying (#1121's review, E2; #1363's review, N1). `start` does nothing to a running one."""
    if not system.systemctl("start", UNIT):
        raise Broken("the release before is back in place, but zab-files doesn't start")


def last(paths: Paths) -> tuple[str, str]:
    """The plan and the phase the status names now: ("", "") without one."""
    try:
        with open(f"{paths.state}/status/status.json", encoding="utf-8") as f:
            found = json.load(f)
    except (OSError, ValueError):
        return "", ""
    if not isinstance(found, dict):
        return "", ""
    plan, phase = found.get("plan"), found.get("phase")
    return (plan, phase) if isinstance(plan, str) and isinstance(phase, str) else ("", "")


def _restart_installed(paths: Paths, system: System) -> None:
    """The release now in `/opt/zab-files` started with the unit saved beside it."""
    _install(f"{paths.running}/{INSTALLED}", _unit_path(paths))
    if not (system.systemctl("daemon-reload") and system.systemctl("restart", UNIT)):
        raise Broken("the release put back didn't restart")


def switch(paths: Paths) -> None:
    """Step 2 (module doc), up to the renames: what `update` rolls back from comes after. A
    second rename that fails puts the first back at once; a cut there is the next run's to
    recover."""
    if not os.path.exists(f"{paths.staged}/venv/bin/python"):
        raise Refused(f"{paths.staged} has no venv: nothing was switched")
    if os.path.exists(f"{paths.runtime_units}/{staged.STAGED}.service"):
        raise Refused("the staged server is still installed: nothing was switched")
    for leftover in (paths.old, paths.failed):  # the rollback to the release before ends here
        try:
            if os.path.islink(leftover) or os.path.isfile(leftover):
                os.unlink(leftover)
            elif os.path.lexists(leftover):
                shutil.rmtree(leftover)
        except OSError as exc:
            raise Refused(
                f"{leftover} can't be removed ({exc.strerror}): nothing was switched"
            ) from None
        if os.path.lexists(leftover):  # never a switch whose steps the directories can't tell
            raise Refused(f"{leftover} is still there: nothing was switched")
    _install(_unit_path(paths), f"{paths.running}/{INSTALLED}")
    _mark(_switching(paths), {"step": "renames"})  # the marker first (Codex, round 5)
    try:
        _rename(paths.running, paths.old)
    except OSError as exc:
        if not os.path.lexists(paths.running):  # it moved, then its fsync failed (F1)
            raise Broken(
                f"the switch's first rename moved, then failed ({exc.strerror}): the next run "
                "puts it back"
            ) from None
        _unmark(_switching(paths))  # nothing moved: no switch under way (#1121's review, B1)
        raise Refused(
            f"the switch's first rename failed ({exc.strerror}): nothing was switched"
        ) from None
    try:
        _rename(paths.staged, paths.running)
    except OSError as exc:
        try:
            _rename(paths.old, paths.running)
            _unmark(_switching(paths))
        except OSError as again:  # #1123's review, F1: after a rename, never `refused`
            raise Broken(
                f"the switch's second rename failed ({exc.strerror}), and so did putting the "
                f"first back ({again.strerror}): the next run puts it back"
            ) from None
        raise Refused(f"the switch's second rename failed ({exc.strerror}): put back") from None


def answering(system: System) -> None:
    """The service as it is now: its unit active, and `files.css` on its port. What can be
    asked of one that was started long ago, whose journal may no longer hold its start."""
    staged.wait_for(system, lambda: system.systemctl("is-active", UNIT), ACTIVE_SECONDS,
                    "the unit: not active")  # fmt: skip
    staged.wait_for(system, lambda: system.http(f"{LOOPBACK}/_zab/static/files.css")[0] == 200,
                    ACTIVE_SECONDS, "files.css: no answer")  # fmt: skip


def check_service(system: System, org: str) -> None:
    """The running service, after a restart: active, answering, its journal clean."""
    answering(system)
    serving = f"serving the repositories of {org}"
    try:  # journald may lag, or journalctl time out once (#1121's review, N6)
        staged.wait_for(system, lambda: serving in system.journal(UNIT), ACTIVE_SECONDS,
                        f"the journal: it doesn't say it serves {org}")  # fmt: skip
    finally:
        lines = system.journal(UNIT)
        if any("rendering off" in line or "Traceback" in line for line in lines):
            raise Refused("the journal: rendering off, or a Traceback")


def rollback(paths: Paths, system: System, check: str) -> None:
    """Step 4 (module doc), for `check`, which failed; Broken when the release before can't be
    put back. The marker first: from here on, the rollback is finished whatever cuts it."""
    if not os.path.isfile(f"{paths.old}/{INSTALLED}"):
        raise Broken(f"{paths.old} has no saved unit: nothing to roll back to")
    _mark(_marker(paths), {"check": check, "attempts": 0})
    finish_rollback(paths, system)


def finish_rollback(paths: Paths, system: System) -> None:
    """The rollback's steps from wherever it was cut, each done only if it isn't yet: the new
    release out to `.failed`, the release before back, its unit, one restart, its checks; then
    the marker goes. Broken when that fails, the marker kept for the next run, up to ATTEMPTS
    tries in all; after, Broken with no restart at all (#1121's review, N1)."""
    found = _read_marker(_marker(paths))
    attempts = found.get("attempts", 0)  # none counted, as in an unreadable marker: a try
    attempts = attempts if isinstance(attempts, int) and attempts >= 0 else 0
    if attempts >= ATTEMPTS:
        raise Broken(f"the rollback failed {attempts} times: left for break-glass SSH")
    try:
        _mark(_marker(paths), {"check": found.get("check", "unknown"), "attempts": attempts + 1})
        if os.path.isdir(paths.running) and os.path.isdir(paths.old):  # not yet moved
            shutil.rmtree(paths.failed, ignore_errors=True)
            _rename(paths.running, paths.failed)
        if not os.path.isdir(paths.running) and os.path.isdir(paths.old):
            _rename(paths.old, paths.running)
        if not os.path.isfile(f"{paths.running}/{INSTALLED}"):
            raise Broken(f"{paths.running} is not the release before: no saved unit there")
        _restart_installed(paths, system)
        check_service(system, staged.organization(paths))
    except Broken:
        raise
    except (Refused, OSError) as exc:
        raise Broken(f"the rollback failed: {exc}") from None
    _unmark(_switching(paths))  # a rollback of a switch ends it too
    _unmark(_marker(paths))


def update(
    paths: Paths, system: System, probe_args: tuple[str, str], host: str,
    phase: Callable[[str], None] = lambda name: None,
) -> dict[str, Any]:  # fmt: skip
    """Steps 2 to 5 (module doc), once the staged checks passed. `probe_args`: the scratch
    repository and the running release's directory (`staged.probing`'s); `phase` says
    CHECKED in the status before the first checks' wait."""
    scratch, release = probe_args
    with staged.probing(paths, scratch, release) as probe:
        switch(paths)
        try:  # the directories moved: whatever fails from here rolls back (Codex, P1)
            _install(f"{paths.running}/{staged.UNIT_FILE}", _unit_path(paths))
            if not (system.systemctl("daemon-reload") and system.systemctl("restart", UNIT)):
                raise Refused("the unit: the new release didn't restart")
            check_service(system, probe.org)
            staged.selftest(paths, system, probe, f"https://{host}", paths.running)
        except Exception as exc:  # every failure rolls back, then is said
            if isinstance(exc, Refused):
                check, said = str(exc).split(":", 1)[0], str(exc)
            else:
                check = type(exc).__name__
                said = f"{check}: {getattr(exc, 'strerror', None) or 'unexpected'}"
            try:  # after the renames: anything but done is broken, never refused (E1)
                rollback(paths, system, check)
            except Broken:
                raise
            except Exception as failed:
                raise Broken(f"the rollback couldn't start: {type(failed).__name__}") from None
            return {"ok": False, "phase": f"rolled back: {check}",
                    "message": f"rolled back: {said}"}  # fmt: skip
    try:
        _unmark(_switching(paths))  # the new release passed: the switch is done
    except OSError as exc:  # the next run would roll a release that passed back (E1)
        raise Broken(f"the switch passed, but its marker can't go ({exc.strerror})") from None
    phase(CHECKED)  # a run cut in the wait switched and checked (#1121's review, N4)
    system.sleep(FIRST_CHECKS)
    first = [line[:300] for line in system.journal(UNIT) if line.startswith(REPORTED)]
    gone = [line for line in first if line.startswith("gone check:")]
    odd = not gone or any(" 0 unknown;" not in line or "none removed" in line for line in gone)
    noted = " (the first gone check needs a look: README step 7)" if odd else ""
    return {"ok": True, "phase": "done", "first_checks": first,
            "message": f"switched and checked{noted}"}  # fmt: skip


def _read(path: str) -> str:
    try:
        with open(path, encoding="ascii") as f:
            return f.read().strip()
    except (OSError, UnicodeDecodeError):
        return ""


def running_facts(paths: Paths, version: str) -> dict[str, str]:
    """What runs, for the status: its release, commit and files_tree, as staging wrote them."""
    return {"release": version, "commit": _read(f"{paths.running}/REVISION"),
            "files_tree": _read(f"{paths.running}/FILES_TREE")}  # fmt: skip


def status(paths: Paths, running: dict[str, str], plan: str, phase: str, now: str) -> None:
    """`status/status.json` (module doc, 6): fixed words and checked values alone."""
    directory = f"{paths.state}/status"
    os.makedirs(directory, mode=0o755, exist_ok=True)
    os.chmod(directory, 0o755)  # noqa: S103 - the host's Caddy reads it (slice 5)
    data = {"version": 1, "running": running, "plan": plan, "phase": phase, "updated": now}
    new = f"{directory}/status.json.new"
    if os.path.lexists(new):
        os.unlink(new)
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        os.fchmod(f.fileno(), 0o644)  # whatever the unit's UMask
        json.dump(data, f, ensure_ascii=True)
        f.write("\n")
    os.replace(new, f"{directory}/status.json")


def record(paths: Paths, line: dict[str, Any]) -> None:
    """One line of `deploys.jsonl`, root's 0600, a crash's half line never joined."""
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(f"{paths.state}/deploys.jsonl", flags, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        size = os.fstat(fd).st_size
        torn = size and os.pread(fd, 1, size - 1) != b"\n"
        f.write(("\n" if torn else "") + json.dumps(line, ensure_ascii=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


def stamp(now: datetime.datetime) -> str:
    return f"{now:%Y-%m-%dT%H:%M:%SZ}"
