"""The files host as the admin bots see it (#993's design §6): its status, read for `!version`'s
line and copied into the audit chain.

The host's update helper writes `/_zab/update/status.json` (`workshop/adminserver/files-host/
switch.py`, `status`): what it runs, its last plan and that plan's phase. `read` fetches it
with no proxy and no redirect, within `TIMEOUT` and `MAX_BYTES`, and keeps each value only if
it passes its pattern, as `workshop/admin/upgrade_files.py` does: a phase in other words is
`UNREAD`, never refused. Nothing the host says reaches Zulip or the chain unchecked.

- `line`: `!version`'s `files host: zab vX.Y.Z+<commit> · up to date`, `· differs` (another
  `files_tree` than the server's own release's) or `· unknown` (a tree either side doesn't
  record: a host updated by hand before #993 says `""`), with `· updating (<phase>)` while a
  run is under way. When the status can't be read, `files host: no update status`, with the
  health (below), or `files host: no answer` when that can't be read either.
- `copied`: the statuses the chain keeps, as `files_upgrade` records (`AdminServer.
  copy_files_host`): a plan's end, each once, by the SHA-256 of its canonical line, as
  `copy_deploys` copies deploys.jsonl's lines. The host's own record (its `deploys.jsonl`,
  root's) has every run; the chain has each run's end that a bot read, at `!version` or after
  an `!upgrade-files` plan.
- **Its disk, and the repositories it can't fetch** (#2022). The host's server answers
  `/_zab/health.json` (`workshop/files/server.py`, `Store.health`): its free space in whole GiB,
  and how many repositories' fetches have all failed for ten minutes or more. Anyone can read it,
  so it names none: the host's journal does. `line` ends with both. `Watch` reads it every
  `EVERY`, and the server's bot (`ghtoken.Watch.bot`) posts in its channel, topic `TOPIC`: under
  `LOW_GIB` free, and under `RESERVE_GIB`, each once until there are `ROOM_GIB`; and when more
  repositories fail than at the last look. It says nothing when either is over: the host counts
  its failures in memory, so a restart of its service ends them all; `line` has the numbers. What
  it has said is kept in memory too, so after a restart of the bots it says once more what still
  holds. No answer, as from a host of an earlier release, changes nothing.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from zab.admin.bot import AdminServer

LOG = logging.getLogger(__name__)
STATUS_PATH = "/_zab/update/status.json"
HEALTH_PATH = "/_zab/health.json"
FIRST, EVERY = 90.0, 600.0  # seconds: the first look after the bots' start, then between looks
#: The host fetches nothing with less than `RESERVE_GIB` free (the server's `DISK_RESERVE`): said
#: then, and ahead, under `LOW_GIB`; again only once there were `ROOM_GIB`, not at each GiB back
#: and forth.
RESERVE_GIB, LOW_GIB, ROOM_GIB = 2, 5, 7
TOPIC = "files host"
TIMEOUT, MAX_BYTES = 10.0, 65536
UNREAD = "(a phase this server doesn't read)"
#: The phases a run of the helper says as it goes (switch.IN_PROGRESS, switch.CHECKED).
UNDER_WAY = frozenset({"checking the request", "staging", "testing the staged release",
                       "switching", "checked; the first checks pending"})  # fmt: skip
_VERSION = re.compile(r"v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:rc[0-9]{1,6})?", re.ASCII)
_COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", re.ASCII)
_SHA256 = re.compile(r"[0-9a-f]{64}", re.ASCII)
_PLAN = re.compile(r"P-[1-9][0-9]{0,8}", re.ASCII)
_PHASE = re.compile(r"[a-z][A-Za-z0-9 :;(),._'-]{0,99}", re.ASCII)  # upgrade_files.py's
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", re.ASCII)


@dataclass(frozen=True, slots=True)
class Status:
    """The host's status, each value checked; "" where it records none."""

    release: str
    commit: str
    files_tree: str
    plan: str
    phase: str
    updated: str
    #: the keys whose value, not empty, failed its pattern: shown as "" (or UNREAD), and named
    #: in the chain's copy, so that a garbled value never reads as one the host doesn't record
    unread: tuple[str, ...] = ()

    @property
    def digest(self) -> str:
        """The SHA-256 of its canonical line: a status is copied once (`copied`)."""
        line = json.dumps(asdict(self), sort_keys=True, ensure_ascii=True)
        return hashlib.sha256(line.encode("ascii")).hexdigest()


def parse(body: bytes) -> Status | None:
    """The status in `body`, or None when it is not one of version 1 with a `running` table."""
    try:
        found = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(found, dict):
        return None
    version, running = found.get("version"), found.get("running")
    if type(version) is not int or version != 1 or not isinstance(running, dict):
        return None

    unread: list[str] = []

    def checked(key: str, value: object, pattern: re.Pattern[str]) -> str:
        if isinstance(value, str) and pattern.fullmatch(value):
            return value
        if value not in (None, ""):
            unread.append(key)
        return ""

    phase = found.get("phase")
    if phase in (None, ""):  # none, as another key's (#1127's review)
        phase = ""
    elif not (isinstance(phase, str) and _PHASE.fullmatch(phase)):
        phase = UNREAD
        unread.append("phase")
    return Status(
        release=checked("release", running.get("release"), _VERSION),
        commit=checked("commit", running.get("commit"), _COMMIT),
        files_tree=checked("files_tree", running.get("files_tree"), _SHA256),
        plan=checked("plan", found.get("plan"), _PLAN),
        phase=phase,
        updated=checked("updated", found.get("updated"), _STAMP),
        unread=tuple(sorted(unread)),
    )


@dataclass(frozen=True, slots=True)
class Health:
    """The host's free space, and how many repositories' fetches keep failing (module doc)."""

    free_gib: int
    failing: int


def parse_health(body: bytes) -> Health | None:
    """The health in `body`, or None when it isn't one of version 1 with two plain counts."""
    try:
        found = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(found, dict):
        return None
    version, free, failing = (found.get(key) for key in ("version", "free_gib", "failing"))
    if any(type(n) is not int or not 0 <= n < 10**6 for n in (version, free, failing)):
        return None
    return Health(free, failing) if version == 1 else None


async def read(url: str) -> Status | None:
    """The status of the files host at `url` (admin.toml's `files_host_url`), or None: nothing
    `_get` takes, or not a status. Never raises."""
    body = await _get(f"{url}{STATUS_PATH}", TIMEOUT)
    return None if body is None else parse(body)


async def read_health(url: str, within: float = TIMEOUT) -> Health | None:
    """The health of the files host at `url`, or None, as `read`, in `within` seconds."""
    body = await _get(f"{url}{HEALTH_PATH}", within)
    return None if body is None else parse_health(body)


async def _get(url: str, within: float) -> bytes | None:
    """What `url` answers, or None: no answer in `within` seconds, not 200, encoded (no
    decompression: MAX_BYTES bounds what is read, as upgrade_files.py's urllib does), or too
    long. Never raises."""
    try:
        async with (
            asyncio.timeout(within),
            httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=within) as client,
            client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as answer,
        ):
            encoding = answer.headers.get("content-encoding", "identity").strip().lower()
            if answer.status_code != 200 or encoding != "identity":
                return None
            body = b""
            async for chunk in answer.aiter_raw():
                body += chunk
                if len(body) > MAX_BYTES:
                    return None
    except Exception:  # httpx's errors, the deadline: no answer, never their text
        return None
    return body


def line(status: Status | None, files_tree: str, health: Health | None = None) -> str:
    """`!version`'s line (module doc); `files_tree` is the server's own release's, or ""."""
    room = "" if health is None else f" · {health.free_gib} GiB free"
    if health is not None and health.failing:
        room += f" · can't fetch {repositories(health.failing)}"
    if status is None:  # its health all the same: the warning sends the admins here
        return f"files host: no update status{room}" if room else "files host: no answer"
    if status.release:
        runs = f"zab {status.release}+{status.commit[:12] or 'unknown'}"
    else:
        runs = "zab (unrecorded)"
    if not (files_tree and status.files_tree):
        state = "unknown"
    else:
        state = "up to date" if status.files_tree == files_tree else "differs"
    under_way = f" · updating ({status.phase})" * (status.phase in UNDER_WAY)
    return f"files host: {runs} · {state}{under_way}{room}"


def repositories(n: int) -> str:
    return f"{n} repositor{'y' if n == 1 else 'ies'}"


def copied(status: Status) -> bool:
    """Whether the chain keeps it: a plan's end (module doc)."""
    return bool(status.plan) and status.phase not in UNDER_WAY


def low(health: Health) -> str:
    """What is said under `LOW_GIB`, and under `RESERVE_GIB`."""
    return (
        f"⚠ **The files host has {health.free_gib} GiB free** on its disk. With less than "
        f"{RESERVE_GIB} GiB it fetches no repository, and no new file link opens. A deployer makes "
        "room: `workshop/files/README.md`, *A full disk*. `!version` reads it again."
    )


def failing(health: Health) -> str:
    """What is said of repositories that the host can't fetch."""
    return (
        f"⚠ **The files host can't fetch {repositories(health.failing)}**: every try for ten "
        "minutes or more has failed, so new file links there don't open. A deployer reads which, "
        "and why, on the host (`workshop/files/README.md`, *SSH to the files host*): ``sudo "
        "journalctl -u zab-files --since '1 day ago' -o cat | grep 'fetch failed'``. *What the "
        "admins are told*, there, says what to do for each cause."
    )


class Watch:
    """The look at the host's disk and at the repositories it can't fetch (module doc)."""

    def __init__(self, server: AdminServer) -> None:
        self.server = server
        self.low = ROOM_GIB  # the last bound said to be passed, until there is room
        self.failing = 0  # how many failed at the last look, each said

    async def run(self) -> None:
        """A look every `EVERY`, the first `FIRST` after the start; a failure is logged."""
        await asyncio.sleep(FIRST)
        while True:
            try:
                await self.look()
            except Exception as exc:
                LOG.warning("the files host's look failed (%s)", type(exc).__name__)
            await asyncio.sleep(EVERY)

    async def look(self) -> None:
        url = self.server.config.files_host_url
        health = await read_health(url) if url else None
        if health is None:
            return
        passed = next((n for n in (RESERVE_GIB, LOW_GIB) if health.free_gib < n), ROOM_GIB)
        if health.free_gib >= ROOM_GIB or (passed < self.low and await self.say(low(health))):
            self.low = passed
        if health.failing <= self.failing or await self.say(failing(health)):
            self.failing = health.failing

    async def say(self, text: str) -> bool:
        """Whether `text` was posted, or may have been: else the next look says it."""
        posted, never = await self.server.ghtoken.post(text, TOPIC)
        return posted is not None or not never
