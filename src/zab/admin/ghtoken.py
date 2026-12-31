"""The server's GitHub token's expiry (docs/ADMIN.md §5; #1238): read from GitHub, shown by
`!version`, and said ahead in the server's channel.

The token (`secrets/github-token`, `Paths.github_token`) is what `!provision repos`, its
`invites-only` and `!adopt-spare` need, and what `!final-sync` and `!retire` check each
repository with (ADMIN §5). Kept VMs need it for months after their workshop: an invitation that
expired is sent again with it (#1238). Without it, those two still sync, unchecked
(`final_sync.py`: on any GitHub error; Codex round 1 on #1267). GitHub says when a token
expires in a header of every answer to it, `GitHub-Authentication-Token-Expiration: 2027-05-31
00:00:00 UTC` (read on Dec 5 from a development machine's token, on `GET /rate_limit`). `read`
asks `GET /rate_limit`, which needs no permission and doesn't count against the primary rate
limit (Codex round 3 on #1267), with the token, no proxy and no redirect, within `TIMEOUT`, and
reads the status and that header alone, never the body.

- **`!version`**, on the bot that warns (`Watch.bot`): `GitHub token: expires 2027-05-31 00:00
  UTC, in 177 days`, or why it can't say (`line`). It waits `VERSION_TIMEOUT` at most for
  GitHub, so that the answer still comes within the 10 s that readiness checks give it (Codex
  round 2 on #1267).
- **The warning** (`Watch`). A look every `EVERY`, the first `FIRST` after the bots' start. Once
  the expiry is `DAYS` days away or less (30, then 7), the server's bot posts in its channel,
  `#zab-admins` (in a workshop's bot's where admin.toml has no `[global]`, as `wakes` does),
  topic `TOPIC`: the date, and that a deployer renews the token (BOOTSTRAP §16). Once per
  threshold and expiry, the nearest threshold passed alone: a first look 5 days before says
  the 7 days' warning, not both. Each post is `github_token` audit records (§2.8), its
  `threshold` and `expires`, read back at the bots' start (`observe`), so a restart doesn't post
  it again; a renewed token, whose expiry is another, starts afresh. The first record goes
  before the post (`pending`), so that a restart in between never posts it twice (Codex round
  3 on #1267); the second says how it went: its message, or `unsure` for a post that may have
  landed, as the waker's alerts do, or `refused` for one Zulip surely never took
  (`AdminBot.deliver`: a 4xx, no connection), which the next look posts again. A pending one
  with nothing after it counts as said. A first record the log refuses: no post, and the next
  look tries again.
- **The token stays a secret.** It is read from its file at each look, sent in the header, and
  dropped: never logged, recorded or posted, and no answer's text or error's is quoted (the
  scrubber holds it too, §2.7). A token that GitHub refuses (401: expired or revoked) or that
  names no expiry gets no warning: `!version` says so.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

import zab

if TYPE_CHECKING:
    from zab.admin.bot import AdminBot, AdminServer

LOG = logging.getLogger(__name__)
API = "https://api.github.com"
HEADER = "github-authentication-token-expiration"
TIMEOUT = 10.0
VERSION_TIMEOUT = 4.0  # `!version`'s wait for GitHub (module doc)
FIRST, EVERY = 60.0, 3600.0  # seconds: the first look after the start, then between looks
DAYS = (30, 7)  # the warnings, in days before the expiry
EVENT = "github_token"
TOPIC = "github token"
DAY = 86400.0
#: GitHub's form, `2027-05-31 00:00:00 UTC`, or with a numeric zone, `… +0000`.
_STAMP = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}) (UTC|[+-][0-9]{4})")
#: The transport of `read`'s client: None, the network; tests put a stand-in here.
transport: httpx.AsyncBaseTransport | None = None


@dataclass(frozen=True, slots=True)
class Expiry:
    """When the token expires, in seconds since the epoch; or None, and why not."""

    at: float | None
    why: str = ""


def parse(value: str) -> float | None:
    """The time in GitHub's header (`_STAMP`), or None for any other text."""
    m = _STAMP.fullmatch(value.strip())
    if m is None:
        return None
    zone = "+0000" if m[2] == "UTC" else m[2]
    try:
        at = datetime.datetime.strptime(f"{m[1]} {zone}", "%Y-%m-%d %H:%M:%S %z")
    except ValueError:  # a day or an hour that isn't one
        return None
    return at.timestamp()


async def read(token_path: str, within: float = TIMEOUT) -> Expiry:
    """The expiry GitHub says for the token in `token_path` (module doc), waiting `within`
    seconds at most, the token file's read included (Codex on #1267). Never raises."""
    deadline = asyncio.get_running_loop().time() + within
    try:
        async with asyncio.timeout_at(deadline):
            token = await asyncio.to_thread(_token, token_path)
    except TimeoutError:  # the thread ends by itself; the answer doesn't wait for it
        token = ""
    if not token:
        return Expiry(None, "the token file can't be read")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": f"zab-admin/{zab.__version__}",
    }
    try:
        async with (
            asyncio.timeout_at(deadline),
            httpx.AsyncClient(
                follow_redirects=False, trust_env=False, timeout=within, transport=transport
            ) as client,
            client.stream("GET", f"{API}/rate_limit", headers=headers) as answer,
        ):
            code, value = answer.status_code, answer.headers.get(HEADER)
    except Exception:  # httpx's errors, the deadline: never their text
        return Expiry(None, "no answer from GitHub")
    if code == 401:
        return Expiry(None, "GitHub refuses it (401): expired or revoked")
    if code != 200:
        return Expiry(None, f"GitHub answered {code}")
    if value is None:
        return Expiry(None, "GitHub names no expiry for it")
    at = parse(value)
    return Expiry(
        at, "" if at is not None else "GitHub's expiry is in a form this bot doesn't read"
    )


def _token(path: str) -> str:
    """The token in `path`, as the runner reads it (`Runner._token`); "" for none."""
    try:
        token = Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return (
        ""
        if not token.isascii() or any(c.isspace() or not c.isprintable() for c in token)
        else token
    )


def utc(at: float) -> str:
    return datetime.datetime.fromtimestamp(at, datetime.UTC).strftime("%Y-%m-%d %H:%M UTC")


def iso(at: float) -> str:
    return datetime.datetime.fromtimestamp(at, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def left(at: float, now: float) -> str:
    """`in 177 days`, `in 1 day`, `in less than a day`."""
    days = math.floor((at - now) / DAY)
    if days < 1:
        return "in less than a day"
    return f"in {days} day{'s' * (days != 1)}"


def line(expiry: Expiry, now: float) -> str:
    """`!version`'s line on the server's bot."""
    if expiry.at is None:
        return f"GitHub token: no expiry read ({expiry.why})"
    if expiry.at <= now:
        return f"GitHub token: expired {utc(expiry.at)}"
    return f"GitHub token: expires {utc(expiry.at)}, {left(expiry.at, now)}"


def warning(at: float, now: float) -> str:
    """The warning's text (module doc), with the expiry `at`."""
    return (
        f"⚠ **The server's GitHub token expires {left(at, now)}**, at {utc(at)}, as GitHub says. "
        "After that, `!provision repos` and its `invites-only` fail, and so does `!adopt-spare`; "
        "`!final-sync` and `!retire` still sync, but no longer check that each repository still "
        "exists (ADMIN §5). A deployer renews it before then, with a new token in its place: "
        "BOOTSTRAP §16. `!version` reads its expiry again."
    )


def _epoch(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        at = datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return at.replace(tzinfo=datetime.UTC).timestamp()


class Watch:
    """The look at the token's expiry, and its warnings (module doc)."""

    def __init__(self, server: AdminServer) -> None:
        self.server = server
        #: each expiry warned of, by the thresholds said: from the audit log at start
        self.warned: dict[float, set[int]] = {}
        self.said = ""  # the last look's line, logged when it changes

    def observe(self, record: dict[str, Any]) -> None:
        """A `github_token` record: that threshold said, for that expiry; or, `refused`, not."""
        at, days = _epoch(record.get("expires")), record.get("threshold")
        if record.get("event") != EVENT or at is None or type(days) is not int:
            return
        said = self.warned.setdefault(at, set())
        if record.get("refused") is True:
            said.discard(days)
        else:
            said.add(days)

    def due(self, at: float, now: float) -> int | None:
        """The threshold to say now for the expiry `at`: the nearest passed, unless it, or a
        nearer one, was said already."""
        passed = [days for days in DAYS if at - now <= days * DAY]
        if not passed:
            return None
        nearest = min(passed)
        return nearest if nearest < min(self.warned.get(at, ()), default=math.inf) else None

    async def run(self) -> None:
        """A look every `EVERY`, the first `FIRST` after the start; a failure is logged."""
        await asyncio.sleep(FIRST)
        while True:
            try:
                await self.look()
            except Exception as exc:
                LOG.warning("the GitHub token's look failed (%s)", type(exc).__name__)
            await asyncio.sleep(EVERY)

    async def look(self) -> None:
        expiry = await read(self.server.paths.github_token)
        now = self.server.clock()
        said = line(expiry, now).split(", in ")[0]
        if said != self.said:
            self.said = said
            LOG.info("%s", said)
        if expiry.at is None or expiry.at <= now:
            return
        days = self.due(expiry.at, now)
        if days is None:
            return
        fields = {"threshold": days, "expires": iso(expiry.at)}
        await self.record(fields | {"pending": True})  # first: never posted twice (round 3)
        posted, never = await self.post(warning(expiry.at, now))
        if posted is None and never:  # Zulip surely never took it: the next look posts it
            LOG.warning("the GitHub token's %d days' warning was not posted", days)
            refused = fields | {"refused": True}
            self.observe({"event": EVENT, **refused})  # first: the next look tries again even if
            await self.server.audit(EVENT, **refused)  # this record fails (Codex round 5)
            return
        unsure = {} if posted is not None else {"unsure": True}  # it may have landed: once
        await self.record(fields | {"message": posted} | unsure)

    async def record(self, fields: dict[str, Any]) -> None:
        """A `github_token` audit record, then what it says (`observe`): a record the log
        refuses changes nothing, so the next look tries again (Codex round 4 on #1267)."""
        await self.server.audit(EVENT, **fields)
        self.observe({"event": EVENT, **fields})

    def bot(self) -> AdminBot | None:
        """The server's bot; without one, the first workshop's (`wakes.channel_bot`)."""
        bots = self.server.bots
        return next((b for b in bots if b.workshop is None), bots[0] if bots else None)

    async def post(self, text: str, topic: str = TOPIC) -> tuple[int | None, bool]:
        """The warning in the bot's channel (`AdminBot.deliver`): its ID, or None and whether
        it surely never landed. `fileshost.Watch` posts its own here, in another `topic`."""
        bot = self.bot()
        if bot is None or not bot.spec.channels:
            return None, True
        channel = sorted(bot.spec.channels)[0]
        return await bot.deliver(type="stream", to=channel, topic=topic, content=text)
