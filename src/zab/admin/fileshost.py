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
  run is under way; `files host: no answer` when the status can't be read.
- `copied`: the statuses the chain keeps, as `files_upgrade` records (`AdminServer.
  copy_files_host`): a plan's end, each once, by the SHA-256 of its canonical line, as
  `copy_deploys` copies deploys.jsonl's lines. The host's own record (its `deploys.jsonl`,
  root's) has every run; the chain has each run's end that a bot read, at `!version` or after
  an `!upgrade-files` plan.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import asdict, dataclass

import httpx

STATUS_PATH = "/_zab/update/status.json"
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


async def read(url: str) -> Status | None:
    """The status of the files host at `url` (admin.toml's `files_host_url`), or None: no
    answer, not 200, encoded (no decompression: MAX_BYTES bounds what is read, as
    upgrade_files.py's urllib does), too long, or not a status. Never raises."""
    try:
        async with (
            asyncio.timeout(TIMEOUT),
            httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=TIMEOUT) as client,
            client.stream(
                "GET", f"{url}{STATUS_PATH}", headers={"Accept-Encoding": "identity"}
            ) as answer,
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
    return parse(body)


def line(status: Status | None, files_tree: str) -> str:
    """`!version`'s line (module doc); `files_tree` is the server's own release's, or ""."""
    if status is None:
        return "files host: no answer"
    if status.release:
        runs = f"zab {status.release}+{status.commit[:12] or 'unknown'}"
    else:
        runs = "zab (unrecorded)"
    if not (files_tree and status.files_tree):
        state = "unknown"
    else:
        state = "up to date" if status.files_tree == files_tree else "differs"
    under_way = f" · updating ({status.phase})" * (status.phase in UNDER_WAY)
    return f"files host: {runs} · {state}{under_way}"


def copied(status: Status) -> bool:
    """Whether the chain keeps it: a plan's end (module doc)."""
    return bool(status.plan) and status.phase not in UNDER_WAY
