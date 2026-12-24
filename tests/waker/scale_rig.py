"""What 500 participants cost the admin server, offline (#918): the waker after an outage, the
starts of many wakes at once, the collector's passes. Each run prints a line of JSON, its
parameters first. #918 has what the runs of Dec 23, 2026, at 500 participants say.

    uv run python tests/waker/scale_rig.py outage --how restart --minutes 60
    uv run python tests/waker/scale_rig.py burst --wakes 50 100 250
    uv run python tests/waker/scale_rig.py collector

It stands beside `load_rig.py` (one start's memory) and `wake_burst.py` (a burst in one
workshop), uses their fakes, and joins what they measure apart. The waker is starter mode's
`run_fleets`, in a process of its own, over TLS to a fake Zulip in this one, which it finds by
name (`localhost`), as in production; the starter is the real one, in a third process, on its
socket, with a fake EC2 that refuses a start past AWS's documented limit. Each child believes it
has the admin server's 2 CPUs, by which Python sizes its thread pool. Its speed is this machine's.

- **outage**, `--minutes` long, with every VM stopped and every participant writing: a message
  each `--every` seconds a channel, a turn in three (`load_rig.Fleet`), the last prompts' ages
  spread evenly over a turn. `--how restart`: the waker was down, and starts with its old marks.
  `queues`: Zulip was away from a waker that ran on, and kept its event queues, as it does for 10
  minutes. `expired`: it dropped them. For `--away` seconds of the last two it answers 502. A
  catch-up asks for no message of the VM's own bots, so it brings no edit history: that worst case,
  a channel that VMs share, is `load_rig.py --foreign`'s.
- **burst**: `--wakes` participants of a quiet fleet write in the same moment.
- **collector**: `--passes` passes, a minute of its own clock apart, over a fake EC2 whose every
  call takes `--ec2` seconds, each VM running and swept, two bot keys a VM to scrub.

A Zulip request takes `--zulip` seconds, 0.2 as in `wake_burst` unless given.

`--src` measures another tree's `src`. `peak_mb` is `VmHWM`, for a waker that ran before the
outage or the burst counted from then on; `fds`, the most open files seen; `users_in_flight`, the
owner checks' reads of a user, or of all, under way together, from the request to the answer's
end, and `users_reads`, all of them; `bucket_wait_s`, the
longest that one of the waker's reads of its VMs' states, a poll's or a wake's, waited for the
starter's own limit on them; `pool_queue`, the waker's calls and name lookups that waited for one
of its threads, and `lookup_queue`, those that waited in the event loop's pool, the lookups' (a
tree from before the starter's calls had their own has that one alone, so the two are equal);
`acks`, the participants who got their ⏰; `away_lines_per_s`, the waker's log lines while Zulip was
away; `connect_timeouts` and `no_files`, the lines of its log that name a `ConnectTimeout`, and a
`ConnectError` or a file that didn't open, as at a low `--nofile`; `scrub_s`, the part of a pass's
`cpu_s` that is `Scrubber.record`'s.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import resource
import socket
import ssl
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))  # run as a script, as its two neighbours are
from tests.waker.load_rig import Fleet, Handler, owner  # noqa: E402

HEARTBEAT = 50.0  # seconds a long poll without an event lasts
QUIET = 90.0  # seconds without a start after which none is expected: a failed wake waits 60
SETTLE = 12.0  # seconds a listening fleet waits: the starter's describes are all there again
HOWS = ("restart", "queues", "expired", "burst")  # the last is the part `burst`'s own
TOML = """provider = "aws"
admins = [101, 102]
deployers = [101]
[global]
scope = "mathagents"
regions = ["us-east-1"]
instance_types = ["m7a.2xlarge"]
"""
WORKSHOP = """[[workshop]]
name = "ws{n}"
github_org = "MathAgents"
refserve_url = "https://files.example.org"
roster = "{ws}/ws{n}/roster.csv"
out_dir = "{ws}/ws{n}/out"
[workshop.bot]
zuliprc = "{etc}/secrets/bots/ws{n}.zuliprc"
user_id = {bot}
channels = [{channel}]
[workshop.aws]
region = "us-east-1"
ami = "ami-0123456789abcdef0"
security_group = "sg-0123456789abcdef0"
instance_types = ["m7a.2xlarge"]
key_name = "zab-admin-ws{n}"
admin_keys = ["{etc}/break-glass/one.pub"]
"""


def toml(workshops: int, ws: object = "/var/lib/zab-admin/ws", etc: object = "/etc/zab-admin"):
    return TOML + "".join(
        WORKSHOP.format(n=n, ws=ws, etc=etc, bot=901 + n, channel=42 + n) for n in range(workshops)
    )


def instance(vm: int) -> str:
    return f"i-{vm:017x}"


# ------------------------------------------------------------------- the fake Zulip, this process


class Realm(Fleet):
    """`load_rig`'s fleet, with event queues that fill while Zulip is away, or are dropped."""

    def __init__(self, a: argparse.Namespace) -> None:
        super().__init__(2 * a.vms, a.new + 1, a.size, a.new, a.members)
        self.every, self.takes = a.every, a.zulip
        self.changed = threading.Condition()
        self.up, self.shown = True, a.how == "restart"  # `shown`: the new messages are there
        self.epoch, self.pending = 0, {}  # which queues live; the messages each bot's holds
        self.polling: set[int] = set()  # the bots that wait on an empty queue since `change`
        self.checks = self.at_once = self.asked = 0  # `users_in_flight`: under way, at most, in all
        self.acks: set[int] = set()

    def sent(self, k: int, i: int) -> float:
        age = self.every * (self.messages - 1 - i) + 3 * self.every * (k // 2) / self.vms
        return self.now - 1 - max(0.0, age - 2 * self.every)

    def newest(self, k: int) -> int:
        return super().newest(k) if self.shown else self.mark(k)

    def change(self, **values: Any) -> None:
        with self.changed:
            vars(self).update(values, polling=set())
            self.changed.notify_all()

    def event(self, k: int, i: int) -> bytes:
        head = {"id": i, "type": "message", "flags": ["mentioned"] if k % 2 == 0 else []}
        return json.dumps(head).encode()[:-1] + b', "message": ' + self.message(k, i) + b"}"


class Zulip(Handler):
    fleet: Realm

    def route(self, method: str, path: str, params: dict[str, str]) -> None:
        realm, check = self.fleet, path.startswith("users") and path != "users/me"
        with realm.lock:
            realm.checks, realm.asked = realm.checks + check, realm.asked + check
            realm.at_once = max(realm.at_once, realm.checks)
        try:
            self.serve(method, path, params)
        finally:
            with realm.lock:
                realm.checks -= check

    def serve(self, method: str, path: str, params: dict[str, str]) -> None:
        realm = self.fleet
        time.sleep(realm.takes)
        if not realm.up:
            self.answer({}, 502)
        elif path == "events":
            self.events(self.bot(), params["queue_id"], "dont_block" in params)
        else:
            super().route(method, path, params)
            if path.endswith("/reactions"):  # on `Fleet.mid`'s message of this VM
                realm.acks.add((int(path.split("/")[1]) - 1) % realm.vms)

    def answer(self, body: Any, status: int = 200) -> None:
        if isinstance(body, dict) and "queue_id" in body:
            body["queue_id"] = str(self.fleet.epoch)
        super().answer(body, status)

    def events(self, k: int, queue: str, at_once: bool) -> None:
        realm, held = self.fleet, None
        with realm.changed:
            gone = queue != str(realm.epoch)
            if not gone:
                if k not in realm.pending and not at_once:
                    realm.polling.add(k)
                if not at_once:
                    realm.changed.wait_for(lambda: k in realm.pending or not realm.up, HEARTBEAT)
                held = realm.pending.pop(k, None) if realm.up else None
        if gone:
            self.answer({"result": "error", "code": "BAD_EVENT_QUEUE_ID", "msg": ""}, 400)
        elif not realm.up:
            self.answer({}, 502)
        elif held is None:
            self.answer({"result": "success", "events": [{"type": "heartbeat", "id": -1}]})
        else:
            events = [(b"," if n else b"") + realm.event(k, i) for n, i in enumerate(held)]
            self.answer([b'{"result": "success", "events": [', *events, b"]}"])


class Server(ThreadingHTTPServer):
    """TLS on ::1, so that each connection to `localhost` is one socket: ::1 is tried first."""

    address_family, daemon_threads, request_queue_size = socket.AF_INET6, True, 4096

    def __init__(self, handler: type, home: Path) -> None:
        key, cert = home / "key.pem", home / "cert.pem"
        subprocess.run(  # noqa: S603
            ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",  # noqa: S607
             "ec_paramgen_curve:prime256v1", "-nodes", "-subj", "/CN=localhost", "-addext",
             "subjectAltName=DNS:localhost", "-days", "2", "-keyout", key, "-out", cert],
            check=True, capture_output=True,
        )  # fmt: skip
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(cert, key)
        super().__init__(("::1", 0), handler)

    def get_request(self) -> Any:
        sock, address = super().get_request()  # the handshake is its thread's
        return self.tls.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), address

    def handle_error(self, *args: Any) -> None:
        pass  # a connection the waker gave up


# -------------------------------------------------------------------------------- the children


def waker_child(a: argparse.Namespace) -> None:
    from zab.config import BotConfig
    from zab.core.store import Store
    from zab.waker import __main__ as main
    from zab.waker import service

    resource.setrlimit(resource.RLIMIT_NOFILE, (a.nofile, a.nofile))
    main.setup_logging()
    home, realm, store = Path(a.home), Realm(a), Store(Path(a.home) / "waker")
    fleets = [main.Fleet(f"ws{n}", 42 + n) for n in range(a.workshops)]
    for k in range(2 * a.vms):
        vm, path = k // 2, home / f"{k}.zuliprc"
        name, site = f"{('codex', 'claude')[k % 2]}-p{vm}", f"https://localhost:{a.port}"
        path.write_text(f"[api]\nsite={site}\nemail=bot{k}@example.test\nkey=decoy\n")
        bot = BotConfig(name=name, zuliprc=str(path), allow_user_ids=[owner(k)])
        fleets[vm % a.workshops].entries.append((bot, instance(vm)))
        store.set(f"{service.MARK}{name}", realm.mark(k))
    serve, pool, made_pools = main.serve, getattr(main, "ThreadPoolExecutor", None), []
    if pool:  # an older tree, such as the report's main, has the event loop's pool alone
        main.ThreadPoolExecutor = lambda n: made_pools.append(pool(n)) or made_pools[-1]

    async def watched(*args: Any) -> None:
        loop, most = asyncio.get_running_loop(), [0, 0]

        def look() -> None:
            nonlocal most
            lookups = loop._default_executor  # type: ignore[attr-defined]
            pools = {id(p): p._work_queue.qsize() for p in (*made_pools, lookups) if p}
            now = [sum(pools.values()), pools.get(id(lookups), 0)]
            if any(n > m for n, m in zip(now, most, strict=True)):
                most = [max(pair) for pair in zip(now, most, strict=True)]
                (home / "pool").write_text(json.dumps(most))
            loop.call_later(0.05, look)

        (home / "pool").write_text(json.dumps(most))
        look()
        await serve(*args)

    main.serve = watched
    (config := home / "config.toml").touch()
    made = {"starter": str(home / "start.sock"), "status_file": str(home / "waker.json")}
    entries = [e for f in fleets for e in f.entries]
    main.run_fleets(config, made | {"fleets": fleets}, entries, store)


def starter_child(a: argparse.Namespace) -> None:
    from tests.waker.wake_burst import FakeEc2

    from zab.admin import starter
    from zab.admin.config import parse_admin_config

    home, waits = Path(a.home), []
    vms = {instance(n): {"workshop": f"ws{n % a.workshops}", "zab-scope": "mathagents",
                         "participant": f"p{n}"} for n in range(a.vms)}  # fmt: skip
    fake = FakeEc2(vms, 1.0)

    class Bucket(starter.Bucket):
        def wait(self) -> float:
            seconds = super().wait()
            if self.burst == starter.BURST:  # the describes', not a region's starts'
                waits.append((time.monotonic(), seconds))
            return seconds

    starter.Bucket = Bucket  # type: ignore[misc]
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(home / "start.sock"))
    listener.listen(128)

    def report() -> None:
        sys.stdin.read()  # until the parent closes it
        found = {"reads": fake.reads, "waits": waits}
        taken = {"aws_refused": fake.refused, "started": len(fake.started), "taken": fake.started}
        print(json.dumps(found | taken), flush=True)
        os._exit(0)

    threading.Thread(target=report, daemon=True).start()
    ec2, config = {"us-east-1": starter.Ec2(fake)}, parse_admin_config(toml(a.workshops))
    asyncio.run(starter.Starter(config, ec2, home, {os.getuid()}).serve(listener))


def collector_child(a: argparse.Namespace) -> None:
    import secrets

    from tests.admin.test_admin_collector import FakeAws, status, vm

    from zab.admin import collector
    from zab.admin.config import Roots, parse_admin_config

    home, now, calls = Path(a.home), time.time() - 60 * a.passes, []
    state, etc, ws = home / "state", home / "etc", home / "ws"
    rows = {f"ws{n}": range(n, a.vms, a.workshops) for n in range(a.workshops)}
    ip = [f"10.0.{n // 250}.{n % 250 + 1}" for n in range(a.vms)]
    for name, vms in rows.items():
        for n in vms:
            (out := ws / name / "out" / f"p{n}").mkdir(parents=True)
            for kind in ("codex", "claude"):
                key = f"[api]\nkey={secrets.token_hex(16)}\nemail=x@y\nsite=https://z.test\n"
                (out / f"{kind}.zuliprc").write_text(key)
        lines = [f"p{n},P,Q,p{n}@example.test,g{n},{ip[n]},us-east-1\n" for n in vms]
        head = "slug,first_name,last_name,email,github,ip,region\n"
        (ws / name / "roster.csv").write_text(head + "".join(lines))
    opted = [
        {"name": name, "checked_at": now, "ready_at": now, "bots": [
            {"bot": f"{kind}-p{n}", "instance": instance(n), "state": "running",
             "last_wake_attempt": now} for n in vms for kind in ("codex", "claude")]}
        for name, vms in rows.items()
    ]  # fmt: skip
    (home / "waker.json").write_text(json.dumps({"written_at": now, "workshops": opted}))
    (state / "console").mkdir(parents=True)
    (etc / "secrets" / "bots").mkdir(parents=True)

    class Aws(FakeAws):
        def call(self, answer: Any) -> Any:
            calls.append(answer)
            time.sleep(a.ec2)
            return answer

        def describe(self, region: str, filters: list) -> list:
            (name,) = next(f["Values"] for f in filters if f["Name"] == "tag:workshop")
            tags = (("workshop", name), ("zab-scope", "mathagents"))
            found = [vm(instance(n), f"p{n}", ip[n], tags=tags, region=region) for n in rows[name]]
            return self.call(found)

        def protected(self, region: str, iid: str) -> bool:
            return self.call(True)

        def volumes(self, region: str, ids: list[str]) -> dict:
            return self.call(dict.fromkeys(ids, collector.Volume(80)))

    def sweep(argv: list[str], env: dict, cwd: str) -> str:
        return json.dumps({"vms": [status(s) for s in argv if re.fullmatch(r"p\d+", s)]})

    under = Roots(str(ws), str(etc / "secrets"), str(etc / "break-glass"))
    config = parse_admin_config(toml(a.workshops, ws, etc), roots=under)
    paths = collector.Paths(str(state), str(etc / "secrets"), str(home / "waker.json"))

    class Scrubber(collector.Scrubber):
        spent, inside = 0.0, False

        def record(self, value: Any) -> Any:
            if self.inside:  # it calls itself for what a value holds
                return super().record(value)
            self.inside, began = True, time.process_time()
            try:
                return super().record(value)
            finally:
                self.inside, self.spent = False, self.spent + time.process_time() - began

    collector.Scrubber = Scrubber  # type: ignore[misc]
    clock, passes = [now], []
    service = collector.Collector(config, paths=paths, aws=Aws(), run=sweep,
                                  clock=lambda: clock[0], background=False)  # fmt: skip
    for n in range(a.passes):
        clock[0], service.scrubber.spent = now + 60 * n, 0.0
        calls.clear()
        worked, began = time.process_time(), time.monotonic()
        service.tick()
        took = {"s": round(time.monotonic() - began, 1), "ec2_calls": len(calls)}
        took |= {
            "cpu_s": round(time.process_time() - worked, 1),
            "scrub_s": round(service.scrubber.spent, 1),
        }
        passes.append(took)
    snapshot = (state / "console" / "snapshot.json").stat().st_size
    found = {"snapshot_kb": round(snapshot / 1024), "peak_mb": memory(os.getpid())["VmHWM"]}
    print(json.dumps({"passes": passes} | found))


# ---------------------------------------------------------------------------------- the parent


def memory(pid: int) -> dict[str, int]:
    text = Path(f"/proc/{pid}/status").read_text()
    return {k: int(kb) // 1024 for k, kb in re.findall(r"^(VmHWM|VmRSS):\s+(\d+)", text, re.M)}


def cpu(pid: int) -> float:
    values = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    return (int(values[11]) + int(values[12])) / os.sysconf("SC_CLK_TCK")


def child(a: argparse.Namespace, kind: str, home: Path, port: int = 0) -> subprocess.Popen:
    given = {k: v for k, v in vars(a).items() if k not in ("part", "wakes", "src")}
    given |= {"child": kind, "home": home, "port": port}
    argv = [sys.executable, __file__, a.part, *(f"--{k}={v}" for k, v in given.items())]
    env = {"PYTHONPATH": a.src, "SSL_CERT_FILE": str(home / "cert.pem"), "PATH": "/usr/bin:/bin"}
    with (home / f"{kind}.log").open("w") as log:
        return subprocess.Popen(  # noqa: S603 - this file, by an argument list
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True, env=env
        )


def waker(a: argparse.Namespace, wakes: int) -> dict[str, Any]:
    """One waker's life through an outage, or a burst of `wakes`, measured."""
    hard = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
    realm, bots, out, files = Realm(a), set(range(2 * a.vms)), {}, [0]
    with tempfile.TemporaryDirectory(prefix="zab-scale-", dir="/tmp") as directory:
        home = Path(directory)
        started, log = home / "log" / "starts.jsonl", home / "waker.log"
        started.parent.mkdir()
        started.touch()
        server = Server(type("Bound", (Zulip,), {"fleet": realm}), home)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        processes = {"starter": child(a, "starter", home)}

        def until(what: str, check: Any) -> None:
            deadline = time.monotonic() + a.timeout
            while not check():
                for name, process in processes.items():
                    if process.poll() is not None:
                        raise RuntimeError(name + (home / f"{name}.log").read_text()[-3000:])
                if time.monotonic() > deadline:  # no figures from a run cut short
                    raise TimeoutError(f"{what}: not in {a.timeout:.0f} s")
                time.sleep(0.05)

        def watch(pid: int) -> None:
            while processes["waker"].poll() is None:
                try:
                    files[0] = max(files[0], len(os.listdir(f"/proc/{pid}/fd")))
                except OSError:
                    return
                time.sleep(0.05)

        try:
            until("the starter's socket", (home / "start.sock").exists)
            processes["waker"] = child(a, "waker", home, server.server_address[1])
            realm.now, pid, worked = time.time(), processes["waker"].pid, 0.0
            threading.Thread(target=watch, args=(pid,), daemon=True).start()
            if a.how != "restart":
                until("every bot listening", lambda: realm.polling >= bots)
                time.sleep(SETTLE)
                out["quiet_mb"], files[0] = memory(pid)["VmRSS"], 0
                Path(f"/proc/{pid}/clear_refs").write_text("5")  # VmHWM from now on
                if a.how != "burst":
                    lines = log.read_text().count("\n")
                    realm.change(up=False)
                    time.sleep(a.away)
                    lines = log.read_text().count("\n") - lines
                    out["away_lines_per_s"] = round(lines / a.away)
                every, worked, realm.now = [*range(1, a.new + 1)], cpu(pid), time.time()
                if a.how == "queues":
                    realm.pending = {k: every for k in bots}
                elif a.how == "burst":  # each owner's prompt
                    realm.pending = {k: every[-3:-2] for k in range(2 * wakes)}
                realm.change(up=True, shown=True, epoch=int(a.how == "expired"))
            if a.how != "burst":
                until("every bot listening again", lambda: realm.polling >= bots)
                out["listening_s"] = round(time.time() - realm.now)

            def quiet() -> bool:
                return time.time() - max(realm.now, started.stat().st_mtime) > QUIET

            until("the last start", quiet)
            text = log.read_text()
            waited = json.loads((home / "pool").read_text())
            out |= {
                "acks": len(realm.acks), "pool_queue": waited[0], "lookup_queue": waited[1],
                "peak_mb": memory(pid)["VmHWM"], "fds": files[0], "cpu_s": round(cpu(pid) - worked),
                "users_reads": realm.asked, "users_in_flight": realm.at_once,
                "connect_timeouts": text.count("ConnectTimeout"),
                "no_files": text.count("ConnectError") + text.count("unable to open"),
            }  # fmt: skip
            began = realm.now - time.time() + time.monotonic()  # by the clock of the fake EC2
            answer, _ = processes["starter"].communicate(timeout=30)
            found = json.loads(answer)
            at = [t - began for t in found.pop("taken")] or [0.0]  # the starts it took
            waits = [seconds for when, seconds in found.pop("waits") if when > began]
            found["bucket_wait_s"] = round(max(waits, default=0.0), 1)
            took = {"median_s": round(statistics.median(at)), "last_s": round(max(at))}
            return {"started": found.pop("started")} | took | out | found
        finally:
            realm.change(up=False)
            for process in processes.values():
                process.kill()
                process.wait()
            if a.log:
                Path(a.log).write_text(log.read_text())
            server.shutdown()
            server.server_close()


def collect(a: argparse.Namespace) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="zab-scale-") as directory:
        process = child(a, "collector", Path(directory))
        try:
            answer, _ = process.communicate(timeout=a.timeout)
        finally:
            process.kill()  # past the timeout; nothing to one that has ended
        if process.returncode:
            raise RuntimeError((Path(directory) / "collector.log").read_text()[-3000:])
        return json.loads(answer)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("part", choices=["outage", "burst", "collector"])
    parser.add_argument("--vms", type=int, default=500, help="participants, two bots each")
    parser.add_argument("--workshops", type=int, default=10)
    parser.add_argument("--members", type=int, default=2000, help="the users GET /users lists")
    parser.add_argument("--how", default="restart", choices=HOWS)
    parser.add_argument("--minutes", type=float, default=10.0)
    parser.add_argument("--every", type=float, default=54.0, help="seconds between messages")
    parser.add_argument("--size", type=int, default=10_000, help="characters a message")
    parser.add_argument("--away", type=float, default=20.0)
    parser.add_argument("--zulip", type=float, default=0.2, help="seconds a Zulip request takes")
    parser.add_argument("--nofile", type=int, default=65536, help="the waker's open-file limit")
    parser.add_argument("--wakes", type=int, nargs="+", default=[50, 100, 250])
    parser.add_argument("--passes", type=int, default=11)
    parser.add_argument("--ec2", type=float, default=0.1, help="seconds an EC2 read takes")
    parser.add_argument("--timeout", type=float, default=600.0, help="seconds each wait may take")
    parser.add_argument("--src", default=str(ROOT / "src"), help="the tree to measure")
    parser.add_argument("--tree", default="this checkout", help="its name, for the output")
    parser.add_argument("--log", default="", help="keep the waker's log here")
    for hidden, default in {"child": "", "home": "", "port": 0, "new": 0}.items():  # a child's
        kind = type(default)
        parser.add_argument(f"--{hidden}", type=kind, default=default, help=argparse.SUPPRESS)
    a = parser.parse_args(argv)
    if a.child:
        # what `ThreadPoolExecutor` asks: the second since Python 3.13
        os.cpu_count = os.process_cpu_count = lambda: 2  # type: ignore[assignment]
        globals()[f"{a.child}_child"](a)
        return
    if a.part == "burst" and not all(1 <= n <= a.vms for n in a.wakes):
        parser.error(f"--wakes: each from 1 to --vms, {a.vms}: only a VM's participant can write")
    given = {"part": a.part, "tree": a.tree, "vms": a.vms, "workshops": a.workshops}

    def report(run: Any, **parameters: Any) -> None:
        load = [round(os.getloadavg()[0])]  # the machine's, over a minute: before and after
        found = run()
        load.append(round(os.getloadavg()[0]))
        ended = {"ended": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime()), "load": load}
        print(json.dumps(given | parameters | ended | found), flush=True)

    if a.part == "collector":
        return report(lambda: collect(a), ec2=a.ec2)
    given |= {"members": a.members, "nofile": a.nofile, "zulip": a.zulip}
    if a.part == "outage":
        a.new = max(3, round(a.minutes * 60 / a.every))
        given |= {"how": a.how, "minutes": a.minutes, "every": a.every, "size": a.size}
        return report(lambda: waker(a, a.vms), new=a.new, away=a.away)
    a.how, a.new, a.every = "burst", 3, 0.0  # each prompt just sent
    for wakes in a.wakes:
        report(lambda wakes=wakes: waker(a, wakes), wakes=wakes, size=a.size)


if __name__ == "__main__":
    main()
