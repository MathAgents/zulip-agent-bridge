"""An answer's snapshot ends `days` after its commit's date (#1595): real git and HTTP through
`test_server`'s site, the store's clock set, so that no test waits; offline, no credentials."""

from __future__ import annotations

import calendar
from email.utils import formatdate
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest
import test_server
from test_server import NAVIGATE, ORG, git, server

pytestmark = pytest.mark.integration
site = test_server.site  # its fixture: a snapshot of alice's, served
DAY = server.DAY

#: Every kind of path under a snapshot: a file, the root, a folder with and without its `/`, a
#: missing file, a denylisted one, a traversal, a rendered view, `?raw=1`, a malformed name,
#: one that isn't UTF-8 (Codex round 1 on #1597).
PATHS = ("note.txt", "", "folder", "folder/", "absent", "auth.json", "%2e%2e/note.txt",
         "docs/README.md", "note.txt?raw=1", "%00", "%ff", "folder/%ff")  # fmt: skip


def made(work, sha: str) -> int:
    return int(git(work, "log", "-1", "--format=%ct", sha))


def test_a_snapshot_is_cached_until_its_end_and_then_every_url_answers_the_same_page(site):
    store, get, sha, _, work, _ = site
    store.fetch_interval = 0.01  # the unknown commit's fetch, at the end, waits out no 5 s
    ends = made(work, sha) + 30 * DAY
    store.clock = lambda: ends - 90
    status, headers, body = get(f"/alice/{sha}/note.txt")
    assert (status, body) == (200, "héllo\n".encode())
    assert headers["Cache-Control"] == "public, max-age=90, must-revalidate, immutable"
    assert headers["Expires"] == formatdate(ends, usegmt=True)
    assert (
        get(f"/alice/{sha}/folder/")[1]["Cache-Control"]
        == "public, max-age=90, must-revalidate, immutable"
    )
    store.days, store.clock = 3650, lambda: ends  # never cached for more than a year
    assert get(f"/alice/{sha}/note.txt")[1]["Cache-Control"] == (
        "public, max-age=31536000, must-revalidate, immutable"  # never reused stale either
    )
    store.days = 30
    seen = set()
    # and a `%2F` that splits as `/` does, before a name that isn't UTF-8 or not (Codex round 2)
    more = [f"/alice/{sha}", f"/Alice/{sha.upper()}/", f"/alice/{sha}%2F%ff", f"/alice/{sha}%2Fa"]
    for path in [*(f"/alice/{sha}/{p}" for p in PATHS), *more]:
        for method in ("GET", "HEAD"):
            for asked in ({}, NAVIGATE):
                status, headers, body = get(path, method, asked)
                assert status == 410 and body == (server.ENDED if method == "GET" else b"")
                headers.pop("Date")
                seen.add(tuple(sorted(headers.items())))
    # one answer for them all, uncached, and nothing of the snapshot in it
    (only,) = seen
    assert dict(only)["Cache-Control"] == "no-store"
    assert dict(only)["Content-Type"] == "text/html; charset=utf-8"
    assert dict(only)["Content-Security-Policy"] == server.SANDBOX
    assert "Expires" not in dict(only) and "Access-Control-Allow-Origin" not in dict(only)
    page = server.ENDED.decode()
    assert "This link has ended" in page and "share link" in page
    assert not any(word in page for word in ("alice", sha, "note", "folder", "README"))
    # a commit the server never knew stays the plain 404
    assert get(f"/alice/{'b' * 40}/note.txt")[::2] == (404, b"Not found\n")


def test_the_ended_page_never_says_the_files_are_there_nor_do_the_documents_that_quote_it():
    """#1599 item 8: an ended snapshot of a deleted repository answers this page too, until a
    check removes its mirror, so its files "may still be" in the repository. Each document that
    quotes the page says the same."""
    said = "files may still be in the participant's repository"
    assert f"has ended. Its {said}.</p>" in server.ENDED.decode()
    root = Path(server.__file__).parents[2]
    for name in ("workshop/files/README.md", "docs/SPEC.md", "docs/ORGANIZERS.md"):
        text = " ".join((root / name).read_text().split())
        assert f"its {said}" in text, name
        assert "files are still in the participant's repository" not in text, name


def test_the_days_are_the_stores_and_its_end_the_commits_own_date(site, monkeypatch):
    """Each snapshot ends at its own commit's date: one made two days before, in the same
    mirror, has ended when the fixture's hasn't, whichever tip the mirror lists first or made
    last (the fresh review of #1597)."""
    store, get, sha, _, work, remote = site
    monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{made(work, sha) - 2 * DAY} +0000")
    old = git(work, "commit-tree", f"{sha}^{{tree}}", "-m", "an older snapshot")
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    git(work, "push", str(remote), f"{old}:refs/zab/turns/a/old")
    store.days, store.clock = 1, lambda: made(work, sha) + DAY - 1
    assert get(f"/alice/{old}/note.txt")[0] == 410  # the first request, which fetches both
    assert (
        get(f"/alice/{sha}/note.txt")[1]["Cache-Control"]
        == "public, max-age=1, must-revalidate, immutable"
    )
    store.clock = lambda: made(work, sha) + DAY
    assert get(f"/alice/{sha}/note.txt")[0] == 410


def test_a_commit_dated_past_the_year_9999_is_served_as_before(site, monkeypatch):
    """A commit's date is whatever its pusher wrote, and no `Expires` names a year past 9999:
    such a snapshot is served, as before #1595, with 9999's last second as its `Expires`, never
    an answer cut off (the fresh review of #1597)."""
    _, get, sha, _, work, remote = site
    year_10000 = calendar.timegm((9999, 12, 31, 23, 59, 59)) + 1  # 10000-01-01T00:00:00Z
    monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{year_10000} +0000")
    far = git(work, "commit-tree", f"{sha}^{{tree}}", "-m", "dated past 9999")
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    git(work, "push", str(remote), f"{far}:refs/zab/turns/far")
    status, headers, body = get(f"/alice/{far}/note.txt")
    assert (status, body) == (200, "héllo\n".encode())
    assert headers["Expires"] == "Fri, 31 Dec 9999 23:59:59 GMT"
    assert headers["Cache-Control"] == "public, max-age=31536000, must-revalidate, immutable"


def test_the_date_is_read_from_the_commit_alone_and_a_tag_is_never_served(site, monkeypatch):
    """Codex round 1 on #1597: one `git log` of the commit asked for, never the dates of every
    tip, and at its first request alone (#1599 item 1); an annotated tag at a turn ref is no
    commit to serve, whatever its commit's date."""
    store, get, sha, _, work, remote = site
    git(work, "tag", "-a", "-m", "a tag", "t1", sha)
    tag = git(work, "rev-parse", "t1")
    git(work, "push", str(remote), f"{tag}:refs/zab/turns/tag")
    calls, original = [], store.git
    monkeypatch.setattr(store, "git", lambda *a, **kw: calls.append(a[1:]) or original(*a, **kw))
    for _ in range(3):  # the first, which fetches, then two of a tip known
        assert get(f"/alice/{sha}/note.txt")[0] == 200
    log = ("log", "-1", "--no-walk", "--format=%H%n%ct%n%B", sha)  # never its parents (#1602)
    assert [args for args in calls if args[0] == "log"] == [log]
    assert not any("committerdate" in " ".join(args) for args in calls)
    store.clock = lambda: made(work, sha) + 400 * DAY
    assert get(f"/alice/{sha}/note.txt")[0] == 410
    assert get(f"/alice/{tag}/note.txt")[::2] == (404, b"Not found\n")


def ran(store, monkeypatch) -> list[str]:
    """The git commands `store` runs from now on, in order: `log`, `cat-file blob`, …"""
    commands, original = [], store.git

    def git_(repo, *args, **kw):
        commands.append(" ".join(args[: 2 if args[0] == "cat-file" else 1]).partition("=")[0])
        return original(repo, *args, **kw)

    monkeypatch.setattr(store, "git", git_)
    return commands


def test_the_git_processes_of_a_snapshots_request(site, monkeypatch):
    """#1599 items 1 and 12: every git process of a request, counted, not `log` alone. The
    commit's header and its date are read at its first request; after that a request runs one
    process before the body slot, the listing of the turn refs, which says that the snapshot is
    still served (`known_tip`), and three in it. The end is read afresh against what is kept:
    the store's days and clock are the request's own."""
    store, get, sha, _, work, _ = site
    assert get(f"/alice/{sha}/note.txt")[0] == 200  # fetched
    store.told.clear()
    commands = ran(store, monkeypatch)
    served = ["cat-file -t", "ls-tree", "cat-file blob"]
    assert get(f"/alice/{sha}/note.txt")[0] == 200
    assert commands == ["for-each-ref", "cat-file --batch-check", "log", *served]
    commands.clear()
    assert get(f"/alice/{sha}/note.txt")[0] == 200
    assert commands == ["for-each-ref", *served]
    commands.clear()
    store.days = 1
    store.clock = lambda: made(work, sha) + DAY
    assert get(f"/alice/{sha}/note.txt")[::2] == (410, server.ENDED)
    assert commands == ["for-each-ref"]


def test_a_date_kept_serves_no_snapshot_whose_ref_is_gone_or_whose_answer_is_revoked(site):
    """#1599 item 1: what is kept says when a snapshot ends, never that it is served. One whose
    date is kept is the plain 404 once a fetch prunes its ref, once its answer is revoked, and
    under another repository's name."""
    store, get, sha, _, work, remote = site
    store.fetch_interval = 0.01
    other = git(work, "commit-tree", f"{sha}^{{tree}}", "-m", "another answer")
    git(work, "push", str(remote), f"{other}:refs/zab/turns/session/2")
    for tip in (sha, other):
        assert get(f"/alice/{tip}/note.txt")[0] == 200
        assert tip in store.told
    assert get(f"/bob/{sha}/note.txt")[0] == 404
    assert store.unshare_answers("alice", other, "test") == ([other], 0)
    assert get(f"/alice/{other}/note.txt")[::2] == (404, b"Not found\n")
    git(remote, "update-ref", "-d", "refs/zab/turns/session/1")
    assert get(f"/alice/{'b' * 40}/x")[0] == 404  # an unknown commit's fetch, which prunes
    assert get(f"/alice/{sha}/note.txt")[::2] == (404, b"Not found\n")
    assert {sha, other} <= set(store.told)


def test_the_dates_kept_are_bounded_the_first_read_going_first(site, monkeypatch):
    """No number of requests grows what the server keeps past `SAID_MAX`; a commit dropped is
    read again, and served by its own date as before."""
    store, get, sha, _, work, remote = site
    monkeypatch.setattr(server, "SAID_MAX", 2)
    tips = [sha]
    for n in (2, 3):
        tips.append(git(work, "commit-tree", f"{sha}^{{tree}}", "-m", f"answer {n}"))
        git(work, "push", str(remote), f"{tips[-1]}:refs/zab/turns/session/{n}")
    for tip in tips:
        assert get(f"/alice/{tip}/note.txt")[0] == 200
    assert list(store.told) == tips[1:]
    headers = get(f"/alice/{sha}/note.txt")[1]
    assert headers["Expires"] == formatdate(made(work, sha) + 30 * DAY, usegmt=True)
    assert list(store.told) == [tips[2], sha]


@pytest.mark.parametrize("kind", ["commit", "tag"])
def test_a_turn_ref_over_the_bound_is_the_plain_404_its_commit_unread(site, monkeypatch, kind):
    """#1599 item 7: `made` had git read a pusher's commit whole (`log`) before a body slot,
    32 requests at once, so a turn ref at a commit with a long message held its size in git
    at each request. A commit over `COMMIT_MAX`, or a tag at a turn ref (whose commit `log`
    reads whole), is the plain 404, its header read alone; the snapshot beside it is served,
    and ends, as before."""
    store, get, sha, _, work, remote = site
    message = work.parent / "message"
    message.write_text("zab turn snapshot big\n\n" + "x\n" * (128 << 10))  # over, with the rest
    tip = git(work, "commit-tree", f"{sha}^{{tree}}", "-F", str(message))
    if kind == "tag":  # a small object at the ref, the big commit behind it
        git(work, "tag", "-a", "-m", "t", "big", tip)
        tip = git(work, "rev-parse", "refs/tags/big")
    git(work, "push", str(remote), f"{tip}:refs/zab/turns/big")
    real, read = server.Store.git, []

    def recorded(store, repo, *args, **kw):
        read.extend([args] if args[0] in ("log", "ls-tree") else [])
        return real(store, repo, *args, **kw)

    monkeypatch.setattr(server.Store, "git", recorded)
    for _ in range(2):  # the first, which fetches it, then one of a tip known
        assert get(f"/alice/{tip}/note.txt")[::2] == (404, b"Not found\n")
    assert read == []
    assert tip not in store.told  # and no date is kept for one (#1599's note, N2)
    ends = made(work, sha) + 30 * DAY
    store.clock = lambda: ends - 90
    status, headers, body = get(f"/alice/{sha}/note.txt")
    assert (status, body) == (200, "héllo\n".encode())
    assert headers["Cache-Control"] == "public, max-age=90, must-revalidate, immutable"
    assert headers["Expires"] == formatdate(ends, usegmt=True)
    store.clock = lambda: ends
    assert get(f"/alice/{sha}/note.txt")[::2] == (410, server.ENDED)


def test_the_bound_is_commit_max_bytes_at_most_and_a_tag_is_never_peeled(site, monkeypatch):
    """The fresh review of #1602: a commit of exactly `COMMIT_MAX` bytes is served, and one a
    byte over is the plain 404, unread; a tag at a turn ref, at a commit within the bound too,
    is read by its own header alone, never peeled to its commit, which reads each tag on the
    way whole."""
    _, get, sha, _, work, remote = site
    probe = git(work, "commit-tree", f"{sha}^{{tree}}", "-m", "x")
    rest = int(git(work, "cat-file", "-s", probe)) - len("x\n")  # its headers, as below
    tips = {}
    for name, size in (("at", server.COMMIT_MAX), ("over", server.COMMIT_MAX + 1)):
        (work.parent / name).write_text("x" * (size - rest - 1) + "\n")
        tips[name] = git(work, "commit-tree", f"{sha}^{{tree}}", "-F", str(work.parent / name))
        assert int(git(work, "cat-file", "-s", tips[name])) == size
    git(work, "tag", "-a", "-m", "t", "at", tips["at"])
    tips["tag"] = git(work, "rev-parse", "refs/tags/at")
    for name, tip in tips.items():
        git(work, "push", str(remote), f"{tip}:refs/zab/turns/bound/{name}")
    real, read = server.Store.git, []

    def recorded(store, repo, *args, **kw):
        read.extend([args[0]] if args[0] in ("log", "ls-tree") else [])
        return real(store, repo, *args, **kw)

    monkeypatch.setattr(server.Store, "git", recorded)
    assert get(f"/alice/{tips['at']}/note.txt")[::2] == (200, "héllo\n".encode())  # fetches
    read.clear()
    for name in ("over", "tag"):
        assert get(f"/alice/{tips[name]}/note.txt")[::2] == (404, b"Not found\n")
    assert read == []


def test_a_tip_is_read_without_its_parents(site):
    """Codex round 1 on #1602: `log -1` reads the commit's parents too, whole, to walk them, so
    a small tip whose parent is a large commit passed `fits`, and git read the parent before a
    body slot. `--no-walk` reads the tip alone. Here the parent's object is taken out of the
    mirror after its fetch, so that any read of it fails: the tip is served by its own date."""
    store, get, sha, _, work, remote = site
    parent = git(work, "commit-tree", f"{sha}^{{tree}}", "-m", "a parent")
    tip = git(work, "commit-tree", f"{sha}^{{tree}}", "-p", parent, "-m", "zab fork base x")
    git(work, "push", str(remote), f"{tip}:refs/zab/turns/fork")
    assert get(f"/alice/{tip}/note.txt")[0] == 200  # the first, which fetches both
    (store.cache / "alice.git" / "objects" / parent[:2] / parent[2:]).unlink()
    store.told.clear()  # so that the tip is read again (#1599 item 1)
    status, headers, body = get(f"/alice/{tip}/note.txt")
    assert (status, body) == (200, "héllo\n".encode())
    assert headers["Expires"] == formatdate(made(work, tip) + 30 * DAY, usegmt=True)


def test_a_ref_pruned_after_it_was_found_answers_as_its_commit(site, monkeypatch):
    """`prepare` reads the date, and its header first (#1599 item 7), from the commit by its
    id: a fetch that prunes the turn ref just after `locate` found it leaves the object, so the
    request answers as the commit does, never by what the refs list then."""
    store, get, sha, _, _, _ = site
    assert get(f"/alice/{sha}/note.txt")[0] == 200  # the first, which fetches
    store.told.clear()  # so that the date is read again (#1599 item 1)
    found = store.locate

    def pruned(slug, tip):
        where = found(slug, tip)
        git(store.cache / "alice.git", "update-ref", "-d", "refs/zab/turns/session/1")
        return where

    monkeypatch.setattr(store, "locate", pruned)
    assert get(f"/alice/{sha}/note.txt")[::2] == (200, "héllo\n".encode())


def test_the_days_are_read_as_the_organization_is_and_a_bad_value_stops_the_service(
    tmp_path, monkeypatch, capsys, caplog
):
    """`--snapshot-days`, by default `$ZAB_FILES_SNAPSHOT_DAYS` (the unit's EnvironmentFile),
    else 30: 1 to 3650, and the service exits 78 (EX_CONFIG) on anything else, before it serves;
    nothing turns the rule off. A deployer's command needs none."""
    served = Mock(side_effect=SystemExit("served"))
    monkeypatch.setattr(server.Server, "serve_forever", served)
    monkeypatch.setattr(server.Checker, "start", Mock())
    monkeypatch.setattr(server, "journal", Mock())
    argv = ["--cache", str(tmp_path / "cache"), "--shares", str(tmp_path / "shares"),
            "--port", "0", "--org", ORG]  # fmt: skip
    for bad in ("0", "-1", "+5", "030", "3651", "1.5", "thirty", "٣٠"):
        monkeypatch.setenv(server.DAYS_ENV, bad)
        assert server.main(argv) == server.EX_CONFIG
        assert f"not a number of days: ZAB_FILES_SNAPSHOT_DAYS={bad!r}" in capsys.readouterr().err
        assert server.main([*argv, "purge", "alice"]) == 0
    served.assert_not_called()
    stores = []
    monkeypatch.setattr(server, "Server", lambda _, store: stores.append(store) or MagicMock())
    for given in ("", " 60\n"):  # as an EnvironmentFile may leave it
        monkeypatch.setenv(server.DAYS_ENV, given)
        assert server.main(argv) == 0
    monkeypatch.delenv(server.DAYS_ENV)
    assert server.main(argv) == 0
    assert server.main([*argv, "--snapshot-days", "3650"]) == 0
    assert [store.days for store in stores] == [30, 60, 30, 3650]
    assert caplog.text.count("answer links end 60 days after their snapshot") == 1
