"""The server's GitHub token's expiry (#1238; ADMIN §5, `zab.admin.ghtoken`): read from GitHub's
header with the token, a stand-in for GitHub answering here; `!version`'s line on the server's
bot; and the warnings in its channel, 30 and 7 days ahead, each once, across a restart."""

import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest

from zab.admin import ghtoken
from zab.admin.bot import REFUSED, AdminBot
from zab.admin.ghtoken import DAY, Expiry

from .botkit import ADMINS_CH, DREW, GLOBAL, HARVARD, OLGA, audit_text, incoming, make_site

pytestmark = pytest.mark.integration
TOKEN = "github_pat_" + "Z" * 40  # botkit's stand-in
MAY = 1_811_721_600.0  # 2027-05-31 00:00 UTC


class GitHub:
    """A stand-in for `GET https://api.github.com/rate_limit`: `expires` in its header (None:
    none), or `code`; each request kept."""

    def __init__(self, expires: str | None = "2027-05-31 00:00:00 UTC", code: int = 200) -> None:
        self.expires, self.code, self.requests = expires, code, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        headers = {} if self.expires is None else {ghtoken.HEADER: self.expires}
        if self.code in (301, 302):
            headers["location"] = "https://example.test/elsewhere"
        return httpx.Response(self.code, headers=headers, text='{"resources": {}}')


@pytest.fixture
def github(monkeypatch):
    found = GitHub()
    monkeypatch.setattr(ghtoken, "transport", httpx.MockTransport(found))
    return found


@pytest.fixture
def site(tmp_path):
    return make_site(tmp_path)


def records(site) -> list[dict]:
    rows = [json.loads(line) for line in audit_text(site.audit).splitlines()]
    return [r for r in rows if r["event"] == ghtoken.EVENT]


def outcomes(site) -> list[tuple]:
    """Each `github_token` record as (threshold, what it says): `pending`, before the post;
    then its message ID, `unsure` or `refused` (Codex round 3 on #1267)."""
    said = [
        "pending" if r.get("pending") else "refused" if r.get("refused") else
        "unsure" if r.get("unsure") else "posted" if isinstance(r.get("message"), int) else r
        for r in records(site)
    ]  # fmt: skip
    return [(r["threshold"], what) for r, what in zip(records(site), said, strict=True)]


def warnings(site) -> list[dict]:
    return [p for p in site.realm.posts(GLOBAL) if p.get("topic") == ghtoken.TOPIC]


def write(path: Path, text: str | None) -> None:
    """The token file holding `text`, or none."""
    if text is None:
        path.unlink()
    else:
        path.write_text(text)


def test_the_header_is_read_in_githubs_form():
    """GitHub's form, as read on Dec 5 (`2027-10-24 04:00:00 UTC`), or a numeric zone; any other
    text, or a date that isn't one, is none."""
    assert ghtoken.parse("2027-05-31 00:00:00 UTC") == MAY
    assert ghtoken.parse("2027-05-30 17:00:00 -0700") == MAY
    assert ghtoken.parse(" 2027-05-31 00:00:00 +0000\r") == MAY
    for text in ("2027-05-31", "2027-05-31T00:00:00Z", "2027-02-30 00:00:00 UTC", "soon", ""):
        assert ghtoken.parse(text) is None, text


async def test_the_token_goes_to_githubs_rate_limit_alone(site, github):
    """One `GET /rate_limit` to api.github.com, the token as a bearer in its header; the expiry
    from the header, never from the body."""
    found = await ghtoken.read(site.paths.github_token)
    assert found == Expiry(MAY)
    (request,) = github.requests
    assert str(request.url) == "https://api.github.com/rate_limit" and request.method == "GET"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (GitHub(code=401), "GitHub refuses it (401): expired or revoked"),
        (GitHub(code=302), "GitHub answered 302"),  # never followed
        (GitHub(code=503), "GitHub answered 503"),
        (GitHub(expires=None), "GitHub names no expiry for it"),
        (GitHub(expires="next May"), "GitHub's expiry is in a form this bot doesn't read"),
    ],
    ids=["401", "redirect", "503", "no header", "unread"],
)
async def test_no_expiry_says_why(site, monkeypatch, answer, why):
    monkeypatch.setattr(ghtoken, "transport", httpx.MockTransport(answer))
    found = await ghtoken.read(site.paths.github_token)
    assert found == Expiry(None, why) and len(answer.requests) == 1
    assert TOKEN not in ghtoken.line(found, MAY - 10 * DAY)


async def test_no_token_and_no_answer_say_so(site, monkeypatch, github):
    """A token file that can't be read, or holds a space, sends nothing; an answer that doesn't
    come is said, never its error's text."""
    path = Path(site.paths.github_token)
    for text in (None, "", "github_pat_ab cd\n", "github_pat_\x00\n"):
        write(path, text)
        assert await ghtoken.read(str(path)) == Expiry(None, "the token file can't be read")
    assert github.requests == []
    write(path, TOKEN + "\n")

    def unanswered(request):
        raise httpx.ConnectError(f"no route for {request.headers['authorization']}")

    monkeypatch.setattr(ghtoken, "transport", httpx.MockTransport(unanswered))
    assert await ghtoken.read(str(path)) == Expiry(None, "no answer from GitHub")


def test_the_line_says_the_date_and_the_days_left():
    assert ghtoken.line(Expiry(MAY), MAY - 177.5 * DAY) == (
        "GitHub token: expires 2027-05-31 00:00 UTC, in 177 days"
    )
    assert ghtoken.line(Expiry(MAY), MAY - 1.5 * DAY).endswith(", in 1 day")
    assert ghtoken.line(Expiry(MAY), MAY - 3600).endswith(", in less than a day")
    assert ghtoken.line(Expiry(MAY), MAY + 1) == "GitHub token: expired 2027-05-31 00:00 UTC"
    assert ghtoken.line(Expiry(None, "no answer from GitHub"), MAY) == (
        "GitHub token: no expiry read (no answer from GitHub)"
    )


async def test_version_says_it_on_the_servers_bot_alone(site, github):
    """The deployers' bot: a workshop's bot doesn't read the token (#1238)."""
    srv = site.server()
    await srv.start()
    try:
        glob = next(bot for bot in srv.bots if bot.user_id == GLOBAL)
        await glob.on_message(incoming(DREW, "!version", stream=ADMINS_CH))
        harvard = next(bot for bot in srv.bots if bot.user_id == HARVARD)
        await harvard.on_message(incoming(OLGA, "!version"))
    finally:
        await srv.close()
    said = [p["content"] for p in site.realm.posts(GLOBAL)][-1].split("\n")
    days = int((MAY - site.clock.now) // DAY)
    assert said[1] == f"GitHub token: expires 2027-05-31 00:00 UTC, in {days} days", said
    assert "GitHub token" not in [p["content"] for p in site.realm.posts(HARVARD)][-1]
    assert len(github.requests) == 1


async def look(site, now: float) -> None:
    """A look by a server started afresh, which reads the audit log first, at `now`."""
    site.clock.now = now
    srv = site.server()
    await srv.start()
    try:
        await srv.ghtoken.look()
    finally:
        await srv.close()


async def test_each_warning_comes_once_and_a_restart_keeps_it(site, github):
    """Nothing 31 days before; the 30 days' warning at 30, in the server's channel, once, across
    restarts; the 7 days' at 7, once; then nothing. A renewed token's expiry starts afresh."""
    await look(site, MAY - 31 * DAY)
    assert warnings(site) == [] and records(site) == []
    for _ in range(2):
        await look(site, MAY - 30 * DAY)
        await look(site, MAY - 8 * DAY)
    (first,) = warnings(site)
    assert first["to"] == str(ADMINS_CH) or json.loads(first["to"]) == ADMINS_CH
    assert first["content"].startswith(
        "⚠ **The server's GitHub token expires in 30 days**, at 2027-05-31 00:00 UTC, as GitHub "
        "says. After that, `!provision repos` and its `invites-only` fail, and so does "
        "`!adopt-spare`; `!final-sync` and `!retire` still sync, but no longer check that each "
        "repository still exists (ADMIN §5)."
    )
    assert "BOOTSTRAP §16" in first["content"] and TOKEN not in first["content"]
    for _ in range(2):
        await look(site, MAY - 6.5 * DAY)
    second = warnings(site)[1]
    assert second["content"].startswith("⚠ **The server's GitHub token expires in 6 days**")
    await look(site, MAY - 0.5 * DAY)
    assert len(warnings(site)) == 2
    assert outcomes(site) == [(30, "pending"), (30, "posted"), (7, "pending"), (7, "posted")]
    assert {r["expires"] for r in records(site)} == {"2027-05-31T00:00:00Z"}
    assert TOKEN not in audit_text(site.audit)
    github.expires = "2027-06-20 00:00:00 UTC"  # renewed, by a token with a near expiry
    await look(site, MAY - 0.5 * DAY)
    assert len(warnings(site)) == 3 and records(site)[-1]["threshold"] == 30


async def test_a_first_look_within_a_week_says_the_nearest_warning_alone(site, github):
    await look(site, MAY - 5 * DAY)
    await look(site, MAY - 4 * DAY)
    (only,) = warnings(site)
    assert only["content"].startswith("⚠ **The server's GitHub token expires in 5 days**")
    assert outcomes(site) == [(7, "pending"), (7, "posted")]


async def test_a_warning_zulip_refuses_is_posted_at_the_next_look(site, github, monkeypatch):
    """Codex round 2 on #1267: a warning Zulip surely never took (a 4xx) is recorded `refused`,
    and posted at the next look; one that may have landed (a 5xx) is recorded `unsure`, and
    never posted twice."""
    real, refusals = AdminBot.delivered, [REFUSED]

    async def delivered(self, **params):
        return (None, refusals.pop()) if refusals else await real(self, **params)

    monkeypatch.setattr(AdminBot, "delivered", delivered)
    await look(site, MAY - 20 * DAY)
    assert warnings(site) == [] and outcomes(site) == [(30, "pending"), (30, "refused")]
    await look(site, MAY - 20 * DAY + 3600)
    assert len(warnings(site)) == 1 and outcomes(site)[2:] == [(30, "pending"), (30, "posted")]
    site.realm.broken.add(GLOBAL)  # a 500: it may have landed
    for hours in (0, 1):
        await look(site, MAY - 6 * DAY + hours * 3600)
    assert len(warnings(site)) == 1 and outcomes(site)[4:] == [(7, "pending"), (7, "unsure")]


async def test_a_refusal_whose_record_fails_is_tried_at_the_next_look(site, github, monkeypatch):
    """Codex round 5 on #1267: Zulip refuses the warning, and the `refused` record then fails
    too. The refusal is observed first, so the next look of the same process posts it."""
    site.clock.now = MAY - 20 * DAY
    real, refusals = AdminBot.delivered, [REFUSED]

    async def delivered(self, **params):
        return (None, refusals.pop()) if refusals else await real(self, **params)

    monkeypatch.setattr(AdminBot, "delivered", delivered)
    srv = site.server()
    await srv.start()
    write, failed = srv.audit, []

    async def audit(event, **fields):
        if fields.get("refused") and not failed:
            failed.append(fields)
            raise OSError("the audit log can't be written")
        return await write(event, **fields)

    srv.audit = audit
    try:
        with pytest.raises(OSError):
            await srv.ghtoken.look()
        assert warnings(site) == [] and outcomes(site) == [(30, "pending")]
        await srv.ghtoken.look()
    finally:
        await srv.close()
    assert len(warnings(site)) == 1 and outcomes(site)[1:] == [(30, "pending"), (30, "posted")]


async def test_a_pending_record_the_log_refuses_is_tried_at_the_next_look(site, github):
    """Codex round 4 on #1267: a `pending` record the audit log refuses posts nothing and marks
    nothing, so the next look of the same process records it and posts the warning."""
    site.clock.now = MAY - 20 * DAY
    srv = site.server()
    await srv.start()
    real, refused = srv.audit, []

    async def audit(event, **fields):
        if event == ghtoken.EVENT and not refused:
            refused.append(fields)
            raise OSError("the audit log can't be written")
        return await real(event, **fields)

    srv.audit = audit
    try:
        with pytest.raises(OSError):
            await srv.ghtoken.look()
        assert warnings(site) == [] and records(site) == [] and srv.ghtoken.warned == {}
        await srv.ghtoken.look()
    finally:
        await srv.close()
    assert len(warnings(site)) == 1 and outcomes(site) == [(30, "pending"), (30, "posted")]


async def test_a_restart_between_the_record_and_the_post_never_posts_twice(site, github):
    """Codex round 3 on #1267: the `pending` record goes before the post, so a restart after
    Zulip took the post, before the record of how it went, finds the warning said."""
    srv = site.server()
    await srv.start()
    try:
        await srv.audit(ghtoken.EVENT, threshold=30, expires="2027-05-31T00:00:00Z", pending=True)
    finally:
        await srv.close()  # the post went, and the bots stopped before its record
    await look(site, MAY - 20 * DAY)
    assert warnings(site) == [] and outcomes(site) == [(30, "pending")]


async def test_a_slow_token_read_counts_in_the_wait(site, monkeypatch, github):
    """Codex on #1267: the token file's read shares `within` with GitHub's answer, so a slow
    read can't hold `!version` past its deadline."""

    def slow(path):
        time.sleep(0.5)
        return TOKEN

    monkeypatch.setattr(ghtoken, "_token", slow)
    started = time.monotonic()
    found = await ghtoken.read(site.paths.github_token, 0.05)
    assert found == Expiry(None, "the token file can't be read")
    assert time.monotonic() - started < 0.4 and github.requests == []


async def test_version_waits_for_github_a_few_seconds_alone(site, monkeypatch):
    """Codex round 2 on #1267: `!version` waits `VERSION_TIMEOUT` at most for GitHub, within
    the 10 s a readiness check gives it; and it says the line on the bot that warns, a
    workshop's where the server has no bot of its own."""

    async def slow(request):
        await asyncio.sleep(30)

    monkeypatch.setattr(ghtoken, "transport", httpx.MockTransport(slow))
    monkeypatch.setattr(ghtoken, "VERSION_TIMEOUT", 0.2)
    srv = site.server()
    await srv.start()
    try:
        srv.bots = [bot for bot in srv.bots if bot.user_id != GLOBAL]
        harvard = next(bot for bot in srv.bots if bot.user_id == HARVARD)
        started = time.monotonic()
        await harvard.on_message(incoming(OLGA, "!version"))
        took = time.monotonic() - started
    finally:
        await srv.close()
    said = [p["content"] for p in site.realm.posts(HARVARD)][-1]
    assert "GitHub token: no expiry read (no answer from GitHub)" in said and took < 5, took


async def test_a_token_github_refuses_or_names_no_expiry_gets_no_warning(site, github):
    for code, expires in ((401, None), (200, None), (200, "2026-12-01 00:00:00 UTC")):
        github.code, github.expires = code, expires  # the last one past
        await look(site, MAY - 3 * DAY)
    assert warnings(site) == [] and records(site) == []
