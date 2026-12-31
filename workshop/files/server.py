#!/usr/bin/env python3
"""Central, read-only turn snapshots and share links (SPEC §10.7, §11.4; PM #35, Mon 07:10;
#710). An answer's snapshot ends 30 days after its commit's date, a share when it is revoked
(#1595).

Git tree parsing and MIME handling adapted from refserve (MIT; notice in
workshop/files/LICENSE), via #135. HTTPS belongs to Caddy.
"""

from __future__ import annotations

import argparse
import calendar
import codecs
import datetime
import errno
import fcntl
import html
import http.client
import importlib.util
import json
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, unquote_to_bytes, urlsplit

from zab.workspace.denylist import upload_denied_reason

SLUG = re.compile(r"(?!\.{1,2}$)[a-zA-Z0-9_.-]{1,100}")
SHA = re.compile(r"[0-9a-fA-F]{40}")
REFSPEC = "+refs/zab/turns/*:refs/zab/turns/*"
#: Answers' snapshots, as a mirror fetches them (`REFSPEC`): what a deployer's `unshare-answer`
#: and `unshare-answers` revoke (#1596).
TURNS = "refs/zab/turns/"
#: Share links (#710): `zab share` pushes `refs/zab/shares/<name>`; a mirror fetches them with
#: the turns, and the share store keeps each share apart (`Store.adopt`).
SHARE_REFSPEC = "+refs/zab/shares/*:refs/zab/shares/*"
SHARE_REFS = "refs/zab/shares/"
SHARE_REF = re.compile(r"refs/zab/shares/[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
#: Live share links (#1109): `zab share --live NAME` points `refs/zab/live/<NAME>/<token>` at its
#: newest share. A mirror fetches them with the shares; the share store keeps each link apart, as
#: `refs/zab/live/<token>` at the share it redirects to (`Store.take_live`). The token, 128 random
#: bits, is the link's capability, as a share's commit is: never logged.
LIVE_REFSPEC = "+refs/zab/live/*:refs/zab/live/*"
LIVE_REFS = "refs/zab/live/"
LIVE_TOKEN = re.compile(r"[0-9a-f]{32}")
LIVE_REF = re.compile(r"refs/zab/live/([A-Za-z0-9][A-Za-z0-9_-]{0,63})/([0-9a-f]{32})")
#: What a store's files are keyed by: a share's commit, or a live link's token.
KEY = re.compile(r"[0-9a-f]{40}|[0-9a-f]{32}")
#: A store's files beside its refs, which name each share by its commit (Codex round 1 on
#: #740: a repository made again under the name may reuse a share's name): each share's
#: repository ID when it was taken, its names on GitHub, and the shares revoked, which are
#: never taken again.
SHARE_IDS, SHARE_NAMES, REVOKED = "zab-share-ids", "zab-share-names", "zab-revoked"
#: The start of the temporary names that `record_revoked` writes the record under, its alone, so
#: that its sweep takes no copy a deployer made beside the record (Codex round 3 on #1643).
REVOKED_NEW = "zab-revoked-new."
#: What a link of a repository whose record can't be read answers, a 503, and after how many
#: seconds to ask again (`Unreadable`, #1606 item 23): someone has to repair the record first.
UNREADABLE = b"This link can't be served now; try again later\n"
RETRY_AFTER = 300
#: How many such repositories are remembered, and said in the log, at most: with the share stores'
#: own directory unreadable, any name asked for is one (Codex round 1 on #1686).
UNREADABLE_MAX = 256
#: Every git command ends after this many seconds, but a mirror's fetch, which may take
#: `FETCH_LIMIT` (#2022): cut off before its end it lands nothing, and the next one starts over.
#: Past `GIT_LIMIT` it is a long one, of which there is one at a time (`Store.fetch_now`).
GIT_LIMIT, FETCH_LIMIT = 30.0, 900.0
#: A fetch that has written nothing into the mirror after this many seconds is cut off (#2022):
#: GitHub, or the connection, is silent. Never by git's `http.lowSpeedLimit`: as GitHub prepares a
#: large pack it sends 5 bytes every 5 seconds, which curl may count as less than 1 a second.
SILENT_LIMIT = 300.0
#: No fetch starts, and no long one goes on, with less than this many bytes free on the mirrors'
#: disk (#2022): a full one stops every repository's new links, and whatever else the host runs.
DISK_RESERVE = 2 << 30
#: `GET` here answers what the admin server's bot says of the host (#2022; `Store.health`). Anyone
#: can read it: free space in whole GiB and a count, never a repository's name. A repository counts
#: as failing once every fetch for `FAILING_AFTER` seconds or more has failed, less those that an
#: hourly check cut off, until one succeeds, GitHub says that it has no such repository, or none was
#: tried for `FAILING_FORGET`.
HEALTH_PATH = "/_zab/health.json"
FAILING_AFTER, FAILING_FORGET = 600.0, 86400.0
#: How many of those are remembered: far more than there are mirrors. With fewer, each that the
#: hourly check finds failing, in the same order every hour, would drop the next one before its
#: turn, and none would count.
FAILING_MAX = 4096
#: What a link answers, a 503, while the server can't tell whether GitHub has its commit: its
#: repository's fetch is under way, was cut off, failed or was put off (#2022), or git was cut off
#: reading its own copy. The same words for every link: they say neither that the commit exists
#: nor what went wrong.
BEHIND = (
    b"This link can't be opened yet: the server is still fetching its repository from GitHub, or "
    b"can't fetch it just now. Try again in a few minutes.\n"
)
BEHIND_AFTER = 60
#: What git prints for a repository that GitHub doesn't have, or doesn't show the token, and for
#: a path without one (the tests' remotes): the one failure of a fetch whose links are a 404.
ABSENT = re.compile(
    rb"^fatal: (?:repository '[^'\n]*' not found|'[^'\n]*' does not appear to be a git repository)",
    re.M,
)
#: A store's lock between processes (`Store.store_lock`): the service's adoption and a
#: deployer's `server.py unshare`. Not `*.lock`, which the stale-lock sweep removes.
STORE_LOCK = "zab-store-flock"
#: `POST /_zab/recheck/<repo>/<sha>` looks a share up on GitHub at once (#710), so that
#: `zab share --revoke` takes effect now: each share at most once every `RECHECK_EVERY` seconds.
#: A check by the repository's ID, which costs an API call, is limited to `RECHECKS_PER_HOUR` in
#: all, or `REVOCATIONS_PER_HOUR` (below), so that a link's holder can't spend the token's quota.
RECHECK_PREFIX = "/_zab/recheck/"
RECHECK_EVERY = 10.0
RECHECKS_PER_HOUR = 120
#: No repository spends more than this of the hour's rechecks (#1109's review), so that the
#: holder of one link can't spend the rest, which revoke the other repositories' shares.
RECHECKS_PER_REPO_HOUR = 30
#: Every recheck, a share's and a live link's (`POST /_zab/recheck/<repo>/live/<token>`, #1109,
#: #1112), first lists the repository's refs on GitHub (`git ls-remote`, no API call): each key
#: once every `RECHECK_EVERY` seconds, `LOOKS_PER_HOUR` in all. While the ref is listed it asks
#: nothing more. A link moves at its new share's first open (`move_live`).
LOOKS_PER_HOUR = 3600
#: No repository spends more than this of the hour's listings (#1287, item 6), so that someone
#: holding one live link, whose versions' commits its redirects show, can't spend the rest, which
#: list the other repositories' refs.
LOOKS_PER_REPO_HOUR = LOOKS_PER_HOUR // 4
#: A revocation, a recheck whose listing finds the ref gone, which only the owner can make so,
#: spends a budget of its own (#1219): `REVOCATIONS_PER_HOUR` in all, `REVOCATIONS_PER_REPO_HOUR`
#: for one repository. The rechecks' budget above is left to a recheck whose refs can't be listed
#: (a renamed repository, or the hour's listings spent) and to a move finished at the recheck
#: (`finish_live`), so that no one holding a link can spend what its owner's revocation needs.
REVOCATIONS_PER_HOUR = 120
REVOCATIONS_PER_REPO_HOUR = 30
MAX_BLOB = 32 * 1024 * 1024
#: The GitHub organization whose repositories are mirrored (#693): `--org`, by default
#: `$ZAB_FILES_ORG`, which the unit reads from `ORG_FILE` (README §3). There is no built-in one,
#: and the service doesn't start without it. Letters, digits and inner hyphens, as GitHub's.
ORG_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", re.ASCII)
ORG_ENV = "ZAB_FILES_ORG"
ORG_FILE = "/etc/zab-files/zab-files.env"
#: The service's exit status without an organization, or with a name GitHub can't have: sysexits'
#: EX_CONFIG, which the unit's `RestartPreventExitStatus` names, so that systemd doesn't restart
#: it in a loop; not 2, which Python and argparse use for errors of their own (review of #770).
EX_CONFIG = 78
API = "https://api.github.com"
#: Every mirror's repository is looked up on GitHub this often, the first time `CHECK_DELAY`
#: after a start (#714): a request for a cached snapshot never fetches, so without the check a
#: deleted or transferred repository's mirror would be served for good.
CHECK_INTERVAL = 3600.0
CHECK_DELAY = 300.0
#: Library updates (#1186; README, *Library updates*). needrestart restarts no zab unit
#: (`workshop/adminserver/files-host/needrestart.conf`), so the server takes an update up
#: itself: every `FRESH_INTERVAL` it reads its own mappings as needrestart's library check reads
#: a process's (`replaced`), and once its interpreter, or a file it maps executable, was replaced
#: since it started, it stops at a quiet moment with EX_TEMPFAIL, and systemd starts it again 5 s
#: later (`Restart=on-failure`), on the new files (`Refresh`). Quiet: no update of the helper's
#: under way (`updating`), then no request in flight, `FRESH_DRAIN` at most once it has stopped
#: taking requests: about a minute in all under full load, where the serving thread may first
#: wait out an admission (`Server.admission_timeout`, 35 s) before it sees the shutdown.
EX_TEMPFAIL = 75
FRESH_INTERVAL = 600.0
FRESH_DRAIN = 30.0
#: The update helper's state (workshop/adminserver/files-host): its status, whose phase names a
#: run under way (switch.py's IN_PROGRESS, then its CHECKED, the wait before it reads the
#: journal of the service's invocation, which a restart would change; a test keeps them equal),
#: and its markers of a switch or a rollback not yet done. The server reads them; it writes
#: nothing there.
UPDATE_STATE = Path("/var/lib/zab-files-update")
UPDATING = ("checking the request", "staging", "testing the staged release", "switching",
            "checked; the first checks pending")  # fmt: skip
MARKERS = ("switch-pending", "rollback-pending")
#: The mappings needrestart leaves out, all eight of Ubuntu 24.04's `blacklist_mappings`
#: (needrestart.conf, 3.6), each searched as needrestart does, in the path with its
#: ` (deleted)`: devices, memfd, aio, JIT and temporary files (the review of #1205, B1). A file
#: a process makes in /tmp or /run, maps executable and unlinks would otherwise be "replaced"
#: in every new process too.
NOT_FILES = tuple(re.compile(pattern, re.ASCII) for pattern in (
    r"^/(SYSV00000000( \(deleted\))?|drm(\s|$)|dev/)",
    r"^/memfd:",
    r"^/\[aio\]",
    r"/orcexec\.[\w\d]+( \(deleted\))?$",
    r"/#\d+( \(deleted\))?$",
    r"/jna\d+\.tmp( \(deleted\))?$",
    r"^(/var)?/tmp/",
    r"^(/var)?/run/",
))  # fmt: skip
#: No second restart within this long for the same files (`Refresh`): a replaced file that a
#: new process maps again, deleted, which none of the patterns above names, can't make the
#: service exit more than once an hour. The files of the last exit, and its time, are kept in
#: the service's own state (`FRESH_MARK`, beside its share store).
FRESH_AGAIN = 3600.0
FRESH_MARK = "refreshed.json"
#: One check removes at most this many mirrors as gone, or a quarter of them if that is more:
#: more at once looks like a token that lost access to them, and none is removed (#714).
GONE_AT_ONCE = 3
#: The organization's listing is read up to this many pages of 100 repositories (#714).
LISTING_PAGES = 50
#: The repository's GitHub ID, written into its mirror by the first check (#714): another ID
#: under the same name is a new repository, so the one mirrored is gone.
ID_FILE = "zab-github-id"
EXISTS, MISSING, UNKNOWN = "exists", "missing", "unknown"
#: An answer's snapshot ends this many days after its commit's date (#1595): `--snapshot-days`,
#: by default `$ZAB_FILES_SNAPSHOT_DAYS`, which the unit reads from `ORG_FILE` (README §3), else
#: 30; 1 to `MAX_DAYS`, and nothing turns the rule off. Shares and live links keep theirs.
DAYS_ENV, SNAPSHOT_DAYS, MAX_DAYS = "ZAB_FILES_SNAPSHOT_DAYS", 30, 3650
DAY, YEAR = 86400, 31536000
#: The last second an `Expires` can name: a commit's date is whatever its pusher wrote, and
#: `formatdate` refuses a year past 9999 (the fresh review of #1597).
LAST_EXPIRES = calendar.timegm((9999, 12, 31, 23, 59, 59))
#: What every URL of an ended snapshot answers, with a 410: the same page for every path, every
#: repository and every commit, so it says nothing of what the snapshot held (#1595).
ENDED = (
    b'<!doctype html><meta charset="utf-8"><title>This link has ended</title>'
    b"<h1>This link has ended</h1>"
    b"<p>This link, from an agent's answer, has ended. Its files may still be in the "
    b"participant's repository.</p><p>To get a link again, ask the agent to link the file "
    b"again, or ask it for a share link to pass on.</p>\n"
)
#: A share made for a time (#1595): `zab share --days N` writes this line in its commit's
#: message, as it writes the nonce's, and the share ends N days after its commit's date, as a
#: snapshot does. A message with two such lines, or one that doesn't read, ends it at once.
DAYS_LINE = re.compile(r"Days: ([1-9][0-9]{0,3})", re.ASCII)
#: The largest commit the server reads before a body slot, a share's or a snapshot's (Codex
#: round 5 on #1598, #1599 item 7): `said` reads its date and its message, before a slot, and
#: git holds the commit whole to do it. `zab share` refuses a
#: message over 128 KiB, and the bridge's snapshot commits
#: carry a line or three, so nothing zab makes comes near this. A larger one, or anything but a
#: commit, is read no further than its header (`fits`): a share ends at once, as a limit that
#: doesn't read, and a snapshot is the plain 404. Its parents are never read: each `log` of it
#: is `--no-walk`, where `log -1` reads them whole to walk them (Codex round 1 on #1602).
COMMIT_MAX = 256 << 10
#: How many commits' dates and limits the server keeps in memory (`Store.said`, #1599 item 1,
#: #1600 item 6), the first read going first: about a megabyte. One dropped is read again.
SAID_MAX = 4096
#: What every URL of a share past its time answers, with a 410, as `ENDED` for a snapshot;
#: nothing of where its files are, since a share outlives its repository (Codex round 5 on
#: #1598).
ENDED_SHARE = (
    b'<!doctype html><meta charset="utf-8"><title>This link has ended</title>'
    b"<h1>This link has ended</h1>"
    b"<p>This share link was made for a limited time, which has ended.</p><p>To get a link "
    b"again, ask the participant for a new share link.</p>\n"
)


class Ended(Exception):
    """A snapshot or a share past its end (#1595): every URL of it answers `page`."""

    def __init__(self, page: bytes = ENDED) -> None:
        super().__init__("ended")
        self.page = page


@dataclass(frozen=True)
class Tip:
    """Where `Store.prepare` found a commit, and when it ends, as a Unix time: a snapshot's,
    or a share's made for a time; None for a share served until it is revoked."""

    where: Path
    ends: float | None


def allowed(path: str) -> bool:
    """Check components and apply filename rules only to the full path."""
    parts = path.split("/") if path else []
    return (
        all(
            part not in ("", ".", "..") and not re.search(r"[\x00-\x1f\x7f\\]", part)
            for part in parts
        )
        and upload_denied_reason(path) is None
    )


@dataclass(frozen=True)
class Entry:
    mode: str
    kind: str
    sha: str
    size: int
    name: str


def entries(data: bytes) -> list[Entry]:
    result = []
    for record in data.split(b"\0"):
        if not record:
            continue
        meta, name = record.split(b"\t", 1)
        mode, kind, sha, size = meta.decode("ascii").split()
        # Undecodable names cannot be represented faithfully in a UTF-8 URL.
        try:
            decoded = name.decode("utf-8")
        except UnicodeDecodeError:
            continue
        result.append(Entry(mode, kind, sha, 0 if size == "-" else int(size), decoded))
    return result


MIME_TYPES = {
    ".html": "text/html",
    ".htm": "text/html",
    ".xhtml": "application/xhtml+xml",
    ".svg": "image/svg+xml",
    ".xml": "application/xml",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".wasm": "application/wasm",
    ".mp4": "video/mp4",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".mov": "video/quicktime",
    ".bmp": "image/bmp",
    ".webm": "video/webm",
    ".ico": "image/x-icon",
    ".css": "text/css",
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".json": "application/json",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
}
SANDBOX = (
    "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox allow-modals allow-downloads"
)


#: Rendered pages' assets (render.py): the second segment is never a commit SHA, so this can't
#: shadow a snapshot URL, whatever the repository is called.
STATIC_PREFIX = "/_zab/static/"
#: A browser navigating to the file gets the rendered page; scripts, stylesheets, `fetch()`,
#: curl and downloads by script get the bytes (issue #256).
PAGE_DESTINATIONS = ("document", "iframe")
#: Renders at once. One can take 1-2 s and 100 MB, beside the eight blob slots under the
#: unit's MemoryMax=1G, and two only share the GIL (review on #266). A navigation waits up to
#: RENDER_WAIT seconds for the slot, holding its blob slot, then gets the bytes, uncached, so
#: that a reload can still get the page. Most renders take milliseconds.
RENDER_SLOTS = 1
RENDER_WAIT = 0.5


def _load_render():
    """render.py beside this file. Without it (or its libraries) files stay plain text.
    Loading it warms it up, so the first burst after a restart can't race Pygments' lazy
    imports (review on #265)."""
    try:
        spec = importlib.util.spec_from_file_location(
            "zab_files_render", Path(__file__).resolve().parent / "render.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception as exc:
        logging.getLogger("zab.files").warning("rendering off: %s", type(exc).__name__)
        return None


RENDER = _load_render()


def content_type(name: str, data: bytes) -> str:
    kind = MIME_TYPES.get(Path(name).suffix.lower())
    if not kind:
        try:
            # Incremental validation handles multibyte boundaries without ever
            # allocating a decoded copy of the full blob.
            decoder = codecs.getincrementaldecoder("utf-8")()
            for offset in range(0, len(data), 8192):
                decoder.decode(data[offset : offset + 8192])
            decoder.decode(b"", final=True)
            kind = "text/plain"
        except UnicodeDecodeError:
            kind = "application/octet-stream"
    return kind + ("; charset=utf-8" if kind.startswith("text/") else "")


class GitError(OSError):
    def __init__(self, code: int, stderr: bytes) -> None:
        super().__init__("git operation failed")
        self.code, self.absent = code, ABSENT.search(stderr) is not None
        first = stderr.decode("utf-8", "replace").splitlines()
        text = first[0] if first else "no stderr"
        text = re.sub(r"(?:github_pat_|gh[pousr]_)[A-Za-z0-9_]+", "[redacted]", text)
        text = re.sub(r"https?://[^/\s]*@", "https://[redacted]@", text)
        text = re.sub(r"[a-fA-F0-9]{32,64}", "[sha]", text)  # a commit, or a live token
        self.detail = "".join(c if c.isprintable() else " " for c in text)[:500]


class FetchBusy(OSError):
    """Repository admission exhausted; ask clients to retry instead of claiming absence."""


class Spent(FetchBusy):
    """An hour's budget of rechecks spent (`Store.spend`), not one key's 10 seconds."""


class NotRecorded(FetchBusy):
    """A revocation whose record can't be read or written (#1606 item 15): no busy store."""

    def __init__(self) -> None:
        super().__init__(
            "its record can't be read or written (a full disk, say): try again once it can"
        )


class Unreadable(NotRecorded):
    """A repository's record of revocations that is there and can't be read (#1606 item 23): none
    of its links is served until it can be, since a revoked one would open again."""

    def __init__(self, why: str) -> None:
        FetchBusy.__init__(
            self,
            f"its record of revocations can't be read ({why}): workshop/files/README.md, "
            "*The record*, says what to do",
        )


@dataclass
class FetchGate:
    lock: threading.Lock = field(default_factory=threading.Lock)
    #: Each unknown tip asked for, and where it is served from once that is known (`Store.settle`):
    #: a mirror, the share store, or None.
    pending: dict[str, Future] = field(default_factory=dict)
    started: float = 0.0
    #: When the last fetch that succeeded began: a share is taken from the mirror only after one
    #: that began after its request (Codex round 2 on #740), never from a mirror a failed or
    #: deferred fetch left as it was. Nor is a long one counted (#2022), whose refs are minutes old
    #: at its end: a share revoked meanwhile, which the store never held, so that its recheck found
    #: nothing to revoke, would be taken from them. The next request's is quick.
    succeeded: float = 0.0
    #: Finishes of a live link's move, and the checks' refreshes (`Store.refresh`, Codex round 1
    #: on #1309), holding or awaiting the gate (`Store.finish_live`): counted apart
    #: from `pending`, whose 8 slots stay the unknown snapshots' (Codex round 5 on #1282);
    #: no cleanup drops a gate either keeps.
    pins: int = 0


def read_token(directory: str | None = None) -> str:
    """The service's GitHub token, checked as askpass.py checks it; "" when there is none."""
    directory = os.environ.get("CREDENTIALS_DIRECTORY", "") if directory is None else directory
    if not directory:
        return ""
    path = Path(directory) / "github-token"
    try:
        if stat.S_IMODE(path.stat().st_mode) & 0o007:
            return ""
        token = path.read_text().strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return "" if not token or any(char.isspace() for char in token) else token


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # `GitHubAPI.get` follows one itself, and only within the API


class GitHubAPI:
    """Read-only REST calls with the service's token, for the check of #714. A redirect, which
    GitHub answers for a renamed or transferred repository, is followed once, and only to
    `<API>/repositories/<id>`. The token goes in a header to the API alone; nothing logs it."""

    def __init__(self, token: str, *, base: str = API, timeout: float = 20.0) -> None:
        self._token, self.base, self.timeout = token, base, timeout
        self._opener = urllib.request.build_opener(_NoRedirect)
        self._moved = re.compile(re.escape(base) + r"/repositories/[0-9]{1,20}(?:/[^\s#]*)?")

    def get(self, path: str) -> tuple[int, Any]:
        """(HTTP status, the JSON body or None). Raises OSError (a timeout included),
        `http.client.HTTPException` or ValueError (a body that isn't JSON) for no answer."""
        status, body, location = self._open(self.base + path)
        if status in (301, 302, 307, 308) and self._moved.fullmatch(location):
            status, body, _ = self._open(location)  # a second redirect stays a redirect
        return status, body

    def _open(self, url: str) -> tuple[int, Any, str]:
        request = urllib.request.Request(  # noqa: S310 - the API's https base, or a test's
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "zab-files",
            },
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return response.status, json.loads(response.read(8 << 20) or b"null"), ""
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, None, exc.headers.get("Location", "")


class Store:
    """Disposable bare mirrors of the turn and share refs, never checked out; and the share
    store (#710), bare repositories that keep each share apart from its mirror, so that a
    mirror removed (#714) or rebuilt never takes a share with it."""

    #: Seconds `store_lock` waits for another process (a deployer's `unshare`) to finish.
    store_wait = 35.0

    def __init__(
        self,
        cache: Path,
        *,
        shares: Path | None = None,
        org: str = "",
        test_remotes: Path | None = None,
        days: int = SNAPSHOT_DAYS,
    ) -> None:
        """`org`: the GitHub organization whose repositories are mirrored (#693); "" for a
        deployer's command (`purge`, `shares`, `unshare`), which never asks GitHub. `days`: how
        long an answer's snapshot is served after its commit's date (#1595)."""
        if org and not ORG_NAME.fullmatch(org):
            raise ValueError(f"not a GitHub organization: {org!r}")
        self.org, self.days = org, days
        self.clock = time.time  # the snapshots' ends are read against it; tests set it
        # Absolute: git runs with `-C <repository>`, and the share store fetches from a mirror
        # by its path, so a relative `--cache` would be read from inside the store (Codex on
        # #740).
        self.cache = cache = Path(cache).absolute()
        cache.mkdir(parents=True, exist_ok=True)
        shares = Path(shares).absolute() if shares is not None else None
        self.shares = shares if shares is not None else cache.with_name(cache.name + "-shares")
        for trash in cache.glob("*.git.gone"):  # a removal cut short (`remove`)
            shutil.rmtree(trash, ignore_errors=True)
        if org:  # the service's start: no fetch runs yet, as one may beside a deployer's command
            for name in self.mirrors():
                self.sweep_partial(cache / f"{name}.git")
            with suppress(OSError):  # their directory can't be listed
                for name in self.stores():
                    self.sweep_store(self.shares / f"{name}.git")
        # Test injection is deliberately absent from the production CLI.
        self.test_remotes = test_remotes
        self.gates: dict[str, FetchGate] = {}
        self.gates_lock = threading.Lock()
        self.pending_tips = 0
        self.last_fetch: dict[str, float] = {}
        #: Those whose last fetch failed, and whether because GitHub doesn't have the repository.
        self.failed_fetch: dict[str, bool] = {}
        #: Those whose fetches have failed since the last that succeeded: when the first of them
        #: began, and when the last ended (`health`).
        self.failing: dict[str, tuple[float, float]] = {}
        self.fetch_capacity = threading.BoundedSemaphore(2)
        self.long_fetch = ""  # the repository whose fetch is a long one now (`fetch_now`)
        self.visit_wait = 35.0  # how long a request waits for what runs `aside`
        self.fetch_interval = 5.0
        self.negative_interval = 60.0
        self.fetch_window = 60.0
        self.fetch_rate_limit = 60  # New mirrors only; room for the initial workshop burst.
        self.fetch_times: deque[float] = deque()
        self.history_lock = threading.Lock()
        self.max_fetch_history = 256
        self.rechecked: dict[tuple[str, str], float] = {}
        self.recheck_times: deque[float] = deque()
        self.recheck_repo_times: dict[str, deque[float]] = {}
        self.looked: dict[tuple[str, str], float] = {}
        self.look_times: deque[float] = deque()
        self.look_repo_times: dict[str, deque[float]] = {}
        self.revoking: dict[tuple[str, str], float] = {}
        self.revocation_times: deque[float] = deque()
        self.revocation_repo_times: dict[str, deque[float]] = {}
        self.recheck_lock = threading.Lock()
        self.meta_lock = threading.Lock()  # each store's ID and name files: read, then written
        self.told: dict[str, tuple[int | None, int | None]] = {}  # `said`'s, by the commit
        self.told_lock = threading.Lock()
        self.unreadable: dict[str, str] = {}  # repository → why its record can't be read
        #: The API client of the share checks: one with the token read afresh, or None
        #: without a token. Tests replace it.
        self.api: Any = lambda: GitHubAPI(token) if (token := read_token()) else None
        self.env = {
            "PATH": "/usr/bin:/bin",
            "HOME": "/nonexistent",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_ASKPASS": str(Path(__file__).with_name("askpass.py")),
            "CREDENTIALS_DIRECTORY": os.environ.get("CREDENTIALS_DIRECTORY", ""),
        }

    def git(
        self, repo: Path, *args: str, local: bool = False, stdin: bytes | None = None,
        go_on: Callable[[], None] | None = None,
    ) -> bytes:  # fmt: skip
        """`local`: the file protocol is allowed, for a share's copy from its own mirror.
        `stdin`: what git reads there (`fits`), else the service's own. Ended after `GIT_LIMIT`
        seconds, or, with `go_on`, when that raises: it is asked every `GIT_LIMIT` seconds."""
        proc = subprocess.Popen(  # noqa: S603 — argument lists, validated repo/path
            [
                "/usr/bin/git",
                "--literal-pathspecs",
                "-C",
                str(repo),
                "-c",
                "credential.helper=",
                "-c",
                "gc.autoDetach=false",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "http.followRedirects=false",
                "-c",
                "protocol.allow=never",
                "-c",
                "protocol.https.allow=always",
                "-c",
                f"protocol.file.allow={'always' if self.test_remotes or local else 'never'}",
                *args,
            ],
            env=self.env,
            stdin=None if stdin is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            while True:
                try:
                    stdout, stderr = proc.communicate(stdin, timeout=GIT_LIMIT)
                    break
                except subprocess.TimeoutExpired:
                    if go_on is None:
                        raise
                    go_on()
        except (OSError, subprocess.TimeoutExpired):
            # Git installs SIGTERM handlers that clean its lock files. Signal
            # the whole process group so HTTPS/GC children cannot outlive it.
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
            raise
        if proc.returncode:
            raise GitError(proc.returncode, stderr)
        return stdout

    def fetch(
        self, slug: str, repo: Path, gate: FetchGate | None = None, source: str = "",
        *, check: bool = False,
    ) -> None:  # fmt: skip
        """`slug`'s mirror fetched from `source` on GitHub (`fetch_now`; by default `slug`), within
        the cooldown, the negative cache and the new mirrors' budget."""
        # Caller holds the normalized repository's own gate. Waiting for cooldown
        # or the fetch pool never consumes a response/body slot.
        now = time.monotonic()
        created = not repo.exists()
        with self.history_lock:
            for name, expiry in list(self.last_fetch.items()):
                if now >= expiry:
                    del self.last_fetch[name]
                    self.failed_fetch.pop(name, None)
            while self.fetch_times and now - self.fetch_times[0] >= self.fetch_window:
                self.fetch_times.popleft()
            reason = None
            if slug in self.failed_fetch:
                reason = "negative cache"
            elif created and len(self.last_fetch) >= self.max_fetch_history:
                reason = "new-mirror history full"
            elif created and len(self.fetch_times) >= self.fetch_rate_limit:
                reason = "new-mirror budget exhausted"
            if reason:
                logging.getLogger("zab.files").warning("fetch deferred repo=%s: %s", slug, reason)
                return
            delay = max(0.0, self.last_fetch.get(slug, now) - now)
            if created:
                self.fetch_times.append(now)
                # Reserve history before dropping its lock, including requests
                # queued for the fetch pool. Other new slugs cannot overfill it.
                self.last_fetch[slug] = now + self.negative_interval
                self.failed_fetch[slug] = False
        if delay:
            time.sleep(delay)
        if not self.fetch_capacity.acquire(timeout=35):
            if created:
                with self.history_lock:
                    self.last_fetch.pop(slug, None)
                    self.failed_fetch.pop(slug, None)
                    with suppress(ValueError):
                        self.fetch_times.remove(now)
            logging.getLogger("zab.files").warning("fetch deferred repo=%s: fetch pool busy", slug)
            raise FetchBusy("fetch pool busy")
        if gate is not None:
            gate.started = time.monotonic()
        try:
            long = self.fetch_now(slug, repo, source, check=check)
            if gate is not None and not long:
                gate.succeeded = gate.started
        except (OSError, subprocess.TimeoutExpired):
            if created:
                shutil.rmtree(repo, ignore_errors=True)
            raise
        finally:
            self.fetch_capacity.release()

    def fetch_now(self, slug: str, repo: Path, source: str = "", *, check: bool = False) -> bool:
        """The atomic, pruning fetch of `slug`'s turn refs into `repo`, from `source`, the
        repository's name on GitHub now when it was renamed (by default `slug`), and its outcome
        in the cooldown and the negative cache. The caller holds the repository's gate and a
        fetch slot. It may take `FETCH_LIMIT` seconds (#2022); past `GIT_LIMIT`, only as the one
        long fetch, `long_fetch`, so that any other holds the second slot for about `GIT_LIMIT` at
        most, only above `DISK_RESERVE`, and past `SILENT_LIMIT` only if something came (`came`):
        else it is cut off. What a cut or failed one leaves half written goes at its end, and
        before the next (`sweep_partial`). A failed one puts the next off by the time it took, a
        minute at least. True when it was a long one. `check`: an hourly check's (`refresh`), never
        a long one, since the check goes from repository to repository: a few slow ones would put
        off the others' revocations by an hour."""
        source, began, long, asked = source or slug, time.monotonic(), False, 0.0

        def came() -> bool:
            """Whether git has written a file among the objects since it was started: a partial
            pack, a pack that landed (it still checks what came with it), or loose objects, which
            are partial for a moment only. Nothing else writes there meanwhile: a gc runs at a
            fetch's end, under this gate, and what git only freshens is an object that came."""
            for top, _, names in os.walk(repo / "objects"):
                for name in names:
                    try:
                        if Path(top, name).lstat().st_mtime >= asked:
                            return True
                    except FileNotFoundError:  # renamed since it was listed: git is at work
                        return True
            return False

        def go_on() -> None:
            nonlocal long
            took = time.monotonic() - began
            if check:
                raise FetchBusy(f"cut off after {took:.0f} s: an hourly check waits no longer")
            if took >= FETCH_LIMIT:
                raise FetchBusy(
                    f"cut off after {took:.0f} s: workshop/files/README.md, *A repository too "
                    "large to fetch*, says what to do"
                )
            if took >= SILENT_LIMIT and not came():
                raise FetchBusy(f"nothing arrived in {SILENT_LIMIT:.0f} s")
            self.room(self.cache)
            with self.history_lock:
                if self.long_fetch not in ("", slug):
                    raise FetchBusy(f"cut off after {took:.0f} s: another long fetch is under way")
                self.long_fetch, long = slug, True

        try:
            repo.mkdir(exist_ok=True)
            if not (repo / "HEAD").exists():
                self.git(repo, "init", "--bare", "--template=")
            # Recover locks left by a previous killed service/fetch. The fetch
            # lock is held, and auto-GC stays attached to its parent process.
            for lock in repo.rglob("*.lock"):
                with suppress(FileNotFoundError):
                    if time.time() - lock.stat().st_mtime > 35:
                        lock.unlink(missing_ok=True)
            self.sweep_partial(repo)
            self.room(self.cache)
            asked = time.time() - 2  # the files' clock, which is coarser, and may be set back
            self.git(
                repo,
                "fetch",
                "--atomic",
                "--prune",
                "--no-tags",
                "--no-recurse-submodules",
                self.remote(source),
                REFSPEC,
                SHARE_REFSPEC,
                LIVE_REFSPEC,
                go_on=go_on,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.sweep_partial(repo)
            with self.history_lock:
                now = time.monotonic()
                self.last_fetch[slug] = now + max(self.negative_interval, now - began)
                self.failed_fetch[slug] = isinstance(exc, GitError) and exc.absent
                # not one that the disk's reserve refused, for any name: `free_gib` says so; nor one
                # that an hourly check cut off: a visitor's fetch, if anyone comes, may take longer
                if asked and not (check and isinstance(exc, FetchBusy)):
                    first, last = self.failing.pop(slug, (began, now))
                    if not self.failed_fetch[slug]:
                        while len(self.failing) >= FAILING_MAX:
                            del self.failing[next(iter(self.failing))]  # tried longest ago
                        self.failing[slug] = (first if now - last < FAILING_FORGET else began, now)
            why = str(exc) if isinstance(exc, FetchBusy) else type(exc).__name__
            logging.getLogger("zab.files").warning(
                "fetch failed repo=%s exit=%s: %s",
                slug,
                exc.code if isinstance(exc, GitError) else "timeout/error",
                exc.detail if isinstance(exc, GitError) else why,
            )
            raise
        finally:
            if long:
                self.long_fetch = ""
        with self.history_lock:
            self.last_fetch[slug] = time.monotonic() + self.fetch_interval
            self.failed_fetch.pop(slug, None)
            self.failing.pop(slug, None)
        return long

    def room(self, folder: Path) -> None:
        """`FetchBusy` with less than `DISK_RESERVE` free on the disk of `folder` (#2022)."""
        if (free := shutil.disk_usage(folder).free) < DISK_RESERVE:
            raise FetchBusy(
                f"{free >> 20} MiB free on the disk, less than the {DISK_RESERVE >> 20} MiB kept "
                "free: workshop/files/README.md, *A full disk*, says what to do"
            )

    def room_for_share(self, name: str) -> None:
        """`room` for a share's copy, on the stores' disk, which may be another than the mirrors':
        asked before anything of the share is recorded, so that a refusal leaves nothing behind.
        The journal says it here, by the repository, since the hourly check goes on without the
        share."""
        self.shares.mkdir(parents=True, exist_ok=True)
        try:
            self.room(self.shares)
        except FetchBusy as exc:
            logging.getLogger("zab.files").warning("share not taken repo=%s: %s", name, exc)
            raise

    def health(self) -> dict[str, int]:
        """What `HEALTH_PATH` answers: the free space of the mirrors' disk, and how many
        repositories' fetches keep failing."""
        now = time.monotonic()
        with self.history_lock:
            spans = list(self.failing.values())
        failing = sum(
            last - first >= FAILING_AFTER and now - last < FAILING_FORGET for first, last in spans
        )
        free = shutil.disk_usage(self.cache).free >> 30
        return {"version": 1, "free_gib": free, "failing": failing}

    def sweep_partial(self, repo: Path) -> None:
        """What an ended git left half written among `repo`'s objects (#2022): a cut fetch's
        download, `tmp_pack_*` or `tmp_obj_*`, as large as what it had got, and a cut gc's
        `.tmp-*`. git removes neither at the next fetch. Only while no git writes there: the caller
        holds the mirror's gate, or the store's lock, or the service hasn't begun to serve."""
        size = 0
        for top, _, names in os.walk(repo / "objects"):
            for name in names:
                if name.startswith(("tmp_", ".tmp-")):
                    with suppress(OSError):
                        path = Path(top, name)
                        size += path.lstat().st_size
                        path.unlink()
        if size:
            logging.getLogger("zab.files").warning(
                "partial downloads removed repo=%s: %d MiB", repo.name.removesuffix(".git"),
                size >> 20,
            )  # fmt: skip

    def sweep_store(self, share: Path) -> None:
        """At the service's start, what a killed one's copy left in a share store (Codex round 4
        on #2030): under the reserve no later copy would start, whose end removes it. Not in a
        store whose lock another process holds, a deployer's `unshare` with its gc, nor in one that
        can't be read or locked: neither stops or delays the start. A copy makes the lock's file
        first, so a store without one has nothing to remove, and gets none."""
        with suppress(OSError):
            if (share / STORE_LOCK).exists():
                with self.store_lock(share, wait=0):
                    self.sweep_partial(share)

    def aside(self, work: Callable[[], Any]) -> Future:
        """`work()`'s outcome, from a thread of its own, which goes on when the request that asked
        no longer waits for it (`outcome`), as a long fetch outlasts it (#2022)."""
        done: Future = Future()

        def run() -> None:
            try:
                result = work()
            except BaseException as exc:
                done.set_exception(exc)
            else:
                done.set_result(result)

        try:
            threading.Thread(target=run, daemon=True).start()
        except RuntimeError as exc:  # no more threads (the unit's `TasksMax`)
            raise FetchBusy("no thread to fetch in") from exc
        return done

    def outcome(self, asked: Future) -> Any:
        """What came of a work `aside`, for the request that asked: its result or its error, or
        `FetchBusy`, a 503, when there is none within `visit_wait` seconds: the work goes on."""
        try:
            return asked.result(self.visit_wait)
        except TimeoutError as exc:
            raise FetchBusy(f"no outcome after {self.visit_wait:.0f} s: it goes on") from exc

    def remote(self, name: str) -> str:
        """`org/name` on GitHub, which git fetches from; in the tests, the bare repository
        `test_remotes/org/name.git`, keyed by the organization as GitHub is, so that a server
        of another one finds nothing there either (review of #770). `GitError` without an
        organization: nothing is fetched then."""
        if not self.org:
            raise GitError(2, b"no GitHub organization to fetch from")
        if self.test_remotes:
            return (self.test_remotes / self.org / f"{name}.git").as_uri()
        return f"https://github.com/{self.org}/{name}.git"

    def known_tip(self, repo: Path, sha: str) -> bool:
        if not (repo / "HEAD").exists():
            return False
        tips = self.git(repo, "for-each-ref", "--format=%(objectname)", "refs/zab/turns/")
        return sha.encode() in tips.splitlines()

    def made(self, repo: Path, sha: str) -> int | None:
        """The date of the commit `sha`, its committer's (Unix time), read from that commit
        alone (Codex round 1 on #1597: not every tip's, at every request); None for another
        object, a tag whose commit `log` would read included, and for a commit over
        `COMMIT_MAX`, which are never served: `fits` reads their header alone (#1599 item 7).
        One `said` keeps passed `fits` when it was read, and its size never changes either."""
        if sha not in self.told and not self.fits(repo, sha):
            return None
        return self.said(repo, sha)[0]

    def said(self, repo: Path, sha: str) -> tuple[int | None, int | None]:
        """What the commit `sha`, one that `fits` passed, says of its end: its committer's date
        (Unix time; None for one git can't read), and its limit in days (`zab share --days`):
        None without a `Days:` line, 0 for one that doesn't read (two lines, `Days:7`, a value
        out of range). Lines end at `\\n` alone, which no path shared holds, where `splitlines`
        would end one inside a file's name too (`\\u2028`; Codex round 1 on #1598). A commit's id
        is of its content, so neither changes: each is read once and kept, `SAID_MAX` of them
        (#1599 item 1, #1600 item 6). Whether the commit is served is never kept: each request
        reads the refs and the revocations again (`locate`). `--no-walk`: the commit alone, never
        its parents (Codex round 1 on #1602)."""
        if (kept := self.told.get(sha)) is not None:
            return kept
        shown = self.git(repo, "log", "-1", "--no-walk", "--format=%H%n%ct%n%B", sha)
        found, at, message = shown.decode("utf-8", "replace").split("\n", 2)
        limits = [line for line in message.split("\n") if line.startswith("Days:")]
        days = None
        if limits:
            line = DAYS_LINE.fullmatch(limits[0]) if len(limits) == 1 else None
            days = int(line[1]) if line and int(line[1]) <= MAX_DAYS else 0
        told = (int(at) if found == sha and at.isdigit() else None), days
        with self.told_lock:
            while len(self.told) >= SAID_MAX:
                del self.told[next(iter(self.told))]
            self.told[sha] = told
        return told

    def lookup(self, repo: Path, sha: str, path: str) -> Entry | None:
        if self.git(repo, "cat-file", "-t", sha).strip() != b"commit":
            return None
        if not path:
            tree = self.git(repo, "rev-parse", f"{sha}^{{tree}}").decode().strip()
            return Entry("040000", "tree", tree, 0, "")
        found = entries(self.git(repo, "ls-tree", "-l", "-z", sha, "--", path))
        return next((entry for entry in found if entry.name == path), None)

    def refs(self, repo: Path, prefix: str) -> list[tuple[str, str]]:
        """`repo`'s refs under `prefix`, as (commit, ref); none without a repository."""
        if not (repo / "HEAD").exists():
            return []
        listed = self.git(repo, "for-each-ref", "--format=%(objectname) %(refname)", prefix)
        pairs = (line.partition(" ") for line in listed.decode("ascii", "replace").splitlines())
        return [(sha, ref) for sha, _, ref in pairs if SHA.fullmatch(sha)]

    def share_refs(self, repo: Path) -> dict[str, list[str]]:
        """The share commits at tips of `repo`'s `refs/zab/shares/*`, each with its refs."""
        out: dict[str, list[str]] = {}
        for sha, ref in self.refs(repo, SHARE_REFS):
            if SHARE_REF.fullmatch(ref):
                out.setdefault(sha, []).append(ref)
        return out

    def live_refs(self, repo: Path) -> dict[str, tuple[str, str]]:
        """A mirror's live links (#1109): token → (its name, the share commit its ref names)."""
        out: dict[str, tuple[str, str]] = {}
        for sha, ref in self.refs(repo, LIVE_REFS):
            if found := LIVE_REF.fullmatch(ref):
                out.setdefault(found[2], (found[1], sha))
        return out

    def live_store(self, share: Path) -> dict[str, str]:
        """A share store's live links (#1109): token → the share commit it redirects to."""
        pairs = ((ref.removeprefix(LIVE_REFS), sha) for sha, ref in self.refs(share, LIVE_REFS))
        return {token: sha for token, sha in pairs if LIVE_TOKEN.fullmatch(token)}

    def prepare(self, slug: str, sha: str, path: str) -> Tip | None:
        """Validate a URL and refresh unknown tips before taking a body slot; where the tip is
        served from: its mirror for a turn, the share store for a share (#710), or None.
        `Ended` for a snapshot `days` or more after its commit's date (#1595), or a share past
        its own days (`share_end`), whatever the path: so the path is checked only after the
        commit is found, and no path of an ended snapshot or share answers otherwise."""
        if not SLUG.fullmatch(slug) or not SHA.fullmatch(sha):
            return None
        slug, sha = slug.lower(), sha.lower()
        where = self.locate(slug, sha)
        if where is None:
            return None
        page, ends = ENDED, None
        if where == self.cache / f"{slug}.git":
            # from the commit itself, which a fetch that prunes its ref meanwhile leaves
            if (made := self.made(where, sha)) is None:  # no commit: never served
                return None
            ends = made + self.days * DAY
        else:  # a share, until it is revoked, or for its time
            page, ends = ENDED_SHARE, self.share_end(where, sha)
        if ends is not None and self.clock() >= ends:
            raise Ended(page)
        return Tip(where, ends) if allowed(path + "/x" if path else "") else None

    def share_end(self, share: Path, sha: str) -> float | None:
        """When the share `sha` ends (#1595): None for one served until it is revoked, without
        a `Days:` line; its commit's date and its days, with one; 0, at once, for a limit or a
        date that doesn't read (`said`). 0 too for a share `fits` refuses, whose message isn't
        read, and for one a revocation deleted since `locate` found it: `fits` reads it by its
        ref, at each request, whatever `said` keeps."""
        if not self.fits(share, SHARE_REFS + sha):
            return 0.0
        made, days = self.said(share, sha)
        if days is None:
            return None
        return made + days * DAY if days and made is not None else 0.0

    def fits(self, repo: Path, name: str) -> bool:
        """Whether the object `name` names in `repo` is a commit of `COMMIT_MAX` bytes at most:
        its type and size, which git reads from the object's header alone, never the object, nor
        a tag's commit (Codex round 5 on #1598). A snapshot's by its id, so that a ref a fetch
        has just pruned reads as its object does (#1599 item 7); a share's by its ref in the
        store (`share_end`), whose deletion is its revocation, so that a request a revocation
        overtakes after `locate` ends at once, never served from the objects its gc has yet to
        prune (the fresh review of #1602). A missing one prints `<name> missing`, which isn't
        one."""
        found = self.git(
            repo,
            "cat-file",
            "--batch-check=%(objecttype) %(objectsize)",
            stdin=f"{name}\n".encode(),
        )
        kind, _, size = found.decode("ascii", "replace").strip().partition(" ")
        return kind == "commit" and size.isdigit() and int(size) <= COMMIT_MAX

    def locate(self, slug: str, sha: str) -> Path | None:
        """`prepare`'s: where the tip `sha` of `slug`, both lowercase, is served from, after a
        fetch when it is unknown (`settle`). None, a 404, only once GitHub was asked: `FetchBusy`,
        a 503, while its fetch is under way, and when it failed or was put off (#2022). While the
        repository's fetch is a long one, no request waits for it."""
        arrived = time.monotonic()
        repo = self.cache / f"{slug}.git"
        share = self.shares / f"{slug}.git"
        try:
            # a share revoked: a 404 at once, never after a fetch that each request after the
            # first waited `fetch_interval` for (#1287, item 11), nor as a turn that names its
            # commit too (Codex round 1 on #1332)
            if sha in self.revoked(share):
                return None
            if sha in self.share_refs(share):
                return share
            if self.known_tip(repo, sha):
                return repo
        except GitError:
            pass  # A concurrent git init may have written HEAD but not the full mirror.
        with self.gates_lock:
            if self.long_fetch == slug:
                raise FetchBusy("the repository's long fetch is under way")
            gate = self.gates.setdefault(slug, FetchGate())
            asked = gate.pending.get(sha)
            if asked is None:
                try:
                    if len(gate.pending) >= 8 or self.pending_tips >= 32:
                        raise FetchBusy("unknown snapshot waiter limit")
                    asked = self.aside(lambda: self.settle(slug, sha, gate, arrived))
                except FetchBusy:
                    if not (gate.pending or gate.pins) and not repo.exists():
                        self.gates.pop(slug, None)
                    raise
                gate.pending[sha] = asked
                self.pending_tips += 1
        return self.outcome(asked)

    def settle(self, slug: str, sha: str, gate: FetchGate, arrived: float) -> Path | None:
        """`locate`'s, `aside`: under the repository's gate, the fetch of an unknown tip asked for
        at `arrived`, unless one began since, and where the tip is served from then."""
        repo, share = self.cache / f"{slug}.git", self.shares / f"{slug}.git"
        try:
            if not gate.lock.acquire(timeout=35):
                raise FetchBusy("repository wait timeout")
            try:
                if not self.known_tip(repo, sha) and gate.started <= arrived:
                    with suppress(OSError, subprocess.TimeoutExpired):  # logged; `found` decides
                        self.fetch(slug, repo, gate)
                fresh = gate.succeeded > arrived  # this request's own fetch, or a later one's
                return self.found(slug, repo, share, sha, fresh=fresh)
            finally:
                gate.lock.release()
        finally:
            with self.gates_lock:
                del gate.pending[sha]
                self.pending_tips -= 1
                if not (gate.pending or gate.pins) and not repo.exists():
                    self.gates.pop(slug, None)

    def found(self, slug: str, repo: Path, share: Path, sha: str, *, fresh: bool) -> Path | None:
        """Where `sha` is served from, under its gate: the mirror for a turn; the share store
        for a share, which takes it from the mirror first, but only when `fresh`, after a fetch
        that began after the request and succeeded, so that the share is on GitHub now. Then
        too, each live link whose fetched ref names the share moves to it (`move_live`, #1112).
        None when `fresh`, or when GitHub doesn't have the repository; else `FetchBusy`: nothing
        says that GitHub doesn't have the commit (#2022)."""
        if sha in self.revoked(share):  # before a turn that names it (Codex round 1 on #1332)
            return None
        if self.known_tip(repo, sha):
            return repo
        if fresh:
            self.move_live(slug, repo, share, sha)
        if sha in self.share_refs(share) or (fresh and self.adopt(slug, repo, share, sha)):
            return share
        if not fresh and not self.failed_fetch.get(slug):
            raise FetchBusy("no fetch of the repository now")
        return None

    def move_live(self, name: str, repo: Path, share: Path, sha: str) -> None:
        """At a share's open, under its gate after a fresh fetch (#1112): each live link whose
        ref, as just fetched, names the share, moved to it (`take_live`, which takes the share
        first), with one lookup of the repository for them all. A share is opened before the
        store holds it (`prepare`) only by whoever knows its new commit: its owner, whose
        `zab share --live` pushes the live ref, then opens the share. So a move needs no request
        that a holder of the link can make, and no budget that one can spend. `FetchBusy` when
        the repository's ID can't be read now: the open answers 503, and its retry, the share
        not taken yet, fetches and moves again."""
        revoked = self.revoked(share)
        tokens = [
            token
            for token, (_, target) in sorted(self.live_refs(repo).items())
            if target == sha and token not in revoked
        ]
        if not tokens or sha not in self.share_refs(repo):
            return
        api = self.api()
        state, ident, _ = self.lookup_repo(api, name) if api else (UNKNOWN, None, "")
        if state == MISSING:
            return  # gone since its fetch
        if state != EXISTS or ident is None:
            raise FetchBusy("the repository's GitHub ID can't be read now")
        for token in tokens:
            self.take_live(name, token, ident=ident)

    def adopt(
        self, slug: str, repo: Path, share: Path, sha: str, *, ident: int | None = None,
        token: str = "",
    ) -> bool:  # fmt: skip
        """The share `sha`, a tip of the mirror's `refs/zab/shares/*`, copied into the share
        store (#710), under `refs/zab/shares/<sha>`: so a share of a repository made again under
        the name, under the same name, takes nothing from one kept (Codex round 1 on #740); its
        names on GitHub are kept beside it. The caller holds the repository's gate, after a
        fetch that began after its request, so the share is on GitHub now. A share is taken only
        with its repository's GitHub ID, looked up first and recorded, with its names, before
        its ref is installed, so that every share kept can be revoked (`check_shares`; the
        reviewer on #740): without one (no token, no answer, a rate limit) it is `FetchBusy`, a
        503, which `zab share`'s first opening retries. A share revoked is never taken again,
        nor one for a live link `token` revoked (`take_live`'s): both are read under the store's
        lock, so a deployer's `unshare` of a recorded link just before is never undone (Codex
        round 6 on #1309, #1287 item 12). `ident`: the ID a caller under the same gate looked
        up just now (`move_live`). `FetchBusy` too without room for the copy (`room_for_share`)."""
        refs = self.share_refs(repo).get(sha)
        if not refs:
            return False
        if ident is None:
            api = self.api()
            state, ident, _ = self.lookup_repo(api, slug) if api else (UNKNOWN, None, "")
            if state == MISSING:
                return False  # gone since its fetch
            if state != EXISTS or ident is None:
                raise FetchBusy("the repository's GitHub ID can't be read now")
        self.room_for_share(slug)
        share.mkdir(parents=True, exist_ok=True)
        with self.store_lock(share):  # a deployer's `unshare` may run its gc meanwhile
            if sha in (revoked := self.revoked(share)) or token in revoked:
                return False
            if not (share / "HEAD").exists():
                self.git(share, "init", "--bare", "--template=")
            self.sweep_locks(share)
            names = " ".join(r.removeprefix(SHARE_REFS) for r in refs)
            self.record(share, SHARE_NAMES, {sha: names})  # raises, and nothing is taken
            self.record_ids(share, {sha: ident})
            mapped = f"+{refs[0]}:{SHARE_REFS}{sha}"
            only = ["--no-tags", "--no-write-fetch-head"]
            if not self.whole(share):  # nor the gc that git runs by itself after a fetch
                only.append("--no-auto-gc")
            try:
                self.git(share, "fetch", *only, str(repo), mapped, local=True)
            finally:  # a cut copy's, which could fill the disk; and a killed service's, before it
                self.sweep_partial(share)
        return sha in self.share_refs(share)

    def sweep_locks(self, share: Path, *only: Path) -> None:
        """A store's git locks left by a killed service, as a mirror's: older than 35 seconds,
        while the caller holds `store_lock`, so no live writer's. `adopt` sweeps them all;
        `take_live`, for a share held already, which skips `adopt` (Codex round 1 on #1282),
        only the lock of the ref it writes (`only`; round 3: not a walk of the whole store for
        each link at each hourly check)."""
        for lock in only or share.rglob("*.lock"):
            with suppress(FileNotFoundError):
                if time.time() - lock.stat().st_mtime > 35:
                    lock.unlink(missing_ok=True)

    def read(
        self, slug: str, sha: str, path: str, repo: Path | None = None
    ) -> tuple[bytes, str, bool] | None:
        """Read a tip admitted by prepare(), from where it said, while the caller holds a body
        slot."""
        repo = repo if repo is not None else self.cache / f"{slug.lower()}.git"
        sha = sha.lower()
        entry = self.lookup(repo, sha, path)
        if entry is None:
            return None
        if entry.kind == "tree":
            rows = []
            base = f"/{slug}/{sha}/"
            if path:
                parent = path.rpartition("/")[0]
                parent_url = base + (quote(parent) + "/" if parent else "")
                rows.append(f'<li><a href="{parent_url}">../</a></li>')
            for child in entries(self.git(repo, "ls-tree", "-l", "-z", entry.sha)):
                child_path = f"{path}/{child.name}" if path else child.name
                if not allowed(
                    child_path + "/x" if child.kind == "tree" else child_path
                ) or child.mode not in ("040000", "100644", "100755"):
                    continue
                suffix = "/" if child.kind == "tree" else ""
                url = base + quote(child_path, safe="/") + suffix
                rows.append(f'<li><a href="{url}">{html.escape(child.name)}{suffix}</a></li>')
            title = html.escape(path or slug)
            page = (
                f'<!doctype html><meta charset="utf-8"><title>{title}</title>'
                f"<ul>{''.join(rows)}</ul>"
            )
            return page.encode(), "text/html; charset=utf-8", True
        if not allowed(path) or entry.mode not in ("100644", "100755") or entry.size > MAX_BLOB:
            return None
        data = self.git(repo, "cat-file", "blob", entry.sha)
        return data, content_type(path, data), False

    # ------------------------------------------------- deleted and transferred repositories (#714)

    def mirrors(self) -> list[str]:
        """The repositories mirrored here, by their lowercase names."""
        names = (path.name.removesuffix(".git") for path in self.cache.glob("*.git"))
        return sorted(name for name in names if SLUG.fullmatch(name) and name == name.lower())

    def lookup_repo(self, api: GitHubAPI, name: str) -> tuple[str, int | None, str]:
        """`EXISTS` with its ID and its name now (another one when it was renamed within
        `org`) when the token reads `org/name`; `MISSING` for a 404, or a redirect to a
        repository outside `org` (moved out of reach, or readable at its new owner's);
        `UNKNOWN` for anything else: no answer, a 401 or 403 (a bad token), a 5xx, a rate
        limit, a 200 without its owner's login, or no organization to look in."""
        if not self.org:
            return UNKNOWN, None, ""
        try:
            status, body = api.get(f"/repos/{self.org}/{quote(name, safe='')}")
        except (OSError, http.client.HTTPException, ValueError):
            return UNKNOWN, None, ""
        if status == 404:
            return MISSING, None, ""
        if status != 200 or not isinstance(body, dict) or type(body.get("id")) is not int:
            return UNKNOWN, None, ""
        owner = body.get("owner")
        login = owner.get("login") if isinstance(owner, dict) else None
        if not isinstance(login, str) or not login:
            return UNKNOWN, None, ""
        if login.casefold() != self.org.casefold():
            return MISSING, None, ""
        return EXISTS, body["id"], str(body.get("name") or name)

    def reads_another(self, api: GitHubAPI, missing: set[str]) -> set[str] | None:
        """The private repositories of `org` that the token lists, when it also reads one of
        them, not in `missing`, afresh: so a 404 isn't a token that reads nothing private
        (an expired approval, a token of another owner). None otherwise, and without an
        organization. Every page of the listing is read, up to `LISTING_PAGES` of 100: a page
        that fails, or more, is None."""
        if not self.org:
            return None
        listed: set[str] = set()
        for page in range(1, LISTING_PAGES + 1):
            try:
                path = f"/orgs/{self.org}/repos?type=private&per_page=100&page={page}"
                status, body = api.get(path)
            except (OSError, http.client.HTTPException, ValueError):
                return None
            if status != 200 or not isinstance(body, list):
                return None
            listed |= {
                str(repo.get("name", "")).lower()
                for repo in body
                if isinstance(repo, dict) and repo.get("private") is True
            }
            if len(body) < 100:
                break
        else:
            return None
        other = sorted(listed - missing)
        if not other or self.lookup_repo(api, other[0])[0] != EXISTS:
            return None
        return listed

    def replaced(self, name: str, ident: int, now: str = "") -> bool:
        """Whether the repository called `name` has another ID than the one its mirror
        recorded: a new repository took the name of the one mirrored. A mirror without an ID
        yet (made before this check, or by a request since the last) may hold a repository
        deleted since, whose name a new one took (Codex round 1 on #733): it is fetched first,
        which prunes its turn refs to the repository found now, and its ID recorded only once
        that fetch succeeded. The fetch is from `now`, the repository's name on GitHub, which
        GitHub's redirect from `name` gave, since the server's git doesn't follow one: so a
        repository made again and then renamed is pruned to as well (Codex round 2)."""
        path = self.cache / f"{name}.git" / ID_FILE
        try:
            known = path.read_text().strip()
        except FileNotFoundError:
            if self.refresh(name, now):
                with suppress(OSError):
                    temporary = path.with_name(ID_FILE + ".new")
                    temporary.write_text(f"{ident}\n")
                    temporary.replace(path)
            return False
        except (OSError, UnicodeDecodeError):
            return False
        return known != str(ident)

    def refresh(self, name: str, source: str = "", then: Any = None, *, make: bool = False) -> bool:
        """`name`'s mirror fetched now for an hourly check, from `source` on GitHub (`fetch_now`),
        under its gate and a fetch slot, as a request's fetch is, but cut off after `GIT_LIMIT`,
        since the other repositories wait (#2022): True when it was, and then `then()` called,
        still under the gate (#1109: a live link taken from the fresh mirror). Requests waiting
        for that gate take this fetch for theirs. Only a mirror there is, unless `make`
        (`sync_live`, #1287); a mirror made whose fetch fails is removed again, as `fetch`'s. The
        gate is pinned from its lookup to its release, as a finish pins it (Codex round 1 on
        #1309): without a mirror, a request's cleanup would otherwise drop it meanwhile, and a
        request's fetch under a new gate could make the same mirror at once."""
        if source and not SLUG.fullmatch(source):
            return False
        with self.gates_lock:
            gate = self.gates.setdefault(name, FetchGate())
            gate.pins += 1
        repo = self.cache / f"{name}.git"
        try:
            if not gate.lock.acquire(timeout=35):
                return False
            try:
                # a folder without HEAD too: a stop cut its making short (Codex round 2 on #1309)
                if make and not (repo / "HEAD").exists():
                    # a request's fetch, within the new mirrors' budget, which removes a mirror
                    # it made whose fetch failed (Codex round 6 on #1309, #1287 item 13); a folder
                    # a stop left without HEAD goes first, so that it counts as new (round 2 on
                    # #1332), and one that can't be removed makes nothing (round 3)
                    try:
                        shutil.rmtree(repo)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        return False
                    asked = time.monotonic()
                    try:
                        self.fetch(name, repo, gate, source, check=True)
                    except (OSError, subprocess.TimeoutExpired):
                        return False
                    if gate.succeeded < asked:  # deferred, past a limit: the next check's
                        return False
                else:
                    if not (repo / "HEAD").exists() or not self.fetch_capacity.acquire(timeout=35):
                        return False
                    try:
                        gate.started = time.monotonic()
                        self.fetch_now(name, repo, source, check=True)
                        gate.succeeded = gate.started
                    except (OSError, subprocess.TimeoutExpired):
                        return False
                    finally:
                        self.fetch_capacity.release()
                if then is not None:
                    then()
                return True
            finally:
                gate.lock.release()
        finally:
            with self.gates_lock:
                gate.pins -= 1
                if (
                    not (gate.pending or gate.pins)
                    and self.gates.get(name) is gate
                    and not repo.exists()
                ):
                    self.gates.pop(name, None)

    def check(self, api: GitHubAPI) -> dict[str, list[str]]:
        """Each mirror's repository looked up on GitHub (#714), and the mirrors of those gone
        removed. Gone means: not found (`MISSING`); then the token lists the organization's
        private repositories and reads another of them; then not found again. A repository
        that its listing shows is not gone, and neither is any repository while the token reads
        nothing, so no failure, outage or bad token removes a mirror: those answer `UNKNOWN`,
        or leave the token reading nothing. More than `GONE_AT_ONCE` at once, or a quarter of
        the mirrors, and none is removed. A repository found under another ID is gone too: a
        new one has its name. Returns what it found, by state, and the mirrors removed."""
        found: dict[str, list[str]] = {EXISTS: [], MISSING: [], UNKNOWN: [], "removed": []}
        names = self.mirrors()
        for name in names:
            state, ident, now = self.lookup_repo(api, name)
            found[state].append(name)
            if ident is not None and self.replaced(name, ident, now):
                if self.remove(name, "another repository has its name"):
                    found["removed"].append(name)
        missing, gone, note = found[MISSING], [], ""
        if missing:
            listed = self.reads_another(api, set(missing))
            if listed is None:
                note = (
                    "; the token reads no other private repository: none removed, kept "
                    + ", ".join(missing)
                )
            else:
                gone = [n for n in missing if n not in listed]
                gone = [n for n in gone if self.lookup_repo(api, n)[0] == MISSING]
                if len(gone) > max(GONE_AT_ONCE, len(names) // 4):
                    # named, so that a deployer can check each on GitHub and purge it (#714)
                    note = (
                        f"; {len(gone)} gone at once: none removed, kept {', '.join(gone)} "
                        "(check the token, then purge by hand those deleted)"
                    )
                    gone = []
        for name in gone:
            if self.remove(name, "deleted or transferred"):
                found["removed"].append(name)
        logging.getLogger("zab.files").warning(
            "gone check: %d mirrors, %d exist, %d not found, %d unknown; removed %s%s",
            len(names),
            len(found[EXISTS]),
            len(missing),
            len(found[UNKNOWN]),
            ", ".join(found["removed"]) or "none",
            note,
        )
        return found

    def remove(self, name: str, why: str) -> bool:
        """Remove `name`'s mirror, under its fetch lock: a later request for it fetches again,
        and gets a 404 unless GitHub has the repository. False when there was none."""
        name = name.lower()
        if not SLUG.fullmatch(name):
            return False
        with self.gates_lock:
            gate = self.gates.setdefault(name, FetchGate())
        if not gate.lock.acquire(timeout=35):
            logging.getLogger("zab.files").warning("mirror kept repo=%s: its fetch is busy", name)
            return False
        repo = self.cache / f"{name}.git"
        try:
            if not repo.exists():
                return False
            trash = repo.with_name(repo.name + ".gone")
            shutil.rmtree(trash, ignore_errors=True)
            try:
                repo.rename(trash)  # readers lose it at once; its contents go after
            except OSError:
                trash = repo
            shutil.rmtree(trash, ignore_errors=True)
            with self.history_lock:
                self.last_fetch.pop(name, None)
                self.failed_fetch.pop(name, None)
                self.failing.pop(name, None)
        finally:
            gate.lock.release()
            with self.gates_lock:
                if (
                    not (gate.pending or gate.pins)
                    and self.gates.get(name) is gate
                    and not repo.exists()
                ):
                    self.gates.pop(name, None)
        logging.getLogger("zab.files").warning("mirror removed repo=%s: %s", name, why)
        return True

    # ------------------------------------------------------------------- share links (#710)

    def stores(self) -> list[str]:
        """The repositories with a share store here, by their lowercase names."""
        names = (path.name.removesuffix(".git") for path in self.shares.glob("*.git"))
        return sorted(name for name in names if SLUG.fullmatch(name) and name == name.lower())

    @contextmanager
    def store_lock(self, share: Path, *, wait: float | None = None) -> Iterator[None]:
        """The store's lock between processes (`flock` on `STORE_LOCK`), around what writes its
        objects or refs: an adoption's fetch, and a revocation with its gc, which could otherwise
        prune the objects of a fetch that hasn't installed its ref yet (Codex round 3 on #740).
        The repository's gate already orders them within the service. `FetchBusy` after `wait`
        seconds, `store_wait` unless given."""
        fd = os.open(share / STORE_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            deadline = time.monotonic() + (self.store_wait if wait is None else wait)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise FetchBusy("share store busy") from None
                    time.sleep(0.05)
            yield
        finally:
            os.close(fd)  # which releases the lock

    def recorded(self, share: Path, kind: str, *, strict: bool = False) -> dict[str, str]:
        """A store's `SHARE_IDS` or `SHARE_NAMES`: commit → its value. One that can't be read is
        none; for `record`, `strict`, which would write over it, `NotRecorded` (#1606)."""
        try:
            text = (share / kind).read_text(encoding="ascii")
        except (OSError, UnicodeDecodeError) as exc:
            if strict and not isinstance(exc, FileNotFoundError):
                raise NotRecorded from exc
            return {}
        pairs = (line.split(" ", 1) for line in text.splitlines())
        return {p[0]: p[1] for p in pairs if len(p) == 2 and KEY.fullmatch(p[0])}

    def record(self, share: Path, kind: str, values: dict[str, str]) -> None:
        """`values` merged into a store's `kind` file, under `meta_lock` (Codex round 1 on
        #740: the adoption and the check may record at once), through a temporary file of its
        own. One that a kill left goes at the next write (#1606): only the service records, no
        command does, so `meta_lock`'s holder is their only writer."""
        with self.meta_lock:
            merged = {**self.recorded(share, kind, strict=True), **values}
            for left in share.glob(f"{kind}-new.*"):
                with suppress(OSError):
                    left.unlink()
            handle, temporary = tempfile.mkstemp(dir=share, prefix=f"{kind}-new.")
            with os.fdopen(handle, "w", encoding="ascii") as out:
                out.write("".join(f"{sha} {v}\n" for sha, v in sorted(merged.items())))
            os.replace(temporary, share / kind)

    def share_ids(self, share: Path, *, strict: bool = False) -> dict[str, int]:
        """Each share's repository ID, as recorded when it was taken; `strict` as `recorded`'s."""
        found = self.recorded(share, SHARE_IDS, strict=strict)
        return {s: int(v) for s, v in found.items() if v.isdigit()}

    def record_ids(self, share: Path, ids: dict[str, int]) -> None:
        self.record(share, SHARE_IDS, {sha: str(ident) for sha, ident in ids.items()})

    def revoked(self, share: Path) -> set[str]:
        """A store's `REVOKED`: its words, split at whitespace as before (Codex round 1 on
        #1608: two keys on one line both count), each a key by itself (#1608). A word that is
        no key, one cut short by an append before #1608 or with a byte that is no ASCII, is one
        that no commit or token equals: it revokes nothing, and every other word still counts.
        It is kept in the set, not matched with `KEY` here, which would make this read, on every
        request, about five times as slow; `record_revoked` leaves it out. No record is none
        revoked; one that can't be read is `Unreadable` (#1606 item 23), said in the log once for
        each cause, and once when it reads again."""
        name = share.name.removesuffix(".git")
        try:
            words = self.read_revoked(share)[1]
        except OSError as exc:
            why = exc.strerror or type(exc).__name__
            with self.told_lock:
                said = self.unreadable.get(name)
                if said is None and len(self.unreadable) >= UNREADABLE_MAX:
                    said = why  # refused all the same, and neither remembered nor said
                else:
                    self.unreadable[name] = why
            if said != why:
                logging.getLogger("zab.files").warning(
                    "record of revocations unreadable repo=%s: %s: its links answer 503 until it "
                    "can be read",
                    name,
                    why,
                )
            raise Unreadable(why) from exc
        if name in self.unreadable:
            with self.told_lock:
                said = self.unreadable.pop(name, None)
            if said:
                logging.getLogger("zab.files").warning(
                    "record of revocations read again repo=%s: its links are served", name
                )
        return set(words)

    def read_revoked(self, share: Path) -> tuple[int | None, list[str]]:
        """A store's `REVOKED`, for its readers and its writer alike: its mode and its words; None
        and none when there is no such file. `OSError` for one that is there and can't be read: no
        permission, an I/O error, a link that leads nowhere, anything but a plain file, which is
        opened without waiting, since a FIFO's open would wait for good."""
        path = share / REVOKED
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except FileNotFoundError:
            if path.is_symlink():
                raise
            return None, []
        try:
            status = os.fstat(fd)
            if not stat.S_ISREG(status.st_mode):
                raise OSError(errno.EINVAL, "Not a plain file")
            with open(fd, "rb", closefd=False) as record:
                words = record.read().decode("ascii", "replace").split()
        finally:
            os.close(fd)
        return stat.S_IMODE(status.st_mode), words

    def record_revoked(self, share: Path, keys: list[str]) -> None:
        """`keys` added to a store's `REVOKED` (#1608), the caller holding the store's lock as
        the store's owner (`main` checks it): the record's keys and these written whole to
        a temporary file of its own, which is then renamed over the record, so that no reader
        and no later writer sees a line cut short. The record renamed into place is its writer's.
        Each key is a line of its own; a word that is no key (`revoked`) is left out. The record
        keeps its mode; a new one is made as `record` makes the store's other files. `OSError`
        when the record can't be read, never taken for an empty one, or can't be written: the
        record is then as it was, and the temporary file is gone. Then one
        `os.sync()` (#1606 item 20) asks that the rename be written too, and the entry of a store
        just made, before the caller answers. It reports no failure: a disk that fails just then
        is in the kernel's log alone. A temporary file that a kill left before its rename goes at
        the next write (item 22): the lock's holder is their only writer."""
        path = share / REVOKED
        mode, words = self.read_revoked(share)
        merged = dict.fromkeys([word for word in words if KEY.fullmatch(word)] + keys)
        for left in share.glob(f"{REVOKED_NEW}*"):
            with suppress(OSError):
                left.unlink()
        handle, temporary = tempfile.mkstemp(dir=share, prefix=REVOKED_NEW)
        try:
            with os.fdopen(handle, "w", encoding="ascii") as out:
                if mode is not None:
                    os.fchmod(out.fileno(), mode)
                out.write("".join(f"{key}\n" for key in merged))
                out.flush()
                os.fsync(out.fileno())  # whole on disk before it replaces the record
            os.replace(temporary, path)
        except BaseException:
            with suppress(OSError):
                os.unlink(temporary)
            raise
        os.sync()

    def remote_shares(self, name: str) -> set[tuple[str, str]]:
        """`org/name`'s `refs/zab/shares/*` and `refs/zab/live/*` (#1109) on GitHub, as (ref,
        sha); raises on any failure. git lists every ref, which the REST API may page."""
        listed = self.git(
            self.cache, "ls-remote", "--refs", self.remote(name), SHARE_REFS + "*", LIVE_REFS + "*"
        )
        pairs = (line.split("\t") for line in listed.decode("ascii", "replace").splitlines())
        # the pattern matches a ref's tail: only `refs/zab/shares/…` itself is a share
        return {
            (ref, sha)
            for sha, ref in (p for p in pairs if len(p) == 2)
            if ref.startswith((SHARE_REFS, LIVE_REFS))
        }

    def lookup_id(self, api: GitHubAPI, ident: int) -> tuple[str, str]:
        """The repository with GitHub ID `ident` (`GET /repositories/<id>`, which follows a
        rename and never names a new repository that took the name): `EXISTS` with its name
        now when it is `org`'s; `MISSING` for a 404 or another owner's; else `UNKNOWN`, as
        `lookup_repo`."""
        if not self.org:
            return UNKNOWN, ""
        try:
            status, body = api.get(f"/repositories/{int(ident)}")
        except (OSError, http.client.HTTPException, ValueError):
            return UNKNOWN, ""
        if status == 404:
            return MISSING, ""
        if status != 200 or not isinstance(body, dict) or body.get("id") != ident:
            return UNKNOWN, ""
        owner = body.get("owner")
        login = owner.get("login") if isinstance(owner, dict) else None
        if not isinstance(login, str) or not login:
            return UNKNOWN, ""
        if login.casefold() != self.org.casefold():
            return MISSING, ""
        now = body.get("name")
        return (EXISTS, now) if isinstance(now, str) and SLUG.fullmatch(now) else (UNKNOWN, "")

    def check_shares(
        self, api: GitHubAPI, name: str, *, strict: bool = False, of: str = "",
        unread: list[str] | None = None,
    ) -> list[str]:  # fmt: skip
        """The shares of `name` whose ref is gone from GitHub, revoked (#710): each looked up by
        the GitHub ID recorded when it was taken (`lookup_id`, the reviewer on #740), so a
        renamed repository is followed and a new one under the name is another. With `of`, a
        recheck's share or token, those of its repository alone (#1219): every version of a live
        link at once, and no other repository's lookup that fails holds it up (Codex round 1 on
        #1280). No share ref on GitHub at its commit, in a repository that exists, revokes it.
        Its repository gone revokes nothing; nor does a failure, or with `strict` (the recheck),
        a failure that leaves the share undecided is `FetchBusy`. Live links (#1109) likewise,
        by their token: no `refs/zab/live/<name>/<token>` on GitHub revokes one. Returns the
        shares and links revoked; with `strict`, `FetchBusy` after them while a ref of the store
        can't be read, since what it names wasn't checked (Codex round 1 on #1743). `unread`: the
        hourly check's, which gets `name` when its IDs can't be read or lack a share's, never
        revoked here then (#1606); from the one read that decides (Codex round 4 on #1764)."""
        share = self.shares / f"{name}.git"
        links, shares = self.live_store(share), self.share_refs(share)
        held, ids, why = [*shares, *links], {}, ""
        try:  # after the refs, since `adopt` records a share's ID before its ref
            ids = self.share_ids(share, strict=True)
            if any(sha not in ids for sha in shares):
                why = "a share without its ID"
        except NotRecorded as exc:
            why = getattr(exc.__cause__, "strerror", None) or type(exc.__cause__).__name__
        if why and unread is not None:
            unread.append(f"{name} ({SHARE_IDS}: {why})")
        for token, target in links.items():  # a link whose ID a rollback dropped: its share's
            if token not in ids and target in ids:  # (Codex round 3 after the review of #1110)
                ids[token] = ids[target]
        if of and of not in ids:  # its ID and its share's both lost (a rollback's): undecided
            if strict:  # (Codex round 3 on #1280: never a "kept" that checked nothing)
                raise FetchBusy("the link's repository can't be told")
            return []
        by_repo: dict[int, list[str]] = {}
        for sha in held:  # a share without an ID is never taken (`adopt`)
            if sha in ids and (not of or ids[sha] == ids.get(of)):
                by_repo.setdefault(ids[sha], []).append(sha)
        gone = []
        for ident, shas in sorted(by_repo.items()):
            state, now = self.lookup_id(api, ident)
            if state == MISSING:
                continue  # its repository is gone: a gone repository revokes nothing
            try:
                if state != EXISTS:
                    raise FetchBusy("GitHub didn't say whether the repository exists")
                listed = set()
                for ref, sha in self.remote_shares(now.lower()):
                    if live := LIVE_REF.fullmatch(ref):
                        listed.add(live[2])  # a live link, by its token
                    elif ref.startswith(SHARE_REFS):
                        listed.add(sha)
            except (FetchBusy, OSError, subprocess.TimeoutExpired):
                if strict:
                    raise FetchBusy("the share can't be checked with GitHub now") from None
                continue
            gone += [sha for sha in shas if sha not in listed]  # under any name
        try:
            done = self.unshare_all(name, gone, "its ref is gone from GitHub") if gone else []
            if strict:
                self.unknown(share)
            return done
        except FetchBusy as exc:  # the hourly check tries again; the recheck answers 503
            if strict:
                raise
            logging.getLogger("zab.files").warning(
                "share check: %d of repo=%s not revoked: %s; the next check tries again",
                len(gone),
                name,
                exc,
            )
            return []

    def check_all_shares(self, api: GitHubAPI) -> dict[str, list[str]]:
        """`check_shares` for every store: within an hour of a ref's deletion, its share goes."""
        out, holding, unread = {}, 0, []
        try:  # `stores` takes a directory that can't be listed for an empty one (#1606)
            os.listdir(self.shares)
        except FileNotFoundError:  # no share taken yet
            pass
        except OSError as exc:
            unread.append(f"every repository (their directory: {exc.strerror})")
        for name in self.stores():
            try:
                self.revoked(self.shares / f"{name}.git")
            except Unreadable:  # nothing of it is served, nor can a revocation be recorded
                unread.append(name)
                continue
            try:  # one whose lock the service can't open, say (#1606 item 21)
                if revoked := self.check_shares(api, name, unread=unread):
                    out[name] = revoked
            except Exception as exc:  # one repository never stops the rest
                logging.getLogger("zab.files").warning(
                    "share check failed repo=%s: %s", name, type(exc).__name__
                )
            try:
                self.clear_revoked(name)
            except Exception as exc:  # one repository never stops the rest
                logging.getLogger("zab.files").warning(
                    "revoked refs check failed repo=%s: %s", name, type(exc).__name__
                )
            try:
                self.sync_live(name)  # a move that `zab share` didn't announce (#1109)
            except Exception as exc:  # the review of #1110: one repository never stops the rest
                logging.getLogger("zab.files").warning(
                    "live check failed repo=%s: %s", name, type(exc).__name__
                )
            with suppress(OSError, subprocess.TimeoutExpired):  # not a record alone (item 16)
                share = self.shares / f"{name}.git"
                holding += bool(self.share_refs(share) or self.live_store(share))
        logging.getLogger("zab.files").warning(
            "share check: %d repositories with shares; revoked %d%s",
            holding,
            sum(len(v) for v in out.values()),
            f"; not checked, record unreadable: {', '.join(unread)}" if unread else "",
        )
        return out

    def unshare(
        self, name: str, sha: str, why: str, *, named: frozenset[str] = frozenset()
    ) -> bool:
        """Revoke one share at once: its refs deleted from the store, its objects pruned, and
        its commit recorded as revoked, so that no later fetch takes it again. False when the
        store held no such share; `FetchBusy` when its repository's gate or the store stays busy
        for `store_wait` seconds (Codex on #740: never a quiet False, which a recheck would
        report as kept). Never logs the commit, which is the link's capability. `sha` may be a
        live link's token (#1109), revoked the same way: its redirect stops at once. `named`:
        `unshare_all`'s."""
        return bool(self.unshare_all(name, [sha], why, named=named))

    def unshare_all(
        self, name: str, keys: list[str], why: str, *, named: frozenset[str] = frozenset()
    ) -> list[str]:
        """`unshare` of each of `keys`, under one hold of the gate and the store's lock, with
        one prune after them all (Codex round 3 on #1280: a sweep of a live link's versions ran
        a gc for each, each version served until its turn): those the store held, revoked, each
        recorded before any ref is deleted; `FetchBusy` when they can't be recorded. A key
        recorded revoked before is taken again, its ref deleted (`clear_revoked`, #1287); a link
        recorded but not held yet (`pending`) is recorded revoked, with no ref to delete; so is
        one of `named`, the live links that a deployer's `unshare` read in the mirror, which the
        store may know nothing of (#1386 item 1), the store made for the record when the
        repository has none, as `unshare_answers` makes it."""
        name = name.lower()
        keys = [key.lower() for key in keys if KEY.fullmatch(key.lower())]
        if not SLUG.fullmatch(name) or not keys:
            return []
        share, done, new, kept = self.shares / f"{name}.git", [], [], 0
        with self.gates_lock:
            gate = self.gates.setdefault(name, FetchGate())
        # a long fetch writes the mirror alone, and nothing is taken from it (`succeeded`): no
        # revocation waits for one (#2022). The store's lock orders it with whoever comes next, as
        # it does a deployer's `unshare`, in a process of its own
        deadline = time.monotonic() + self.store_wait
        while gated := self.long_fetch != name:  # asked again: a fetch may become long meanwhile
            if gate.lock.acquire(timeout=min(1.0, self.store_wait)):
                break
            if time.monotonic() >= deadline:
                raise FetchBusy("the repository's gate is busy")
        try:
            mirror = self.cache / f"{name}.git"
            # without HEAD, a pending link's store may be
            if not share.is_dir() and not (named and mirror.is_dir()):
                return []
            share.mkdir(parents=True, exist_ok=True)
            with self.store_lock(share):  # Codex round 3 on #740: the service's adoption
                links, held = self.live_store(share), self.share_refs(share)
                # (Codex round 2 on #1309)
                pending = self.pending(share) | named
                found = {}
                for key in dict.fromkeys(keys):
                    if LIVE_TOKEN.fullmatch(key):
                        found[key] = [LIVE_REFS + key] if key in links else []
                    else:
                        found[key] = held.get(key) or []
                done = [key for key, refs in found.items() if refs or key in pending]
                known = self.revoked(share)  # read once (Codex round 1 on #1309)
                new = [key for key in done if key not in known]
                # every one recorded first, which alone stops serving it (Codex round 4 on
                # #1280): a ref that then can't be deleted holds up no other
                try:
                    if new:
                        self.record_revoked(share, new)
                except OSError as exc:
                    raise NotRecorded from exc
                # a lock a killed process left, as an adoption sweeps one (#1287): a by-hand
                # `unshare` took it for done and left the share's files for good
                refs = [ref for key in done for ref in found[key]]
                # nothing deleted nor pruned: the hourly check does it once every ref can be read
                if refs and not self.whole(share):
                    kept, refs = len(refs), []
                # One that can't be removed: revoked all the same, its ref counted in `kept`
                with suppress(OSError):
                    self.sweep_locks(
                        share, share / "packed-refs.lock", *(share / f"{r}.lock" for r in refs)
                    )
                for ref in refs:
                    try:
                        self.git(share, "update-ref", "-d", ref)
                    except (OSError, subprocess.TimeoutExpired):
                        kept += 1  # the hourly check deletes it (`clear_revoked`)
                # their objects, no longer reachable, go; a failed gc leaves them, never served.
                # A live link's ref may be what still reached a share revoked before it (Codex
                # round 2 on #1110), so its deletion prunes too.
                if refs:
                    with suppress(OSError, subprocess.TimeoutExpired):
                        self.git(share, "gc", "--prune=now", "--quiet")
        finally:
            if gated:
                gate.lock.release()
        for _ in new:
            logging.getLogger("zab.files").warning("share revoked repo=%s: %s", name, why)
        if kept:
            logging.getLogger("zab.files").warning(
                "revoked refs kept repo=%s: %d not deleted; the hourly check tries again",
                name,
                kept,
            )
        return done

    def unshare_answers(self, name: str, commit: str | None, why: str) -> tuple[list[str], int]:
        """A deployer's revocation of answers' links (#1596): the answer whose snapshot is the
        commit `commit`, or, with None, every answer this host has fetched, the tips of the
        mirror's `refs/zab/turns/*`, each recorded in the share store's `zab-revoked`, which
        `locate` reads first for any commit. No ref is deleted: the turn refs stay, in the mirror
        and on GitHub, and every request for the commit answers 404. A commit the store holds, a
        share's or a live link's version, is no answer here: `unshare` revokes it. The tips are
        read once, in the same hold of the repository's gate and the store's lock as the
        record's write. The store is made for the record when the repository has none, as
        `adopt` makes it: a directory, with its lock. Returns the answers revoked, recorded now
        or before, and how many tips were left out as held; `FetchBusy` when the gate or the
        store stays busy for `store_wait` seconds or the record can't be read or written; what git
        raises when the mirror or the store can't be read, with nothing recorded. Never logs a
        commit."""
        name = name.lower()
        commit = None if commit is None else commit.lower()
        if not SLUG.fullmatch(name) or (commit is not None and not SHA.fullmatch(commit)):
            return [], 0
        repo, share, new = self.cache / f"{name}.git", self.shares / f"{name}.git", []

        def answers() -> Iterator[str]:
            """The tips now that are answers, `commit` alone when it is given: what a request
            serves (`made`), a commit of `COMMIT_MAX` bytes at most, never a tag or a tree
            pushed there by hand. Each is checked as it is asked for."""
            tips = {sha.lower() for sha, _ in self.refs(repo, TURNS)}
            return (s for s in (tips if commit is None else tips & {commit}) if self.fits(repo, s))

        with self.gates_lock:
            gate = self.gates.setdefault(name, FetchGate())
        if not gate.lock.acquire(timeout=self.store_wait):
            raise FetchBusy("the repository's gate is busy")
        try:
            if not (repo / "HEAD").exists():
                return [], 0  # never mirrored, or removed: no answer fetched
            # no store made for nothing (#1606 item 17): is there one answer?
            if not share.is_dir() and next(answers(), None) is None:
                return [], 0
            share.mkdir(parents=True, exist_ok=True)
            with self.store_lock(share):
                chosen = set(answers())  # the one read that counts
                held = chosen & {*self.share_refs(share), *self.live_store(share).values()}
                done = sorted(chosen - held)
                known = self.revoked(share)
                new = [sha for sha in done if sha not in known]
                try:
                    if new:
                        self.record_revoked(share, new)
                except OSError as exc:
                    raise NotRecorded from exc
        finally:
            gate.lock.release()
        for _ in new:
            logging.getLogger("zab.files").warning("answer revoked repo=%s: %s", name, why)
        return done, len(held)

    def whole(self, share: Path, *, packed: bool = True) -> bool:
        """Whether every directory and file of a store's refs can be read, asked before any gc
        (#1606): git takes a directory that can't be for an empty one, with no error, and its gc
        would delete the files of the shares whose refs are there; it leaves a ref whose file can't
        be out of what it lists (Codex round 2 on #1743). Walked as git walks them: into a link's
        directory, and past the two kinds of name that it never reads as a ref (round 6). One that
        can't be read is said in the log; one that isn't there holds none, but a link that leads
        nowhere is there. With `packed`, nor is `packed-refs` empty, which git never leaves without
        its header line: emptied, by a failing disk say, it is no refs to git, with no error."""
        errors: list[OSError] = []
        try:
            if packed and not (share / "packed-refs").stat().st_size:
                errors.append(OSError(errno.ENODATA, "packed-refs is empty"))
        except OSError as exc:
            errors.append(exc)
        for top, _, names in os.walk(share / "refs", onerror=errors.append, followlinks=True):
            for name in names:
                if name.startswith(".") or name.endswith(".lock"):
                    continue
                try:  # opened without waiting, since a FIFO's open would wait for good
                    with open(os.open(Path(top, name), os.O_RDONLY | os.O_NONBLOCK), "rb") as ref:
                        ref.read()
                except OSError as exc:
                    errors.append(exc)
        if failed := [
            exc
            for exc in errors
            if not isinstance(exc, FileNotFoundError) or os.path.islink(exc.filename)
        ]:
            logging.getLogger("zab.files").warning(
                "share refs unreadable repo=%s: %s: no file of a revoked link is deleted until "
                "they can be read",
                share.name.removesuffix(".git"),
                failed[0].strerror or type(failed[0]).__name__,
            )
        return not failed

    def unknown(self, share: Path, *, packed: bool = True) -> None:
        """None, a recheck's 404 for a key the store doesn't show, which `zab share` takes for a
        revocation; `FetchBusy`, its 503, while the store's refs can't all be read. Asked before a
        share's recheck answers 200 too."""
        if not self.whole(share, packed=packed):
            raise FetchBusy("the store's refs can't be read now")

    def lingering(self, name: str) -> list[str]:
        """The shares and live links of `name` recorded revoked whose refs the store still holds:
        never served, but their files stay on disk (#1287)."""
        share = self.shares / f"{name.lower()}.git"
        revoked = self.revoked(share)
        return [key for key in [*self.share_refs(share), *self.live_store(share)] if key in revoked]

    def clear_revoked(self, name: str) -> None:
        """The hourly check's (#1287): the refs left of shares and links recorded revoked,
        deleted again. A deletion that failed, the recheck's or a deployer's `unshare`, is
        otherwise retried only by a check that finds the ref gone from GitHub, which an
        organizer's revocation, its ref still there, never is (Codex round 5 on #1280)."""
        if left := self.lingering(name):
            self.unshare_all(name, left, "its ref deleted again")

    def recheck(self, name: str, sha: str) -> str | None:
        """`POST /_zab/recheck/<repo>/<sha>` (#710): the share checked with GitHub at once:
        "revoked" or "kept"; None when it is no share here. It lists the repository's refs first
        (`look`): a share whose ref is listed is "kept", with no API call and nothing of either
        budget spent, so that someone holding the link and asking every 10 seconds spends nothing
        that its owner's revocation needs (#1219). A ref gone is a revocation: every share and link
        of the repository checked by its ID (`check_shares`), on the revocations' budget. Refs
        that can't be listed, or the hour's listings spent, are checked so on the rechecks'
        budget. `FetchBusy` (a 503) past a limit, without a token, when GitHub doesn't say (the
        reviewer on #740: never "kept" for a share left undecided), or while a ref can't be read
        (`unknown`): try later."""
        if not SLUG.fullmatch(name) or not SHA.fullmatch(sha):
            return None
        name, sha = name.lower(), sha.lower()
        share = self.shares / f"{name}.git"
        # one recorded revoked whose ref a stale lock kept is none either, never a revocation
        # to spend again (Codex round 5 on #1280), as a revoked token's live recheck. The record
        # first, as there: a store whose directory can't be read may read as one without refs
        if sha in self.revoked(share):
            return None
        if sha not in self.share_refs(share):
            return self.unknown(share)
        try:
            pairs = self.look(name, sha)
        except Spent:  # every repository's listings: checked by its ID, on the rechecks' budget
            pairs = None
        if pairs is not None and any(r.startswith(SHARE_REFS) and s == sha for r, s in pairs):
            self.unknown(share)  # `zab share` takes a 200 for every share's (round 3 on #1743)
            return "kept"
        api = self.spend_recheck(name, sha, revocation=pairs is not None)
        return "revoked" if sha in self.check_shares(api, name, strict=True, of=sha) else "kept"

    def look(self, name: str, key: str) -> set[tuple[str, str]] | None:
        """The repository's share and live refs on GitHub (`remote_shares`) for a recheck of
        `key`: `key` once every `RECHECK_EVERY` seconds (`FetchBusy`), `LOOKS_PER_HOUR` in all
        and `LOOKS_PER_REPO_HOUR` for the repository (`Spent`); None when they can't be listed."""
        limits = ((LOOKS_PER_HOUR, 3600.0), (LOOKS_PER_REPO_HOUR, 3600.0))
        self.spend(name, key, self.looked, self.look_times, self.look_repo_times, limits)
        try:
            return self.remote_shares(name)
        except (OSError, subprocess.TimeoutExpired):
            return None

    def spend_recheck(self, name: str, key: str, *, revocation: bool = False) -> Any:
        """One check of `key` (a share's commit, or a live link's token) by its repository's ID,
        within the limits: each key once every `RECHECK_EVERY` seconds; for its repository and in
        all, `RECHECKS_PER_REPO_HOUR` and `RECHECKS_PER_HOUR`, or for a `revocation`, a listing
        that found the ref gone (#1219), `REVOCATIONS_PER_REPO_HOUR` and `REVOCATIONS_PER_HOUR`.
        The API client, or `FetchBusy`."""
        if revocation:
            limits = ((REVOCATIONS_PER_HOUR, 3600.0), (REVOCATIONS_PER_REPO_HOUR, 3600.0))
            spent = self.revoking, self.revocation_times, self.revocation_repo_times
        else:
            limits = ((RECHECKS_PER_HOUR, 3600.0), (RECHECKS_PER_REPO_HOUR, 3600.0))
            spent = self.rechecked, self.recheck_times, self.recheck_repo_times
        self.spend(name, key, *spent, limits)
        api = self.api()
        if api is None:
            raise FetchBusy("no token for the recheck")
        return api

    def spend(
        self, name: str, key: str, last: dict[tuple[str, str], float], times: deque[float],
        per_repo: dict[str, deque[float]], limits: tuple[tuple[int, float], tuple[int, float]],
    ) -> None:  # fmt: skip
        """One use of a limited request: `key` once every `RECHECK_EVERY` seconds, else
        `FetchBusy`; `limits` (in all, for the repository), each a count within its window, else
        `Spent`."""
        now = time.monotonic()
        (most, window), (repo_most, repo_window) = limits
        with self.recheck_lock:
            while times and now - times[0] >= window:
                times.popleft()
            mine = per_repo.setdefault(name, deque())
            while mine and now - mine[0] >= repo_window:
                mine.popleft()
            for old in [k for k, at in last.items() if now - at >= RECHECK_EVERY]:
                del last[old]
            for repo in [r for r, q in per_repo.items() if not q and r != name]:
                del per_repo[repo]
            if (name, key) in last:
                raise FetchBusy("recheck limit")
            if len(times) >= most or len(mine) >= repo_most:
                raise Spent("recheck limit")
            times.append(now)
            mine.append(now)
            last[(name, key)] = now

    # ------------------------------------------------------------- live share links (#1109)

    def live_target(self, name: str, token: str, path: str) -> str | None:
        """Where `GET /<repo>/live/<token>/<path>` redirects: the share the store's copy of the
        link names, while the store holds both and neither is revoked; else None, for an unknown
        token and a revoked one alike. It reads the store alone, never the mirror or GitHub, so
        no request for a token fetches, and its answer and its time say nothing about others."""
        if not SLUG.fullmatch(name) or not LIVE_TOKEN.fullmatch(token):
            return None
        share = self.shares / f"{name.lower()}.git"
        self.revoked(share)  # first: `Unreadable`, before git fails on the same directory
        sha = self.live_store(share).get(token)
        revoked, held = self.revoked(share), self.share_refs(share)
        if not allowed(path + "/x" if path else "") or sha is None or sha not in held:
            return None
        return None if token in revoked or sha in revoked else sha

    def take_live(
        self, name: str, token: str, *, ident: int | None = None, held_only: bool = False
    ) -> bool:
        """The live link `token`, as the mirror has it, into the store: its share taken first
        (`adopt`), then `refs/zab/live/<token>` pointed at it, with the link's name and its
        repository's ID. The repository is looked up on GitHub first, every time (Codex round 1
        on #1110: the IDs recorded with a kept share say nothing of the repository now under
        the name), and its ID must be the link's and the share's; the share must be a share of
        the mirror too, on GitHub now. A link revoked, or found in another repository (a new one
        under the name), or whose share can't be taken, stays as it was; `FetchBusy` when the
        repository's ID can't be read now, or without room for a share not held yet. The caller
        holds the repository's gate, after a fetch that began after the request and succeeded.
        True when the store's link names the mirror's share. `ident`: the repository's ID, looked
        up just now under the same gate (`move_live`), for a lookup of its own. `held_only`: only
        to a share the store holds already (`finish_live`), which only an opening takes."""
        repo, share = self.cache / f"{name}.git", self.shares / f"{name}.git"
        named = self.live_refs(repo).get(token)
        if named is None or token in self.revoked(share):
            return False
        label, sha = named
        if sha not in self.share_refs(repo):
            return False  # never a commit that isn't a share on GitHub now
        if held_only and sha not in self.share_refs(share):
            return False
        if ident is None:
            api = self.api()
            state, ident, _ = self.lookup_repo(api, name) if api else (UNKNOWN, None, "")
            if state == MISSING:
                return False
            if state != EXISTS or ident is None:
                raise FetchBusy("the repository's GitHub ID can't be read now")
        if sha not in self.share_refs(share):  # `adopt`'s, before the link is recorded
            self.room_for_share(name)
        if self.live_store(share).get(token) is None and token not in self.share_ids(share):
            # a link not held yet, recorded before its share is taken (Codex round 5 on #1282,
            # #1287): a move cut after that, the mirror that alone named the token discarded
            # since, is still finished (`pending`); with its name, for a deployer's `unshare`
            share.mkdir(parents=True, exist_ok=True)
            self.record(share, SHARE_NAMES, {token: label})
            self.record_ids(share, {token: ident})
        if sha not in self.share_refs(share) and not self.adopt(
            name, repo, share, sha, ident=ident, token=token
        ):
            return False
        ids = self.share_ids(share)
        # the link's own ID; for a link held without one (an older release's rollback dropped
        # it; Codex round 2 after the review of #1110), its current share's, else none: only a
        # link not held yet takes the repository's ID now
        held = self.live_store(share).get(token)
        owner = ids.get(token, ident if held is None else ids.get(held))
        if ids.get(sha) != ident or owner != ident:
            return False
        with self.store_lock(share):
            if token in self.revoked(share) or sha in self.revoked(share):
                return False
            # the link is what still reaches a share revoked before: it stays there until a prune
            # is safe, or nothing would delete that share's files (Codex round 1 on #1743); no
            # share at all may be one whose ref can't be read (round 2), but an emptied
            # `packed-refs` holds up no link without one: nothing would end that wait
            left = self.live_store(share).get(token)
            if left is None or left in self.revoked(share):
                self.unknown(share, packed=left is not None)
            self.record(share, SHARE_NAMES, {token: label})
            self.record_ids(share, {token: ident})
            # a restart's, cutting this before: never retried into for good
            self.sweep_locks(share, share / f"{LIVE_REFS}{token}.lock")
            self.git(share, "update-ref", LIVE_REFS + token, sha)
            if left in self.revoked(share):  # the link was what still reached it: prune it
                with suppress(OSError, subprocess.TimeoutExpired):
                    self.git(share, "gc", "--prune=now", "--quiet")
        return True

    def sync_live(self, name: str) -> None:
        """The hourly check's (#1109): the live links of `name` moved to where GitHub's refs name
        now, the mirror fetched, then each taken (`take_live`): those the store holds, and those
        only the mirror has, a first run's whose move failed (the review of #1110), less those
        revoked; the mirror made again for such a link the store recorded (`pending`, #1287). A
        link that can't be taken now stays where it was, and nothing is raised."""
        share, repo = self.shares / f"{name}.git", self.cache / f"{name}.git"
        pending = self.pending(share)
        if not self.live_store(share) and not self.live_refs(repo) and not pending:
            return

        def take() -> None:
            held = set(self.live_store(share)) | set(self.live_refs(repo))
            for token in sorted(held - self.revoked(share)):
                with suppress(FetchBusy):  # its repository's ID not readable now, or no room
                    self.take_live(name, token)
            # a recorded link whose ref GitHub no longer has, as this fetch shows, its run's
            # failed opening deleted: retired, as a held link whose ref is gone is revoked, so
            # that it costs no fetch an hour for good (Codex round 1 on #1309); only from a
            # mirror still there once read, never one a `purge` removed meanwhile (round 5)
            named = self.live_refs(repo)
            if (repo / "HEAD").exists() and (gone := self.pending(share) - set(named)):
                with suppress(FetchBusy, OSError), self.store_lock(share):
                    self.record_revoked(share, sorted(gone))

        self.refresh(name, then=take, make=bool(pending))

    def pending(self, share: Path) -> set[str]:
        """The live links of a store not held yet, nor revoked, whose IDs `take_live` recorded
        before taking their shares (#1287): each a move cut short, which only the mirror named."""
        tokens = {key for key in self.share_ids(share) if LIVE_TOKEN.fullmatch(key)}
        return tokens - set(self.live_store(share)) - self.revoked(share)

    def recheck_live(self, name: str, token: str) -> str | None:
        """`POST /_zab/recheck/<repo>/live/<token>` (#1109), which `zab share --live` asks after
        its share opened and `--revoke` after deleting the link. The owner's opening of the new
        share moved the link (`move_live`, #1112). It lists the repository's
        refs on GitHub (`look`: no API call), the token once every `RECHECK_EVERY` seconds and
        `LOOKS_PER_HOUR` in all, a 503 past either. While the link's ref is there: "live" when the
        store's link names the share the ref names; when it names another that the store holds
        already, a move cut short or put back after a failed opening, the move is finished
        (`finish_live`, #1219); else "kept" (that share not opened yet), and
        so when the store doesn't hold the link yet but GitHub's ref names a share (a first run's
        move that failed, which the hourly check takes, #1227). Once the ref is gone, which only
        the owner can make so, every share and live link of the repository is checked
        (`check_shares`), on the revocations' budget, so a revoked link and its shares stop at
        once: "revoked". So someone holding the link and asking every 10 seconds spends nothing
        that its owner's moves or revocations need. Refs that can't be listed (a renamed
        repository, whose redirect the server's git doesn't follow) are checked so on the
        rechecks' budget. None when neither the store, with its record of a link not held yet
        (`pending`, #1287), nor the mirror knows the token, and nothing is asked, or when only
        those do and GitHub no longer lists it; `FetchBusy` (a 503) past a limit, without a GitHub
        token, when GitHub doesn't say, and for None while a ref can't be read (`unknown`)."""
        if not SLUG.fullmatch(name) or not LIVE_TOKEN.fullmatch(token):
            return None
        name = name.lower()
        share, repo = self.shares / f"{name}.git", self.cache / f"{name}.git"
        revoked = self.revoked(share)
        if token in revoked:
            return None
        held = self.live_store(share).get(token)
        # the recorded IDs, which a link keeps from recorded (`pending`) to held: so a link the
        # hourly check takes between these reads is no 404 (Codex round 4 on #1309)
        if (
            held is None
            and token not in self.live_refs(repo)
            and token not in self.share_ids(share)
        ):
            return self.unknown(share)
        pairs = self.look(name, token)
        if pairs is None and held is None:  # not held: undecided, never a 404
            raise FetchBusy("the repository's refs can't be listed now")  # (Codex round 2, #1280)
        if pairs is not None:
            listed = {live[2]: sha for ref, sha in pairs if (live := LIVE_REF.fullmatch(ref))}
            shared = {sha for ref, sha in pairs if ref.startswith(SHARE_REFS)}
            # a share ref `take_live` follows, never a nested one (#1287, item 7)
            followed = {sha for ref, sha in pairs if SHARE_REF.fullmatch(ref)}
            target = listed.get(token)
            # a first run's too (Codex round 2 on #1282); never to a share recorded revoked whose
            # ref a failed deletion left, which `take_live` refuses after a fetch and a lookup,
            # at every recheck (round 6)
            if (
                target not in (None, held)
                and target in followed
                and target not in revoked
                and target in self.share_refs(share)
            ):
                return self.outcome(self.aside(lambda: self.finish_live(name, token)))
            if held is None:
                # a first run's link whose move failed, or one a server before #1112 opened, to a
                # share not taken yet: the hourly check takes it while its ref names a share, so
                # no revocation's 404, which the client takes for an organizer's (#1227); a ref at
                # a commit that is no share is never followed, and one gone from GitHub has
                # nothing to revoke
                return "kept" if target in shared else self.unknown(share)
            if target is not None:
                return "live" if target == held else "kept"
        api = self.spend_recheck(name, token, revocation=pairs is not None)
        if token in self.check_shares(api, name, strict=True, of=token):
            return "revoked"
        return "kept" if held is not None else None

    def finish_live(self, name: str, token: str) -> str:
        """The recheck's (#1219): the link moved to the share its ref names, one that the store
        holds already: a move that `take_live` cut short between the share and the link (a lock's
        timeout, a restart), or a live ref put back to a version held, as #1219's client half
        (#1284) does after an opening it didn't see succeed. A retried opening takes the held
        share without a move (`prepare`), so nothing else would finish it before the hourly
        check. Under the repository's gate, after
        a fresh fetch of the mirror (`fetch`), so that a listing taken before the owner pushed
        and opened a newer version never moves the link back; and only to a share held already
        (`take_live`'s `held_only`), which only the owner's opening takes, with the repository
        looked up as at any move. On the rechecks' budget, since a link that can't move (another
        repository under the name) is asked about again at each recheck. "live" when the link
        names the mirror's share then, "kept" when not; `FetchBusy` when it can't be done now, a
        git error's included, never the 404 that the client takes for a revocation (Codex round 1
        on #1282)."""
        if self.long_fetch == name:
            raise FetchBusy("the repository's long fetch is under way")
        self.spend_recheck(name, token)
        moved: list[bool] = []

        repo = self.cache / f"{name}.git"
        with self.gates_lock:  # pinned from its lookup to its release, so that no cleanup drops
            gate = self.gates.setdefault(name, FetchGate())  # it meanwhile for a request to make
            gate.pins += 1  # another (Codex rounds 4 and 5 on #1282)
        try:
            if not gate.lock.acquire(timeout=35):
                raise FetchBusy("the repository's gate is busy")
            try:
                asked = time.monotonic()
                # a request's fetch, which makes a mirror cleared since again (Codex round 3 on
                # #1282), within the same limits
                self.fetch(name, repo, gate)
                if gate.succeeded < asked:
                    raise FetchBusy("the repository can't be fetched now")
                try:
                    moved.append(self.take_live(name, token, held_only=True))
                except FetchBusy:
                    raise
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise FetchBusy("the move can't be finished now") from exc
            finally:
                gate.lock.release()
        finally:
            with self.gates_lock:
                gate.pins -= 1
                if (
                    not (gate.pending or gate.pins)
                    and self.gates.get(name) is gate
                    and not repo.exists()
                ):
                    self.gates.pop(name, None)
        return "live" if moved == [True] else "kept"

    def list_live(self, name: str) -> list[tuple[str, str, str]]:
        """A store's live links, for a deployer: (token, its name, the share it redirects to)."""
        share = self.shares / f"{name.lower()}.git"
        names = self.recorded(share, SHARE_NAMES)
        return [(t, names.get(t, "?"), sha) for t, sha in sorted(self.live_store(share).items())]

    def list_shares(self, name: str) -> list[tuple[str, str, str, list[str], list[str]]]:
        """A store's shares, for a deployer: (sha, date, link path, its names on GitHub, the
        paths shared); the date of a share made for a time with its end (#1595)."""
        share = self.shares / f"{name.lower()}.git"
        names, out = self.recorded(share, SHARE_NAMES), []
        for sha in sorted(self.share_refs(share)):
            fits = self.fits(share, sha)  # else read no further, as a request (`share_end`)
            date = f"(over {COMMIT_MAX >> 10} KiB, or not a commit: not read)"
            if fits:
                date = (
                    self.git(share, "log", "-1", "--no-walk", "--format=%cI", sha).decode().strip()
                )
            if (ends := self.share_end(share, sha)) is not None:
                # a commit's date is whatever its pusher wrote: past the year 9999, which
                # `datetime` refuses, said so (Codex round 4 on #1598: it stopped `shares`,
                # and `unshare` of every share of the repository)
                when = "after 9999-12-31T23:59:59+00:00"
                if ends <= LAST_EXPIRES:
                    when = datetime.datetime.fromtimestamp(ends, datetime.UTC).isoformat()
                date += f", ends {when}"
            message = b""
            if fits:
                message = self.git(share, "log", "-1", "--no-walk", "--format=%B", sha)
            text = message.decode("utf-8", "replace")
            paths = [line[6:] for line in text.splitlines() if line.startswith("Path: ")]
            out.append((sha, date, f"/{name.lower()}/{sha}/", names.get(sha, "?").split(), paths))
        return out


class Checker(threading.Thread):
    """`Store.check`, every `CHECK_INTERVAL` seconds from `CHECK_DELAY` after the start, with the
    token read afresh each time, so a rotated token (README §3) needs no restart."""

    def __init__(
        self, store: Store, *, delay: float = CHECK_DELAY, interval: float = CHECK_INTERVAL
    ) -> None:
        super().__init__(name="zab-files-check", daemon=True)
        self.store, self.delay, self.interval = store, delay, interval
        self.stopped = threading.Event()

    def run(self) -> None:
        wait = self.delay
        while not self.stopped.wait(wait):
            wait = self.interval
            token = read_token()
            if not token:
                logging.getLogger("zab.files").warning("gone check skipped: no token")
                continue
            for check in (self.store.check, self.store.check_all_shares):  # #714, #710
                try:
                    check(GitHubAPI(token))
                except Exception as exc:  # the next check tries again; serving goes on
                    logging.getLogger("zab.files").warning(
                        "%s failed: %s", check.__name__, type(exc).__name__
                    )


def replaced(maps: Path = Path("/proc/self/maps"), exe: Path = Path("/proc/self/exe")) -> list[str]:
    """The files this process runs that were replaced since it started, as needrestart's library
    check finds them: its interpreter, and each file it maps executable, which the kernel marks
    ` (deleted)` once an upgrade has renamed a new file over it. None when it can't tell."""
    found: list[str] = []
    with suppress(OSError):
        target = os.readlink(exe)
        if target.endswith(" (deleted)"):
            found.append(target.removesuffix(" (deleted)"))
    with suppress(OSError):
        for line in maps.read_text().splitlines():
            fields = line.split(maxsplit=5)
            if len(fields) < 6 or "x" not in fields[1] or fields[4] == "0":
                continue
            path = fields[5]
            if path.endswith(" (deleted)") and not any(p.search(path) for p in NOT_FILES):
                if (path := path.removesuffix(" (deleted)")) not in found:
                    found.append(path)
    return found


def updating(state: Path = UPDATE_STATE) -> bool:
    """Whether the update helper is under way: a switch or a rollback marked, or its status's
    phase that of a run in progress. A host without the helper has neither."""
    if any(os.path.lexists(state / name) for name in MARKERS):
        return True
    try:
        phase = json.loads((state / "status" / "status.json").read_text()).get("phase")
    except (OSError, ValueError, AttributeError):
        return False
    return phase in UPDATING


class Refresh(threading.Thread):
    """`replaced`, every `interval`; once a file is, at the first moment the helper isn't
    `updating`, the server's end (above): `code` becomes EX_TEMPFAIL, the server stops taking
    requests, and `main` waits for those in flight (`Server.drain`) before it returns."""

    def __init__(self, server: Server, *, interval: float = FRESH_INTERVAL,
                 state: Path = UPDATE_STATE, mark: Path | None = None) -> None:  # fmt: skip
        super().__init__(name="zab-files-refresh", daemon=True)
        self.server, self.interval, self.state, self.mark = server, interval, state, mark
        self.stopped, self.code, self.said = threading.Event(), 0, False

    def _last(self) -> tuple[float, set[str]]:
        """The last exit's time and files (`FRESH_MARK`); none when there is no mark."""
        try:
            found = json.loads(self.mark.read_text()) if self.mark else {}
            return float(found["at"]), {str(f) for f in found["files"]}
        except (OSError, ValueError, KeyError, TypeError):
            return 0.0, set()

    def run(self) -> None:
        while not self.stopped.wait(self.interval):
            at, before = self._last()
            found = replaced()
            again = time.time() - at < FRESH_AGAIN
            files = [f for f in found if not (again and f in before)]
            if found and not files and not self.said:  # within the hour: once, then quiet
                self.said = True
                logging.getLogger("zab.files").warning(
                    "library update: %s replaced again within an hour of a restart for it: "
                    "no restart for it before that hour is over",
                    found[0],
                )
            if not files or updating(self.state):
                continue
            logging.getLogger("zab.files").warning(
                "library update: %s was replaced since the start: the server restarts", files[0]
            )
            if self.mark is not None:
                with suppress(OSError):
                    new = self.mark.with_name(self.mark.name + ".new")
                    new.write_text(json.dumps({"at": time.time(), "files": found}))
                    os.replace(new, self.mark)
            self.code = EX_TEMPFAIL
            self.server.shutdown()
            return


#: The handlers at once (`Server.process_request`).
ADMISSIONS = 32


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address: tuple[str, int], store: Store) -> None:
        self.store = store
        self.capacity = threading.BoundedSemaphore(8)
        self.render_capacity = threading.BoundedSemaphore(RENDER_SLOTS)
        self.admission = threading.BoundedSemaphore(ADMISSIONS)
        self.admission_timeout = 35
        super().__init__(address, Handler)

    def process_request(self, request, client_address) -> None:
        # Wait before starting another thread; the listen backlog absorbs bursts.
        # Bound handlers to 32 and blob responses to eight under TasksMax=128.
        request.settimeout(40)
        if not self.admission.acquire(timeout=self.admission_timeout):
            logging.getLogger("zab.files").warning(
                "load shed status=503: handler admission timeout"
            )
            try:
                request.settimeout(1)
                request.sendall(
                    b"HTTP/1.0 503 Service Unavailable\r\n"
                    b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                )
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.admission.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.admission.release()

    def drain(self, seconds: float) -> bool:
        """Once it has stopped taking requests: until none is in flight, every admission taken
        back, `seconds` at most. Whether none is (#1186)."""
        deadline, taken = time.monotonic() + seconds, 0
        while taken < ADMISSIONS:
            if not self.admission.acquire(timeout=max(0.0, deadline - time.monotonic())):
                return False
            taken += 1
        return True


class Handler(BaseHTTPRequestHandler):
    server: Server
    #: The request's snapshot's end, or its share's made for a time (#1595), which bounds its
    #: caching; None for a share served until it is revoked.
    ends: float | None = None

    def log_message(self, format: str, *args: object) -> None:
        pass  # SHA URLs are capabilities. Do not put request paths in access logs.

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_POST(self) -> None:
        """Only `POST /_zab/recheck/<repo>/<sha>` (#710) and `…/<repo>/live/<token>` (#1109):
        never a request's body. A live recheck whose token is malformed is a 400, which tells a
        server with live links from one without (the end-to-end suite's probe)."""
        self.response_started = False
        try:
            target = urlsplit(self.path)
            parts = unquote(target.path, errors="strict").split("/")
            said, ours = None, not target.netloc and target.path.startswith(RECHECK_PREFIX)
            live = ours and len(parts) == 6 and parts[4] == "live"
            if live and not LIVE_TOKEN.fullmatch(parts[5]):
                self.reply(400, b"Bad request\n", "text/plain; charset=utf-8")
                return
            if live:
                said = self.server.store.recheck_live(parts[3], parts[5])
            elif ours and len(parts) == 5:
                said = self.server.store.recheck(parts[3], parts[4])
            if said is not None:
                self.reply(200, f"{said}\n".encode(), "text/plain; charset=utf-8", transient=True)
                return
            self.reply(404, b"Not found\n", "text/plain; charset=utf-8")
        except Unreadable:  # the log has it already (`Store.revoked`)
            with suppress(OSError):
                self.reply(503, UNREADABLE, "text/plain; charset=utf-8", retry_after=RETRY_AFTER)
        except FetchBusy as exc:
            logging.getLogger("zab.files").warning("recheck refused status=503: %s", exc)
            with suppress(OSError):
                self.reply(503, b"Busy; retry shortly\n", "text/plain; charset=utf-8")
        except (OSError, subprocess.TimeoutExpired) as exc:
            # a recheck that couldn't read its store or mirror, or start git, hasn't decided: a
            # 503, never the 404 that `zab share` takes for a revocation (Codex rounds 2 and 3
            # on #1282); an unknown token's 404 is the answer above
            logging.getLogger("zab.files").warning(
                "recheck refused status=503: %s", type(exc).__name__
            )
            if not self.response_started:
                with suppress(OSError):
                    self.reply(503, b"Busy; retry shortly\n", "text/plain; charset=utf-8")
        except ValueError:  # a path that isn't UTF-8
            if not self.response_started:
                with suppress(OSError):
                    self.reply(404, b"Not found\n", "text/plain; charset=utf-8")

    def do_GET(self) -> None:
        self.response_started, self.ends = False, None
        try:
            self.serve_get()
        except OSError:
            pass  # A disconnected client must not produce a server traceback.

    def serve_get(self) -> None:
        try:
            target = urlsplit(self.path)
            if target.path.startswith(STATIC_PREFIX) and not target.netloc:
                self.serve_static(unquote(target.path[len(STATIC_PREFIX) :], errors="strict"))
                return
            if target.path == HEALTH_PATH and not target.netloc:
                body = json.dumps(self.server.store.health()).encode() + b"\n"
                self.reply(200, body, "application/json", transient=True)
                return
            try:
                parts = unquote(target.path, errors="strict").split("/", 3)
            except UnicodeDecodeError:
                # a path that isn't UTF-8, never served, which an ended snapshot answers as any
                # other, with its 410 (Codex round 1 on #1597); a repository or commit that isn't
                # stays a 404. Decoded, then split, as above (round 2: a `%2F` splits too)
                raw = unquote_to_bytes(target.path).split(b"/", 3)
                parts = [p.decode("utf-8") for p in raw[:3]] + ["\x00"] * (len(raw) > 3)
            if not target.netloc and len(parts) == 4 and parts[0] == "" and parts[2] == "live":
                token, _, path = parts[3].partition("/")
                self.serve_live(parts[1], token, path)
                return
            if not target.netloc and len(parts) >= 3 and parts[0] == "":
                slug, sha = parts[1:3]
                path = parts[3].removesuffix("/") if len(parts) == 4 else ""
                if tip := self.server.store.prepare(slug, sha, path):
                    slug, sha = slug.lower(), sha.lower()
                    where, self.ends = tip.where, tip.ends
                    if not self.server.capacity.acquire(timeout=35):
                        logging.getLogger("zab.files").warning(
                            "load shed status=503: response pool busy"
                        )
                        self.reply(503, b"Busy; retry shortly\n", "text/plain; charset=utf-8")
                        return
                    try:
                        result = self.server.store.read(slug, sha, path, where)
                        if result:
                            data, kind, directory = result
                            # Relative HTML assets need a canonical directory base.
                            if directory and not target.path.endswith("/"):
                                self.response_started = True
                                self.send_response(308)
                                self.send_header("Location", target.path + "/")
                                self.headers_common(False)
                                self.send_header("Content-Length", "0")
                                self.end_headers()
                            elif directory:
                                # a listing, even of `pkg.py/`: never a rendered view (codex
                                # round 1 on #266)
                                self.reply(200, data, kind)
                            else:
                                self.serve_file(slug, sha, path, data, kind, target.query)
                            return
                    finally:
                        self.server.capacity.release()
        except Unreadable:  # the log has it already (`Store.revoked`)
            self.reply(503, UNREADABLE, "text/plain; charset=utf-8", retry_after=RETRY_AFTER)
            return
        except FetchBusy as exc:
            logging.getLogger("zab.files").warning("load shed status=503: %s", exc)
            self.reply(503, BEHIND, "text/plain; charset=utf-8", retry_after=BEHIND_AFTER)
            return
        except Ended as ended:  # its own page, uncached; nothing of what it held (#1595)
            self.reply(410, ended.page, "text/html; charset=utf-8")
            return
        except subprocess.TimeoutExpired:  # a git cut off says nothing of the commit (#2022)
            if not self.response_started:
                self.reply(503, BEHIND, "text/plain; charset=utf-8", retry_after=BEHIND_AFTER)
            return
        except (OSError, ValueError):
            if self.response_started:
                return  # A partial response cannot be replaced by a second HTTP response.
        self.reply(404, b"Not found\n", "text/plain; charset=utf-8")

    def serve_live(self, slug: str, token: str, path: str) -> None:
        """`GET /<repo>/live/<token>/<path>` (#1109): a 302 to the same path in the share the
        live link names now, marked `no-store` so that every request asks again, while the share
        keeps its immutable caching; a plain 404 for a token unknown or revoked alike. The query
        is dropped, never echoed into `Location` (the review of #1110). The token is never
        logged (`log_message`)."""
        sha = self.server.store.live_target(slug, token, path.removesuffix("/"))
        if sha is None:
            self.reply(404, b"Not found\n", "text/plain; charset=utf-8")
            return
        location = f"/{slug}/{sha}/{quote(path, safe='/')}"  # never the query (the review)
        self.response_started = True
        self.send_response(302)
        self.send_header("Location", location)
        self.headers_common(False)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def serve_static(self, name: str) -> None:
        data = RENDER.static_file(name) if RENDER else None
        if data is None:
            self.reply(404, b"Not found\n", "text/plain; charset=utf-8")
            return
        self.reply(200, data, content_type(name, data), static=True)

    def serve_file(
        self, slug: str, sha: str, path: str, data: bytes, kind: str, query: str
    ) -> None:
        """The rendered page when a browser navigates to a Markdown or source file (#256),
        else the exact bytes, as before; `?raw=1` always gets the bytes. When the page is
        wanted but not rendered for a passing reason (a renderer error, no free render slot,
        or a HEAD request, which never renders), the bytes are sent with `no-store`; a
        file over the caps stays plain text for good, and is cached as such."""
        renderable = RENDER is not None and RENDER.language(path) is not None
        if not (
            renderable
            and parse_qs(query).get("raw") != ["1"]
            and self.headers.get("Sec-Fetch-Dest", "") in PAGE_DESTINATIONS
        ):
            self.reply(200, data, kind, vary=renderable)
            return
        page, transient = None, True
        if self.command == "GET" and self.server.render_capacity.acquire(timeout=RENDER_WAIT):
            try:
                page = RENDER.render(path, data, base=f"/{quote(slug)}/{sha}")
                transient = False
            except Exception as exc:  # a renderer bug must never cost the file itself
                logging.getLogger("zab.files").warning("render failed: %s", type(exc).__name__)
            finally:
                self.server.render_capacity.release()
        elif self.command == "GET":
            logging.getLogger("zab.files").warning("render slot busy: sent the bytes")
        if page is not None:
            self.reply(200, page, "text/html; charset=utf-8", vary=True)
        else:
            self.reply(200, data, kind, vary=True, transient=transient)

    def reply(
        self,
        status: int,
        data: bytes,
        kind: str,
        *,
        static: bool = False,
        vary: bool = False,
        transient: bool = False,
        retry_after: int = 0,
    ) -> None:
        """`transient`: this URL may answer differently later, so the reply is `no-store`."""
        self.response_started = True
        self.send_response(status)
        if retry_after:
            self.send_header("Retry-After", str(retry_after))
        self.headers_common(status == 200 and not transient, kind, static=static)
        if vary:
            # one URL, two responses: the page for navigation, the bytes for everything else
            self.send_header("Vary", "Sec-Fetch-Dest")
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            body = memoryview(data)
            started = time.monotonic()
            for offset in range(0, len(body), 256 * 1024):
                # Bound elapsed time by bytes already sent, not the advertised size.
                remaining = started + max(40, offset / (64 * 1024)) - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("response deadline")
                self.connection.settimeout(min(40, remaining))
                self.wfile.write(body[offset : offset + 256 * 1024])

    def headers_common(self, immutable: bool, kind: str = "", *, static: bool = False) -> None:
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        # Preserve interactive HTML, but give each document an opaque origin so
        # another participant's page cannot read its opener's SHA URL or DOM.
        mime = kind.split(";", 1)[0]
        if mime == "text/html" or mime in ("text/xml", "application/xml") or mime.endswith("+xml"):
            self.send_header("Content-Security-Policy", SANDBOX)
        if immutable:
            self.send_header(
                "Access-Control-Allow-Origin", "*"
            )  # also lets sandboxed pages load fonts
        if static:
            # pages link files.css, math.js and KaTeX by content hash; the fonts KaTeX's CSS
            # names have no hash, so a day, not a year
            self.send_header("Cache-Control", "public, max-age=86400")
            return
        if not immutable:
            self.send_header("Cache-Control", "no-store")
            return
        # never cached past its end (#1595); a share without one keeps its year
        if self.ends is None:
            self.send_header("Cache-Control", f"public, max-age={YEAR}, immutable")
            return
        left = max(0, min(YEAR, int(self.ends - self.server.store.clock())))
        # never reused stale either, even by a cache cut off from the host (Codex round 3)
        self.send_header("Cache-Control", f"public, max-age={left}, must-revalidate, immutable")
        self.send_header("Expires", formatdate(min(self.ends, LAST_EXPIRES), usegmt=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("/var/cache/zab-files"))
    parser.add_argument("--shares", type=Path, default=Path("/var/lib/zab-files/shares"))
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument(
        "--check-delay", type=float, default=CHECK_DELAY, help="seconds before the first check"
    )
    parser.add_argument(
        "--org",
        default=os.environ.get(ORG_ENV, "").strip(),
        help=f"the GitHub organization whose repositories are served (default: ${ORG_ENV}, "
        f"which the unit reads from {ORG_FILE}); the service needs it, a command doesn't",
    )
    parser.add_argument(
        "--snapshot-days",
        default=os.environ.get(DAYS_ENV, "").strip() or str(SNAPSHOT_DAYS),
        help=f"days an answer's snapshot is served after its commit's date, 1 to {MAX_DAYS} "
        f"(default: ${DAYS_ENV}, from the same file, else {SNAPSHOT_DAYS}; #1595)",
    )
    commands = parser.add_subparsers(
        dest="command", metavar="purge|shares|unshare|unshare-answer|unshare-answers"
    )
    purge = commands.add_parser("purge", help="remove one repository's mirror at once (#714)")
    purge.add_argument("repo", help="the repository's name, as in its links")
    shares = commands.add_parser("shares", help="list the share links kept here (#710)")
    shares.add_argument("repo", nargs="?", help="one repository's (default: every one)")
    unshare = commands.add_parser("unshare", help="revoke share links at once (#710)")
    unshare.add_argument("repo", help="the repository's name, as in its links")
    unshare.add_argument("share", help="a share's link, commit or name, or `all`")
    answer = commands.add_parser(
        "unshare-answer",
        help="revoke every link of one answer, by its commit, once the VM has ended (#1596)",
    )
    answer.add_argument("repo", help="the repository's name, as in its links")
    answer.add_argument(
        "commit",
        help="the answer's link, or the 40 hex digits that follow /<repo>/ in it",
    )
    answers = commands.add_parser(
        "unshare-answers",
        help="revoke the links of every answer the files host has fetched, at once (#1596)",
    )
    answers.add_argument("repo", help="the repository's name, as in its links")
    args = parser.parse_args(argv)
    for name in filter(None, (getattr(args, "repo", None),)):
        if not SLUG.fullmatch(name):
            print(f"not a repository name: {name!r}", file=sys.stderr)
            return 2
    if args.command in ("unshare", "unshare-answer", "unshare-answers"):
        # as the service's user alone, before anything is opened or made: a lock, a store or a
        # record of root's the service couldn't open (#1607, #1608; one check, #1606 item 19).
        # The repository's own too, whoever owns the directories (Codex round 1 on #1673)
        own = f"{args.repo.lower()}.git"
        for kept in (args.cache, args.cache / own, args.shares, args.shares / own):
            if kept.exists() and kept.stat().st_uid != os.geteuid():
                print(
                    "nothing revoked: the mirrors or the share stores are another user's: run it "
                    "as the files service's user, with `sudo -u zab-files`",
                    file=sys.stderr,
                )
                return 2
    if args.command == "purge":
        name = args.repo.lower()
        try:
            store = Store(args.cache, shares=args.shares)
            said = f"{'removed' if store.remove(name, 'purged by hand') else 'no'} mirror of {name}"
            # what couldn't be deleted, or a mirror that a request has made since (#1606), as the
            # directory lists it: `exists` hides an error on Python 3.14 (Codex round 4 on #1743)
            listed, both = os.listdir(store.cache), (f"{name}.git", f"{name}.git.gone")
            if left := [str(store.cache / n) for n in both if n in listed]:
                said += f"; still on the disk: {', '.join(left)}"
        except OSError as exc:
            said, left = f"whether a mirror of {name} is left isn't known: {exc.strerror}", [name]
        journal(f"purge: {said}")
        print(said)
        return 1 if left else 0
    if args.command == "shares":
        store = Store(args.cache, shares=args.shares)
        for name in [args.repo.lower()] if args.repo else store.stores():
            for _sha, date, link, names, paths in store.list_shares(name):
                print(f"{name}\t{', '.join(names)}\t{date}\t{link}\t{' '.join(paths)}")
            for token, label, sha in store.list_live(name):  # #1109
                print(f"{name}\t{label}\tlive\t/{name}/live/{token}/\t/{name}/{sha}/")
        return 0
    if args.command == "unshare":
        return unshare_by_hand(Store(args.cache, shares=args.shares), args.repo, args.share)
    if args.command in ("unshare-answer", "unshare-answers"):
        commit, name = None, args.repo.lower()
        if args.command == "unshare-answer" and not (commit := answer_commit(name, args.commit)):
            print(  # before anything is opened, and never what was given
                f"not an answer's link of {name}, nor its commit: give the link as it was posted, "
                f"https://<host>/{name}/<commit>/…, or the 40 hex digits after /{name}/ in it",
                file=sys.stderr,
            )
            return 2
        return unshare_answers_by_hand(Store(args.cache, shares=args.shares), args.repo, commit)
    if not ORG_NAME.fullmatch(args.org):
        said = f"not a GitHub organization: {args.org!r}" if args.org else "no GitHub organization"
        print(
            f"{said}: give --org, or {ORG_ENV}=<organization> in {ORG_FILE} "
            "(workshop/files/README.md §3)",
            file=sys.stderr,
        )
        return EX_CONFIG
    days = args.snapshot_days
    if not re.fullmatch(r"[1-9][0-9]{0,3}", days, re.ASCII) or int(days) > MAX_DAYS:
        print(
            f"not a number of days: {DAYS_ENV}={days!r}: give 1 to {MAX_DAYS}, in {ORG_FILE}, "
            f"or no line for {SNAPSHOT_DAYS} (workshop/files/README.md §3)",
            file=sys.stderr,
        )
        return EX_CONFIG
    store = Store(args.cache, shares=args.shares, org=args.org, days=int(days))
    logging.getLogger("zab.files").warning("serving the repositories of %s", args.org)
    logging.getLogger("zab.files").warning("answer links end %s days after their snapshot", days)
    Checker(store, delay=args.check_delay).start()
    with Server(("127.0.0.1", args.port), store) as server:
        refresh = Refresh(server, mark=args.shares.parent / FRESH_MARK)
        refresh.start()
        server.serve_forever()
        if refresh.code:  # no listening socket while it drains: a new connection fails at once
            server.server_close()
        if refresh.code and not server.drain(FRESH_DRAIN):
            logging.getLogger("zab.files").warning(
                "library update: requests still in flight after %.0f s are cut", FRESH_DRAIN
            )
    return refresh.code


def journal(message: str) -> None:
    """A deployer's command's outcome in the system log, which journald keeps, under the
    service's name (`journalctl -t zab-files`); sudo's own log records the command."""
    with suppress(OSError, ImportError):
        import syslog

        syslog.openlog("zab-files")
        syslog.syslog(syslog.LOG_WARNING, message)


def answer_commit(repo: str, given: str) -> str | None:
    """The commit that `unshare-answer`'s argument names (#1606 item 12, the maintainer's
    decision): 40 hex digits alone, or the one in a whole link of `repo`'s, in the form the
    bridge writes (`quote`, then `#L<line>` for a source file's line, #448), whatever its host,
    which this command isn't told. None for anything else, with no guess: another repository's
    link, a live link, a query or another fragment, and a path that a browser would open
    elsewhere (`..`) or that holds a second commit."""
    link = re.fullmatch(
        rf"https://[A-Za-z0-9.-]+/(?i:{re.escape(repo)})/([0-9a-fA-F]{{40}})"
        r"(?!.*[0-9a-fA-F]{40}|.*/\.\.?(?:[/#]|$)|.*%2[eE])"
        r"(?:/(?:[A-Za-z0-9_.~/-]|%[0-9a-fA-F]{2})*(?:#L[0-9]+)?)?",
        given,
        re.ASCII,
    )
    return link[1] if link else given if SHA.fullmatch(given) else None


def unshare_by_hand(store: Store, repo: str, share: str) -> int:
    """`server.py unshare REPO SHARE`: one share by its link, commit or name, or `all` of the
    repository's; each revoked at once, as the checks revoke one (`Store.unshare`). A live link
    (#1109) by its link, token or name, with the shares made for it (`live.<name>.…`); one
    recorded but not held yet too (`Store.pending`), which the hourly check would otherwise
    take later (Codex round 2 on #1309). Read in the order a link goes, recorded, then held,
    then its shares, so that one the service takes meanwhile is in one read or the next (Codex
    round 3); the shares again once the links are revoked, which no one takes a share through
    then, so that one the service took through a link before its revocation goes too (round
    5). A live link that only the mirror names, fetched and not taken yet, too (#1386 item 1);
    with a mirror that can't be read, or cut short as it was made (no `HEAD`), that is said, exit
    1, and the rest is revoked."""
    stored = store.shares / f"{repo.lower()}.git"
    named, unread = {}, False
    try:  # before what the store has recorded, which a link goes to from there
        mirror = store.cache / f"{repo.lower()}.git"
        unread = mirror.is_dir() and not (mirror / "HEAD").exists()
        known = store.live_refs(mirror)
        # one revoked before too, as `unshare-answer` takes an answer again
        named = {t: n for t, (n, _) in known.items()}
    except (OSError, subprocess.TimeoutExpired):  # a damaged one, say
        unread = True
    try:
        pending = store.pending(stored)
    except Unreadable as exc:  # nothing could be recorded, so nothing would be revoked
        print(f"nothing revoked of {repo.lower()}: {exc}", file=sys.stderr)
        return 1
    labels = store.recorded(stored, SHARE_NAMES)
    live = named | {token: labels.get(token, "?") for token in pending}
    live |= {token: label for token, label, _ in store.list_live(repo)}
    key = r"/(?:live/)?([0-9a-fA-F]{40}|[0-9a-f]{32})(?:/|$)"
    # what follows the repository's name first, whose name may be 32 or 40 hex digits itself
    # (#1606 item 18): taken for the token, its link was `no such share`
    match = re.search(f"/(?i:{re.escape(repo)}){key}", share) or re.search(key, share)
    wanted = match.group(1).lower() if match else share.lower()
    tokens = [t for t, label in live.items() if share in ("all", label) or t == wanted]
    made = tuple(f"live.{live[t]}." for t in tokens)

    def chosen() -> dict[str, list[str]]:
        return {
            sha: names
            for sha, _, _, names, _ in store.list_shares(repo)
            if share in ("all", *names) or sha == wanted or any(n.startswith(made) for n in names)
        }

    first = {} if tokens else chosen()  # with a link, listed after it alone (round 2 on #1332)
    if unread:
        print(
            f"the mirror of {repo.lower()} can't be read, so a live link that only it names isn't "
            "revoked: workshop/files/README.md, *Live links*, says what to do",
            file=sys.stderr,
        )
    if hidden := not store.whole(stored):  # a live link's versions, say (the review of #1743)
        print(
            f"the refs of {repo.lower()}'s share store can't all be read, so a share or a live "
            "link not named below may open again once they can: workshop/files/README.md, *Another "
            "part of a store that can't be read*, says what to do; run this again after it",
            file=sys.stderr,
        )
    if not tokens and not first:
        print(f"no such share of {repo.lower()}", file=sys.stderr)
        return 1
    failed = int(unread or hidden)

    def left(key: str, what: str) -> int:
        """1 when `key`'s ref is still in the store (#1287): revoked, never served, but its files
        stay on disk, which a deletion request needs gone."""
        try:
            if key not in store.lingering(repo):
                return 0
        except Unreadable as exc:  # revoked and recorded; the others go on (Codex round 2 on #1686)
            print(f"{what}: whether its files are gone isn't known: {exc}", file=sys.stderr)
            return 1
        print(  # by its link, which matches it whatever else is gone (Codex round 1 on #1309)
            f"{what}: its ref couldn't be deleted, so its files stay on disk, never served, until "
            f"the hourly check deletes them; sooner: in a minute, `shares {repo.lower()}`, and "
            "while it lists this one, `unshare` again with its link",
            file=sys.stderr,
        )
        return 1

    for token in sorted(tokens):
        try:
            done = store.unshare(repo, token, "revoked by hand", named=frozenset(named))
            why = "it was revoked meanwhile"
        except NotRecorded as exc:  # never "busy", which a retry gets past
            done, why = False, str(exc)
        except FetchBusy:
            done, why = False, "the store is busy: try again"
        except (OSError, subprocess.TimeoutExpired) as exc:  # a full disk as its store is made
            done, why = False, f"its share store can't be read or written ({type(exc).__name__})"
        if done:
            print(f"revoked live link {live[token]} of {repo.lower()}")
            journal(f"unshare: revoked live link {live[token]} of {repo.lower()}")  # no token
            failed += left(token, f"live link {live[token]} of {repo.lower()}")
        else:
            failed += 1
            print(f"not revoked: live link {live[token]} of {repo.lower()}: {why}", file=sys.stderr)
    shas = chosen() if tokens else first  # listed once when no link goes (Codex round 6)
    for sha in sorted(shas):
        names = ", ".join(shas[sha])
        try:
            done = store.unshare(repo, sha, "revoked by hand")
            why = "it was revoked meanwhile"
        except NotRecorded as exc:
            done, why = False, str(exc)
        except FetchBusy:
            done, why = False, "the store is busy: try again"
        except (OSError, subprocess.TimeoutExpired) as exc:  # a full disk as its store is made
            done, why = False, f"its share store can't be read or written ({type(exc).__name__})"
        if done:
            print(f"revoked {names} ({sha[:12]}) of {repo.lower()}")
            journal(f"unshare: revoked {names} of {repo.lower()}")  # never the commit
            failed += left(sha, f"{names} ({sha[:12]}) of {repo.lower()}")
        else:
            failed += 1
            print(f"not revoked: {names} ({sha[:12]}) of {repo.lower()}: {why}", file=sys.stderr)
    return 1 if failed else 0


def unshare_answers_by_hand(store: Store, repo: str, commit: str | None) -> int:
    """`server.py unshare-answer REPO COMMIT` and `server.py unshare-answers REPO` (#1596): the
    answer whose snapshot is the commit, or every answer the files host has fetched, revoked at
    once (`Store.unshare_answers`), after the participant's VM has ended. The caller has read
    the commit, 40 hex digits, from the argument (`answer_commit`)."""
    name = repo.lower()
    each = "answers" if commit is None else f"answer ({commit[:12].lower()})"
    try:
        done, kept = store.unshare_answers(name, commit, "revoked by hand")
    except FetchBusy as exc:
        why = str(exc) if isinstance(exc, NotRecorded) else "the store is busy: try again"
        print(f"not revoked: {each} of {name}: {why}", file=sys.stderr)
        return 1
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(
            f"not revoked: {each} of {name}: its mirror or share store can't be read "
            f"({type(exc).__name__})",
            file=sys.stderr,
        )
        return 1
    held = (
        f"the files host keeps {'it' if commit else kept} as a share or a live link's version, "
        f"which `server.py unshare {name} <its link, commit or name>` revokes"
    )
    if commit is not None and kept:
        print(f"not revoked: {each} of {name}: {held}", file=sys.stderr)
        return 1
    if not done:
        said = "none at that commit" if commit is not None else "none"
        said = held if kept else f"the files host has fetched {said}"
        print(f"no such answer of {name}: {said}", file=sys.stderr)
        return 1
    said = each if commit is not None else f"{len(done)} answer{'s' * (len(done) != 1)}"
    print(f"revoked {said} of {name}")
    if kept:
        print(f"left out: {held}")
    whole = "answer" if commit is not None else said  # never the commit
    journal(f"unshare-answer{'s' * (commit is None)}: revoked {whole} of {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
