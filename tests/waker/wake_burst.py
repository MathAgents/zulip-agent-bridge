"""How long wakes at once wait for their VMs' starts, offline (#1639).

`--wakes N` participants, each with a stopped VM, write to their bots in the same moment, as a
workshop does back from a break after the idle stop. The waker is starter mode's, the real one,
over a real Unix socket to the real starter (`zab.admin.starter`, its token buckets included);
EC2 and Zulip are fakes that take `EC2_READ`, `EC2_START` and `ZULIP` seconds a call. The fake EC2
refuses a start past AWS's own request limit for `StartInstances` with `RequestLimitExceeded`:
5 at once, then 2 a second for an account in a region (the EC2 developer guide, "Request
throttling for the Amazon EC2 API", read Dec 22, 2026). Each program's thread pool has `--threads`
threads, by default 6, Python's own number on the admin server's 2 vCPUs.

Every duration is divided by `--scale` and every rate multiplied by it; the report scales back:
when the median and the last `StartInstances` were made after the messages, how many started,
how many starts AWS refused, and the EC2 calls. The waker tries a refused start again after a
minute, which isn't scaled: when any was refused, the last start's time means nothing.

    uv run python tests/waker/wake_burst.py --wakes 10 44 100

It imports the `zab` its interpreter finds: `PYTHONPATH=<a tree's src>` measures another tree's
waker and starter. On a loaded machine take a smaller `--scale`: the machine's own delays are
multiplied by it. `test_starter_mode.py` holds the property, without a clock: N wakes at once take
a few reads, not N.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import socket
import statistics
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

EC2_READ, EC2_START, ZULIP = 0.3, 0.8, 0.2  # seconds a call takes
AWS_BURST, AWS_RATE = 5, 2.0  # StartInstances, per account and region
FIRST = 1000  # the first participant's Zulip user ID


class Throttled(Exception):
    response = {"Error": {"Code": "RequestLimitExceeded"}}  # noqa: RUF012


class FakeEc2:
    """boto3's client, as the starter uses it, for `vms` (ID to tags), each stopped."""

    def __init__(self, vms: dict[str, dict[str, str]], scale: float) -> None:
        self.vms, self.scale, self.lock = vms, scale, threading.Lock()
        self.states = dict.fromkeys(vms, "stopped")
        self.reads, self.refused, self.started = 0, 0, []
        self.tokens, self.at = float(AWS_BURST), time.monotonic()

    def describe_instances(self, *, Filters: list, NextToken: None = None) -> dict:
        (ids,) = (f["Values"] for f in Filters if f["Name"] == "instance-id")
        time.sleep(EC2_READ / self.scale)
        with self.lock:
            self.reads += 1
            found = [
                {"InstanceId": i, "State": {"Name": self.states[i]},
                 "Placement": {"AvailabilityZone": "us-east-1a"},
                 "Tags": [{"Key": k, "Value": v} for k, v in self.vms[i].items()]}
                for i in ids
            ]  # fmt: skip
        return {"Reservations": [{"Instances": found}]}

    def start_instances(self, *, InstanceIds: list[str]) -> dict:
        now = time.monotonic()
        with self.lock:
            self.tokens += (now - self.at) * AWS_RATE * self.scale
            self.tokens, self.at = min(AWS_BURST, self.tokens), now
            if self.tokens < 1:
                self.refused += 1
                raise Throttled
            self.tokens -= 1
            self.started.append(now)
            self.states[InstanceIds[0]] = "pending"
        time.sleep(EC2_START / self.scale)
        return {}


def transport(wakes: int, scale: float) -> httpx.MockTransport:
    """The Zulip that the owner checks and the notices need."""
    members = [
        {"user_id": FIRST + n, "email": f"p{n}@example.test", "is_bot": False, "is_active": True}
        for n in range(wakes)
    ]

    async def handle(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(ZULIP / scale)
        answer: dict[str, Any] = {"result": "success", "id": 1}
        if request.url.path.endswith("/users/me"):
            answer |= {"user_id": 1, "is_bot": True, "bot_owner_id": None}
        elif request.url.path.endswith("/users"):
            answer |= {"members": members}
        elif "/users/" in request.url.path:
            answer |= {"user": members[int(request.url.path.rpartition("/")[2]) - FIRST]}
        return httpx.Response(200, json=answer)

    return httpx.MockTransport(handle)


async def burst(wakes: int, scale: float, threads: int, state: Path) -> dict[str, Any]:
    from tests.admin.test_admin_starter import CONFIG

    from zab.admin import starter
    from zab.admin.config import parse_admin_config
    from zab.config import BotConfig
    from zab.core.store import Store
    from zab.waker import service
    from zab.waker.starter_client import StarterClient
    from zab.zulip.client import ZulipClient

    bucket, grace = starter.Bucket, service.GRACE
    starter.Bucket = lambda burst, rate: bucket(burst, rate * scale)
    service.GRACE = grace / scale
    tags = {"workshop": "alpha", "zab-scope": "mathagents", "zab-role": "test"}
    ids = [f"i-{n:017x}" for n in range(wakes)]
    fake = FakeEc2({i: tags | {"participant": f"p{n}"} for n, i in enumerate(ids)}, scale)
    (state / "log").mkdir()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(state / "start.sock"))
    listener.listen(128)

    def serve() -> None:
        """The starter's process on the server: here a thread, with its own loop and pool."""

        async def run() -> None:
            asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(threads))
            regions = {"us-east-1": starter.Ec2(fake)}
            config = parse_admin_config(CONFIG)
            await starter.Starter(config, regions, state, {os.getuid()}).serve(listener)

        asyncio.run(run())

    threading.Thread(target=serve, daemon=True).start()
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(threads))
    zulip = transport(wakes, scale)
    targets = [
        service.Target(
            BotConfig(name=f"codex-p{n}", allow_user_ids=[FIRST + n]), i,
            ZulipClient("https://zulip.example", f"bot{n}", "decoy", transport=zulip),
        )
        for n, i in enumerate(ids)
    ]  # fmt: skip
    store = Store(state / "waker")
    client = StarterClient(str(state / "start.sock"), dict.fromkeys(ids, "alpha"))
    waker = service.Waker(targets, client, store, 42, "alpha")
    await waker.refresh(force=True)
    await asyncio.sleep(starter.BURST / starter.RATE / scale)  # its bucket is full again
    fake.reads, began = 0, time.monotonic()
    await asyncio.gather(*(
        waker.message(t, {"id": n + 1, "sender_id": FIRST + n, "type": "private"})
        for n, t in enumerate(targets)
    ))  # fmt: skip
    await asyncio.gather(*waker.tasks.values())
    for target in targets:
        await target.client.close()
    store.close()
    starter.Bucket, service.GRACE = bucket, grace
    after = [(t - began) * scale for t in fake.started]
    return {
        "wakes": wakes, "started": len(after), "refused by AWS": fake.refused,
        "median_s": round(statistics.median(after), 1), "last_s": round(max(after), 1),
        "reads": fake.reads,
    }  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--wakes", type=int, nargs="+", default=[10, 44, 100])
    parser.add_argument("--scale", type=float, default=10.0)
    parser.add_argument("--threads", type=int, default=6)
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # for the starter's test config
    logging.disable(logging.CRITICAL)
    for wakes in args.wakes:
        with tempfile.TemporaryDirectory(prefix="zb-", dir="/tmp") as state:
            report = asyncio.run(burst(wakes, args.scale, args.threads, Path(state)))
        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
