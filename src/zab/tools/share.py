"""`zab share`: a link to some files or folders alone, for the agents (issue #710; SPEC §10.7).

    zab share PATH [PATH…]
    zab share --live NAME PATH [PATH…]
    zab share --list
    zab share --revoke LINK|NAME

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
that name: each run makes a share as above, named `live.<NAME>.<time>`, then points
`refs/zab/live/<NAME>/<token>` at it and asks the file server to follow. The token, 128 random
bits, is made at the name's first run and read back from GitHub at each later one, so the URL
never changes, whichever VM runs it. Revoking the name revokes the link and its shares.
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
from collections.abc import Callable
from dataclasses import dataclass, field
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
TOKEN_BYTES = 16
_TOKEN = re.compile(r"[0-9a-f]{32}")
_LIVE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_LIVE_LINK = re.compile(r"/live/([0-9a-f]{32})(?:/|$)")
#: How long `zab share` waits for the file server to serve its new share, and `--revoke` for it
#: to stop: within an agent's 50-second call.
WAIT_S = 45.0
NONCE_BYTES = 32
_SHA = re.compile(r"/([0-9a-f]{40})(?:/|$)")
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
    opens: dict[str, str] | None = None,
) -> str:  # fmt: skip
    """The share's commit, holding exactly `picked.files`, under `refs/zab/shares/<name>`."""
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
        lines += "".join(f"Path: {path}\n" for path in picked.named)
        message = f"zab share {name}\n\n{lines}Nonce: {secrets.token_hex(NONCE_BYTES)}"
        sha = (await run("commit-tree", tree, "-m", message, env=g._SNAPSHOT_IDENTITY)).strip()
        await run("update-ref", SHARE_REFS + name, sha, "")
        return sha
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp, True)


async def push(ws: LocalWorkspace, top: str, *refspecs: str, atomic: bool = False) -> None:
    res = await g.git(
        ws, "push", "--quiet", "--no-verify", *(["--atomic"] if atomic else []), "origin",
        *refspecs, cwd=top,
        timeout_s=g.PUSH_TIMEOUT_S, env=g._PUSH_ENV,
    )  # fmt: skip
    if res.exit_code != 0:
        last = res.stderr.strip().splitlines()[-1][:200] if res.stderr.strip() else ""
        raise ShareError(f"the push to GitHub failed: {last}")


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
    pairs = (line.split("\t") for line in res.stdout.splitlines())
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
) -> tuple[str, str]:  # fmt: skip
    """The share `name` of `picked`, committed, pushed and opened once: its commit and link.
    With `live` (NAME, each token → the path its URL opens), the live link's refs are pointed
    at it, in one push, before
    it is opened, so the server's fetch takes them all. When it fails, nothing stays on GitHub
    but those live refs, which then name a commit that is no share, which the server never
    follows."""
    sha = await commit(ws, top, picked, name, *((live[0], live[1]) if live else ()))
    ref = SHARE_REFS + name
    try:
        await push(ws, top, f"{ref}:{ref}")
    except (ShareError, TimeoutError, OSError) as exc:
        await g.git(ws, "update-ref", "-d", ref, cwd=top)
        raise ShareError(await unpushed(ws, top, remote, name, exc)) from None
    url = link(base, repo, sha, picked.named)
    status, said = 0, "the live link couldn't be moved"
    try:
        if live:
            await push(ws, top, *(f"+{sha}:{LIVE_REFS}{live[0]}/{t}" for t in sorted(live[1])))
        status = await asyncio.to_thread(opens, http, "HEAD", url, frozenset({200}))
        answer = f"HTTP {status}" if status else "no answer"
        said = f"the file server didn't serve the new share ({answer})"
    except (ShareError, TimeoutError, OSError) as exc:
        said += f" ({exc or type(exc).__name__})"
    if status != 200:
        failed = await withdraw(ws, top, name)
        then = (
            "so it was withdrawn and no link was made: try again in a minute"
            if failed is None
            else f"and it couldn't be withdrawn from GitHub ({failed}): no link was made; revoke "
            f"it with `zab share --revoke {name}`"
        )
        raise ShareError(f"{said}, {then}")
    return sha, url


def left_out(picked: Picked) -> list[str]:
    if not picked.left_out:
        return []
    line = "Left out: " + "; ".join(f"{p} ({why})" for p, why in picked.left_out[:20])
    more = len(picked.left_out) - 20
    return [line + (f"; and {more} more" if more > 0 else "")]


async def share(
    ws: LocalWorkspace, top: str, base: str, repo: str, remote: str, paths: list[str],
    http: Callable[..., int],
) -> str:  # fmt: skip
    picked = await pick(ws, top, ws.cwd, paths)
    name = stamp()
    _sha, url = await made(ws, top, base, repo, remote, picked, name, http)
    out = [url, f"It opens only {', '.join(picked.named)}, for anyone who has the link."]
    out += left_out(picked)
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
    sha, url = await made(ws, top, base, repo, remote, picked, name, http, (label, opens))
    fixed = live_link(base, repo, token, [opens[token]] if opens[token] else [])
    rechecks = f"{base}/_zab/recheck/{quote(repo, safe='')}/live/"
    for other in every[1:]:  # asked once each; the hourly check moves any not taken now
        with contextlib.suppress(httpx.HTTPError):
            await asyncio.to_thread(http, "POST", rechecks + other, timeout=10.0)
    said, refused = await asyncio.to_thread(follows, http, locate, rechecks + token, fixed, sha)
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
    sha: str,
) -> tuple[str, bool]:  # fmt: skip
    """The server asked to recheck the live link until it redirects to `sha`, or `WAIT_S`
    passes: ("", False), or what it did last; True when the server refuses the token, as one
    revoked there: it answers the recheck 404 where it serves live links (a malformed token's
    recheck is its 400)."""
    deadline, said = time.monotonic() + WAIT_S, "no answer"

    def left() -> float:
        """What is left of the one budget, 40 s at most, taken again before each request
        (Codex round 6 on #1111): a request's timeout, never under 1 s; none is made past it."""
        return min(40.0, deadline - time.monotonic())

    while True:
        try:
            status = http("POST", recheck, timeout=max(1.0, left()))
            said = f"its recheck answered HTTP {status}"
            if status == 404:  # it doesn't know the link: revoked there, or no live links at all
                if left() <= 0:
                    return said + ", and no time was left to ask the server why", False
                probe = recheck.rsplit("/", 1)[0] + "/probe"
                if http("POST", probe, timeout=max(1.0, left())) == 400:
                    return said, True
                return said + ", so it may not serve live links yet: tell the organizers", False
            if status == 200:
                if left() <= 0:
                    return said + ", and no time was left to follow the link", False
                status, where = locate(fixed, timeout=max(1.0, left()))
                found = _SHA.search(where.lower())
                if status == 302 and found and found.group(1) == sha:
                    return "", False
                said = "it redirects elsewhere" if status == 302 else f"HTTP {status}"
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
    for ref in refs:
        await g.git(ws, "update-ref", "-d", ref, cwd=top)
    return failed


async def describe(ws: LocalWorkspace, top: str, sha: str) -> tuple[str, list[str]]:
    res = await g.git(ws, "log", "-1", "--format=%cI%n%B", sha, cwd=top)
    if res.exit_code != 0:
        return "(made elsewhere)", []
    date, *body = res.stdout.splitlines()
    return date, [line[6:] for line in body if line.startswith("Path: ")]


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
        shown = ", ".join(paths) or "?"
        lines.append(f"{name} · {date} · {shown} · {link(base, repo, sha, paths)}")
    return "\n".join(lines)


async def revoke(
    ws: LocalWorkspace, top: str, base: str, repo: str, remote: str, what: str,
    http: Callable[..., int],
) -> str:  # fmt: skip
    shares, lives = await on_github(ws, top, remote), await live_links(ws, top, remote)
    found, token = _SHA.search(what.lower()), _LIVE_LINK.search(what.lower())
    # a live link (#1109) by its name or its link, with every share made under it
    labels = sorted(n for n, ts in lives.items() if n == what or (token and token[1] in ts))
    # by the name alone too, so that the shares of a link whose ref is gone are found
    under = tuple(f"live.{n}." for n in {*labels, *([what] if _LIVE_NAME.fullmatch(what) else [])})
    names = [
        n
        for n, sha in shares.items()
        if (found and sha == found.group(1)) or n == what or n.startswith(under)
    ]
    if not names and not labels:
        raise ShareError(
            "no share link of this repository has that link or name (`zab share --list` shows "
            "them; an answer's own links aren't share links and can't be revoked)",
            2,
        )
    live = [f"{LIVE_REFS}{n}/{t}" for n in labels for t in sorted(lives[n])]
    revoked = ", ".join([*(f"the live link {n}" for n in labels), *names])
    # one atomic push (Codex round 1 on #1111): a failure deletes nothing, so the same command
    # finds everything again
    if (failed := await withdraw(ws, top, *live, *names, atomic=True)) is not None:
        raise ShareError(f"{revoked} wasn't revoked: {failed}")
    where = quote(repo, safe="")
    # the server checks it at once (200: revoked or kept; 404: no copy there); 503: try again.
    # A live link's revocation checks every share of the repository too. Without one, or when
    # its check didn't answer 200 (a token the server had revoked already answers 404; Codex
    # round 1 after the review of #1111), each share is checked (Codex round 2 on #1111), all
    # within the call's time.
    shas = list(dict.fromkeys(shares[n] for n in names))
    tokens = [(n, t) for n in labels for t in sorted(lives[n])]
    probes = [f"{base}/{where}/live/{t}/" for _, t in tokens]
    probes += [f"{base}/{where}/{sha}/" for sha in shas]
    deadline, checked = time.monotonic() + WAIT_S, 200
    first = 0
    if tokens:
        live_recheck = f"{base}/_zab/recheck/{where}/live/{tokens[0][1]}"
        first = await asyncio.to_thread(
            opens, http, "POST", live_recheck, frozenset({200, 404}), deadline
        )
        checked = first if first not in (200, 404) else checked
    for sha in shas if first != 200 else []:
        answer = 0  # past the deadline: not checked
        # each check within what is left of the one budget (Codex, after main's merge into #1111)
        if time.monotonic() < deadline:
            recheck = f"{base}/_zab/recheck/{where}/{sha}"
            answer = await asyncio.to_thread(
                opens, http, "POST", recheck, frozenset({200, 404}), deadline
            )
        checked = checked if answer in (200, 404) else answer
    # the probes share 40 seconds, as one probe had (Codex round 3 on #1111): one not made in
    # them leaves the revocation unconfirmed
    status, deadline = 404, time.monotonic() + 40.0
    for probe in probes:
        left = deadline - time.monotonic()
        if left < 1:
            status = 0
            break
        try:
            if (answer := await asyncio.to_thread(http, "HEAD", probe, timeout=left)) != 404:
                status = answer
        except httpx.HTTPError:
            status = 0
    said = "the link no longer opens"
    # No deadline unless the server confirmed it (Codex on #744): the server drops a share only
    # at a check that reaches GitHub while the repository exists, and a repository deleted first
    # revokes nothing.
    later = (
        "it stops at the server's next check that reaches GitHub, while this repository still "
        "exists, so don't delete the repository before the link answers Not found; to have it "
        "removed at once, ask the organizers"
    )
    if status != 404 and checked not in (200, 404):  # 503: GitHub didn't say
        said = (
            "its ref is deleted on GitHub, but the file server couldn't check it with GitHub "
            f"just now: {later}"
        )
    elif status != 404:
        said = (
            f"its ref is deleted on GitHub, but the file server still served it just now: {later}"
        )
    return (
        f"Revoked {revoked}: {said}. A copy someone has already opened, or that a browser kept, "
        "can't be recalled."
    )


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="zab share",
        description="A link to some files or folders of this repository alone, for someone the "
        "participant shares them with (issue #710). Never share an answer's own link for that.",
    )
    p.add_argument("paths", nargs="*", metavar="PATH", help="files or folders to share")
    p.add_argument(
        "--live",
        metavar="NAME",
        help="a live link (#1109): a fixed URL that always opens the newest version shared under "
        "NAME (letters, digits, - and _); run it again to update it, at the same URL",
    )
    p.add_argument("--list", action="store_true", help="this repository's share links")
    p.add_argument(
        "--revoke",
        metavar="LINK|NAME",
        nargs="?",
        const="",
        help="revoke a share link, or a live link with every version shared under it "
        "(`--live NAME --revoke` too)",
    )
    p.add_argument("--config", help="zab's config file (default: $ZAB_CONFIG or ~/.config/zab)")
    return p


async def run(
    args: argparse.Namespace, base: str, owner: str, http: Callable[..., int],
    locate: Callable[..., tuple[int, str]] = http_location,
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
    if args.revoke:
        return await revoke(ws, top, base, repo, remote, args.revoke, http)
    if args.live:
        return await share_live(ws, top, base, repo, remote, args.live, args.paths, http, locate)
    return await share(ws, top, base, repo, remote, args.paths, http)


def main(
    argv: list[str], *, http: Callable[..., int] = http_status,
    locate: Callable[..., tuple[int, str]] = http_location,
) -> int:  # fmt: skip
    p = parser()
    args = p.parse_args(argv)
    if sum((bool(args.paths), args.list, args.revoke is not None)) != 1:
        p.error("give paths to share, or --list, or --revoke LINK|NAME")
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
        print(asyncio.run(run(args, base, config.render.refserve_owner, http, locate)))
    except ShareError as exc:
        print(f"zab share: {exc}", file=sys.stderr)
        return exc.code
    except (TimeoutError, OSError) as exc:
        print(f"zab share: {type(exc).__name__}: {exc}"[:300], file=sys.stderr)
        return 1
    return 0
