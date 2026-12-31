"""`zab share`: a link to some files or folders alone, for the agents (issue #710; SPEC §10.7).

    zab share PATH [PATH…]
    zab share --days N PATH [PATH…]
    zab share --live NAME PATH [PATH…]
    zab share --list
    zab share --revoke LINK|NAME
    zab share --revoke-answers

For agents: when the participant wants to share a file or a folder with someone, this makes the
link. It commits only the given paths, as they stand in the working tree (uncommitted changes
included), with no parent and a random 256-bit nonce in its message, so that no one can compute
the link from the files; pushes it to `refs/zab/shares/<name>` with the deploy key, as turn
snapshots are pushed; and opens the link once, which is when the file server copies the share,
checking that it serves it. The link then opens only what was shared, for anyone who has it, and
keeps working until it is revoked, even after the VM ends and after the repository is deleted.

The rules are a snapshot's: the SPEC §11.4 denylist, 20 MB a file and 50 MB in all, no symbolic
links, no submodules, nothing outside the repository. A path named that breaks one is refused
with its reason, and nothing is pushed; inside a folder, files that break one, and files that
`.gitignore` excludes, are left out and listed. `--list` shows this repository's shares on
GitHub; `--revoke` deletes one's ref there, then asks the file server to check it at once.

A live link (#1109), `--live NAME`, is a fixed URL that follows the newest share made under
that name: each run makes a share as above, named `live.<NAME>.<time>`, and points
`refs/zab/live/<NAME>/<token>` at it before the share's first opening, at which the file server
moves the link (#1112); then it asks the server's recheck, which an older file server moves the
link at, and follows the link until it leads to the new share. The token, 128 random
bits, is made at the name's first run and read back from GitHub at each later one, so the URL
never changes, whichever VM runs it. A run whose opening fails puts the live refs back where
they were before it withdraws its share (#1219), since the server may have moved the link all
the same. Revoking the name revokes the link and its shares.

A share for a time (#1595), `--days N`, carries `Days: N` in its commit's message, beside its
nonce: the file server ends it N days after its commit's date. Its first opening must carry the
server's `Expires`, that end, or the share is withdrawn and no link is given: a server before
#1595 would serve it until it is revoked. A live link has no time limit. `--list` says the days
a share was made for, never its end, which is the server's to keep (#1600).

An answer's link (#1596) is a turn snapshot's, `refs/zab/turns/<session>/<turn>`, which opens
every file of that answer for 30 days. `--revoke <its link>` deletes every turn ref at the
link's commit on GitHub in one atomic push, each only while it is still at that commit, and here,
so that a completion retried later makes a new commit rather than push this one again; then it
asks the file server, once, for a commit no one has, which makes it fetch the repository and
prune the refs deleted (under the link's repository name too, where that is another). It says
what it deleted, never whether a link still opens, which the server's answer can't tell (#1596).
`--revoke-answers` does so for every turn ref of the repository. Share links and live links are
unchanged.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import re
import secrets
import shutil
import stat as statmod
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote

import httpx

from zab.config import ConfigError, load_config
from zab.workspace import git as g
from zab.workspace.denylist import upload_denied_reason
from zab.workspace.local import LocalWorkspace

SHARE_REFS = "refs/zab/shares/"
#: Live links (#1109): `refs/zab/live/<NAME>/<token>`, at the newest share made under NAME.
LIVE_REFS = "refs/zab/live/"
#: Answers' snapshots (SPEC §10.7): `refs/zab/turns/<session id>/<turn row>`, which `--revoke`
#: and `--revoke-answers` delete (#1596).
TURN_REFS = "refs/zab/turns/"
#: How many of an answer's files a revocation's line names, then `and <k> more` (#1596, D2).
NAMED = 5
#: What `--revoke` answers when nothing of this repository matches (#1596, D2).
NOTHING = (
    "no share link or answer's link of this repository has that link or name (zab share --list "
    "shows the share links; an answer's link is the one in its message)"
)
RECALL = "A copy someone has already opened, or that a browser kept, can't be recalled."
TOKEN_BYTES = 16
_TOKEN = re.compile(r"[0-9a-f]{32}")
_LIVE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_LIVE_LINK = re.compile(r"/live/([0-9a-f]{32})(?:/|$)")
#: How long `zab share` waits for the file server to serve its new share, and `--revoke` for it
#: to stop: within an agent's 50-second call. Like every time budget here, a scheduling cutoff:
#: no request starts after it, and each has the time left as httpx's timeout, which bounds each
#: of its operations (connect, read, …), not its whole time (#1287 item 19).
WAIT_S = 45.0
#: How long `--revoke` asks the live recheck alone before the shares' (`rechecked`): past the
#: file server's 10 seconds a token (its `RECHECK_EVERY`), and one more.
LIVE_FIRST_S = 11.0
#: The file server's 10 seconds for each share or token, within which it answers that key's
#: recheck once (its `RECHECK_EVERY`), and 503 to the others.
KEY_S = 10.0
NONCE_BYTES = 32
#: The most a share's commit message holds: the file server reads no share commit over 256 KiB.
MESSAGE_MAX = 128 << 10
#: `--days`' bounds, as the file server reads a share's `Days:` line (#1595).
MAX_DAYS, DAY = 3650, 86400
#: A commit's date as git gives it, `%cI`. For one it can't read git gives the placeholder, for
#: one too far on the first second of 1970, which no share `zab share` made has (#1600 item 11).
_DATED = re.compile(r"(?!1970-01-01T00:00:00)[0-9]{4,}-[0-9]{2}-[0-9]{2}T")
_DAYS_LINE = re.compile(r"Days: ([1-9][0-9]{0,3})", re.ASCII)  # as `commit` writes it
_SHA = re.compile(r"/([0-9a-f]{40})(?:/|$)")
#: A token or a commit in git's words, each a link's capability (`push`, #1360 item 8).
_HEX = re.compile(r"[0-9a-fA-F]{32,64}")
#: What the file server never serves in a path's component (`workshop/files/server.py`,
#: `allowed`): a control character or a backslash.
_UNSERVED = re.compile(r"[\x00-\x1f\x7f\\]")
UNSERVED = "a name the file server never serves (a control character or a backslash)"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")


class ShareError(Exception):
    """A refusal or a failure, as one line for the agent."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


class Stale(ShareError):
    """A push refused for sure, for a lease (`--force-with-lease`: a ref wasn't where expected)
    or by GitHub (#1287, item 9): nothing of it landed."""


@dataclass
class Picked:
    named: list[str] = field(default_factory=list)  # the paths given, folders with a `/`
    files: list[str] = field(default_factory=list)  # what goes in, repository-relative
    left_out: list[tuple[str, str]] = field(default_factory=list)  # inside folders, and why
    size: int = 0


def candidate(top: str, rel: str) -> tuple[str | None, int]:
    """Why the file at `rel` can't be shared, or None; and its size. Every component of its
    path is checked itself, never trusting git's listing (the reviewer on #744)."""
    parts = rel.split("/")
    if any(_UNSERVED.search(part) for part in parts):
        return UNSERVED, 0
    if upload_denied_reason(rel):
        return "the denylist", 0
    here = top
    for part in parts[:-1]:
        here = os.path.join(here, part)
        if os.path.islink(here):
            return "inside a symbolic link", 0
    try:
        st = os.lstat(os.path.join(top, rel))
    except OSError:
        return "gone", 0
    if statmod.S_ISLNK(st.st_mode):
        return "a symbolic link", 0
    if not statmod.S_ISREG(st.st_mode):
        return "not a regular file", 0
    if st.st_nlink > 1:
        return "more than one hard link", 0
    if st.st_size > g.SNAPSHOT_FILE_CAP:
        return f"over {g.SNAPSHOT_FILE_CAP >> 20} MB", 0
    return None, st.st_size


def resolve(top: str, cwd: str, given: str) -> tuple[str, bool]:
    """`given` as a repository-relative path, and whether it is a folder; ShareError (code 2)
    for a path that can't be shared, with its reason."""

    def refuse(why: str) -> ShareError:
        return ShareError(f"{given!r} {why}: nothing was shared", 2)

    if not given or any(c in given for c in "\n\r\0"):
        raise refuse("is not a path")
    if any(_UNSERVED.search(part) for part in given.split("/")):
        raise refuse(f"has {UNSERVED}")
    # Each component as written, before `..` is collapsed (Codex round 2 on #744): with `link`
    # a symbolic link, `link/../x` names x beside the link's target, which normpath would turn
    # into the x beside the link.
    here = "/" if os.path.isabs(given) else cwd
    for part in given.split("/"):
        if part in ("", "."):
            continue
        here = os.path.dirname(here) if part == ".." else os.path.join(here, part)
        if os.path.islink(here):
            raise refuse("is a symbolic link, or inside one")
    full = os.path.normpath(os.path.join(cwd, given))
    rel = os.path.relpath(full, top)
    if rel == ".":
        raise refuse("is the whole repository: share files or folders of it")
    if rel == ".." or rel.startswith(".." + os.sep) or os.path.isabs(rel):
        raise refuse("is outside the repository")
    here, st = top, None
    for part in rel.split(os.sep):
        here = os.path.join(here, part)
        try:
            st = os.lstat(here)
        except OSError:
            raise refuse("doesn't exist") from None
        if statmod.S_ISLNK(st.st_mode):
            raise refuse("is a symbolic link, or inside one")
    folder = st is not None and statmod.S_ISDIR(st.st_mode)
    if folder and os.path.lexists(os.path.join(full, ".git")):
        raise refuse("is a git repository of its own (a submodule)")
    if upload_denied_reason(rel + "/x" if folder else rel):
        raise refuse("is on the denylist of files never shared (SPEC §11.4)")
    if not folder:
        why, _ = candidate(top, rel)
        if why:
            raise refuse(f"can't be shared: {why}")
    return rel.replace(os.sep, "/"), folder


async def pick(ws: LocalWorkspace, top: str, cwd: str, paths: list[str]) -> Picked:
    """What the share holds: each file named, and each folder's files that git sees (tracked,
    or untracked and not ignored), less those a snapshot would leave out."""
    picked, seen = Picked(), set()

    async def listed(*args: str) -> list[str]:
        res = await g.git(ws, "--literal-pathspecs", "ls-files", "-z", *args, cwd=top, timeout_s=60)
        if res.exit_code != 0:
            raise ShareError(f"git can't list the files: {res.stderr.strip()[:200]}")
        return [p for p in res.stdout.split("\0") if p]

    for given in paths:
        rel, folder = await asyncio.to_thread(resolve, top, cwd, given)
        picked.named.append(rel + "/" if folder else rel)
        if not folder:
            found = [rel]
        else:
            found = []
            for entry in await listed("-s", "--", rel):  # `<mode> <sha> <stage>\t<path>`
                meta, _, path = entry.partition("\t")
                if meta.split(" ", 1)[0] == "160000":
                    picked.left_out.append((path, "a submodule"))
                else:
                    found.append(path)
            for path in await listed("--others", "--exclude-standard", "--", rel):
                if path.endswith("/"):
                    picked.left_out.append((path, "a git repository of its own"))
                else:
                    found.append(path)
        kept = 0
        for path in found:
            if path in seen:
                kept += 1
                continue
            why, size = await asyncio.to_thread(candidate, top, path)
            if why == "gone":
                continue  # a tracked file deleted in the working tree
            if why:
                picked.left_out.append((path, why))
                continue
            seen.add(path)
            picked.files.append(path)
            picked.size += size
            kept += 1
        if not kept:
            raise ShareError(f"{given!r} has nothing that can be shared: nothing was shared", 2)
    if picked.size > g.SNAPSHOT_TOTAL_CAP:
        raise ShareError(
            f"that is {picked.size >> 20} MB in all, over the {g.SNAPSHOT_TOTAL_CAP >> 20} MB a "
            "share can hold: nothing was shared",
            2,
        )
    return picked


async def commit(
    ws: LocalWorkspace, top: str, picked: Picked, name: str, live: str = "",
    opens: dict[str, str] | None = None, days: int = 0,
) -> str:  # fmt: skip
    """The share's commit, holding exactly `picked.files`, under `refs/zab/shares/<name>`;
    with `days`, its `Days:` line (#1595)."""
    tmp = await asyncio.to_thread(tempfile.mkdtemp, prefix="zab-share-")
    try:
        env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}

        async def run(*args: str, **kw: Any) -> str:
            res = await g.git(ws, "--literal-pathspecs", *args, cwd=top, timeout_s=60, **kw)
            if res.exit_code != 0:
                raise ShareError(f"git {args[0]} failed: {res.stderr.strip()[:200]}")
            return res.stdout

        spec = os.path.join(tmp, "paths")
        await asyncio.to_thread(g._write, spec, "\0".join(picked.files) + "\0")
        await run("read-tree", "--empty", env=env)
        await run("add", "-f", f"--pathspec-from-file={spec}", "--pathspec-file-nul", env=env)
        entries = [e for e in (await run("ls-files", "-s", "-z", env=env)).split("\0") if e]
        held = {e.split("\t", 1)[1]: e.split(" ", 1)[0] for e in entries}
        modes_ok = all(mode in ("100644", "100755") for mode in held.values())
        if set(held) != set(picked.files) or not modes_ok:
            raise ShareError("the files changed while they were being shared: try again")
        tree = (await run("write-tree", env=env)).strip()
        # a live version names the path each of its URLs opens, `/` for the root, carried from
        # the first (Codex rounds 3 and 4 after the review of #1111): `Opens: <token> <path>`
        lines = f"Live: {live}\n" if live else ""
        lines += "".join(f"Opens: {t} {o or '/'}\n" for t, o in sorted((opens or {}).items()))
        lines += f"Days: {days}\n" if days else ""
        lines += "".join(f"Path: {path}\n" for path in picked.named)
        message = f"zab share {name}\n\n{lines}Nonce: {secrets.token_hex(NONCE_BYTES)}\n"
        if len(message.encode()) > MESSAGE_MAX:
            raise ShareError(
                "those are too many paths to name in one share: share a folder that holds them: "
                "nothing was shared",
                2,
            )
        # in a file only this user can read, never on a command line, which another user of the
        # machine can read (#1606 item 8)
        said = os.path.join(tmp, "message")
        await asyncio.to_thread(g._write, said, message)
        sha = (await run("commit-tree", tree, "-F", said, env=g._SNAPSHOT_IDENTITY)).strip()
        await run("update-ref", "--no-deref", SHARE_REFS + name, sha, "")
        return sha
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp, True)


async def push(
    ws: LocalWorkspace, top: str, *refspecs: str, atomic: bool = False, leases: tuple[str, ...] = ()
) -> None:
    """`refspecs` pushed to origin; `leases`, `<ref>:<commit>`, each a ref updated only while
    GitHub has it at that commit (`--force-with-lease`): `Stale` when every ref was refused for
    sure, else `ShareError`, the outcome unknown. git's `--porcelain` gives each ref's status on
    a line, `!<TAB><src>:<dst><TAB><summary> (<reason>)` for one not pushed, in words it doesn't
    translate: `[rejected]` (refused here: a lease, or an atomic push's other refs) and `[remote
    rejected]` (by GitHub; Codex round 7 on #1284, #1287 item 9) land nothing, where `[remote
    failure]` (no report) or no line at all (no answer) may have landed. git's reason is said
    with each token and commit cut: GitHub's refusal of a lease quotes the live ref, whose last
    part is the link's token, and the commits it found and expected (`… cannot lock ref …: is
    at … but expected …`, seen live on #1334). A run's output goes to whoever runs it, the
    participant or their agent, which may post it in a topic: the links a run gives out are
    its own lines, and git's words add none (#1360 item 8). A push cut at its time is a
    `ShareError` in fixed words, its outcome unknown: the workspace's `TimeoutError` names the
    whole command, the leases' tokens and commits too (Codex round 1 on #1373)."""
    try:
        res = await g.git(
            ws, "push", "--quiet", "--porcelain", "--no-verify", *(["--atomic"] if atomic else []),
            *(f"--force-with-lease={lease}" for lease in leases), "origin", *refspecs, cwd=top,
            timeout_s=g.PUSH_TIMEOUT_S, env=g._PUSH_ENV,
        )  # fmt: skip
    except TimeoutError:
        raise ShareError("the push to GitHub didn't finish (TimeoutError)") from None
    if res.exit_code != 0:
        said = {}
        for line in res.stdout.split("\n"):  # never at a U+2028 in a ref's name
            if len(parts := line.split("\t")) == 3 and parts[0] == "!":
                said[parts[1].rpartition(":")[2]] = parts[2]
        refused = [said.get(spec.rpartition(":")[2], "") for spec in refspecs]
        stale = bool(refused) and all(
            w.startswith(("[rejected]", "[remote rejected]")) for w in refused
        )
        # GitHub's own reason first, the one the others' "atomic push failed" follows from
        shown = sorted((w for w in refused if w), key=lambda w: not w.startswith("[remote"))
        last = shown[0] if shown else (res.stderr.strip().splitlines() or [""])[-1]
        last = _HEX.sub("…", last)
        raise (Stale if stale else ShareError)(f"the push to GitHub failed: {last[:200]}")


async def on_github(
    ws: LocalWorkspace, top: str, remote: str, prefix: str = SHARE_REFS
) -> dict[str, str]:
    """This repository's shares on GitHub: name → commit, read from `remote`, the push
    destination `_github_origin` validated, where the shares were pushed (Codex round 1 on
    #744: `ls-remote origin` reads the fetch URL, which may name another repository). With
    `prefix` `LIVE_REFS`, its live links: `<NAME>/<token>` → commit."""
    res = await g.git(
        ws, "ls-remote", "--refs", remote, prefix + "*", cwd=top, timeout_s=60, env=g._PUSH_ENV
    )
    if res.exit_code != 0:
        raise ShareError(f"GitHub can't be read: {res.stderr.strip()[:200]}")
    # at "\n" alone: git takes U+2028 and the like in a ref's name, where `splitlines` splits
    # (Codex on the review of #1605)
    pairs = (line.split("\t") for line in res.stdout.split("\n"))
    # the pattern matches a ref's tail: only a ref under `prefix` itself counts
    return {
        ref.removeprefix(prefix): sha
        for sha, ref in (p for p in pairs if len(p) == 2)
        if ref.startswith(prefix)
    }


async def live_links(ws: LocalWorkspace, top: str, remote: str) -> dict[str, dict[str, str]]:
    """This repository's live links on GitHub (#1109): name → {token: the share it names}."""
    out: dict[str, dict[str, str]] = {}
    for tail, sha in (await on_github(ws, top, remote, LIVE_REFS)).items():
        name, _, token = tail.partition("/")
        if _LIVE_NAME.fullmatch(name) and _TOKEN.fullmatch(token):
            out.setdefault(name, {})[token] = sha
    return out


def opens(
    http: Callable[..., int],
    method: str,
    url: str,
    want: frozenset[int],
    deadline: float | None = None,
) -> int:
    """`url` asked with `method` until it answers one of `want`, or `WAIT_S` passes (by
    `deadline`, a `time.monotonic()` value, when the caller shares one budget among several
    calls): the last status (0: no answer). The server fetches a new share from GitHub at its
    first request, and answers 404 or 503 until it has it."""
    deadline, status = time.monotonic() + WAIT_S if deadline is None else deadline, 0
    while True:
        try:
            status = http(method, url, timeout=min(40.0, max(1.0, deadline - time.monotonic())))
        except httpx.HTTPError:
            status = 0
        if status in want or time.monotonic() + 3 > deadline:
            return status
        time.sleep(3)


def http_status(method: str, url: str, timeout: float) -> int:
    with httpx.Client(follow_redirects=False, timeout=timeout) as client:
        return client.request(method, url).status_code


def http_location(url: str, timeout: float) -> tuple[int, str]:
    """`HEAD url`, redirects not followed: its status and `Location`."""
    with httpx.Client(follow_redirects=False, timeout=timeout) as client:
        response = client.head(url)
        return response.status_code, response.headers.get("location", "")


def http_expires(url: str, timeout: float) -> tuple[int, str]:
    """`HEAD url`, redirects not followed: its status and `Expires`, a share's end where the
    file server ends shares (#1595)."""
    with httpx.Client(follow_redirects=False, timeout=timeout) as client:
        response = client.head(url)
        return response.status_code, response.headers.get("expires", "")


async def ends_at(ws: LocalWorkspace, top: str, sha: str, days: int) -> int | None:
    """The end of the share `sha` made for `days` (#1595), as the file server reads it: its
    commit's date and the days; None when the commit can't be read."""
    res = await g.git(ws, "log", "-1", "--format=%ct", sha, cwd=top)
    made = res.stdout.strip()
    return int(made) + days * DAY if res.exit_code == 0 and made.isdigit() else None


def commit_in(what: str, base: str = "") -> str | None:
    """The commit a link names: the part after its repository's name, which may itself be 40 hex
    digits (#1606 item 5), on the file server `base` or, written so, anywhere; else, in a link
    of another form, its first part of 40 hex digits. None without one."""
    what, base = what.lower(), base.lower()
    if base and what.startswith(base + "/"):
        path = what[len(base) :]
    else:
        path = what.partition("://")[2].partition("/")[2] if "://" in what else what
    parts = path.lstrip("/").split("/")
    if len(parts) > 1 and _SHA.fullmatch("/" + parts[1]):
        return parts[1]
    found = _SHA.search(what)
    return found.group(1) if found else None


def utc(at: float) -> str:
    """`at` in UTC, `YYYY-MM-DDTHH:MM:SSZ`: a share's end that the file server confirmed, an
    HTTP date's (`parsedate_to_datetime`), which `time.gmtime` takes."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def link(base: str, repo: str, sha: str, named: list[str]) -> str:
    """The file itself for one file, the folder for one folder, the share's root otherwise."""
    tail = quote(named[0], safe="/") if len(named) == 1 else ""
    return f"{base}/{quote(repo, safe='')}/{sha}/{tail}"


def live_link(base: str, repo: str, token: str, named: list[str]) -> str:
    """A live link's fixed URL (#1109), with `link`'s path."""
    return link(base, repo, f"live/{token}", named)


def stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + secrets.token_hex(4)


async def made(
    ws: LocalWorkspace, top: str, base: str, repo: str, remote: str, picked: Picked, name: str,
    http: Callable[..., int], live: tuple[str, dict[str, str]] | None = None,
    before: dict[str, str] | None = None, days: int = 0,
    expiry: Callable[..., tuple[int, str]] = http_expires,
) -> tuple[str, str, float | None]:  # fmt: skip
    """The share `name` of `picked`, committed, pushed and opened once: its commit, its link,
    and its end, as the server confirmed it, with `days`.
    With `days` (#1595), opened by `expiry`, whose last answer must carry the share's end as
    its `Expires`: one without it, from a server before #1595, which would serve the share
    until it is revoked, is a failed opening, and the share is withdrawn. The end is read here
    before anything is pushed, so that a failure to read it, this VM's own, shares nothing and
    is never said to be the server's (#1600 item 1).
    With `live` (NAME, each token → the path its URL opens), the live link's refs are pointed
    at it, in one push, before it is opened, so the server's fetch takes them all. When it
    fails, nothing stays on GitHub. The live refs are put back first (`put_back`, to `before`,
    each token → the share it named; a first run's are deleted), and the server is asked to
    follow them (#1219): it moves the link during the opening, which may have succeeded unseen,
    and would otherwise leave it on the share withdrawn. When they can't be put back, the share
    stays, since the link may lead to it. A share withdrawn stays served, where the server took
    it unseen, until the server's next check of it, which the message says (#1287 item 8): its
    own recheck would check every share of the repository and could revoke another failed run's
    version that a live link still names (Codex round 4 on #1334)."""
    sha = await commit(ws, top, picked, name, *((live[0], live[1]) if live else ()), days=days)
    ref, ends = SHARE_REFS + name, None
    if days:
        why = "git doesn't give its commit's date"
        try:
            ends = await ends_at(ws, top, sha, days)
        except (TimeoutError, OSError) as exc:  # never the commit a timeout's command names
            why = type(exc).__name__
        if ends is None:
            await g.git(ws, "update-ref", "--no-deref", "-d", ref, sha, cwd=top)
            raise ShareError(
                f"the share's end couldn't be read on this VM ({why}): nothing was shared: try "
                "again"
            )
    try:
        await push(ws, top, f"{ref}:{ref}")
    except (ShareError, TimeoutError, OSError) as exc:
        await g.git(ws, "update-ref", "--no-deref", "-d", ref, sha, cwd=top)
        raise ShareError(await unpushed(ws, top, remote, name, exc)) from None
    url = link(base, repo, sha, picked.named)
    status, said, landed, refused = 0, "the live link couldn't be moved", False, False
    heard: list[str] = []  # each opening's `Expires`, with `days`

    def head(method: str, target: str, timeout: float) -> int:
        status, expires = expiry(target, timeout=timeout)
        heard.append(expires)
        return status

    unended, verified = "", None
    try:
        if live:
            # all or none, each only from where this run read it (Codex round 1 on #1284): a
            # concurrent run's update is never overwritten, nor put back past below
            refs = {t: f"{LIVE_REFS}{live[0]}/{t}" for t in sorted(live[1])}
            try:
                await push(
                    ws, top, *(f"{sha}:{ref}" for ref in refs.values()), atomic=True,
                    leases=tuple(f"{ref}:{(before or {}).get(t, '')}" for t, ref in refs.items()),
                )  # fmt: skip
            except Stale:  # surely nothing landed; any other failure may have
                refused = True
                raise
            landed = True
        status = await asyncio.to_thread(
            opens, head if days else http, "HEAD", url, frozenset({200})
        )
        answer = f"HTTP {status}" if status else "no answer"
        said = f"the file server didn't serve the new share ({answer})"
        if status == 503:  # as the server's own page says it, whatever the reason (#2022)
            said += ": it is still fetching this repository from GitHub, or can't fetch it just now"
        if status == 200 and days:
            try:
                end = parsedate_to_datetime(heard[-1]).timestamp()
            except (IndexError, TypeError, ValueError, OverflowError):  # (round 2: a huge year)
                end = None
            if end is not None and end == ends:
                verified = end
            else:
                status, unended = 0, "another" if heard[-1] else "none"
                carried = "another end than the share's" if heard[-1] else "no `Expires`"
                said = (
                    "the file server didn't confirm that the share ends by itself (its answer "
                    f"carried {carried})"
                )
    except (ShareError, TimeoutError, OSError) as exc:
        # never a commit or a token in the words, as `push` and `main` cut them (the fresh review)
        said += f" ({_HEX.sub('…', str(exc)) or type(exc).__name__})"
    if status != 200:
        soon = "in a few minutes" if status == 503 else "in a minute"
        then = f"so it was withdrawn and no link was made: try again {soon}"
        if unended:  # the server took it, whose link no one has, until it checks it again
            cause, ask = "Until the file server is upgraded", "can upgrade the file server"
            if unended == "another":  # it does end shares, or something before it sets `Expires`
                cause, ask = "Until the file server gives the share's own end", "can look into it"
            then = (
                f"so it was withdrawn and no link was made. {cause}, a share link can't have a "
                "time limit: tell the participant, and share without `--days` (the link then "
                "keeps working until it is revoked) only if they agree; the organizers " + ask
            )
        if live and not refused:  # a refused move moved nothing (Codex round 3 on #1284)
            label, tokens = live[0], sorted(live[1])

            def fixed(token: str) -> str:
                return live_link(base, repo, token, [live[1][token]] if live[1][token] else [])

            outcome, why = await put_back(ws, top, remote, label, sha, before or {}, tokens)
            rechecks = f"{base}/_zab/recheck/{quote(repo, safe='')}/live/"
            for token in tokens:  # a moved link goes back now, or at a later check
                with contextlib.suppress(httpx.HTTPError):
                    await asyncio.to_thread(http, "POST", rechecks + token, timeout=5.0)
            if outcome == "stuck":
                raise ShareError(
                    f"{said}, and the live link {label} couldn't be put back where it was ({why}), "
                    f"so this version was kept, since the link may lead to it, now or from the "
                    f"server's next check that reaches GitHub: {url}. Run `zab share --live "
                    f"{label} …` again, or revoke the link with `zab share --revoke {label}`"
                )
            if outcome == "moved":  # that run may still put the link back to it
                raise ShareError(
                    f"{said}, and another run of `zab share --live {label}` has moved the link "
                    f"since, which may yet put it back to this version, so this was kept: {url}. "
                    f"`zab share --revoke {name}` removes it once that run's version is shared"
                )
            if outcome == "gone":  # the link revoked meanwhile, or put back by another run's
                # failed first opening, which no run puts back: a later run's move, its answer
                # lost or not, is leased on the commits the link named before, so it can't land
                # on refs deleted since (Codex round 1 on #1334). The server keeps what it took
                # of a repository deleted first: its checks skip one gone (#710, #1360)
                # The recheck above finds the link's refs gone; this version's ref goes below,
                # after it, so only a later check takes the version (#1386 item 4). Its URL isn't
                # printed: no one was given it
                then = (
                    f"so it was withdrawn: the live link {label}'s refs that this run tried to "
                    "move are gone from GitHub (revoked, or put back by another run's failed first "
                    f"opening). The link, {fixed(tokens[0])}, may still open until the server's "
                    "recheck or its next check that reaches GitHub, and this version, which the "
                    "server may have taken, until that next check, both only while this "
                    "repository still exists: don't delete the repository before the link answers "
                    "Not found, and to be sure that both are gone, or to have them removed at "
                    "once, ask the organizers first"
                )
            elif not landed:  # its answer lost, the move may land yet, after the put-back
                # a first run's token may land after a run that found none and made another, so
                # only this URL leading on shows it moved (Codex round 6 on #1284, #1287; round 1
                # on #1334: a run prints only the smallest token's URL)
                after = (
                    "that run has succeeded" if before else
                    f"a later run has succeeded and this link's URL, {fixed(tokens[0])}, leads to "
                    "that run's version: a run may make another link, or put its move back, and "
                    "this one may still land on this version"
                )  # fmt: skip
                raise ShareError(  # (Codex rounds 4 and 5 on #1284)
                    f"{said}, so the live link {label} was put back where it was; but the move's "
                    f"answer was lost and it may land yet, so this version was kept, in case the "
                    f"link leads to it: {url}. Run `zab share --live {label} …` again, which moves "
                    f"the link on from wherever it is. Don't remove this version before {after}, "
                    f"or the link may land on it once removed; after, `zab share --revoke {name}` "
                    f"removes it"
                )
            elif before:
                then = (
                    f"so it was withdrawn, and the live link {label}'s ref put back on GitHub to "
                    "the version before, which the file server follows at that recheck or its "
                    "next check that reaches GitHub; this version's own URL may open until the "
                    f"server checks it: try again {soon}"
                )
        failed = await withdraw(ws, top, name)
        if failed is not None:
            then = (
                f"and it couldn't be withdrawn from GitHub ({failed}): no link was made; revoke "
                f"it with `zab share --revoke {name}`"
            )
        raise ShareError(f"{said}, {then}")
    return sha, url, verified


async def put_back(
    ws: LocalWorkspace, top: str, remote: str, label: str, sha: str, before: dict[str, str],
    tokens: list[str],
) -> tuple[str, str]:  # fmt: skip
    """The live refs of `label` that a run pointed at its share `sha`, put back after its opening
    failed (#1219): each token's to the share it named before (`before`), or deleted when it
    named none (a first run's), and each only while GitHub still has it at `sha`
    (`--force-with-lease`), so that another run's move since stays. ("back", "") once the push
    has put each back; when it failed or its answer was lost, by GitHub's refs read again:
    ("back", "") when each is where it was, ("gone", "") when every one is gone, the link
    revoked meanwhile, which no run puts back (Codex round 6 on #1284, #1287 item 4), ("moved",
    "") when none names `sha` but another run has moved one since (Codex round 1 on #1284),
    ("stuck", why) while one still names `sha`, or GitHub can't tell."""
    refs = {token: f"{LIVE_REFS}{label}/{token}" for token in tokens}
    specs = (f"{before[t]}:{ref}" if t in before else f":{ref}" for t, ref in refs.items())
    failed = "GitHub still has them there"
    try:
        await push(
            ws, top, *specs, atomic=True,  # every URL or none (Codex round 4 on #1284)
            leases=tuple(f"{ref}:{sha}" for ref in refs.values()),
        )  # fmt: skip
        # every lease held, so each ref went back: what moves one after is another run's, from
        # there (Codex round 3 on #1284), and GitHub isn't read again
        return "back", ""
    except ShareError as exc:
        failed = str(exc)
    except (TimeoutError, OSError) as exc:
        failed = f"the push didn't finish ({type(exc).__name__})"
    try:
        now = await on_github(ws, top, remote, LIVE_REFS)
    except (ShareError, TimeoutError, OSError) as exc:
        # a timeout names its command: its digits cut, as `main` cuts them (#1386 item 3)
        why = _HEX.sub("…", str(exc)) or type(exc).__name__
        return "stuck", f"{failed}; and GitHub can't be read to tell ({why})"
    if any(now.get(f"{label}/{t}") == sha for t in tokens):
        return "stuck", failed
    if before and not any(f"{label}/{t}" in now for t in tokens):
        return "gone", ""
    moved = any(now.get(f"{label}/{t}") != before.get(t) for t in tokens)
    return ("moved" if moved else "back"), ""


def left_out(picked: Picked) -> list[str]:
    if not picked.left_out:
        return []
    line = "Left out: " + "; ".join(f"{p} ({why})" for p, why in picked.left_out[:20])
    more = len(picked.left_out) - 20
    return [line + (f"; and {more} more" if more > 0 else "")]


async def share(
    ws: LocalWorkspace, top: str, base: str, repo: str, remote: str, paths: list[str],
    http: Callable[..., int], days: int = 0,
    expiry: Callable[..., tuple[int, str]] = http_expires,
) -> str:  # fmt: skip
    picked = await pick(ws, top, ws.cwd, paths)
    name = stamp()
    _sha, url, end = await made(
        ws, top, base, repo, remote, picked, name, http, days=days, expiry=expiry
    )
    out = [url, f"It opens only {', '.join(picked.named)}, for anyone who has the link."]
    out += left_out(picked)
    if end is not None:  # the end the server confirmed (Codex round 1 on #1598)
        out.append(
            f"It keeps working for {days} day{'s' * (days != 1)}, until {utc(end)}, after this VM "
            f"ends too, then ends by itself. Revoke it sooner with `zab share --revoke {name}` "
            "while this VM runs; after that, the organizers can."
        )
        return "\n".join(out)
    out.append(
        f"It keeps working until it is revoked, after this VM ends too. Revoke it with "
        f"`zab share --revoke {name}` while this VM runs; after that, the organizers can."
    )
    return "\n".join(out)


async def share_live(
    ws: LocalWorkspace, top: str, base: str, repo: str, remote: str, label: str,
    paths: list[str], http: Callable[..., int], locate: Callable[..., tuple[int, str]],
) -> str:  # fmt: skip
    """`zab share --live NAME PATH…` (#1109): a share as `zab share` makes one, and the live link
    NAME moved to it, at the URL its token fixed, read from GitHub (never one made again while
    GitHub can't be read); then the server asked to follow it, until it redirects there."""
    picked = await pick(ws, top, ws.cwd, paths)
    tokens = (await live_links(ws, top, remote)).get(label, {})
    token = min(tokens) if tokens else secrets.token_hex(TOKEN_BYTES)
    # every token of the name moves (Codex round 1 after the review of #1111): two first runs
    # at once may each have made one, and both URLs were given out. Each URL keeps the path it
    # was given out with (rounds 2 to 4), which every later version must share again
    every = sorted(tokens) or [token]
    opens = {token: picked.named[0] if len(picked.named) == 1 else ""}
    if tokens:
        opens = {t: await opened_before(ws, top, remote, label, t, tokens[t]) for t in every}
    for tail in sorted(set(opens.values())):
        if tail and not any(f == tail or (tail.endswith("/") and f.startswith(tail))
                            for f in picked.files):  # fmt: skip
            raise ShareError(
                f"the live link {label} opens {tail}, which this run doesn't share: share "
                f"{tail} again (with anything else), or give the new paths another NAME: nothing "
                "was shared",
                2,
            )
    name = f"live.{label}.{stamp()}"
    sha, url, _ = await made(
        ws, top, base, repo, remote, picked, name, http, (label, opens), tokens
    )
    fixed = live_link(base, repo, token, [opens[token]] if opens[token] else [])
    rechecks = f"{base}/_zab/recheck/{quote(repo, safe='')}/live/"
    for other in every[1:]:  # asked once each; the hourly check moves any not taken now
        with contextlib.suppress(httpx.HTTPError):
            await asyncio.to_thread(http, "POST", rechecks + other, timeout=10.0)
    said, refused = await asyncio.to_thread(
        follows, http, locate, rechecks + token, fixed, sha, not tokens
    )
    if refused:  # the review of #1111 (F7): revoked there, by a deployer's `unshare`
        raise ShareError(
            f"the file server won't follow the live link {label}: it was revoked there, by the "
            f"organizers, so {fixed} stays Not found. For a new link, run `zab share --revoke "
            f"{label}`, then `zab share --live {label} …` again, which makes a new URL. The new "
            f"version alone: {url}"
        )
    if said:  # the review of #1111 (F6): a first run has no version before
        before = "it opens the one before" if tokens else f"its URL, {fixed}, answers Not found"
        raise ShareError(
            f"the file server didn't move the live link {label} to the new version ({said}): "
            f"{before} until the server's next check, within the hour, or until `zab share --live "
            f"{label} …` runs again. The new version alone: {url}"
        )
    return "\n".join(
        [
            fixed,
            f"It always opens the newest version shared as {label} (now "
            f"{', '.join(picked.named)}), for anyone who has the link; `zab share --live {label} "
            "PATH…` again updates it, at the same URL.",
            f"This version alone: {url}",
            *left_out(picked),
            f"It keeps working until it is revoked, after this VM ends too. Revoke it, with every "
            f"version shared under it, with `zab share --revoke {label}` while this VM runs; "
            "after that, the organizers can.",
        ]
    )


async def opened_before(
    ws: LocalWorkspace, top: str, remote: str, label: str, token: str, sha: str
) -> str:
    """The path the live link `token`'s URL opens ("" for the root), as its current version
    carries it from the first (its `Opens: <token> <path>` line; Codex rounds 3 and 4 after the
    review of #1111: never the current version's own paths): read from the commit, fetched from
    GitHub when it isn't here (another VM's); ShareError when it can't be read."""

    async def message() -> list[str]:
        res = await g.git(ws, "log", "-1", "--format=%B", sha, cwd=top)
        return res.stdout.splitlines() if res.exit_code == 0 else []

    lines = await message()
    if not lines:
        await g.git(
            ws, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", remote,
            f"{LIVE_REFS}{label}/{token}", cwd=top, timeout_s=60, env=g._PUSH_ENV,
        )  # fmt: skip
        lines = await message()
    opens = [line[7:].partition(" ") for line in lines if line.startswith("Opens: ")]
    mine = [path for t, _, path in opens if t == token and path]
    if not mine:
        raise ShareError(
            f"the live link {label}'s current version can't be read from GitHub: try again"
        )
    return "" if mine[0] == "/" else mine[0]


def follows(
    http: Callable[..., int], locate: Callable[..., tuple[int, str]], recheck: str, fixed: str,
    sha: str, first: bool = False,
) -> tuple[str, bool]:  # fmt: skip
    """The server asked to recheck the live link until it redirects to `sha`, or `WAIT_S`
    passes: ("", False), or what it did last; True when the server refuses the token, as one
    revoked there: it answers the recheck 404 where it serves live links (a malformed token's
    recheck is its 400). The redirect is looked at after any answer but 404, a 503 too: a file
    server that moves the link at the share's opening (#1112) has moved it already, while the
    recheck may answer 503 all along, its token's 10 seconds taken by someone else holding the
    link (the review of #1213). A `first` run's token is new, so no one can have revoked it: its
    404 is a link the server doesn't hold yet (a move cut short, or an opening at a server
    before #1112), which is followed on as after a 503 (#1219)."""
    deadline, said, probed = time.monotonic() + WAIT_S, "no answer", False

    def left() -> float:
        """What is left of the one budget, 40 s at most, taken again before each request
        (Codex round 6 on #1111): a request's timeout, never under 1 s; none is made past it."""
        return min(40.0, deadline - time.monotonic())

    while True:
        try:
            status = http("POST", recheck, timeout=max(1.0, left()))
            said = f"its recheck answered HTTP {status}"
            if status == 404 and not probed:  # revoked there, or no live links at all
                if left() <= 0:
                    return said + ", and no time was left to ask the server why", False
                probe = recheck.rsplit("/", 1)[0] + "/probe"
                if http("POST", probe, timeout=max(1.0, left())) != 400:
                    return said + ", so it may not serve live links yet: tell the organizers", False
                if not first:
                    return said, True
                probed = True
            if status == 404:  # a first run's
                said += ": the server doesn't hold the link yet"
            if left() <= 0:
                return said + ", and no time was left to follow the link", False
            located, where = locate(fixed, timeout=max(1.0, left()))
            if located == 302 and commit_in(where) == sha:
                return "", False
            if status == 200:  # else what the recheck answered says more
                said = "it redirects elsewhere" if located == 302 else f"HTTP {located}"
        except httpx.HTTPError:
            said = "no answer"
        if time.monotonic() + 3 > deadline:
            return said, False
        time.sleep(3)


async def unpushed(ws: LocalWorkspace, top: str, remote: str, name: str, exc: BaseException) -> str:
    """What became of a share whose push failed or was cut short, which may have landed all the
    same (the reviewer and Codex on #744: a connection can drop after GitHub took the ref):
    GitHub is asked; a share there is withdrawn; the message says which."""
    if isinstance(exc, ShareError):
        why = str(exc)
    else:
        why = f"the push to GitHub didn't finish ({type(exc).__name__})"
    try:
        landed = name in await on_github(ws, top, remote)
    except (ShareError, TimeoutError, OSError):
        landed = None  # can't tell
    if landed is False:
        return why  # nothing landed
    failed = await withdraw(ws, top, name) if landed else "GitHub can't be read to tell"
    if failed is None:
        return f"{why}; it had reached GitHub, and was withdrawn again: try again"
    return (
        f"{why}; it may be on GitHub, and couldn't be withdrawn ({failed}): try again later, "
        f"then `zab share --list`, and `zab share --revoke {name}` if it is there"
    )


async def withdraw(ws: LocalWorkspace, top: str, *names: str, atomic: bool = False) -> str | None:
    """Shares' refs deleted on GitHub, in one push (`atomic`: all or none), then here: None, or
    why GitHub's deletion failed (the local refs go either way). A name may be a full ref: a
    live link's (#1109)."""
    refs = [n if n.startswith("refs/") else SHARE_REFS + n for n in names]
    try:
        if atomic:
            await push(ws, top, *(f":{ref}" for ref in refs), atomic=True)
        else:
            await push(ws, top, *(f":{ref}" for ref in refs))
        failed = None
    except ShareError as exc:
        failed = str(exc)
    except (TimeoutError, OSError) as exc:
        failed = f"the push didn't finish ({type(exc).__name__})"
    for ref in refs:  # the ref itself: a symbolic one names a branch, say (Codex round 3)
        await g.git(ws, "update-ref", "--no-deref", "-d", ref, cwd=top)
    return failed


async def describe(ws: LocalWorkspace, top: str, sha: str) -> tuple[str, list[str]]:
    """A share's date, with the days it was made for (#1595), and its paths. Never an end:
    whether a share still opens, and until when, is the file server's, which this VM can't
    confirm after the share's opening, and one before #1595 serves it until it is revoked
    (#1600 items 8 and 9). A date git can't read, a hand-made commit's, is `(no usable date)`,
    never what git prints for it (item 11)."""
    res = await g.git(ws, "log", "-1", "--format=%cI%n%B", sha, cwd=top)
    if res.exit_code != 0:
        return "(made elsewhere)", []
    # lines end at `\n` alone, never inside a path (`\u2028`; Codex round 1 on #1598)
    date, *body = [*res.stdout.split("\n"), ""]
    date = date if _DATED.match(date) else "(no usable date)"
    days = limit(body)
    if days == 0:
        date += ", its time limit doesn't read"
    elif days:
        date += f", made for {days} day{'s' * (days != 1)}"
    return date, [line[6:] for line in body if line.startswith("Path: ")]


def limit(body: list[str]) -> int | None:
    """A share's days, read from its message's lines in the form `zab share --days` writes
    them (#1595; Codex round 2 on #1598): None without a `Days:` line; 0 for lines in no such
    form (two, `Days:7`, `Days: 3651`)."""
    lines = [line for line in body if line.startswith("Days:")]
    if not lines:
        return None
    found = _DAYS_LINE.fullmatch(lines[0]) if len(lines) == 1 else None
    return int(found[1]) if found and int(found[1]) <= MAX_DAYS else 0


async def listing(ws: LocalWorkspace, top: str, base: str, repo: str, remote: str) -> str:
    shares, lives = await on_github(ws, top, remote), await live_links(ws, top, remote)
    if not shares and not lives:
        return "This repository has no share links."
    lines = []
    for label, tokens in sorted(lives.items()):  # #1109: first, each with its fixed URL
        for token, sha in sorted(tokens.items()):
            date, paths = await describe(ws, top, sha)
            shown = ", ".join(paths) or "?"
            # the path the URL was given out with, never the version's own (Codex round 4 after
            # the review of #1111); the root, which any version opens, when it can't be read
            try:
                opened = await opened_before(ws, top, remote, label, token, sha)
            except ShareError:
                opened = ""
            url = live_link(base, repo, token, [opened] if opened else [])
            lines.append(f"live {label} · {date} · {shown} · {url}")
    for name, sha in sorted(shares.items()):
        date, paths = await describe(ws, top, sha)
        if date == "(made elsewhere)":  # its commit isn't here, and none is fetched (#1595)
            date = (
                "(made elsewhere: whether it has a time limit, and when that ends, isn't known "
                "on this VM; the organizers can tell)"
            )
        shown = ", ".join(paths) or "?"
        lines.append(f"{name} · {date} · {shown} · {link(base, repo, sha, paths)}")
    return "\n".join(lines)


def rechecked(
    http: Callable[..., int], live: str, shares: list[str], targets: int = 0,
    answers: dict[str, int] | None = None,
) -> int:  # fmt: skip
    """`--revoke`'s rechecks, within `WAIT_S` in all: 200, or the last answer of the first
    share's check left open (0: none in time). `answers` gets each one's last answer.

    First the live one (`live`, "" for none) alone, for `LIVE_FIRST_S` (a quarter of `WAIT_S` at
    most), each request within that time and every 3 seconds, the last at 10 seconds or later:
    past the token's 10 seconds that the run's own recheck may still hold. One revocation then
    takes every share, where a file server before #1219 spends one of its repository's rechecks
    on each share's (Codex round 1 on #1284). Then, a round every 3 seconds, each share's in
    `shares`' order, the links' current targets first (the first `targets`), and the live one
    last, until the live one answers 200, which checked every share, or every share's has
    answered 200 or 404. A live recheck that answers 503 all along, the hour's listings taken by
    others, or slowly, so leaves the shares their time (#1219; Codex round 2 on #1284), where it
    took all but 3 seconds. The other versions wait for the targets, until each has answered 200
    or 404, or has been asked again `KEY_S` after its first try, past its own 10 seconds: such a
    file server revokes the share rechecked alone, so with one recheck left in the hour, an
    older version's could take it from the target's retry, and the link went on leading to the
    target until the hourly check (Codex round 5 on #1284, #1287). They wait no more in the last
    `grace` seconds, which a target's request leaves them until each has had a try, so that a
    target that answers slowly can't take all their time (Codex rounds 1 and 3 on #1310), and a
    round that held one back ends by then, its live request and its sleep included (round 2). A
    request capped at the reserve has what is left of it, without a second's floor, and none is
    made once it has come, so that the older versions not tried yet have all of it (rounds 4
    and 5); a target so skipped is asked after them, before the live request, in the time they
    leave (round 6): none where an older version takes the whole reserve, so that a second
    target, which before #1287 could be asked in that time, may then go unasked: the reserve's
    trade-off (the review of #1334, N3; #1360 item 6). These times are when requests start and
    end by: httpx's timeout bounds each of its operations (connect, read, …), not the request's
    whole time (#1287 item 19)."""
    start, grace = time.monotonic(), min(LIVE_FIRST_S, WAIT_S / 4)  # 11 s of 45
    deadline, left = start + WAIT_S, [*shares, *([live] if live else [])]
    answers = {} if answers is None else answers
    tried: dict[str, float] = {}  # each recheck's first try
    past: set[str] = set()  # the targets asked again `KEY_S` after it
    # the older versions' last `grace` seconds at least (Codex round 1 on #1310)
    reserve = deadline - grace

    def waits(url: str) -> bool:
        """Whether `url`, a version no link leads to, waits for a target still open."""
        return (
            url not in shares[:targets]
            and time.monotonic() < reserve
            and any(t in left and t not in past for t in shares[:targets])
        )

    def ask(url: str, until: float, floor: float = 1.0) -> int:
        if url in tried and time.monotonic() - tried[url] >= KEY_S:
            past.add(url)
        tried.setdefault(url, time.monotonic())
        try:  # each within what is left of its time (Codex, after main's merge into #1111)
            left_s = until - time.monotonic()
            answers[url] = http("POST", url, timeout=min(40.0, max(floor, left_s)))
        except httpx.HTTPError:
            answers[url] = 0
        if answers[url] in (200, 404):
            left.remove(url)
        return answers[url]

    while live in left and (at := time.monotonic() - start) < grace:
        if ask(live, start + grace) == 200:
            return 200
        if at >= grace - 1:  # a request at the token's 10 seconds or later
            break
        time.sleep(min(3.0, max(0.0, grace - 1 - (time.monotonic() - start))))
    while True:
        held, order, at = False, list(left), 0  # held: an older version held back this round
        while at < len(order):
            url, at = order[at], at + 1
            if deadline - time.monotonic() <= 0 or (url == live and left == [live]):
                break
            if url != live and waits(url):
                held = True
                continue
            # a live request ends with the grace's length at most, so that a share's left
            # open gets another round (Codex round 4 on #1284); a target's, while an older
            # version has had no try, by `reserve` (Codex round 3 on #1310: not past their
            # tries, for a target slow to answer then), and so does a round's that held one
            # back, its sleep too, so that their turn comes (Codex round 2 on #1310)
            until = deadline
            if url == live:
                until = min(deadline, time.monotonic() + grace, reserve if held else deadline)
            elif url in shares[:targets] and any(u not in tried for u in shares[targets:]):
                until = reserve
            # one capped at the reserve has what is left of it, not a second at least, and none
            # with nothing left is made (Codex round 5 on #1310)
            capped = until == reserve
            if capped and reserve - time.monotonic() <= 0:
                # a target's turn again, once, after the older versions and before the live
                # request, uncapped then (Codex round 6 on #1310, #1287 item 18)
                if url != live and order.count(url) == 1:
                    order.insert(order.index(live) if live in order else len(order), url)
                continue
            if ask(url, until, 0.0 if capped else 1.0) == 200 and url == live:
                return 200
        if not (open_ := [url for url in left if url != live]):
            return 200
        if held:
            time.sleep(max(0.0, min(3.0, reserve - time.monotonic())))
            continue
        if time.monotonic() + 3 > deadline:
            return answers.get(open_[0], 0)
        time.sleep(3)


async def revoke(
    ws: LocalWorkspace, top: str, base: str, repo: str, remote: str, what: str,
    http: Callable[..., int],
) -> str:  # fmt: skip
    shares, lives = await on_github(ws, top, remote), await live_links(ws, top, remote)
    found, token = commit_in(what, base), _LIVE_LINK.search(what.lower())
    # a live link (#1109) by its name or its link, with every share made under it
    labels = sorted(n for n, ts in lives.items() if n == what or (token and token[1] in ts))
    # by the name alone too, so that the shares of a link whose ref is gone are found
    under = tuple(f"live.{n}." for n in {*labels, *([what] if _LIVE_NAME.fullmatch(what) else [])})
    names = [
        n
        for n, sha in shares.items()
        if (found and sha == found) or n == what or n.startswith(under)
    ]
    if not names and not labels:
        if found:  # no share at that commit: an answer's link, if a turn ref is (#1596)
            return await revoke_answer(ws, top, base, repo, remote, found, http, what)
        raise ShareError(NOTHING, 2)
    live = [f"{LIVE_REFS}{n}/{t}" for n in labels for t in sorted(lives[n])]
    revoked = ", ".join([*(f"the live link {n}" for n in labels), *names])
    # one atomic push (Codex round 1 on #1111): a failure deletes nothing, so the same command
    # finds everything again
    # each share by its full ref: a name GitHub lists may read `refs/heads/…` itself, which
    # `withdraw` would take for a full ref, the participant's branch (the review of #1605)
    full = [SHARE_REFS + n for n in names]
    if (failed := await withdraw(ws, top, *live, *full, atomic=True)) is not None:
        listed = {**dict.fromkeys(live, ""), **{SHARE_REFS + n: shares[n] for n in names}}
        if (left := await still_there(ws, top, remote, listed)) is None:
            raise ShareError(
                f"whether {revoked} was revoked isn't known: {failed}, and {UNREAD}{AT_CHECK}"
            )
        if left:
            raise ShareError(f"{revoked} wasn't revoked: {failed}")
    where = quote(repo, safe="")
    # the server checks it at once (200: revoked or kept; 404: no copy there); 503: try again.
    # A live link's revocation checks every share of the repository too. Without one, or when
    # its check didn't answer 200 (a token the server had revoked already answers 404; Codex
    # round 1 after the review of #1111), each share is checked (Codex round 2 on #1111), the
    # shares the links name first (#1219), and the others once those have answered (#1287), all
    # within the call's time (`rechecked`).
    tokens = [(n, t) for n in labels for t in sorted(lives[n])]
    targets = list(dict.fromkeys(lives[n][t] for n, t in tokens))
    shas = list(dict.fromkeys([*targets, *(shares[n] for n in names)]))
    probes = [f"{base}/{where}/live/{t}/" for _, t in tokens]
    probes += [f"{base}/{where}/{sha}/" for sha in shas]
    live_recheck = f"{base}/_zab/recheck/{where}/live/{tokens[0][1]}" if tokens else ""
    rechecks = [f"{base}/_zab/recheck/{where}/{sha}" for sha in shas]
    answers: dict[str, int] = {}
    checked = await asyncio.to_thread(
        rechecked, http, live_recheck, rechecks, len(targets), answers
    )
    # the probes share 40 seconds, as one probe had (Codex round 3 on #1111): one not made in
    # them leaves the revocation unconfirmed
    served, unsure, ended, deadline = False, "", 0, time.monotonic() + 40.0
    for probe in probes:
        left = deadline - time.monotonic()
        if left < 1:
            unsure = "no answer in time"
            break
        try:
            answer = await asyncio.to_thread(http, "HEAD", probe, timeout=left)
        except httpx.HTTPError:
            unsure = "no answer in time"
            continue
        if answer == 410:  # past its time (#1595): the server serves its files no more
            ended += 1
        elif answer < 400:  # a live link's is a redirect
            served = True
        elif answer != 404:  # an error of the server's says nothing of the link (#2022)
            unsure = f"HTTP {answer}"
            if answer == 503:
                unsure += ", as while it is still fetching this repository from GitHub"
    said = "the link no longer opens"
    if ended == len(probes):
        said += ", since its time limit had ended it"
    # No deadline unless the server confirmed it (Codex on #744): the server drops a share only
    # at a check that reaches GitHub while the repository exists, and a repository deleted first
    # revokes nothing.
    later = (
        "it stops at the server's next check that reaches GitHub, while this repository still "
        "exists, so don't delete the repository before the link answers Not found; to be sure it "
        "is gone, or to have it removed at once, ask the organizers"
    )
    # a 200 checked every share of the repository, a 404 its own alone (Codex round 1 on #1743)
    sure = 200 in answers.values() or all(answers.get(url) == 404 for url in rechecks)
    if not served and not unsure and ended < len(probes) and not sure:
        # the server can't read its copy, say: the 404 may last only as long as that (#1606)
        said = (
            "its ref is deleted on GitHub, but the file server couldn't check it just now: the "
            "link doesn't open now, but may again until the server's next check that reaches "
            "GitHub, so don't delete the repository yet; to be sure it is gone, or to have it "
            "removed at once, ask the organizers"
        )
    elif served and checked not in (200, 404):  # 503: GitHub didn't say
        said = (
            "its ref is deleted on GitHub, but the file server couldn't check it with GitHub "
            f"just now: {later}"
        )
    elif served:
        said = (
            f"its ref is deleted on GitHub, but the file server still served it just now: {later}"
        )
    elif unsure:  # never "run it again": by its name nothing is left to revoke
        said = (
            "its ref is deleted on GitHub, but the file server can't tell yet whether the link "
            f"still opens ({unsure}). Open the link again in a few minutes: if it still opens, "
            f"{later}"
        )
    return f"Revoked {revoked}: {said}. {RECALL}"


async def answer_of(ws: LocalWorkspace, top: str, sha: str) -> str:
    """The answer whose snapshot is the commit `sha`, as a revocation names it (#1596, D2):
    `the answer of <its date> (<its first files>, and <k> more)`; `that answer` when the
    commit isn't in this checkout, another VM's. A name the file server never serves is shown
    with `?` for each such character, so that the line stays one line."""
    made = await g.git(ws, "log", "-1", "--no-walk", "--format=%ct", sha, cwd=top)
    tree = await g.git(ws, "ls-tree", "-r", "-z", "--name-only", sha, cwd=top)
    at = made.stdout.strip()
    if made.exit_code != 0 or tree.exit_code != 0 or not at.isdigit():
        return "that answer"
    paths = [path for path in tree.stdout.split("\0") if path]
    shown = [_UNSERVED.sub("?", path) for path in paths[:NAMED]]
    shown += [f"and {len(paths) - NAMED} more"] if len(paths) > NAMED else []
    return f"the answer of {utc(int(at))}" + (f" ({', '.join(shown)})" if shown else "")


async def ask_fetch(http: Callable[..., int], base: str, names: list[str]) -> str:
    """The file server asked to fetch the repository (#1596): "", or why it didn't take that: no
    answer, or a 5xx, which it gives when it fetches nothing for the request (it is busy, or can't
    read the repository's record of revocations; #1606). One `GET`
    under each of the repository's `names` (`served_as`), at once, so that they take one's time,
    of a commit no one has, for which the file server fetches the repository from GitHub and
    prunes the refs deleted there (`Store.fetch_now`; a known tip never fetches), or defers
    that fetch (for a minute after a failed one, at least), a 503 since #2022, as while a long
    fetch, begun before the refs went, is under way. Nothing else is asked, and any other answer
    tells only that there was one: a 404 can't tell whether a link still opens (the server
    answers one for a read error, and before #2022 for a fetch it deferred)."""

    def ask(name: str) -> str:
        url = f"{base}/{name}/{secrets.token_hex(20)}/"
        try:
            status = http("GET", url, timeout=min(40.0, WAIT_S))
        except httpx.HTTPError:
            return "it didn't answer"
        return f"it didn't take the request (HTTP {status})" if status >= 500 else ""

    said = await asyncio.gather(*(asyncio.to_thread(ask, name) for name in names))
    return next(filter(None, said), "")


#: What to do about a fetch that the file server didn't take, where a second run asks for it again.
AGAIN = "so run the same command again in a few minutes"


async def fetches(
    http: Callable[..., int], base: str, names: list[str], again: bool = True
) -> str:  # fmt: skip
    """What a revocation of answers' links did once their refs are deleted (`ask_fetch`). `again`:
    whether the same command run again asks the server again (`asked_again`); it doesn't for a
    link under another name, or a commit alone (Codex round 1 on #1743)."""
    asked = "zab share has asked it for one"
    if why := await ask_fetch(http, base, names):
        then = AGAIN if again else (
            "so if the link still opens in a few minutes, ask the organizers to revoke it"
        )  # fmt: skip
        asked = f"zab share asked it for one, but {why}, {then}"
    return (
        "their refs are deleted on GitHub and here, and the file server stops serving them at "
        f"its next fetch of this repository: {asked}"
    )


async def asked_again(http: Callable[..., int], base: str, repo: str) -> str:
    """What a revocation of answers' links that finds none on GitHub adds (#1606): the links may
    have been revoked before, and the fetch asked for then may have failed, so that they still
    open. The file server is asked again, for this repository alone."""
    # before #2022 it fetches nothing in the minute after a fetch that failed, and answers all the
    # same
    asked = (
        "has asked it again for one; if that link still opens in a few minutes, run the same "
        "command again"
    )
    if why := await ask_fetch(http, base, [quote(repo, safe="")]):
        asked = f"asked it again for one, but {why}, {AGAIN}"
    return (
        "the file server stops serving an answer's link revoked before at its next fetch of this "
        f"repository that succeeds: zab share {asked}"
    )


#: What a revocation says when its push failed and GitHub can't be read to tell what became of it,
#: then when the file server follows: an answer's links go at a fetch alone (its hourly check makes
#: one only for live links), a share or a live link at a check (its store keeps it over a fetch).
UNREAD = (
    "GitHub can't be read to tell. Run the same command again in a minute: if it finds nothing "
    "to revoke then, GitHub had deleted them, and the file server stops serving them at its next "
)
AT_FETCH = "fetch of this repository that succeeds"
AT_CHECK = "check that reaches GitHub, while this repository still exists"


async def still_there(
    ws: LocalWorkspace, top: str, remote: str, refs: Mapping[str, str]
) -> bool | None:
    """Whether GitHub, read again after a deletion of `refs` (each → the commit it was listed at,
    unused for a live link's) that failed or whose answer was lost, still has what one of them
    makes the file server serve, under any name, since a ref may have been moved by hand (Codex
    on #1641): a share's commit at a share's ref, or
    that ref itself, at whatever commit; a live link's token; an answer's commit at a turn's ref
    or a share's. An answer's own ref at another commit is a later snapshot's (#1606 item 1).
    None when it can't be read. With none left they are deleted, by this push or another run's
    (item 2): the revocation goes on."""
    try:
        now = await on_github(ws, top, remote, "refs/zab/")
    except (ShareError, TimeoutError, OSError):
        return None
    shared = {sha for tail, sha in now.items() if tail.startswith("shares/")}
    turns = {sha for tail, sha in now.items() if tail.startswith("turns/")}
    tokens = {tail.rpartition("/")[2] for tail in now if tail.startswith("live/")}

    def left(ref: str, sha: str) -> bool:
        if ref.startswith(LIVE_REFS):
            return ref.rpartition("/")[2] in tokens
        if ref.startswith(SHARE_REFS):
            return sha in shared or ref.removeprefix("refs/zab/") in now
        return sha in turns or sha in shared

    return any(left(ref, sha) for ref, sha in refs.items())


async def unrefer(
    ws: LocalWorkspace, top: str, remote: str, links: str, refs: dict[str, str],
    http: Callable[..., int], base: str, names: list[str], again: bool = True,
) -> str:  # fmt: skip
    """Answers' turn refs, each → the commit it was listed at, deleted, here first, then on
    GitHub in one atomic push (#1596), each only while it is at that commit (#1606 item 1): a
    ref replaced since is another snapshot's. Then the file server asked to fetch, under
    `names`: what it did (`fetches`), or ShareError, about `links`, when they weren't deleted,
    or that isn't known, the file server asked all the same. Here first, each it has (a ref it
    hasn't is no error, and one at another commit stays), and a ref that can't be deleted here,
    a lock left say, stops it before GitHub is asked (Codex round 1): a ref left here would keep
    the revoked commit. A push that fails deletes nothing there (atomic), so the same command
    finds the refs again; one whose answer was lost is told from it by GitHub's refs read again
    (`still_there`)."""
    listed = await g.git(
        ws, "for-each-ref", "--format=%(refname) %(objectname) %(symref)", TURN_REFS, cwd=top
    )
    if listed.exit_code != 0:
        raise ShareError(f"{links} weren't revoked: the refs here can't be read")
    here = {name: rest for name, _, rest in (x.partition(" ") for x in listed.stdout.split("\n"))}
    for ref, sha in refs.items():  # the ref itself, never what a symbolic one names (round 3)
        at, _, symbolic = here.get(ref, "").partition(" ")
        if not at or (at != sha and not symbolic):
            continue  # one made here since the listing is another snapshot's too
        res = await g.git(ws, "update-ref", "--no-deref", "-d", ref, at, cwd=top)
        if res.exit_code != 0:
            said = _HEX.sub("…", (res.stderr.strip().splitlines() or [""])[0])[:200]
            raise ShareError(f"{links} weren't revoked: its ref here couldn't be deleted: {said}")
    try:
        await push(
            ws, top, *(f":{ref}" for ref in refs), atomic=True,
            leases=tuple(f"{ref}:{sha}" for ref, sha in refs.items()),
        )  # fmt: skip
    except (ShareError, TimeoutError, OSError) as exc:
        failed = f"the push didn't finish ({type(exc).__name__})"
        if isinstance(exc, ShareError):
            failed = str(exc)
        left = await still_there(ws, top, remote, refs)
        if left is None:  # a lease refused too: another revocation's deletion may be why
            await fetches(http, base, names)
            raise ShareError(
                f"{links} may not be revoked: {failed}, and {UNREAD}{AT_FETCH}"
            ) from None
        if left is not False:
            raise ShareError(f"{links} weren't revoked: {failed}") from None
    return await fetches(http, base, names, again)


#: A repository's name in a link, as the file server takes one (`workshop/files/server.py`,
#: `SLUG`).
_REPO = re.compile(r"(?!\.{1,2}$)[a-zA-Z0-9_.-]{1,100}")


def served_as(base: str, what: str, sha: str, repo: str) -> list[str]:
    """The repository's names under which the file server may serve the link `what`, quoted:
    `repo`'s, this checkout's, and the link's own when it is another, on the server (`base`): a
    link made before the repository was renamed has its old name, a mirror of its own (Codex
    round 2 on #1596). Both, since a link edited to name another repository looks the same
    (#1606 item 4). The server takes a name in any case as one. Never another host."""
    names = [quote(repo, safe="")]
    if what.startswith(base + "/"):
        name, _, rest = what[len(base) + 1 :].partition("/")
        if _REPO.fullmatch(name) and rest.lower().startswith(sha):
            names += [name] * (name.lower() != repo.lower())
    return names


def names_this(base: str, what: str, sha: str, repo: str) -> bool:
    """Whether `what` is a link on the file server (`base`) to the commit `sha` of `repo`, this
    checkout's, whose name the server takes in any case."""
    parts = what.lower().removeprefix(base.lower() + "/").split("/")
    return what.lower().startswith(base.lower() + "/") and parts[:2] == [repo.lower(), sha]


async def revoke_answer(
    ws: LocalWorkspace, top: str, base: str, repo: str, remote: str, sha: str,
    http: Callable[..., int], what: str = "",
) -> str:  # fmt: skip
    """`--revoke` of an answer's link `what` (#1596): every turn ref at its commit `sha` on
    GitHub, deleted here and there (`unrefer`): a completion retried later then makes a new
    commit, where it would have pushed this one again. Then the file server is asked to fetch
    (`fetches`), under this checkout's name and the link's (`served_as`). With no such ref, for
    a link of this repository on the file server, it is asked to again (`asked_again`)."""
    turns = await on_github(ws, top, remote, TURN_REFS)
    refs = {TURN_REFS + tail: at for tail, at in sorted(turns.items()) if at == sha}
    if not refs:
        if not names_this(base, what, sha, repo):
            raise ShareError(NOTHING, 2)
        raise ShareError(f"{NOTHING}; {await asked_again(http, base, repo)}", 2)
    told = await answer_of(ws, top, sha)
    names, again = served_as(base, what, sha, repo), names_this(base, what, sha, repo)
    said = await unrefer(ws, top, remote, f"the links of {told}", refs, http, base, names, again)
    return f"Revoked the links of {told}: {said}. {RECALL}"


async def revoke_answers(
    ws: LocalWorkspace, top: str, base: str, repo: str, remote: str, http: Callable[..., int]
) -> str:
    """`--revoke-answers` (#1596): every turn ref of the repository on GitHub, whichever VM
    pushed it, deleted as `revoke_answer` deletes one answer's; then the file server asked to
    fetch (`fetches`), under this checkout's name, again when there is none (`asked_again`).
    Share links and live links are unchanged."""
    turns = await on_github(ws, top, remote, TURN_REFS)
    if not turns:
        again = await asked_again(http, base, repo)
        raise ShareError(f"this repository has no answer's links to revoke; {again}", 2)
    refs = {TURN_REFS + tail: at for tail, at in sorted(turns.items())}
    every = "the links of every answer of this repository so far"
    said = await unrefer(ws, top, remote, every, refs, http, base, [quote(repo, safe="")])
    n = len(set(turns.values()))
    kept = "Share links and live links are unchanged: zab share --list shows them."
    return f"Revoked {every} ({n} answer{'s' * (n != 1)}): {said}. {kept} {RECALL}"


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="zab share",
        description="A link to some files or folders of this repository alone, for someone the "
        "participant shares them with (issue #710). An answer's link opens every file of that "
        "answer, for 30 days: for a link to give others, share the files.",
    )
    p.add_argument("paths", nargs="*", metavar="PATH", help="files or folders to share")
    p.add_argument(
        "--live",
        metavar="NAME",
        help="a live link (#1109): a fixed URL that always opens the newest version shared under "
        "NAME (letters, digits, - and _); run it again to update it, at the same URL",
    )
    p.add_argument(
        "--days",
        type=int,
        metavar="N",
        help=f"a time limit, when the participant asks for one (#1595): the link ends by itself "
        f"N days from now, 1 to {MAX_DAYS}; without it, it keeps working until it is revoked. "
        "Not with --live",
    )
    p.add_argument("--list", action="store_true", help="this repository's share links")
    p.add_argument(
        "--revoke",
        metavar="LINK|NAME",
        nargs="?",
        const="",
        help="revoke a share link, or a live link with every version shared under it "
        "(`--live NAME --revoke` too), or an answer's link, with every link of that answer",
    )
    p.add_argument(
        "--revoke-answers",
        action="store_true",
        help="the links of every answer of this repository so far",
    )
    p.add_argument("--config", help="zab's config file (default: $ZAB_CONFIG or ~/.config/zab)")
    return p


async def run(
    args: argparse.Namespace, base: str, owner: str, http: Callable[..., int],
    locate: Callable[..., tuple[int, str]] = http_location,
    expiry: Callable[..., tuple[int, str]] = http_expires,
) -> str:  # fmt: skip
    cwd = os.getcwd()
    ws = LocalWorkspace(cwd, cwd)
    res = await g.git(ws, "rev-parse", "--show-toplevel")
    if res.exit_code != 0 or not res.stdout.strip():
        raise ShareError("this isn't a git repository: run it in the topic's checkout", 2)
    top = res.stdout.strip()
    ws = LocalWorkspace(top, cwd)
    origin = await g._github_origin(ws)
    if origin is None or origin[0].casefold() != owner.casefold():
        raise ShareError(
            f"this repository's origin isn't a GitHub repository of {owner}: the file server "
            "serves only those",
            2,
        )
    repo, remote = origin[1].removesuffix(".git"), origin[2]
    if args.list:
        return await listing(ws, top, base, repo, remote)
    if args.revoke_answers:
        return await revoke_answers(ws, top, base, repo, remote, http)
    if args.revoke:
        return await revoke(ws, top, base, repo, remote, args.revoke, http)
    if args.live:
        return await share_live(ws, top, base, repo, remote, args.live, args.paths, http, locate)
    return await share(ws, top, base, repo, remote, args.paths, http, args.days or 0, expiry)


def main(
    argv: list[str], *, http: Callable[..., int] = http_status,
    locate: Callable[..., tuple[int, str]] = http_location,
    expiry: Callable[..., tuple[int, str]] = http_expires,
) -> int:  # fmt: skip
    p = parser()
    args = p.parse_args(argv)
    if sum((bool(args.paths), args.list, args.revoke is not None, args.revoke_answers)) != 1:
        p.error("give paths to share, or --list, or --revoke LINK|NAME, or --revoke-answers")
    if args.revoke_answers and args.live is not None:
        p.error("--revoke-answers goes alone")
    if args.days is not None and not 1 <= args.days <= MAX_DAYS:
        p.error(f"--days takes a number of days, 1 to {MAX_DAYS}")
    if args.days is not None and (args.live is not None or not args.paths):
        p.error("--days goes with paths to share, never with --live: a live link has no limit")
    if args.live is not None and not _LIVE_NAME.fullmatch(args.live):
        p.error("--live takes a name of letters, digits, - and _ (64 at most)")
    if args.live is not None and args.list:
        p.error("--list lists the live links too: give it alone")
    if args.revoke == "" and args.live is not None:
        args.revoke = args.live  # `--live NAME --revoke`
    elif args.revoke is not None and args.live is not None:
        p.error("give --revoke NAME, or --live NAME --revoke")
    what = args.revoke
    link_ = what is not None and (_SHA.search(what.lower()) or _LIVE_LINK.search(what.lower()))
    if what is not None and not (link_ or _NAME.fullmatch(what)):
        p.error("--revoke takes a share's link or its name")
    try:
        config = load_config(args.config)
    except (ConfigError, OSError) as exc:
        print(f"zab share: cannot read zab's config: {exc}", file=sys.stderr)
        return 2
    base = config.render.refserve_url.rstrip("/")
    if not base:
        print("zab share: share links are off: no file server is configured", file=sys.stderr)
        return 2
    try:
        print(asyncio.run(run(args, base, config.render.refserve_owner, http, locate, expiry)))
    except ShareError as exc:
        print(f"zab share: {exc}", file=sys.stderr)
        return exc.code
    except (TimeoutError, OSError) as exc:  # a timeout names its command: never a token in it
        print(_HEX.sub("…", f"zab share: {type(exc).__name__}: {exc}")[:300], file=sys.stderr)
        return 1
    return 0
