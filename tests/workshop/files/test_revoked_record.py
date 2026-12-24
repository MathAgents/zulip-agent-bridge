"""The record of revocations, a share store's `zab-revoked` (#1608): written whole, by a rename
under the store's lock, and read word by word, each by itself, so that an append cut short
before, or a byte that is no ASCII, voids no revocation. Each for a share (`server.py unshare`)
and an answer (`server.py unshare-answer`), and the hourly check's retirement of a live link.
Real git and HTTP to local bare repositories through `test_shares`' site, GitHub's API faked;
offline."""

from __future__ import annotations

import contextlib
import errno
import os
import resource
import shutil
import signal
import stat
from http.client import HTTPConnection
from pathlib import Path

import pytest
from test_live import OTHER, TOKEN, cut_at_the_link, point
from test_shares import Site, git, server
from test_unshare_answers import answer, run

pytestmark = pytest.mark.integration

#: A commit's first 17 digits with no newline, as an append cut short left them before #1608.
FRAGMENT = "0123456789abcdef0"
#: A revocation recorded before.
BEFORE = "c" * 40


@pytest.fixture
def site(tmp_path, monkeypatch):
    site = Site(tmp_path)
    monkeypatch.setattr(server, "journal", lambda message: None)
    yield site
    site.close()


def opened(site) -> tuple[str, str]:
    """A share of alice's taken into its store, and alice's answer fetched: both open."""
    shared, sha = site.share("alice", {"a.txt": "shared"}), site.turns["alice"]
    assert site.request(f"/alice/{shared}/a.txt") == (200, b"shared")
    assert site.request(f"/alice/{sha}/note.txt")[0] == 200
    return shared, sha


def served(site, shared: str, sha: str) -> tuple[int, int]:
    """Each link's status after a fetch, which takes a share whose ref is on GitHub again
    unless the record names it."""
    site.store.last_fetch.clear()
    return site.request(f"/alice/{shared}/a.txt")[0], site.request(f"/alice/{sha}/note.txt")[0]


def test_a_revocation_after_a_record_cut_short_is_a_line_of_its_own(site, capsys):
    """The record ends in a fragment; `unshare` of a share, then (after another fragment)
    `unshare-answer`: each commit is a line of its own, the fragments are gone, and both links
    answer 404, the share's ref still on GitHub. Main's append ran each commit into the fragment
    before it, so that the next fetch took the share again and the answer stayed open."""
    shared, sha = opened(site)
    store = site.store.shares / "alice.git"
    record = store / server.REVOKED
    record.write_text(f"{BEFORE}\n{FRAGMENT}", encoding="ascii")
    assert run(site, "unshare", "alice", shared) == 0
    assert capsys.readouterr().out == f"revoked s1 ({shared[:12]}) of alice\n"
    with record.open("a", encoding="ascii") as out:
        out.write(FRAGMENT)
    assert run(site, "unshare-answer", "alice", sha) == 0
    assert capsys.readouterr().out == f"revoked answer ({sha[:12]}) of alice\n"
    assert served(site, shared, sha) == (404, 404)
    assert {shared, sha} <= site.store.revoked(store)
    assert record.read_text(encoding="ascii") == f"{BEFORE}\n{shared}\n{sha}\n"


def test_a_line_with_a_byte_that_is_no_ascii_voids_no_other_revocation(site, capsys):
    """A line with a byte that is no ASCII, between the share's and the answer's: both still
    answer 404, where main read the whole record as none and served them again. Words split at
    whitespace count each, as main read them (Codex round 1): the share's shares its line with
    another key, after a tab. The next write leaves the bad word out, and puts each key on a
    line of its own."""
    shared, sha = opened(site)
    assert run(site, "unshare", "alice", shared) == 0
    assert run(site, "unshare-answer", "alice", sha) == 0
    capsys.readouterr()
    record = site.store.shares / "alice.git" / server.REVOKED
    bad = b"c" * 20 + b"\xe9" + b"c" * 19  # a revocation with one byte gone wrong
    record.write_bytes(f"{shared}\t{BEFORE}\n".encode() + bad + f"\n{sha}\n".encode())
    assert served(site, shared, sha) == (404, 404)
    assert {shared, BEFORE, sha} <= site.store.revoked(site.store.shares / "alice.git")
    other = answer(site, "alice", 2, "<p>two</p>")
    assert site.request(f"/alice/{other}/page.html") == (200, b"<p>two</p>")
    assert run(site, "unshare-answer", "alice", other) == 0
    assert record.read_bytes() == f"{shared}\n{BEFORE}\n{sha}\n{other}\n".encode()
    assert served(site, shared, sha) == (404, 404)
    assert site.request(f"/alice/{other}/page.html")[0] == 404


#: Root reads a file, and enters a directory, of mode 000 (Codex round 5 on #1686).
not_root = pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file of mode 000")


def refusing(record: Path, number: int):
    """`os.open`, which fails with the error `number` for `record` alone."""
    real = os.open

    def opened_or_not(path, *args, **kwargs):
        if path == record:
            raise OSError(number, os.strerror(number))
        return real(path, *args, **kwargs)

    return opened_or_not


@contextlib.contextmanager
def failing(cut: str, record: Path, monkeypatch):
    """The record's write fails part-way: the rename refused (a full disk's `ENOSPC`), or a
    file size limit that cuts a write short, as a full disk does, 20 bytes past the record's
    size, so that main's append left a fragment there; or the record can't be read (an I/O
    error, where main's append went through), which a writer must never take for an empty one
    and write over (the fresh review)."""
    if cut == "read":
        with monkeypatch.context() as patch:
            patch.setattr(server.os, "open", refusing(record, errno.EIO))
            yield
        return
    if cut == "rename":
        replace = os.replace

        def refused(source, target):
            if Path(target) == record:
                raise OSError(errno.ENOSPC, "No space left on device")
            return replace(source, target)

        with monkeypatch.context() as patch:
            patch.setattr(server.os, "replace", refused)
            yield
        return
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # a write past it fails, EFBIG
    resource.setrlimit(resource.RLIMIT_FSIZE, (record.stat().st_size + 20, hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        signal.signal(signal.SIGXFSZ, handler)


@pytest.mark.parametrize("cut", ["write", "rename", "read"])
def test_a_write_that_fails_leaves_the_record_as_it_was(site, capsys, monkeypatch, cut):
    """The temporary file's write cut short, the rename refused, or the record unreadable: each
    command says so, and not that the store is busy (#1606 item 15), exit 1; the record is byte
    for byte as it was, no temporary file is left, and both links still open, so nothing was
    revoked."""
    shared, sha = opened(site)
    store = site.store.shares / "alice.git"
    record = store / server.REVOKED
    record.write_text(f"{BEFORE}\n", encoding="ascii")
    for command, each in (
        (("unshare", "alice", shared), f"s1 ({shared[:12]})"),
        (("unshare-answer", "alice", sha), f"answer ({sha[:12]})"),
    ):
        with failing(cut, record, monkeypatch):
            assert run(site, *command) == 1, command
        said = "can't be read or written (a full disk, say): try again once it can\n"
        if cut == "read":  # `unshare` reads it before anything else (#1606 item 23)
            each = each if command[0] == "unshare-answer" else None
            said = (
                "of revocations can't be read (Input/output error): workshop/files/README.md, "
                "*The record*, says what to do\n"
            )
        what = f"not revoked: {each} of alice" if each else "nothing revoked of alice"
        assert capsys.readouterr().err.endswith(f"{what}: its record {said}"), command
        assert record.read_bytes() == f"{BEFORE}\n".encode(), command
        assert [p.name for p in store.iterdir() if p.name.startswith(server.REVOKED)] == [
            server.REVOKED
        ]
    assert served(site, shared, sha) == (200, 200)


def test_a_reader_during_a_write_sees_the_old_record_or_the_new_one(site, capsys, monkeypatch):
    """The record is replaced by a rename: until it, a read sees the old record whole, while
    the new one is whole in its temporary file; after it, the new one. Main appended in place,
    where a read in between could see a line cut short."""
    shared, sha = opened(site)
    store = site.store.shares / "alice.git"
    record = store / server.REVOKED
    record.write_text(f"{BEFORE}\n", encoding="ascii")
    replace, seen = os.replace, []

    def watched(source, target):
        if Path(target) == record:
            seen.append((site.store.revoked(store), record.read_text(), Path(source).read_text()))
        replace(source, target)
        if Path(target) == record:
            seen.append(site.store.revoked(store))

    monkeypatch.setattr(server.os, "replace", watched)
    assert run(site, "unshare", "alice", shared) == 0
    assert run(site, "unshare-answer", "alice", sha) == 0
    capsys.readouterr()
    assert seen == [
        ({BEFORE}, f"{BEFORE}\n", f"{BEFORE}\n{shared}\n"),
        {BEFORE, shared},
        ({BEFORE, shared}, f"{BEFORE}\n{shared}\n", f"{BEFORE}\n{shared}\n{sha}\n"),
        {BEFORE, shared, sha},
    ]


def test_a_rewritten_record_keeps_its_mode_and_a_new_one_is_the_stores(site, capsys):
    """A record rewritten, a file anew, keeps its mode and owner (here 0640, for a share and an
    answer); a record made anew, in bob's store made for it, is 0600, as the store's other
    files are made."""
    shared, sha = opened(site)
    record = site.store.shares / "alice.git" / server.REVOKED
    record.write_text(f"{BEFORE}\n", encoding="ascii")
    record.chmod(0o640)
    for command in (("unshare", "alice", shared), ("unshare-answer", "alice", sha)):
        before = record.stat()
        assert run(site, *command) == 0, command
        after = record.stat()
        assert after.st_ino != before.st_ino, command  # a file anew, renamed over it
        assert stat.S_IMODE(after.st_mode) == 0o640 and after.st_uid == before.st_uid, command
    assert record.read_text(encoding="ascii") == f"{BEFORE}\n{shared}\n{sha}\n"
    bob = site.turns["bob"]
    assert site.request(f"/bob/{bob}/note.txt")[0] == 200
    assert run(site, "unshare-answer", "bob", bob) == 0
    capsys.readouterr()
    made = site.store.shares / "bob.git" / server.REVOKED
    assert stat.S_IMODE(made.stat().st_mode) == 0o600 and made.read_text() == f"{bob}\n"


def test_a_store_that_cant_be_made_or_opened_stops_no_other_revocation(site, capsys, monkeypatch):
    """#1606 (the review of #1643, N3): a full disk as `unshare` makes a store, or a store left
    owned by another user, raised out of the command at the first link. Each link is said, exit 1,
    none is `revoked`; a link whose store can be written then is revoked all the same."""
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    for token in (TOKEN, OTHER):
        point(site, "alice", sha, token=token)
    assert site.request(f"/alice/{site.turns['alice']}/")[0] == 200  # the mirror names both
    lock, tried = server.Store.store_lock, []

    def full(self, share):
        tried.append(share)
        if len(tried) in (1, 2, 3):
            raise OSError(errno.ENOSPC, "No space left on device")
        return lock(self, share)

    monkeypatch.setattr(server.Store, "store_lock", full)
    said = (
        "not revoked: live link dash of alice: its share store can't be read or written (OSError)\n"
    )
    assert run(site, "unshare", "alice", "dash") == 1
    assert capsys.readouterr() == ("", said * 2)
    assert run(site, "unshare", "alice", "dash") == 1  # the disk has room again at the second
    assert capsys.readouterr() == ("revoked live link dash of alice\n", said)
    assert len(site.store.revoked(site.store.shares / "alice.git")) == 1


def test_a_share_whose_store_cant_be_opened_is_said(site, capsys, monkeypatch):
    """The same for a share: its lock another user's, say; exit 1 and no traceback."""
    shared, _ = opened(site)

    def refused(self, share):
        raise PermissionError(errno.EACCES, "Permission denied")

    with monkeypatch.context() as patch:
        patch.setattr(server.Store, "store_lock", refused)
        assert run(site, "unshare", "alice", shared) == 1
    assert capsys.readouterr().err == (
        f"not revoked: s1 ({shared[:12]}) of alice: its share store can't be read or written "
        "(PermissionError)\n"
    )
    assert site.request(f"/alice/{shared}/a.txt")[0] == 200


def test_a_stale_lock_that_cant_be_removed_is_no_failed_revocation(site, capsys, monkeypatch):
    """Codex round 6 on #1673: the record is written before the stale locks are swept, so a lock
    that can't be removed leaves a revoked share, 404, and its ref: said as such, exit 1, never
    `not revoked`. Once the lock can go, the hourly check deletes the ref."""
    shared, _ = opened(site)
    store = site.store.shares / "alice.git"
    lock = store / "refs" / "zab" / "shares" / f"{shared}.lock"
    lock.touch()
    os.utime(lock, (1, 1))
    unlink = Path.unlink

    def refused(path, *args, **kwargs):
        if path == lock:
            raise PermissionError(errno.EACCES, "Permission denied")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", refused)
        assert run(site, "unshare", "alice", shared) == 1
    shown = capsys.readouterr()
    assert shown.out == f"revoked s1 ({shared[:12]}) of alice\n"
    assert "its ref couldn't be deleted" in shown.err and "not revoked" not in shown.err
    assert site.request(f"/alice/{shared}/a.txt")[0] == 404
    assert shared in site.store.share_refs(store)
    site.store.check_all_shares(site.api)
    assert site.store.share_refs(store) == {} and not lock.exists()


@pytest.mark.parametrize("why", ["record", "busy"])
def test_a_revocation_the_hourly_check_puts_off_is_said(site, caplog, monkeypatch, why):
    """#1606 (N1): a share whose ref is gone, its record not to be written or its store busy, was
    put off to the next check without a line, each hour for as long as that lasted. The journal
    says how many and why, never the commit; once it can be, the next check revokes it."""
    shared, _ = opened(site)
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/s1")

    def failed(self, *args):
        if why == "busy":
            raise server.FetchBusy("share store busy")
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(server.Store, "store_lock" if why == "busy" else "record_revoked", failed)
        assert site.store.check_all_shares(site.api) == {}
    reason = "share store busy" if why == "busy" else str(server.NotRecorded())
    said = f"share check: 1 of repo=alice not revoked: {reason}; the next check tries again"
    assert said in [r.getMessage() for r in caplog.records]
    assert shared not in caplog.text
    assert site.store.check_all_shares(site.api) == {"alice": [shared]}


@pytest.mark.parametrize("kind", [server.SHARE_IDS, server.SHARE_NAMES])
def test_a_temporary_file_a_kill_left_of_the_stores_other_files_goes_too(site, kind):
    """#1606 item 11: `Store.record`'s, left between its making and its rename, stayed for good.
    The next write removes it, and no copy that a deployer made beside the file."""
    shared, _ = opened(site)
    store = site.store.shares / "alice.git"
    before = site.store.recorded(store, kind)
    (store / f"{kind}-new.a1b2c3d4").write_text(FRAGMENT)
    copies = {f"{kind}.bak", f"{kind}.original"}
    for name in copies:
        (store / name).write_text("kept\n")
    site.store.record(store, kind, {BEFORE: "7"})
    assert {p.name for p in store.iterdir() if p.name.startswith(kind)} == copies | {kind}
    assert site.store.recorded(store, kind) == before | {BEFORE: "7"}
    assert shared in before and stat.S_IMODE((store / kind).stat().st_mode) == 0o600


def test_the_hourly_checks_retirement_of_a_link_is_a_line_of_its_own(site, monkeypatch):
    """The third writer: a recorded live link whose ref its run deleted, retired by the hourly
    check (Codex round 1 on #1309), after a fragment. Its token is a line of its own, so it is
    revoked and no longer pending; main's append ran it into the fragment, and the link stayed
    pending, which fetches the repository every hour."""
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    cut_at_the_link(site, monkeypatch, sha)
    store = site.store.shares / "alice.git"
    assert site.store.pending(store) == {TOKEN}
    with (store / server.REVOKED).open("a", encoding="ascii") as out:
        out.write(FRAGMENT)
    git(site.remotes / "alice.git", "update-ref", "-d", f"refs/zab/live/dash/{TOKEN}")
    shutil.rmtree(site.store.cache / "alice.git")
    assert site.store.check_all_shares(site.api) == {}
    assert (store / server.REVOKED).read_text(encoding="ascii") == f"{TOKEN}\n"
    assert TOKEN in site.store.revoked(store) and not site.store.pending(store)


def test_a_sync_is_asked_for_after_the_records_rename_and_before_the_answer(
    site, capsys, monkeypatch
):
    """#1606 item 20: the record's file synced, renamed over the record, then one `os.sync()`,
    all before the command prints `revoked`: for a share, and for an answer of a repository
    whose store is made for the record, whose own entry that sync covers too."""
    shared, _ = opened(site)
    bob, steps = site.turns["bob"], []
    assert site.request(f"/bob/{bob}/note.txt")[0] == 200
    assert not (site.store.shares / "bob.git").exists()
    replace, fsync = os.replace, os.fsync

    def renamed(source, target):
        replace(source, target)
        steps.extend(["rename"] if Path(target).name == server.REVOKED else [])

    monkeypatch.setattr(server.os, "replace", renamed)
    monkeypatch.setattr(server.os, "fsync", lambda fd: (steps.append("file"), fsync(fd)))
    monkeypatch.setattr(server.os, "sync", lambda: steps.append("sync"))
    monkeypatch.setattr(server, "print", lambda said, **kw: steps.append(said), raising=False)
    for command, said in (
        (("unshare", "alice", shared), f"revoked s1 ({shared[:12]}) of alice"),
        (("unshare-answer", "bob", bob), f"revoked answer ({bob[:12]}) of bob"),
    ):
        steps.clear()
        assert run(site, *command) == 0
        assert steps == ["file", "rename", "sync", said]


def test_a_temporary_file_a_kill_left_goes_at_the_next_write(site, capsys):
    """#1606 item 22: the temporary file left between its making and its rename stayed for good.
    The next write, which holds the store's lock, removes it, and nothing else: not a copy of
    the record that a deployer made beside it (Codex round 3 on #1643)."""
    shared, _ = opened(site)
    store = site.store.shares / "alice.git"
    left = store / f"{server.REVOKED_NEW}a1b2c3d4"
    left.write_text(FRAGMENT)
    copies = {f"{server.REVOKED}.bak", f"{server.REVOKED}.original"}
    for name in copies:
        (store / name).write_text(f"{BEFORE}\n")
    assert run(site, "unshare", "alice", shared) == 0
    capsys.readouterr()
    found = {p.name for p in store.iterdir() if p.name.startswith(server.REVOKED)}
    assert found == copies | {server.REVOKED}


def unreadable(record: Path, how: str, monkeypatch) -> None:
    """The record there and not to be read, `how`."""
    if how == "permission":
        record.chmod(0)
    elif how == "an I/O error":
        monkeypatch.setattr(server.os, "open", refusing(record, errno.EIO))
    elif how == "a directory in its place":
        record.unlink()
        record.mkdir()
    elif how == "a FIFO":
        record.unlink()
        os.mkfifo(record)
    elif how == "a link to nothing":
        record.unlink()
        record.symlink_to(record.with_name("nowhere"))
    else:
        record.unlink()
        record.symlink_to(record)


HOW = {
    "permission": "Permission denied",
    "an I/O error": "Input/output error",
    "a directory in its place": "Not a plain file",
    "a FIFO": "Not a plain file",
    "a link to nothing": "No such file or directory",
    "a link to itself": "Too many levels of symbolic links",
}


def headers_of(site, path: str, method: str = "GET") -> tuple[int, str | None, str | None, bytes]:
    with contextlib.closing(HTTPConnection(*site.http.server_address, timeout=10)) as conn:
        conn.request(method, path)
        found = conn.getresponse()
        return found.status, found.getheader("Retry-After"), found.getheader("Cache-Control"), (
            found.read()
        )  # fmt: skip


@pytest.mark.parametrize(
    "how", [pytest.param(how, marks=not_root) if how == "permission" else how for how in HOW]
)
def test_a_record_that_cant_be_read_stops_its_repository_alone(
    site, capsys, monkeypatch, caplog, how
):
    """#1606 item 23: a record that is there and can't be read was taken for none, so every link
    revoked there opened again, and a FIFO held every request and the hourly check for good. Each
    link of the repository, revoked or not, a commit nobody has and a live link's recheck
    included, answers 503 with a `Retry-After`, with no fetch. Bob's links are served, and the
    hourly check revokes his share. The journal has one line for them all; the commands revoke
    nothing, exit 1, with the cause."""
    shared, sha = opened(site)
    kept = site.share("alice", {"b.txt": "kept"}, ref="live.dash.1")
    point(site, "alice", kept)
    bob = site.share("bob", {"b.txt": "bob's"})
    for path in (f"/alice/{kept}/", f"/bob/{bob}/", f"/bob/{site.turns['bob']}/"):
        assert site.request(path)[0] == 200
    assert run(site, "unshare", "alice", shared) == run(site, "unshare-answer", "alice", sha) == 0
    capsys.readouterr()
    record = site.store.shares / "alice.git" / server.REVOKED
    fetched = dict(site.store.last_fetch)
    unreadable(record, how, monkeypatch)
    paths = [f"/alice/{shared}/a.txt", f"/alice/{sha}/note.txt", f"/alice/{kept}/b.txt",
             f"/Alice/{sha}/", f"/alice/{'9' * 40}/", f"/alice/live/{TOKEN}/b.txt",
             f"/alice/live/{'9' * 32}/"]  # fmt: skip
    refused = (503, str(server.RETRY_AFTER), "no-store", server.UNREADABLE)
    for path in paths * 2:
        assert headers_of(site, path) == refused, path
    assert headers_of(site, f"/_zab/recheck/alice/live/{TOKEN}", "POST") == refused
    assert site.store.last_fetch == fetched and not site.store.pending_tips
    assert site.request(f"/bob/{bob}/b.txt") == (200, b"bob's")
    assert site.request(f"/bob/{site.turns['bob']}/note.txt")[0] == 200
    git(site.remotes / "bob.git", "update-ref", "-d", "refs/zab/shares/s1")
    assert site.store.check_all_shares(site.api) == {"bob": [bob]}
    why = HOW[how]
    lines = [r.getMessage() for r in caplog.records if "alice" in r.getMessage()]
    assert lines == [
        "share revoked repo=alice: revoked by hand",
        "answer revoked repo=alice: revoked by hand",
        f"record of revocations unreadable repo=alice: {why}: its links answer 503 until it can "
        "be read",
        "share check: 0 repositories with shares; revoked 1; not checked, record unreadable: alice",
    ]
    said = (
        f"its record of revocations can't be read ({why}): workshop/files/README.md, *The record*, "
        "says what to do\n"
    )
    for command, each in (
        (("unshare", "alice", "all"), "nothing revoked of alice"),
        (("unshare-answer", "alice", sha), f"not revoked: answer ({sha[:12]}) of alice"),
        (("unshare-answers", "alice"), "not revoked: answers of alice"),
    ):
        assert run(site, *command) == 1, command
        shown = capsys.readouterr()
        assert shown.out == "" and shown.err.endswith(f"{each}: {said}"), command


@not_root
def test_a_record_that_reads_again_is_served_by_and_each_new_cause_is_said(site, caplog):
    """The same record put right: the revoked links are 404 and the others open at the next
    request, and the journal says so once. A second cause, or the same one later, is said."""
    shared, sha = opened(site)
    assert run(site, "unshare", "alice", shared) == 0
    record = site.store.shares / "alice.git" / server.REVOKED
    whole = record.read_bytes()
    caplog.clear()

    def asked() -> tuple[int, int]:
        return site.request(f"/alice/{shared}/")[0], site.request(f"/alice/{sha}/")[0]

    for _ in range(2):
        record.chmod(0)
        assert asked() == (503, 503)
        record.unlink()
        record.mkdir()
        assert asked() == (503, 503)
        record.rmdir()
        record.write_bytes(whole)
        assert asked() == asked() == (404, 200)
    said = "record of revocations"
    assert [r.getMessage() for r in caplog.records if r.getMessage().startswith(said)] == [
        f"{said} unreadable repo=alice: Permission denied: its links answer 503 until it can be "
        "read",
        f"{said} unreadable repo=alice: Not a plain file: its links answer 503 until it can be "
        "read",
        f"{said} read again repo=alice: its links are served",
    ] * 2


@pytest.mark.parametrize("how", ["a file in its place", pytest.param("permission", marks=not_root)])
def test_a_shares_recheck_reads_the_record_first(site, caplog, how):
    """The recheck that `zab share --revoke` asks for, with the share store's own directory not
    to be read: the repository's 503 for any commit, said once in the journal, never a 404, which
    says that the host has no such share: its refs, read first, can read as none there. Once the
    directory reads again, the recheck revokes."""
    shared, _ = opened(site)
    store, aside = site.store.shares / "alice.git", site.store.shares / "aside"
    if how == "permission":
        store.chmod(0)
    else:
        store.rename(aside)
        store.touch()
    try:
        for sha in (shared, "9" * 40) * 2:
            found = headers_of(site, f"/_zab/recheck/alice/{sha}", "POST")
            assert found == (503, str(server.RETRY_AFTER), "no-store", server.UNREADABLE), sha
    finally:
        if how == "permission":
            store.chmod(0o700)
        else:
            store.unlink()
            aside.rename(store)
    assert len(caplog.records) == 1
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/s1")
    assert site.request(f"/_zab/recheck/alice/{shared}", "POST") == (200, b"revoked\n")


def test_the_writer_never_writes_over_a_record_it_cant_read(site, monkeypatch):
    """`record_revoked` reads the record itself, after its callers have: one that can't be read
    just then is left as it was, never taken for none and written over, which would lose every
    revocation in it. And a record refused leaves no file descriptor open, one a request, which
    would end with every repository refused."""
    shared, _ = opened(site)
    assert run(site, "unshare", "alice", shared) == 0
    store = site.store.shares / "alice.git"
    record = store / server.REVOKED
    whole = record.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(server.os, "open", refusing(record, errno.EIO))
        with pytest.raises(OSError, match="Input/output error"):
            site.store.record_revoked(store, [BEFORE])
    assert record.read_bytes() == whole
    record.rename(store / "aside")
    record.mkdir()
    held = len(os.listdir("/proc/self/fd"))
    for _ in range(50):
        with pytest.raises(OSError, match="Not a plain file"):
            site.store.record_revoked(store, [BEFORE])
    assert len(os.listdir("/proc/self/fd")) < held + 25  # the site's server may open a few
    assert record.is_dir() and (store / "aside").read_bytes() == whole


def test_no_record_or_a_link_to_one_is_read_as_before(site, capsys):
    """No record, as in every repository before its first revocation, is none revoked; a record
    that is a link to a readable file is read through it, and the next write puts a file there."""
    shared, sha = opened(site)
    assert served(site, shared, sha) == (200, 200)
    assert run(site, "unshare", "alice", shared) == 0
    record = site.store.shares / "alice.git" / server.REVOKED
    record.rename(record.with_name("elsewhere"))
    record.symlink_to(record.with_name("elsewhere"))
    assert served(site, shared, sha) == (404, 200)
    assert run(site, "unshare-answer", "alice", sha) == 0
    assert not record.is_symlink() and record.read_text().split() == [shared, sha]
    assert served(site, shared, sha) == (404, 404)


@not_root
def test_the_repositories_said_to_be_unreadable_are_bounded(site, monkeypatch, caplog):
    """Codex round 1 on #1686: with the share stores' own directory not to be read, any name asked
    for has a record that can't be read. Each is refused; `UNREADABLE_MAX` of them at most are
    remembered and said, and those are forgotten once they read again."""
    monkeypatch.setattr(server, "UNREADABLE_MAX", 3)
    site.store.shares.mkdir(parents=True)
    site.store.shares.chmod(0)
    try:
        for _ in range(2):
            for number in range(6):
                assert site.request(f"/nobody{number}/{'9' * 40}/")[0] == 503
                assert site.request(f"/nobody{number}/live/{TOKEN}/")[0] == 503  # round 4 there
    finally:
        site.store.shares.chmod(0o700)
    assert sorted(site.store.unreadable) == ["nobody0", "nobody1", "nobody2"]
    assert caplog.text.count("record of revocations unreadable") == 3
    for number in range(6):
        assert site.request(f"/nobody{number}/{'9' * 40}/")[0] == 404
    assert not site.store.unreadable and caplog.text.count("read again") == 3


def test_a_read_that_fails_after_a_revocation_stops_no_other(site, capsys, monkeypatch):
    """Codex round 2 on #1686: `unshare all` reads the record again after each revocation, for the
    refs left. One such read that fails is said, exit 1, and the other shares are revoked."""
    first, _ = opened(site)
    second = site.share("alice", {"b.txt": "b"}, ref="s2")
    assert site.request(f"/alice/{second}/")[0] == 200
    lingering, failed = server.Store.lingering, []

    def once(self, name):
        if not failed:
            failed.append(name)
            raise server.Unreadable("Input/output error")
        return lingering(self, name)

    monkeypatch.setattr(server.Store, "lingering", once)
    assert run(site, "unshare", "alice", "all") == 1
    shown = capsys.readouterr()
    assert shown.out.count("revoked s") == 2
    assert shown.err.count("whether its files are gone isn't known: its record of") == 1
    assert site.store.revoked(site.store.shares / "alice.git") == {first, second}
