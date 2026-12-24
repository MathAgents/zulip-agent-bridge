"""A share store some part of which can't be read, its permissions changed by hand or its disk
failing (#1606, what the reviews of #1686 left): what can't be read is never taken for empty, and
then pruned or written over. Real git and HTTP to local bare repositories through `test_shares`'
site, GitHub's API faked; offline."""

from __future__ import annotations

import contextlib
import errno
import os
from pathlib import Path

import pytest
from test_live import TOKEN, cut_move, later, live, recheck, where
from test_revoked_record import not_root
from test_shares import Site, git, held, server
from test_unshare_answers import run

pytestmark = pytest.mark.integration


@pytest.fixture
def site(tmp_path, monkeypatch):
    site = Site(tmp_path)
    monkeypatch.setattr(server, "journal", lambda message: None)
    yield site
    site.close()


@contextlib.contextmanager
def closed(path: Path, mode: int = 0):
    """`path` at mode 000, or `mode`, then as it was."""
    before = path.stat().st_mode & 0o777
    path.chmod(mode)
    try:
        yield
    finally:
        path.chmod(before)


def taken(site, ref: str) -> str:
    """A share of alice's, `<ref>.txt`, opened, so that the store holds it."""
    sha = site.share("alice", {f"{ref}.txt": ref}, ref=ref)
    assert site.request(f"/alice/{sha}/{ref}.txt")[0] == 200
    return sha


def said(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "refs" in r.getMessage()]


UNLISTED = (
    "share refs unreadable repo=alice: Permission denied: no file of a revoked link is deleted "
    "until they can be read"
)
KEPT = "revoked refs kept repo=alice: {} not deleted; the hourly check tries again"


@not_root
@pytest.mark.parametrize("what", ["the shares' directory", "one share's ref"])
def test_a_revocation_never_prunes_a_share_whose_ref_cant_be_read(site, caplog, what):
    """The review of #1686, N9: git lists no ref of a directory it can't read, with no error, so the
    gc after a link's revocation deleted the files of every share kept there. Nothing is deleted
    then: the link stops, the journal says why its files stay, and once the directory reads, the
    shares open as before and the hourly check deletes what was revoked. A ref's own file that
    can't be read stopped git's gc itself, and the revoked files stayed for good."""
    kept = [taken(site, "one"), taken(site, "two")]
    version = live(site, {"a.txt": "live"}, "live.dash.1")
    store = site.store.shares / "alice.git"
    shares = store / "refs/zab/shares"
    git(site.remotes / "alice.git", "update-ref", "-d", f"refs/zab/live/dash/{TOKEN}")
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/live.dash.1")
    caplog.clear()
    with closed(shares if what == "the shares' directory" else shares / kept[0]):
        assert TOKEN in site.store.check_shares(site.api, "alice")
        assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404
    for sha, name in zip(kept, ("one", "two"), strict=True):
        assert site.request(f"/alice/{sha}/{name}.txt") == (200, name.encode())
    seen = 1 if what == "the shares' directory" else 2  # the link's own ref, and its version's
    assert said(caplog) == [UNLISTED, KEPT.format(seen)]
    site.store.check_all_shares(site.api)
    assert site.request(f"/alice/{version}/a.txt")[0] == 404
    assert not held(store, version) and site.store.live_store(store) == {}


@not_root
def test_what_git_never_reads_as_a_ref_holds_up_no_revocation(site):
    """Codex round 6 on #1743: a lock that a killed git left beside a ref names no share, nor does a
    hidden file: git reads neither. Taken for refs, and not to be read, they kept the revoked files
    on disk for good."""
    sha, store = taken(site, "one"), site.store.shares / "alice.git"
    lock, hidden = (store / "refs/zab/shares" / name for name in (f"{sha}.lock", ".one.swp"))
    for path in (lock, hidden):
        path.touch(0)
    os.utime(lock, (1, 1))
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/one")
    assert site.store.check_shares(site.api, "alice") == [sha]
    assert not held(store, sha) and not lock.exists()


@not_root
def test_a_stores_refs_are_read_through_a_link_and_without_waiting(site):
    """The review of #1743: the shares' directory a link, to a disk not mounted or one that can't be
    read, is one that git takes for empty too, and a revocation deleted every share's files; and
    the check waited for good at a FIFO, its store's lock held, and the hourly check with it."""
    store, disk = site.store.shares / "alice.git", site.tmp / "disk"
    (store / "refs/zab").mkdir(parents=True)
    os.mkfifo(store / "refs/pipe")
    (store / "refs/zab/shares").symlink_to(disk)
    assert not site.store.whole(store)
    disk.mkdir()
    assert site.store.whole(store)
    with closed(disk):
        assert not site.store.whole(store)


def test_a_revocation_prunes_nothing_while_packed_refs_is_empty(site, caplog):
    """The review of #1743: `packed-refs` emptied, by a failing disk say, is no refs to git, with no
    error, and a revocation deleted the files of every share packed there. They stay until the file
    is back; a share or a live link still on GitHub doesn't wait for that. git itself never leaves
    the file empty: a store that packed nothing has none, and one whose refs all went keeps the
    header line, and both prune."""
    kept, version = taken(site, "one"), live(site, {"a.txt": "live"}, "live.dash.1")
    store = site.store.shares / "alice.git"
    packed = store / "packed-refs"
    assert not packed.exists() and site.store.whole(store)
    git(store, "pack-refs", "--all")
    revoked, before = taken(site, "two"), packed.read_bytes()
    packed.write_bytes(b"")
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/two")
    caplog.clear()
    assert site.store.check_shares(site.api, "alice") == [revoked]
    empty = UNLISTED.replace("Permission denied", "packed-refs is empty")
    assert said(caplog) == [empty, KEPT.format(1)]
    assert held(store, kept) and held(store, revoked)
    site.store.check_all_shares(site.api)
    assert where(site) == f"/alice/{version}/a.txt" and packed.read_bytes() == b""
    assert site.request(f"/alice/{kept}/one.txt") == (200, b"one")
    packed.write_bytes(before)
    site.store.check_all_shares(site.api)
    assert held(store, kept) and not held(store, revoked)
    assert run(site, "unshare", "alice", "all") == 0
    assert len(packed.read_text().splitlines()) == 1 and site.store.whole(store)
    assert not held(store, kept)


@not_root
def test_a_revocation_by_hand_says_that_the_files_stay(site, capsys):
    """The same by a deployer's `unshare`, the shares packed by an earlier gc, less one taken since,
    alone in the directory that can't be read: main deleted that one's files. The command exits 1
    and says that the revoked share's files stay on disk; run again after the repair, it deletes
    them."""
    revoked, packed = taken(site, "one"), taken(site, "two")
    store = site.store.shares / "alice.git"
    git(store, "pack-refs", "--all")
    since = taken(site, "three")
    with closed(store / "refs/zab/shares"):
        assert run(site, "unshare", "alice", revoked) == 1
    for sha, name in ((packed, "two"), (since, "three")):
        assert site.request(f"/alice/{sha}/{name}.txt")[0] == 200
    shown = capsys.readouterr()
    assert shown.out == f"revoked one ({revoked[:12]}) of alice\n"
    assert "its ref couldn't be deleted, so its files stay on disk, never served" in shown.err
    assert site.request(f"/alice/{revoked}/one.txt")[0] == 404 and held(store, revoked)
    assert run(site, "unshare", "alice", revoked) == 0
    assert not held(store, revoked) and held(store, since)


@not_root
@pytest.mark.parametrize("what", ["refs/zab", "refs/zab/shares"])
def test_a_links_versions_that_cant_be_seen_are_said_by_hand(site, capsys, what):
    """The review of #1743: a live link revoked by hand while its versions' refs can't be read. The
    command said that its files are never served, or `revoked` alone, exit 0, and the version's own
    link opened again after the repair, for good. It says so, and run again revokes it."""
    version = live(site, {"a.txt": "live"}, "live.dash.1")
    with closed(site.store.shares / "alice.git" / what):
        assert run(site, "unshare", "alice", "dash") == 1
    assert "a live link not named below may open again once they can" in capsys.readouterr().err
    assert site.request(f"/alice/{version}/a.txt")[0] == 200
    assert run(site, "unshare", "alice", "dash") == 0
    assert site.request(f"/alice/{version}/a.txt")[0] == 404


@not_root
def test_a_recheck_is_no_404_while_a_ref_cant_be_read(site):
    """`zab share --revoke` takes a recheck's 404 for a revocation (#1282). With its ref in a
    directory that can't be read, or its ref's own file (Codex round 2 on #1743), a share's or a
    live link's was one, and the link opened again after the repair, until the hourly check. It is
    a 503 meanwhile, then the revocation; one of a repository with no store stays a 404. A live
    link's is one too when the link is revoked and its versions can't be seen: a 200 says that
    every share was checked (round 1), so a share kept is a 503 too (round 3)."""
    version = live(site, {"a.txt": "live"}, "live.dash.1")
    store = site.store.shares / "alice.git"
    github = site.remotes / "alice.git"
    links, shares = store / "refs/zab/live", store / "refs/zab/shares"
    with closed(links):
        assert site.request(f"/_zab/recheck/alice/{version}", "POST")[0] == 503
    later(site.store)
    assert site.request(f"/_zab/recheck/alice/{version}", "POST") == (200, b"kept\n")
    git(github, "update-ref", "-d", f"refs/zab/live/dash/{TOKEN}")
    git(github, "update-ref", "-d", "refs/zab/shares/live.dash.1")
    for path, mode in ((links, 0), (links, 0o400), (links / TOKEN, 0)):
        with closed(path, mode):
            assert recheck(site)[0] == recheck(site, "0" * 32)[0] == 503
    assert recheck(site, "0" * 32)[0] == 404
    for path, mode in ((shares, 0o400), (shares / version, 0)):
        with closed(path, mode):
            assert site.request(f"/_zab/recheck/alice/{version}", "POST")[0] == 503
    with closed(shares):
        assert site.request(f"/_zab/recheck/alice/{version}", "POST")[0] == 503
        assert site.request(f"/_zab/recheck/bob/{version}", "POST")[0] == 404
        assert recheck(site)[0] == 503 and site.store.revoked(store) == {TOKEN}
        assert recheck(site)[0] == 404
    later(site.store)
    assert site.request(f"/_zab/recheck/alice/{version}", "POST") == (200, b"revoked\n")
    assert site.request(f"/_zab/recheck/alice/{version}", "POST")[0] == 404


@not_root
@pytest.mark.parametrize(("what", "mode"), [("shares", 0), ("live", 0o300)])
def test_a_link_stays_on_a_revoked_share_while_nothing_can_be_pruned(site, monkeypatch, what, mode):
    """The other gc, a live link's as it leaves a version revoked before, deleted a share it
    couldn't list. The link waits: moved without that gc, it would leave the version's files for
    good (Codex round 1 on #1743), and so with its own ref not to be seen, in a directory where git
    can still replace it (round 2). The hourly check moves it, and prunes, after the repair."""
    first, second = cut_move(site, monkeypatch)
    store = site.store.shares / "alice.git"
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/live.dash.1")
    assert site.store.check_shares(site.api, "alice") == [first]  # the link still reaches it
    if what == "shares":  # the version it moves to, seen all the same
        git(store, "pack-refs", "--all")
    else:  # the link's ref, a file of its own again
        for change in (["-d", server.LIVE_REFS + TOKEN], [server.LIVE_REFS + TOKEN, first]):
            git(store, "update-ref", *change)
    since = taken(site, "three")
    with closed(store / "refs/zab" / what, mode):
        answer = recheck(site)[0]
    assert site.request(f"/alice/{since}/three.txt") == (200, b"three")
    assert answer == 503 and site.store.live_store(store) == {TOKEN: first}
    site.store.check_all_shares(site.api)
    assert where(site) == f"/alice/{second}/a.txt" and not held(store, first)
    assert held(store, since)


@not_root
def test_taking_a_share_deletes_none_whose_ref_it_cant_list(site):
    """git's own gc after the fetch that takes a share, once the store has some 6,700 loose objects
    (here 1, so that it runs): main deleted every share older than two weeks whose ref it couldn't
    list. The three objects are what git counts, a sample in `objects/17`."""
    old, store = taken(site, "one"), site.store.shares / "alice.git"
    git(store, "config", "gc.auto", "1")
    for number in ("32", "119", "334"):
        (site.tmp / number).write_text(number)
        assert git(store, "hash-object", "-w", str(site.tmp / number)).startswith("17")
    for loose in (store / "objects").glob("??/*"):
        os.utime(loose, (1, 1))
    new = site.share("alice", {"a.txt": "new"}, ref="new")
    with closed(store / "refs/zab/shares"):
        assert site.request(f"/alice/{new}/a.txt")[0] == 404
    assert site.request(f"/alice/{old}/one.txt") == (200, b"one")


@not_root
@pytest.mark.parametrize("kind", [server.SHARE_IDS, server.SHARE_NAMES])
def test_a_file_of_the_store_that_cant_be_read_is_never_written_over(site, kind):
    """The shares' IDs, or their names, there and not to be read: main took them for none, and the
    next share's record replaced them, so that the hourly check never revoked an earlier share
    again. The new share waits, 503, until the file reads."""
    taken(site, "one")
    store = site.store.shares / "alice.git"
    before = (store / kind).read_bytes()
    sha = site.share("alice", {"a.txt": "new"}, ref="new")
    with closed(store / kind):
        assert site.request(f"/alice/{sha}/a.txt")[0] == 503
    assert (store / kind).read_bytes() == before
    assert site.request(f"/alice/{sha}/a.txt") == (200, b"new")
    assert len(site.store.recorded(store, kind)) == 2


@not_root
def test_the_hourly_check_says_that_the_stores_cant_be_listed(site, caplog):
    """Codex 7999299770 on #1686: with the stores' own directory not to be read, the check found no
    store and said `0 repositories with shares`, and nothing more, while it revoked nothing. A host
    that has taken no share yet has no such directory: that is no fault."""
    assert not site.store.shares.exists() and site.store.check_all_shares(site.api) == {}
    assert caplog.records[-1].getMessage() == "share check: 0 repositories with shares; revoked 0"
    sha = taken(site, "one")
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/one")
    with closed(site.store.shares):
        assert site.store.check_all_shares(site.api) == {}
    assert caplog.records[-1].getMessage() == (
        "share check: 0 repositories with shares; revoked 0; not checked, record unreadable: every "
        "repository (their directory: Permission denied)"
    )
    assert site.store.check_all_shares(site.api) == {"alice": [sha]}


@not_root
def test_the_hourly_check_says_whose_ids_cant_be_read(site, caplog, monkeypatch):
    """The review of #1743, N1: without a repository's `zab-share-ids` the check revokes nothing
    there, and its line said so of no repository."""
    sha = taken(site, "one")
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/one")
    ids = site.store.shares / "alice.git" / server.SHARE_IDS
    said = "share check: 1 repositories with shares; revoked 0; not checked, record unreadable: "
    with closed(ids):
        assert site.store.check_all_shares(site.api) == {}
    assert caplog.records[-1].getMessage() == f"{said}alice (zab-share-ids: Permission denied)"
    before = ids.read_bytes()
    ids.write_bytes(b"\xff" + before)
    assert site.store.check_all_shares(site.api) == {}
    assert caplog.records[-1].getMessage() == f"{said}alice (zab-share-ids: UnicodeDecodeError)"
    ids.write_bytes(before)
    # a read that fails once: said by the check that revoked nothing for it (Codex on #1764)
    read, failing = Path.read_text, [OSError(errno.EIO, "Input/output error")]

    def once(path, *args, **kwargs):
        if path == ids and failing:
            raise failing.pop()
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", once)
    assert site.store.check_all_shares(site.api) == {}
    assert caplog.records[-1].getMessage() == f"{said}alice (zab-share-ids: Input/output error)"
    assert site.store.check_all_shares(site.api) == {"alice": [sha]}


def test_the_readmes_steps_for_a_store_that_has_lost_a_file(site, capsys):
    """The review of #1764: a store whose record is gone opens every revoked link, until a directory
    in the record's place refuses the repository again; a share whose ref an emptied `packed-refs`
    lost is no share to `unshare` until its link is opened; and a damaged `zab-share-ids` out of the
    way, shares are taken again. None needs a restart. Without `zab-share-names`, a live link's
    revocation leaves its version, which its own link revokes (Codex on #1764)."""
    store = site.store.shares / "alice.git"
    shas = {name: taken(site, name) for name in ("one", "two")}
    assert run(site, "unshare", "alice", "one") == 0
    (store / server.REVOKED).unlink()
    assert site.request(f"/alice/{shas['one']}/one.txt")[0] == 200
    (store / server.REVOKED).mkdir()
    assert [site.request(f"/alice/{sha}/{name}.txt")[0] for name, sha in shas.items()] == [503] * 2
    (store / server.REVOKED).rmdir()

    (store / server.SHARE_IDS).write_bytes(b"\xff")
    new = site.share("alice", {"new.txt": "new"}, ref="new")
    assert site.request(f"/alice/{new}/new.txt")[0] == 503
    (store / server.SHARE_IDS).rename(store / f"{server.SHARE_IDS}.old")
    assert site.request(f"/alice/{new}/new.txt")[0] == 200

    git(store, "pack-refs", "--all")
    (store / "packed-refs").write_bytes(b"")
    link = f"https://files.example/alice/{shas['two']}/two.txt"
    assert run(site, "unshare", "alice", link) == 1
    assert "no such share of alice" in capsys.readouterr().err
    assert site.request(f"/alice/{shas['two']}/two.txt")[0] == 200
    assert run(site, "unshare", "alice", link) == 1
    assert f"revoked two ({shas['two'][:12]}) of alice" in capsys.readouterr().out
    assert site.request(f"/alice/{shas['two']}/two.txt")[0] == 404

    version, names = live(site, {"a.txt": "live"}, "live.dash.1", name="bob"), server.SHARE_NAMES
    (site.store.shares / f"bob.git/{names}").rename(site.store.shares / f"bob.git/{names}.old")
    site.store.check_all_shares(site.api)  # the link's name is back, never its version's
    assert site.store.list_live("bob") == [(TOKEN, "dash", version)]
    assert run(site, "unshare", "bob", f"https://files.example/bob/live/{TOKEN}/a.txt") == 0
    assert where(site, name="bob") is None and site.request(f"/bob/{version}/a.txt")[0] == 200
    assert run(site, "shares", "bob") == 0
    name, link = capsys.readouterr().out.splitlines()[-1].split("\t")[1:4:2]
    assert (name, link) == ("?", f"/bob/{version}/") and run(site, "unshare", "bob", link) == 0
    assert site.request(f"/bob/{version}/a.txt")[0] == 404


def test_the_hourly_check_says_which_repository_has_a_share_without_its_id(site, caplog):
    """Codex on #1762: `zab-share-ids` deleted, or written anew by a later share, gives no error,
    and the check never revokes a share that has no ID in it. A store that never had a share says
    nothing, nor does a live link whose own ID a rollback dropped, checked by its share's. A
    revocation by hand needs no ID, and ends the line."""
    line = "share check: {} repositories with shares; revoked {}"
    odd = "; not checked, record unreadable: alice (zab-share-ids: a share without its ID)"
    store, answers = site.store.shares / "alice.git", site.api.answers
    ids = store / server.SHARE_IDS

    def check() -> str:
        site.store.check_all_shares(site.api)
        return caplog.records[-1].getMessage()

    store.mkdir(parents=True)
    site.store.record_revoked(store, ["f" * 40])  # an answer revoked, before any share
    assert check() == line.format(0, 0) and not ids.exists()
    version = live(site, {"a.txt": "live"}, "live.dash.1")
    ids.write_text("".join(row for row in ids.read_text().splitlines(True) if TOKEN not in row))
    site.api.answers = {}  # its repository gone: the check records no ID again
    assert check() == line.format(1, 0)
    assert version in ids.read_text() and TOKEN not in ids.read_text()
    site.api.answers = answers
    ids.unlink()
    assert check() == line.format(1, 0) + odd
    sha = taken(site, "one")
    assert ids.read_text().startswith(sha) and check() == line.format(1, 0) + odd
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/one")
    assert check() == line.format(1, 1) + odd and where(site) == f"/alice/{version}/a.txt"
    assert run(site, "unshare", "alice", "all") == 0 and check() == line.format(0, 0)
    sha = taken(site, "two")
    ids.write_text(ids.read_text().replace(f"{sha} 1", f"{sha} ?"))
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/two")
    assert check() == line.format(1, 0) + odd
    assert site.request(f"/_zab/recheck/alice/{sha}", "POST")[0] == 503  # `zab share --revoke`'s
    assert site.request(f"/alice/{sha}/two.txt") == (200, b"two")
    assert run(site, "unshare", "alice", f"https://files.example/alice/{sha}/two.txt") == 0
    assert check() == line.format(0, 0)


@not_root
def test_a_purge_says_what_it_couldnt_delete(site, capsys, monkeypatch):
    """#1673's review: `purge` said `removed`, exit 0, whatever stayed of the mirror, and the next
    one `no mirror`. It names what is left, in the journal too, and exits 1 until all is gone."""
    logged = []
    monkeypatch.setattr(server, "journal", logged.append)
    assert site.request(f"/alice/{site.turns['alice']}/")[0] == 200
    mirror = site.store.cache / "alice.git"
    gone = mirror.with_name("alice.git.gone")
    left = f"; still on the disk: {gone}"
    (mirror / "objects").chmod(0o500)  # its entries can't be deleted
    try:
        for found in ("removed", "no"):
            assert run(site, "purge", "alice") == 1
            assert capsys.readouterr().out == f"{found} mirror of alice{left}\n"
    finally:
        (gone / "objects").chmod(0o700)
    # the mirrors' own directory closed: `exists` is False there on Python 3.14, so `purge` said
    # `no mirror`, exit 0 (Codex round 4 on #1743); the one above it closed, a traceback (round 5)
    unknown = "whether a mirror of alice is left isn't known: Permission denied"
    for directory in (site.store.cache, site.store.cache.parent):
        with closed(directory):
            assert run(site, "purge", "alice") == 1
        assert capsys.readouterr().out == f"{unknown}\n" and gone.exists()
    assert run(site, "purge", "alice") == 0
    assert capsys.readouterr().out == "no mirror of alice\n" and not gone.exists()
    assert logged == [
        f"purge: removed mirror of alice{left}",
        f"purge: no mirror of alice{left}",
        *[f"purge: {unknown}"] * 2,
        "purge: no mirror of alice",
    ]
