"""The files host as the admin bots see it (#993's design §6; `zab.admin.fileshost`): its
status, read and checked; `!version`'s line; and its copy into the audit chain, a plan's end
once, as deploys.jsonl's lines are copied."""

import asyncio
import contextlib
import gzip
import http.server
import json
import threading
import time

import httpx
import pytest

from zab.admin import fileshost, planning
from zab.admin.audit import verify

from .botkit import ADMINS_CH, DEE, DREW, GLOBAL, incoming, make_site
from .test_admin_bot import DEPLOY, _deploys, records, replies
from .test_admin_newworkshop import DoneRunner
from .test_admin_planning import LATE, bot_of, request, settle

COMMIT, TREE, OLD = "1" * 40, "a" * 64, "b" * 64
DONE = {"version": 1, "plan": "P-7", "phase": "done", "updated": "2026-11-23T00:10:00Z",
        "running": {"release": "v0.3.1", "commit": COMMIT, "files_tree": TREE}}  # fmt: skip


def status(**changes):
    found = json.loads(json.dumps(DONE))
    running = changes.pop("running", {})
    found.update(changes)
    found["running"].update(running)
    return found


# ----------------------------------------------------------------------- parse and line


def test_a_status_is_read_value_by_value():
    found = fileshost.parse(json.dumps(DONE).encode())
    assert found == fileshost.Status("v0.3.1", COMMIT, TREE, "P-7", "done", "2026-11-23T00:10:00Z")
    odd = status(plan="<b>", phase="Not <fixed>", running={"release": "main", "commit": "x"})
    found = fileshost.parse(json.dumps(odd).encode())
    assert (found.release, found.commit, found.plan) == ("", "", "")  # each value checked
    assert found.phase == fileshost.UNREAD  # shown in fixed words, never refused
    # #1127's review, N4: a garbled value is named, never read as one the host doesn't record
    assert found.unread == ("commit", "phase", "plan", "release")
    blank = fileshost.parse(json.dumps(status(running={"files_tree": ""})).encode())
    assert blank.files_tree == "" and blank.unread == ()
    none = json.loads(json.dumps(DONE))
    del none["phase"]
    assert fileshost.parse(json.dumps(none).encode()).phase == ""  # missing: as another key
    empty = fileshost.parse(json.dumps(status(phase="")).encode())  # #1129's review, n1
    assert (empty.phase, empty.unread) == ("", ())


@pytest.mark.parametrize(
    "body", [b"", b"[]", b"\xff", json.dumps(status(version=True)).encode(),
             json.dumps(status(version=2)).encode(), json.dumps({"version": 1}).encode()],
)  # fmt: skip
def test_what_is_not_a_status_is_none(body):
    assert fileshost.parse(body) is None


@pytest.mark.parametrize(
    ("found", "tree", "said"),
    [
        (status(), TREE, "files host: zab v0.3.1+111111111111 · up to date"),
        (status(), OLD, "files host: zab v0.3.1+111111111111 · differs"),
        (status(), "", "files host: zab v0.3.1+111111111111 · unknown"),
        # a host updated by hand before #993 records no tree (#1124's review, N8)
        (status(running={"files_tree": ""}), TREE, "files host: zab v0.3.1+111111111111 · unknown"),
        (status(phase="switching"), OLD, "· differs · updating (switching)"),
        (status(running={"release": "", "commit": ""}), TREE, "files host: zab (unrecorded)"),
        (None, TREE, "files host: no answer"),
    ],
)
def test_the_version_line(found, tree, said):
    parsed = None if found is None else fileshost.parse(json.dumps(found).encode())
    assert said in fileshost.line(parsed, tree)


def test_the_chain_keeps_a_plans_end_alone():
    def parsed(**changes):
        return fileshost.parse(json.dumps(status(**changes)).encode())

    assert fileshost.copied(parsed())
    assert fileshost.copied(parsed(phase="rolled back: selftest"))
    assert not fileshost.copied(parsed(plan="", phase="ready"))  # a host with no plan yet
    assert not fileshost.copied(parsed(phase="staging"))  # under way
    assert parsed().digest != parsed(updated="2026-11-23T00:11:00Z").digest


# ----------------------------------------------------------------------- the host's HTTP


class Host:
    """The files host's `/_zab/update/status.json`: `answer`, a status or None (404), or
    `raw` bytes; `redirect`, a 302 elsewhere."""

    def __init__(self) -> None:
        self.answer: dict | None = status()
        self.raw: bytes | None = None
        self.redirect = False
        host = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if host.redirect and self.path == fileshost.STATUS_PATH:
                    self.send_response(302)  # to a path that serves a good status (N1)
                    self.send_header("Location", f"{host.url}/elsewhere")
                    self.end_headers()
                    return
                if host.answer is None or self.path not in (fileshost.STATUS_PATH, "/elsewhere"):
                    self.send_response(404)
                    self.end_headers()
                    return
                body = host.raw if host.raw is not None else json.dumps(host.answer).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


@pytest.fixture
def host():
    made = Host()
    yield made
    made.server.shutdown()
    made.server.server_close()


async def test_read_takes_a_200_status_and_nothing_else(host):
    assert (await fileshost.read(host.url)).phase == "done"
    host.raw = b"x" * (fileshost.MAX_BYTES + 1)
    assert await fileshost.read(host.url) is None  # too long
    host.raw, host.redirect = None, True
    assert await fileshost.read(host.url) is None  # never followed
    host.redirect, host.answer = False, None
    assert await fileshost.read(host.url) is None  # 404: no helper
    assert await fileshost.read("http://127.0.0.1:9") is None  # no answer


async def test_a_redirect_to_a_good_status_is_never_followed(host):
    """#1127's review, N1: the redirect's target serves a good status, so None means it was
    not followed."""
    host.redirect = True
    assert await fileshost.read(host.url) is None
    async with httpx.AsyncClient(follow_redirects=True, trust_env=False) as client:
        followed = await client.get(f"{host.url}{fileshost.STATUS_PATH}")
    assert fileshost.parse(followed.content).phase == "done"  # what following would read


class Drip(http.server.BaseHTTPRequestHandler):
    """A host that sends its status a byte every 0.2 s: no read of its waits long."""

    def do_GET(self):
        body = json.dumps(DONE).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            for byte in body:
                self.wfile.write(bytes([byte]))
                self.wfile.flush()
                time.sleep(0.2)
        except (BrokenPipeError, ConnectionResetError):  # the reader gave up: as it should
            pass

    def log_message(self, *args):
        pass


class Gzipped(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = gzip.compress(json.dumps(DONE).encode())
        self.send_response(200)
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@contextlib.contextmanager
def serving(handler):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


async def test_a_dripping_host_holds_no_read_past_the_deadline(monkeypatch):
    """#1127's review, N2: each byte comes well within httpx's own timeout, so only the
    overall deadline (asyncio.timeout) ends the read, at 0.5 s, not after the whole body."""
    monkeypatch.setattr(fileshost, "TIMEOUT", 0.5)
    with serving(Drip) as url:
        started = time.monotonic()
        assert await fileshost.read(url) is None
        assert time.monotonic() - started < 2.0


async def test_an_encoded_answer_is_refused_never_decompressed():
    """#1127's review, N3: MAX_BYTES bounds what is read, as upgrade_files.py's urllib does."""
    with serving(Gzipped) as url:
        assert await fileshost.read(url) is None


# ------------------------------------------------------------------- the chain, !version


@pytest.fixture
def site(tmp_path, host):
    made = make_site(tmp_path)
    text = made.config_path.read_text()
    extra = (
        f'release = "rc"\nfiles_host_url = "{host.url}"\nconsole_url = "https://a.example.org"\n'
    )
    if 'release = "' in text:
        text = text.replace('release = "final"\n', "", 1)
    made.config_path.write_text(text.replace("[global]\n", f"{extra}\n[global]\n", 1))
    return made


async def test_a_plans_end_is_copied_once_across_restarts(site, host):
    srv = site.server()
    await srv.start()
    try:
        await srv.copy_files_host()
        await srv.copy_files_host()
    finally:
        await srv.close()
    (copied,) = records(site, "files_upgrade")
    assert (copied["source"], copied["host"]) == ("status.json", "127.0.0.1")
    assert copied["status"]["phase"] == "done" and copied["status"]["files_tree"] == TREE
    srv = site.server()
    await srv.start()
    try:
        await srv.copy_files_host()  # the ledger read the chain: the same status is copied
        host.answer = status(plan="P-8", phase="rolled back: selftest")
        await srv.copy_files_host()
        host.answer = status(plan="P-9", phase="staging")  # under way: not yet
        await srv.copy_files_host()
    finally:
        await srv.close()
    assert [r["status"]["plan"] for r in records(site, "files_upgrade")] == ["P-7", "P-8"]
    assert verify(site.audit).ok


async def test_copies_at_once_append_one_record(site, host):
    """#1127's Codex review: two `!version`s, or one and a plan's end, at once: the digest's
    check and the append are one step, so one record."""
    srv = site.server()
    await srv.start()
    try:
        status = await fileshost.read(host.url)
        await asyncio.gather(*(srv.copy_files_host(status) for _ in range(4)))
    finally:
        await srv.close()
    assert len(records(site, "files_upgrade")) == 1


async def test_version_names_what_the_files_host_runs(site, host):
    _deploys(site, json.dumps(DEPLOY | {"version": "v0.3.1", "files_tree": TREE}))
    srv = site.server()
    await srv.start()
    try:
        glob = next(bot for bot in srv.bots if bot.user_id == GLOBAL)
        await glob.on_message(incoming(DREW, "!version", stream=ADMINS_CH))
        assert "files host: zab v0.3.1+111111111111 · up to date" in replies(site, GLOBAL)[-1]
        host.answer = status(running={"files_tree": OLD})
        await glob.on_message(incoming(DREW, "!version", stream=ADMINS_CH, mid=9001))
        assert "· differs" in replies(site, GLOBAL)[-1]
    finally:
        await srv.close()
    assert [r["status"]["files_tree"] for r in records(site, "files_upgrade")] == [TREE, OLD]


async def test_an_upgrade_files_plans_end_copies_the_hosts_status(site, host):
    """The design's §6: once an `!upgrade-files` plan's apply ends, its bot reads the host's
    status and copies it into the chain."""
    srv = site.server(planner=planning.Planning(DoneRunner(), restart=lambda: None))
    await srv.start()
    try:
        plan = await request(srv, "!upgrade-files v0.3.1", sender=DEE, bot=GLOBAL,
                             stream=ADMINS_CH, mid=5000)  # fmt: skip
        assert not records(site, "files_upgrade")
        approve = incoming(DEE, f"!approve {plan.name} {plan.hash[:6]}", stream=ADMINS_CH, mid=LATE)
        await bot_of(srv, GLOBAL).on_message(approve)
        await settle(srv)
        for _ in range(100):  # the copy's own task, beside the bot's queue
            if records(site, "files_upgrade"):
                break
            await asyncio.sleep(0.02)
    finally:
        await srv.close()
    (copied,) = records(site, "files_upgrade")
    assert copied["status"]["plan"] == "P-7"


async def test_version_with_no_answer_reads_the_host_once(site, host, monkeypatch):
    """#1127's Codex review, round 2: no answer is one read, not a second by the copy."""
    reads = []

    async def unanswered(url):
        reads.append(url)

    monkeypatch.setattr(fileshost, "read", unanswered)
    srv = site.server()
    await srv.start()
    try:
        glob = next(bot for bot in srv.bots if bot.user_id == GLOBAL)
        await glob.on_message(incoming(DREW, "!version", stream=ADMINS_CH))
        assert "files host: no answer" in replies(site, GLOBAL)[-1]
    finally:
        await srv.close()
    assert len(reads) == 1 and not records(site, "files_upgrade")


async def test_the_chains_copy_names_the_unread_keys(site, host):
    """#1127's re-review: `unread` is in the record, so a garbled value never reads as one
    the host doesn't record."""
    host.answer = status(running={"commit": "not-hex"})
    srv = site.server()
    await srv.start()
    try:
        await srv.copy_files_host()
    finally:
        await srv.close()
    (copied,) = records(site, "files_upgrade")
    assert copied["status"]["commit"] == "" and copied["status"]["unread"] == ["commit"]
