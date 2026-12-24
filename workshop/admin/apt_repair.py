#!/usr/bin/env python3
"""A VM's `apt-get update` repaired: the expired Macaulay2 snapshot source removed (#947).

    sudo /usr/bin/python3 apt_repair.py [--sources PATH] [--apt-mark CMD] [--dpkg-query CMD]

An image built with the Macaulay2 PPA pinned to a Launchpad snapshot (`build.sh`'s step 1d, the
Oct 19 image's among them) leaves `/etc/apt/sources.list.d/macaulay2.sources` naming
`https://snapshot.ppa.launchpadcontent.net/…/<time>`. Launchpad expires such snapshots, and an
expired one makes every `apt-get update` exit 100 ("no longer has a Release file"), so any
`apt-get update && apt-get install …` on the VM fails (#945).

Every release rollout of `push_config.py` runs this as root, with only the standard library, and
so does `trust_fix.py` before its `apt-get update` (`trust_fix_remote.step_apt`). It
looks at that one file (`--sources`), read as deb822 (comments and other fields ignored), and acts
only on what it recognises exactly:

- a regular file whose sources are that snapshot's and nothing else's (every `URIs:` value in
  it on that host, and one at least in a stanza not `Enabled: no`): the installed ones of
  macaulay2, macaulay2-common, gfan, msolve and libmsolve3 held (`apt-mark hold`), so that a
  source added later can't change them unasked, then the file removed. Their packages stay as
  they are. A hold that fails, or a `dpkg-query` that can't read dpkg's database, keeps the
  file, so that the next rollout tries both again, and exits 1, which the rollout records;
- no file there, or one whose live sources don't name the snapshot (the PPA itself, say, with
  the snapshot's line commented out): nothing to do ("nothing to repair");
- a file that names the snapshot beside other sources, a link or any other kind of file, or a
  file too large to be a sources file: left alone, but said ("kept"), since apt may still fail
  there and only a person can tell what the file is for.

**dpkg's lock** (#1779). While another program holds it, as Ubuntu's daily package job may soon
after a start, `apt-mark hold` fails at once, whatever `DPkg::Lock::Timeout` says: its `dpkg
--set-selections` doesn't wait (apt 2.8.4, dpkg 1.22.6). So the look and the holds are tried again
every `LOCK_RETRY_S`, for `LOCK_WAIT_S`. Past that the file is kept, and the line has dpkg's own
words, which name the lock and its holder's PID, and that process's name; the exit is `LATER`,
not 1, and a rollout notes it and doesn't fail the row, since nothing else there needs the repair
and the next rollout tries again. A wait of more than `SAID_S` is said in the line. Any other
failure ends the run at once.

So a rerun changes nothing once it has acted. It prints one line, `apt: …`, which the rollout
notes unless it says "nothing to repair"; it exits 1, or `LATER`, with a line saying why, when
something fails, the file kept unless the line says otherwise. Every program runs from an
argument list, never a shell.
"""

from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess
import sys
import time
import urllib.parse

SOURCES = "/etc/apt/sources.list.d/macaulay2.sources"
#: What marks the expiring source: Launchpad's snapshots of a PPA.
SNAPSHOT_HOST = "snapshot.ppa.launchpadcontent.net"
#: The packages `build.sh` installs from that source, held once it is gone.
PACKAGES = ("macaulay2", "macaulay2-common", "gfan", "msolve", "libmsolve3")
LIMIT = 65536  # a sources file is a few lines: more than this is no source of ours
#: deb822's `Enabled:` values that turn a stanza off (apt's spellings of a false boolean).
OFF = ("no", "false", "off", "without", "disable", "0")
#: Seconds. A rollout's step has 180, its SSH connection included (`push_config.apt_step`): no try
#: begins after LOCK_WAIT_S, and `apt-mark` is cut off HOLD_S after the first one began, so the
#: last has 30 at least, and 30 are left for the connection, dpkg-query and the removal.
LOCK_WAIT_S, HOLD_S, LOCK_RETRY_S, SAID_S = 120.0, 150.0, 2.0, 5.0
#: The exit when dpkg's lock was held past LOCK_WAIT_S, and nothing else: EX_TEMPFAIL.
LATER = 75
#: dpkg's words for a lock another program holds, its frontend's or its database's.
LOCKED = re.compile(r"^dpkg: error: (dpkg \w+ lock was locked by another process.*)$", re.M)
UNHELD = "apt: hold failed, so {} is kept for the next rollout: {}"


class Locked(Exception):
    """Another program holds dpkg's lock: dpkg's own words, and that program's name."""


def installed(dpkg_query: str, package: str) -> bool:
    """Whether dpkg has `package` installed, held or not (`ii`, `hi`), by dpkg-query's own status.
    dpkg-query exits 0 too for a package it knows but hasn't installed (`un`, `rc`): the status's
    second letter tells. It exits 1 for a package it doesn't know, and 2 for a fatal error, its
    database unreadable or malformed, say (dpkg-query(1), EXIT STATUS): anything but 0 or 1
    raises, so that nothing is removed unheld (#949's Codex round 2), and `main` says why."""
    done = subprocess.run(  # noqa: S603 - an argument list
        [dpkg_query, "-W", "-f=${db:Status-Abbrev}", package],
        capture_output=True, text=True, check=False, timeout=60,
    )  # fmt: skip
    if done.returncode not in (0, 1):
        why = " ".join(done.stderr.split()) or "no message"
        raise subprocess.SubprocessError(f"dpkg-query {package}: exit {done.returncode}: {why}")
    return done.returncode == 0 and done.stdout[1:2] == "i"


def stanzas(text: str) -> list[dict[str, str]]:
    """A deb822 file's stanzas, each as {field, lower-cased: value}, by apt's rules: a line ends
    at "\\n" alone, less a trailing "\\r"; comment lines dropped; a folded line, one of blanks
    included, joined to its field; only an empty line between stanzas."""
    found: list[dict[str, str]] = []
    fields: dict[str, str] = {}
    name = ""
    for line in text.split("\n"):  # never splitlines(), which also breaks at \v, \f, \x85…
        line = line.removesuffix("\r")
        if line.startswith("#"):
            continue
        if not line:
            if fields:
                found.append(fields)
            fields, name = {}, ""
        elif line[:1] in (" ", "\t"):
            if name:
                fields[name] += " " + line.strip()
        else:
            key, colon, value = line.partition(":")
            name = key.strip().lower() if colon else ""
            if name:
                fields[name] = value.strip()
    if fields:
        found.append(fields)
    return found


def host(uri: str) -> str | None:
    """A URI's host, lower-cased; None for one without a host, or one malformed."""
    try:
        return urllib.parse.urlsplit(uri).hostname
    except ValueError:  # an unclosed "[", say: no source apt could use either
        return None


def hosts(group: list[dict[str, str]]) -> set[str | None]:
    """The hosts of the stanzas' `URIs:` values."""
    return {host(uri) for one in group for uri in one.get("uris", "").split()}


def hold(apt_mark: str, packages: list[str], timeout: float) -> str:
    """`apt-mark hold`: "" once made, or why it failed, by the first error line, dpkg's or apt's:
    apt's last is `Executing dpkg failed. Are you root?` whatever dpkg said. Raises `Locked` for
    dpkg's lock. LC_ALL=C, since dpkg translates its messages."""
    done = subprocess.run(  # noqa: S603 - an argument list
        [apt_mark, "hold", *packages], capture_output=True, text=True, check=False,
        timeout=timeout, env={**os.environ, "LC_ALL": "C"},
    )  # fmt: skip
    if done.returncode == 0:
        return ""
    if locked := LOCKED.search(done.stderr):
        raise Locked(locked[1] + comm(locked[1].rpartition(" with pid ")[2]))
    lines = done.stderr.strip().splitlines() or [f"exit {done.returncode}"]
    return next((x for x in lines if x.startswith(("dpkg: error: ", "E: "))), lines[-1])


def comm(pid: str) -> str:
    """` (<name>)` of the process PID; "" when it is gone, or PID is none."""
    try:
        with open(f"/proc/{int(pid)}/comm", encoding="utf-8", errors="replace") as f:
            return f" ({''.join(c for c in f.read() if c.isprintable())})"  # no newline of its own
    except (OSError, ValueError):
        return ""


def repair(sources: str, apt_mark: str, dpkg_query: str, timeout: float) -> tuple[int, str]:
    """One try: the exit status and the line to print (module doc). Raises `Locked`, with nothing
    changed, while another program holds dpkg's lock. TIMEOUT is `apt-mark`'s."""
    try:
        found = os.lstat(sources)
    except FileNotFoundError:
        return 0, "apt: nothing to repair"
    odd = f"apt: kept {sources}: not a regular file, so apt may still fail there; look at it"
    if not stat.S_ISREG(found.st_mode):
        return 0, odd
    # never through a link swapped in since, never waiting on a FIFO
    fd = os.open(sources, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):  # on the descriptor: fdopen refuses a directory
        os.close(fd)
        return 0, odd
    with os.fdopen(fd, "rb") as f:
        data = f.read(LIMIT + 1)
    if len(data) > LIMIT:
        return 0, f"apt: kept {sources}: over {LIMIT} bytes, so no sources file of the image's"
    every = stanzas(data.decode("utf-8", "replace"))
    live = [one for one in every if one.get("enabled", "yes").lower() not in OFF]
    if SNAPSHOT_HOST not in hosts(live):
        return 0, f"apt: nothing to repair: {sources} has no live {SNAPSHOT_HOST} source"
    if hosts(every) != {SNAPSHOT_HOST}:
        return 0, (
            f"apt: kept {sources}: it names other sources beside the expired {SNAPSHOT_HOST} "
            "one, so apt still fails there; fix it by hand"
        )
    # the holds first, the source's removal only once they hold (#949's Codex round 1): a hold
    # that fails leaves the source, so the next rollout tries both again
    held = [package for package in PACKAGES if installed(dpkg_query, package)]
    if held and (why := hold(apt_mark, held, timeout)):
        return 1, UNHELD.format(sources, why)
    try:
        os.unlink(sources)
    except OSError as exc:
        return 1, f"apt: {sources} not removed: {exc.strerror}"
    holds = f"held {', '.join(held)}" if held else "none of its packages installed"
    return 0, f"apt: removed {sources}, an expired {SNAPSHOT_HOST} source; {holds}"


def waiting(sources: str, apt_mark: str, dpkg_query: str) -> tuple[int, str]:
    """`repair`, tried until dpkg's lock is free or LOCK_WAIT_S is over, each time from its look
    on: the file may change while this waits, and only what was just read is removed."""
    began, waited = time.monotonic(), 0.0
    while True:
        try:
            code, line = repair(sources, apt_mark, dpkg_query, HOLD_S - waited)
            break
        except Locked as exc:
            so_far = time.monotonic() - began
            if so_far + LOCK_RETRY_S > LOCK_WAIT_S:
                return LATER, UNHELD.format(sources, f"waited {so_far:.0f} s: {exc}")
            time.sleep(LOCK_RETRY_S)
            waited = time.monotonic() - began
        except (OSError, subprocess.SubprocessError) as exc:
            # a program missing or cut off, the file unreadable: all before the removal, so it stays
            why = (str(exc).strip().splitlines() or [type(exc).__name__])[0]
            code, line = 1, f"apt: {sources} kept for the next rollout: {why}"
            break
    return code, line + (f"; waited {waited:.0f} s for dpkg's lock" if waited > SAID_S else "")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="apt_repair.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("--sources", default=SOURCES, help=f"the file to look at ({SOURCES})")
    parser.add_argument("--apt-mark", default="/usr/bin/apt-mark", help=argparse.SUPPRESS)
    parser.add_argument("--dpkg-query", default="/usr/bin/dpkg-query", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    code, line = waiting(args.sources, args.apt_mark, args.dpkg_query)
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
