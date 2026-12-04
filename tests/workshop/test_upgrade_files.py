"""`workshop/admin/upgrade_files.py`, the bot's side of `!upgrade-files` (#993; design §5, §6),
against a stand-in for the files host: a local HTTP server that serves its status and
`files.css`, and moves through an update's phases once the request is served. The request it
serves is read back with the files host helper's own parser (`update.parse`)."""

from __future__ import annotations

import datetime
import http.server
import importlib.util
import json
import os
import pathlib
import signal
import stat
import sys
import threading
import time

import pytest
import upgrade_files as uf

ROOT = pathlib.Path(__file__).resolve().parents[2]
COMMIT, TREE, OLD_TREE = "1" * 40, "a" * 64, "b" * 64


def helper_update():
    """The files host helper's `update` module, for its request parser."""
    spec = importlib.util.spec_from_file_location(
        "files_host_update_af", ROOT / "workshop/adminserver/files-host/update.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["files_host_update_af"] = module
    spec.loader.exec_module(module)
    return module


class FakeHost:
    """The files host's HTTP: `status` (None: 404), `css`; `steps`, the phases its status takes
    one GET after another once `requests/request.json` is P-7's, the last one kept."""

    def __init__(self, requests: pathlib.Path) -> None:
        self.requests = requests
        self.status: dict | None = {"version": 1, "plan": "P-3", "phase": "done",
                                    "running": {"release": "v0.3.0", "commit": "2" * 40,
                                                "files_tree": OLD_TREE}}  # fmt: skip
        self.css = 200
        self.steps: list[tuple[str, dict]] = []
        self.seen: list[dict] = []
        self.modes: list[int] = []  # the served request's mode, at each read of the status
        self.delay = 0.0  # seconds before each answer
        host = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                time.sleep(host.delay)
                code, body = host.answer(self.path)
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def answer(self, path: str) -> tuple[int, bytes]:
        if path == "/_zab/static/files.css":
            return self.css, b".hl {}"
        if path != "/_zab/update/status.json":
            return 404, b""
        request = self.requests / "request.json"
        served = json.loads(request.read_text()) if request.exists() else {}
        if served:
            self.modes.append(stat.S_IMODE(request.stat().st_mode))
        if served.get("plan") == "P-7" and self.steps:
            self.seen.append(served)
            phase, running = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
            self.status = {"version": 1, "plan": "P-7", "phase": phase, "running": running}
        if self.status is None:
            return 404, b""
        return 200, json.dumps(self.status).encode()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(uf, "POLL", 0.01)
    monkeypatch.setattr(uf, "WAIT", 2.0)
    opt = tmp_path / "opt"
    (opt / "releases" / "v0.3.1").mkdir(parents=True)
    (opt / "current").symlink_to(opt / "releases" / "v0.3.1")
    record = {"event": "upgrade", "version": "v0.3.1", "commit": COMMIT, "files_tree": TREE}
    (opt / "deploys.jsonl").write_text(json.dumps(record) + "\n")
    requests = tmp_path / "requests"
    requests.mkdir()
    host = FakeHost(requests)
    yield host, opt, requests
    host.server.shutdown()
    host.server.server_close()


def run(setup, *more, release="v0.3.1"):
    host, opt, requests = setup
    argv = ["--plan", "P-7", "--release", release, "--files-url", host.url, "--opt", str(opt),
            "--requests", str(requests), *more]  # fmt: skip
    return uf.main(argv)


NEW = {"release": "v0.3.1", "commit": COMMIT, "files_tree": TREE}


def test_the_plan_shows_both_releases_and_is_hashed_on_no_time(setup, capsys):
    assert run(setup, "--dry-run") == 0
    out = capsys.readouterr().out.splitlines()
    host = setup[0]
    assert out[0] == f"!upgrade-files v0.3.1 on {host.url}"
    assert out[1] == f"the admin server runs v0.3.1: commit {COMMIT}, files_tree {TREE}"
    assert out[2] == (f"the files host runs v0.3.0: commit {'2' * 40}, files_tree {OLD_TREE}; "
                      "its last plan: P-3: done")  # fmt: skip
    assert run(setup, "--dry-run") == 0 and capsys.readouterr().out.splitlines() == out


def test_a_host_running_that_tree_has_nothing_to_change(setup, capsys):
    setup[0].status["running"]["files_tree"] = TREE
    assert run(setup, "--dry-run") == uf.NOTHING
    assert "nothing to change" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda h, opt: None, "v0.3.2 is not the release this server runs (v0.3.1)"),
        (lambda h, opt: (opt / "deploys.jsonl").write_text(
            json.dumps({"event": "upgrade", "version": "v0.3.1", "commit": COMMIT}) + "\n"),
         "names no files_tree for v0.3.1"),
        (lambda h, opt: setattr(h, "status", None), "has no update helper yet"),
        (lambda h, opt: h.status.update(phase="staging", plan="P-5"), "an update is under way"),
        (lambda h, opt: h.status.update(phase="broken"), "says it is broken"),
        (lambda h, opt: h.status.update(version=2), "is not one this server reads"),
        (lambda h, opt: h.status.update(version=True), "is not one this server reads"),  # nit
    ],
)  # fmt: skip
def test_a_plan_that_cant_be_made_is_refused(setup, capsys, change, said):
    host, opt, _ = setup
    change(host, opt)
    release = "v0.3.2" if "v0.3.2" in said else "v0.3.1"
    assert run(setup, "--dry-run", release=release) == 1
    assert said in capsys.readouterr().out


def test_a_host_that_doesnt_answer_is_refused(setup, capsys):
    host = setup[0]
    host.server.shutdown()
    host.server.server_close()
    assert run(setup, "--dry-run") == 1
    assert "the files host doesn't answer" in capsys.readouterr().out


def test_the_apply_serves_the_request_follows_the_host_and_withdraws_it(setup, capsys):
    host, _, requests = setup
    host.steps = [("staging", host.status["running"]), ("switching", host.status["running"]),
                  ("done", NEW)]  # fmt: skip
    assert run(setup) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("the request is served for the files host, 127.0.0.1")
    done = f"done: the files host runs v0.3.1, commit {COMMIT}, files_tree {TREE}"
    assert out[1:] == ["the files host: staging", "the files host: switching",
                       "the files host: done", done]  # fmt: skip
    assert not (requests / "request.json").exists()  # withdrawn
    body = host.seen[0]
    parsed = helper_update().parse(json.dumps(body).encode())  # the helper's own reader
    assert (parsed.host, parsed.plan, parsed.release, parsed.commit, parsed.files_tree) == (
        "127.0.0.1", "P-7", "v0.3.1", COMMIT, TREE)  # fmt: skip
    ahead = parsed.expires - datetime.datetime.now(datetime.UTC)
    assert datetime.timedelta(minutes=20) < ahead <= datetime.timedelta(minutes=25)


@pytest.mark.parametrize(
    ("steps", "css", "said"),
    [
        ([("rolled back: the selftest failed (exit 1)", None)], 200, "rolled back: the selftest"),
        ([("refused", None)], 200, "refused: see the files host's journal"),
        # a broken run whose next run cleared it, the broken poll missed (#1125's review, N3)
        ([("ready", None)], 200, "broken: the files host's run of P-7 was broken"),
        # an exception's name, as switch.update says a rollback after one (Codex, #1125)
        ([("rolled back: OSError", None)], 200, "rolled back: OSError: see the files host's"),
        ([("done", NEW)], 404, "done, says the files host, but files.css answers 404"),
        ([("done", {**NEW, "commit": "3" * 40})], 200, "its status names another commit"),
    ],
)
def test_an_apply_that_doesnt_end_done_and_checked_fails(setup, capsys, steps, css, said):
    host, _, requests = setup
    host.steps = [(phase, running or host.status["running"]) for phase, running in steps]
    host.css = css
    assert run(setup) == 1
    assert said in capsys.readouterr().out
    assert not (requests / "request.json").exists()


def test_a_host_that_never_takes_the_request_is_no_answer(setup, capsys):
    host, _, requests = setup
    assert run(setup) == 1
    assert "no answer: the files host said no end of P-7 within 2 s" in capsys.readouterr().out
    assert not (requests / "request.json").exists() and host.status["plan"] == "P-3"


def test_another_plans_request_is_never_replaced(setup, capsys):
    _, _, requests = setup
    (requests / "request.json").write_text("{}")
    assert run(setup) == 1
    assert "another plan's request is served" in capsys.readouterr().out
    assert (requests / "request.json").read_text() == "{}"


def test_an_expired_request_an_apply_that_was_killed_left_is_withdrawn_first(setup, capsys):
    """#1125's Codex review: a SIGKILL or a reboot leaves the request; once it has expired, no
    apply can still own it (TTL is longer than WAIT), and the next apply takes its place."""
    host, _, requests = setup
    gone = {"version": 1, "plan": "P-5", "expires": "2026-01-01T00:00:00Z"}
    (requests / "request.json").write_text(json.dumps(gone))
    host.steps = [("done", NEW)]
    assert run(setup) == 0
    out = capsys.readouterr().out
    assert "an expired request, which an apply that was killed left, is withdrawn" in out
    assert host.seen[0]["plan"] == "P-7" and not (requests / "request.json").exists()


def test_sigterm_withdraws_the_request(setup, monkeypatch):
    """#1125's Codex review: the runner's SIGTERM, at a timeout or a stop, runs the withdrawal;
    the handler before the apply is back after it."""
    _, _, requests = setup
    served, real = [], uf.status

    def terminated(url):
        if not (requests / "request.json").exists():
            return real(url)  # the plan's checks, before the request
        served.append(True)
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(1)  # the handler raises here, at once
        raise AssertionError("SIGTERM didn't end the apply")

    monkeypatch.setattr(uf, "status", terminated)
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(SystemExit) as ended:
        run(setup)
    assert ended.value.code == 128 + signal.SIGTERM and served == [True]
    assert not (requests / "request.json").exists()
    assert signal.getsignal(signal.SIGTERM) is before


@pytest.mark.parametrize("phase", ["Not <fixed> words", 7, None])
def test_a_phase_this_server_doesnt_read_is_shown_in_fixed_words_never_refused(
    setup, capsys, phase
):
    """#1125's review, N1: a phase a later helper writes, or one in other words, locks out no
    plan: the plan is made, with fixed words for it."""
    setup[0].status["phase"] = phase
    assert run(setup, "--dry-run") == 0
    assert "its last plan: P-3: (a phase this server doesn't read)" in capsys.readouterr().out


def test_an_apply_ending_in_a_phase_this_server_doesnt_read_fails_at_once(setup, capsys):
    host, _, requests = setup
    host.steps = [("staging", host.status["running"]), ("Wholly <new>", host.status["running"])]
    assert run(setup) == 1
    out = capsys.readouterr().out
    assert "(a phase this server doesn't read): see the files host's journal" in out
    assert not (requests / "request.json").exists()


def test_a_rollback_whose_check_has_an_apostrophe_is_read(setup, capsys):
    """#1125's review, N1: `rolled back: the selftest didn't start` (host.System.run)."""
    host, _, _ = setup
    host.steps = [("rolled back: the selftest didn't start", host.status["running"])]
    assert run(setup) == 1
    assert "rolled back: the selftest didn't start: see the files host's" in capsys.readouterr().out


def test_the_request_is_0644_under_the_bots_umask(setup):
    """#1125's review, N2: the bot's UMask=0077; Caddy, another user, reads the request."""
    host, _, _ = setup
    host.steps = [("done", NEW)]
    old = os.umask(0o077)
    try:
        assert run(setup) == 0
    finally:
        os.umask(old)
    assert host.modes and set(host.modes) == {0o644}


def test_sigterm_as_the_request_is_served_withdraws_it(setup, monkeypatch):
    """#1125's review, N3: the handler is set before the request is served, so a SIGTERM just
    after the link withdraws it too."""
    _, _, requests = setup
    real = uf.serve

    def served_then_terminated(target, body):
        real(target, body)
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(1)  # the handler raises here, at once

    monkeypatch.setattr(uf, "serve", served_then_terminated)
    with pytest.raises(SystemExit):
        run(setup)
    assert not (requests / "request.json").exists()


def test_another_plans_request_put_there_meanwhile_is_never_withdrawn(setup, monkeypatch):
    """#1125's review, N4: the withdrawal removes this apply's request alone, by its nonce."""
    monkeypatch.setattr(uf, "WAIT", 0.3)
    host, _, requests = setup
    host.steps = [("staging", host.status["running"])]
    real = host.answer

    def answer(path):
        found = real(path)
        if host.seen:  # once this apply's was read, another takes its place
            (requests / "request.json").write_text(json.dumps({"nonce": "0" * 32}))
        return found

    host.answer = answer
    assert run(setup) == 1
    assert json.loads((requests / "request.json").read_text()) == {"nonce": "0" * 32}
    assert not list(requests.glob("request.*.new"))


def test_no_answer_names_the_last_phase(setup, capsys, monkeypatch):
    """#1125's review, N5: a host still at work when WAIT ends is said so."""
    host, _, _ = setup
    host.steps = [("switching", host.status["running"])]
    monkeypatch.setattr(uf, "WAIT", 0.3)
    assert run(setup) == 1
    out = capsys.readouterr().out
    assert "; it last said: switching" in out and "it may still be at work" in out


class Trickle(http.server.BaseHTTPRequestHandler):
    """A host that answers a byte every 0.1 s, for 3 s: no socket read waits long."""

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "30")
        self.end_headers()
        for _ in range(30):
            self.wfile.write(b" ")
            self.wfile.flush()
            time.sleep(0.1)

    def log_message(self, *args):
        pass


def test_a_host_that_trickles_its_answer_holds_no_read_past_the_deadline(monkeypatch):
    """#1125's review 2, P2: a byte every 0.1 s, under a 0.5 s deadline: each socket read is
    quick, so only the overall deadline ends the read, at 0.5 s, not 3; an alarm set before is
    put back, less the time spent (P1)."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Trickle)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    monkeypatch.setattr(uf, "STATUS_SECONDS", 0.5)
    signal.setitimer(signal.ITIMER_REAL, 30.0)  # an earlier alarm, as a test runner's
    try:
        started = time.monotonic()
        assert uf._get(f"http://127.0.0.1:{server.server_address[1]}/") == (0, b"")
        assert time.monotonic() - started < 1.5
        left, _ = signal.getitimer(signal.ITIMER_REAL)
        assert 25.0 < left < 30.0
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("step", ["serve", "withdraw"])
def test_serving_and_withdrawing_wait_for_the_directorys_lock(setup, step):
    """#1125's Codex review, round 3: the check, a reclaim and the link of a request, and the
    check and unlink of its withdrawal, each hold the directory's lock, so that two applies
    never both reclaim one expired request, nor one remove the other's: while another holds
    the lock, neither moves."""
    _, _, requests = setup
    target = requests / "request.json"
    nonce = "a" * 32
    if step == "withdraw":
        uf.serve(target, {"nonce": nonce})
    work = {"serve": lambda: uf.serve(target, {"nonce": nonce}),
            "withdraw": lambda: uf.withdraw(target, nonce)}[step]  # fmt: skip
    with uf.locked(target):
        thread = threading.Thread(target=work)
        thread.start()
        thread.join(0.3)
        assert thread.is_alive()  # waiting for the lock
        assert target.exists() == (step == "withdraw")  # nothing moved yet
    thread.join(5)
    assert not thread.is_alive() and target.exists() == (step == "serve")
