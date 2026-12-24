"""A share made for a time (#1595, `zab share --days`): its commit's `Days: N` line ends it N
days after its commit's date. Real git and HTTP through `test_shares`' site, the store's clock
set, so that no test waits; GitHub's API faked; offline, no credentials."""

from __future__ import annotations

import calendar
import datetime
import threading
from contextlib import closing
from email.utils import formatdate
from http.client import HTTPConnection

import pytest
from test_shares import Site, git, later, server

pytestmark = pytest.mark.integration
DAY = server.DAY


@pytest.fixture
def site(tmp_path):
    site = Site(tmp_path)
    yield site
    site.close()


def fetch(site, path, method="GET"):
    """(status, headers less `Date`, body) of one request."""
    with closing(HTTPConnection(*site.http.server_address, timeout=10)) as conn:
        conn.request(method, path)
        response = conn.getresponse()
        headers = {k.lower(): v for k, v in response.getheaders() if k.lower() != "date"}
        return response.status, headers, response.read()


def limited(site, files, lines, ref):
    """A share as `zab share --days` makes one, its `lines` (`Days: N`) beside the nonce,
    pushed to alice's `refs/zab/shares/<ref>`: its commit and its commit's date."""
    work = site.tmp / f"limited-{ref}"
    work.mkdir()
    git(work, "init", "-q")
    for path, text in files.items():
        (work / path).write_text(text)
    git(work, "add", "-f", ".")
    paths = "".join(f"Path: {p}\n" for p in files)
    git(work, "commit", "-q", "-m", f"zab share {ref}\n\n{lines}{paths}Nonce: {'cd' * 32}")
    git(work, "push", "-q", str(site.remotes / "alice.git"), f"HEAD:refs/zab/shares/{ref}")
    return git(work, "rev-parse", "HEAD"), int(git(work, "log", "-1", "--format=%ct"))


def test_a_share_for_a_time_is_served_until_then_and_its_end_said(site, capsys):
    sha, made = limited(site, {"a.txt": "one"}, "Days: 2\n", "s2")
    ends = made + 2 * DAY
    site.store.clock = lambda: ends - 60
    status, headers, body = fetch(site, f"/alice/{sha}/a.txt")
    assert (status, body) == (200, b"one")
    assert headers["cache-control"] == "public, max-age=60, must-revalidate, immutable"
    assert headers["expires"] == formatdate(ends, usegmt=True)  # what `zab share --days` checks
    plain = site.share("alice", {"b.txt": "two"}, ref="s3")  # no limit: as before
    status, headers, body = fetch(site, f"/alice/{plain}/b.txt")
    assert headers["cache-control"] == "public, max-age=31536000, immutable"
    assert "expires" not in headers
    args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
    assert server.main([*args, "shares", "alice"]) == 0
    end = datetime.datetime.fromtimestamp(ends, datetime.UTC).isoformat()
    assert f", ends {end}\t/alice/{sha}/\ta.txt\n" in capsys.readouterr().out


def test_past_its_time_every_url_of_it_answers_one_page_and_a_revocation_still_404s(site):
    sha, made = limited(site, {"a.txt": "one"}, "Days: 2\n", "s2")
    plain = site.share("alice", {"b.txt": "two"}, ref="s3")
    assert site.request(f"/alice/{sha}/a.txt") == (200, b"one")
    site.store.clock = lambda: made + 2 * DAY
    seen = set()
    for path in ("a.txt", "", "missing", "auth.json", "%ff"):
        for method in ("GET", "HEAD"):
            status, headers, body = fetch(site, f"/alice/{sha}/{path}", method)
            assert status == 410 and body == (server.ENDED_SHARE if method == "GET" else b"")
            seen.add(tuple(sorted(headers.items())))
    (only,) = seen
    assert dict(only)["cache-control"] == "no-store" and "expires" not in dict(only)
    assert b"share link" in server.ENDED_SHARE and b"one" not in server.ENDED_SHARE
    assert b"repository" not in server.ENDED_SHARE  # a share outlives it (Codex round 5)
    assert site.request(f"/alice/{plain}/b.txt") == (200, b"two")  # until it is revoked
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/s2")
    later(site.store)
    assert site.request(f"/_zab/recheck/alice/{sha}", "POST") == (200, b"revoked\n")
    assert site.request(f"/alice/{sha}/a.txt") == (404, b"Not found\n")  # revocation first


@pytest.mark.parametrize(
    "lines",
    ["Days: 2\nDays: 2\n", "Days: 3651\n", "Days: 02\n", "Days: x\n", "Days:7\n", "Days:\n"],
)
def test_a_limit_that_doesnt_read_ends_the_share_at_once(site, lines):
    """Fail closed: a share whose limit can't be read is never served as one without a limit,
    nor one whose line lacks its blank (Codex round 1 on #1598)."""
    sha, _ = limited(site, {"a.txt": "one"}, lines, "s2")
    status, _, body = fetch(site, f"/alice/{sha}/a.txt")
    assert (status, body) == (410, server.ENDED_SHARE)


def pushed_raw(site, when: str, lines: str, ref: str) -> str:
    """A share of alice's whose commit names `when` as its dates, whatever git makes of it."""
    work = site.tmp / f"raw-{ref}"
    work.mkdir()
    git(work, "init", "-q")
    (work / "a.txt").write_text("one")
    git(work, "add", "-f", ".")
    raw = site.tmp / f"{ref}-commit"
    raw.write_text(
        f"tree {git(work, 'write-tree')}\nauthor T <t@e.invalid> {when}\n"
        f"committer T <t@e.invalid> {when}\n\nzab share {ref}\n\n{lines}Path: a.txt\n"
        f"Nonce: {'cd' * 32}\n"
    )
    sha = git(work, "hash-object", "-t", "commit", "-w", "--literally", str(raw))
    git(work, "push", "-q", str(site.remotes / "alice.git"), f"{sha}:refs/zab/shares/{ref}")
    return sha


def test_a_share_for_a_time_whose_date_git_cant_read_ends_at_once(site):
    """#1600 item 10: a `Days:` line on a commit whose committer's date git can't read counts
    from no date, so the share ends at once, at its opening and after; without the line it is
    served until it is revoked, whatever its date."""
    sha = pushed_raw(site, "no date", "Days: 2\n", "undated")
    plain = pushed_raw(site, "no date", "", "plain")
    for _ in range(2):
        assert fetch(site, f"/alice/{sha}/a.txt")[::2] == (410, server.ENDED_SHARE)
        assert fetch(site, f"/alice/{plain}/a.txt")[::2] == (200, b"one")


def test_a_shares_limit_is_read_once_and_its_ref_at_each_request(site, monkeypatch):
    """#1600 item 6: one `git log` for a share, limited or not, however often it is asked for;
    its header is read by its ref at each request still, so that a revocation that overtakes
    one ends it (below), and its end against the request's own clock."""
    sha, made = limited(site, {"a.txt": "one"}, "Days: 2\n", "s2")
    plain = site.share("alice", {"b.txt": "two"}, ref="s3")
    calls, real = [], site.store.git
    monkeypatch.setattr(site.store, "git", lambda r, *a, **kw: calls.append(a) or real(r, *a, **kw))
    for path, commit in ((f"/alice/{sha}/a.txt", sha), (f"/alice/{plain}/b.txt", plain)):
        calls.clear()
        for _ in range(3):
            assert site.request(path)[0] == 200
        assert [args[-1] for args in calls if args[0] == "log"] == [commit]
        assert len([args for args in calls if args[1].startswith("--batch-check")]) == 3
    calls.clear()
    site.store.clock = lambda: made + 2 * DAY
    assert fetch(site, f"/alice/{sha}/a.txt")[::2] == (410, server.ENDED_SHARE)
    assert not any(args[0] == "log" for args in calls)


def test_an_end_past_the_year_9999_lists_and_unshares(site, capsys, monkeypatch):
    """Codex round 4 on #1598: a share dated the year 9999's last second, `Days: 1`, ends in
    the year 10000, which `datetime` refuses: `shares` stopped on it, and so did `unshare` of
    any share of the repository, which lists them first."""
    monkeypatch.setattr(server, "journal", lambda message: None)
    when = f"{calendar.timegm((9999, 12, 31, 23, 59, 59))} +0000"
    sha = pushed_raw(site, when, "Days: 1\n", "far")
    plain = site.share("alice", {"b.txt": "two"}, ref="s3")
    assert site.request(f"/alice/{sha}/a.txt") == (200, b"one")
    assert site.request(f"/alice/{plain}/b.txt") == (200, b"two")
    args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
    assert server.main([*args, "shares", "alice"]) == 0
    assert ", ends after 9999-12-31T23:59:59+00:00\t" in capsys.readouterr().out
    assert server.main([*args, "unshare", "alice", "s3"]) == 0
    assert site.request(f"/alice/{plain}/b.txt") == (404, b"Not found\n")


@pytest.mark.parametrize("kind", ["commit", "tag"])
def test_a_share_over_the_bound_ends_at_once_its_message_unread(site, capsys, monkeypatch, kind):
    """Codex round 5 on #1598: `share_end` read a pusher's whole message at each request,
    before a body slot, and split it: megabytes of short lines held hundreds of MiB a
    request. A commit over `COMMIT_MAX`, or a tag at a share's ref (whose commit `log`
    would read whole), ends at once, as a limit that doesn't read; neither a request nor the
    deployer's listing runs `log` on it."""
    work = site.tmp / "big"
    work.mkdir()
    git(work, "init", "-q")
    (work / "a.txt").write_text("one")
    git(work, "add", "-f", ".")
    lines = "x\n" * (128 << 10)  # 256 KiB: over the bound with the rest
    (site.tmp / "message").write_text(f"zab share big\n\nDays: 2\nPath: a.txt\n{lines}")
    git(work, "commit", "-q", "-F", str(site.tmp / "message"))
    sha = git(work, "rev-parse", "HEAD")
    if kind == "tag":  # a small object at the ref, the big commit behind it
        git(work, "tag", "-a", "-m", "t", "t", sha)
        sha = git(work, "rev-parse", "refs/tags/t")
    git(work, "push", "-q", str(site.remotes / "alice.git"), f"{sha}:refs/zab/shares/big")
    real, logs = server.Store.git, []

    def recorded(store, repo, *args, **kw):
        logs.extend([args] if "log" in args else [])
        return real(store, repo, *args, **kw)

    monkeypatch.setattr(server.Store, "git", recorded)
    for _ in range(2):  # its opening, which takes it, then a request of it held
        assert fetch(site, f"/alice/{sha}/a.txt")[::2] == (410, server.ENDED_SHARE)
    args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
    assert server.main([*args, "shares", "alice"]) == 0
    assert "(over 256 KiB, or not a commit: not read), ends 1970-" in capsys.readouterr().out
    assert logs == []


def test_a_share_is_read_without_its_parents(site, capsys):
    """Codex round 1 on #1602: `log -1` reads the commit's parents too, whole, to walk them, so
    a share under the bound whose parent is a large commit had git read the parent at each
    request, before a body slot, and in the deployer's listing. Each `log` is `--no-walk`. Here
    the parent's object is taken out of the store after the share's opening, so that any read
    of it fails: the share is served by its own limit, and listed."""
    work = site.tmp / "parented"
    work.mkdir()
    git(work, "init", "-q")
    (work / "a.txt").write_text("one")
    git(work, "add", "-f", ".")
    git(work, "commit", "-q", "-m", "a parent")
    parent = git(work, "rev-parse", "HEAD")
    message = f"zab share p\n\nDays: 2\nPath: a.txt\nNonce: {'cd' * 32}"
    git(work, "commit", "-q", "--allow-empty", "-m", message)
    sha = git(work, "rev-parse", "HEAD")
    git(work, "push", "-q", str(site.remotes / "alice.git"), "HEAD:refs/zab/shares/p")
    assert site.request(f"/alice/{sha}/a.txt") == (200, b"one")  # its opening, which takes it
    (site.store.shares / "alice.git" / "objects" / parent[:2] / parent[2:]).unlink()
    site.store.told.clear()  # so that the share is read again (#1600 item 6)
    status, headers, body = fetch(site, f"/alice/{sha}/a.txt")
    assert (status, body) == (200, b"one") and "expires" in headers
    args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
    assert server.main([*args, "shares", "alice"]) == 0
    ends = int(git(work, "log", "-1", "--format=%ct")) + 2 * DAY
    end = datetime.datetime.fromtimestamp(ends, datetime.UTC).isoformat()
    assert f", ends {end}\t/alice/{sha}/\ta.txt\n" in capsys.readouterr().out


def test_a_revocation_that_overtakes_a_request_after_locate_ends_it(site, monkeypatch):
    """The fresh review of #1602: read by the commit's id, a share's header still passed when a
    revocation recorded the share and deleted its ref just after `locate` found it, its gc not
    yet run, and the request served the share's files, with a year's caching, where it had
    ended at once. Read through the store's ref, which the revocation deleted, it ends."""
    sha = site.share("alice", {"a.txt": "one"})
    assert site.request(f"/alice/{sha}/a.txt") == (200, b"one")  # its opening, which takes it
    store, found, real = site.store, site.store.locate, site.store.git
    deleted, release, revoking = threading.Event(), threading.Event(), []

    def held(repo, *args, **kw):  # the revocation's gc, after its ref's deletion, waits
        if args[0] == "gc":
            deleted.set()
            assert release.wait(10)
        return real(repo, *args, **kw)

    def overtaken(slug, tip):
        where = found(slug, tip)
        revoking.append(threading.Thread(target=store.unshare_all, args=(slug, [tip], "t")))
        revoking[0].start()
        assert deleted.wait(10)
        return where

    monkeypatch.setattr(store, "git", held)
    monkeypatch.setattr(store, "locate", overtaken)
    try:
        assert fetch(site, f"/alice/{sha}/a.txt")[::2] == (410, server.ENDED_SHARE)
    finally:
        release.set()
        for thread in revoking:
            thread.join(10)
    monkeypatch.undo()
    assert site.request(f"/alice/{sha}/a.txt") == (404, b"Not found\n")


def test_a_name_that_holds_a_unicode_line_break_makes_no_limit(site):
    """Codex round 1 on #1598: `splitlines` ends a line at `\\u2028` too, which a shared file's
    name may hold, so `Path: a\\u2028Days: 1` read as a limit. Lines end at `\\n` alone."""
    sha, made = limited(site, {"a" + chr(0x2028) + "Days: 1": "one"}, "", "s2")  # U+2028
    site.store.clock = lambda: made + 400 * DAY
    status, headers, body = fetch(site, f"/alice/{sha}/a%E2%80%A8Days%3A%201")
    assert (status, body) == (200, b"one") and "expires" not in headers
