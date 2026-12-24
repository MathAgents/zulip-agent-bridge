"""The waker's EC2 on the admin server: requests to zab-admin-starter (docs/ADMIN.md §1.2).

There the waker holds no AWS credential and no IMDS route (#329): it sends the starter, over its
Unix socket, the requests that `zab.admin.starter` documents. This client has the two methods
`Waker` calls on boto3's client, so `Waker` is the same in both modes, and it imports no AWS SDK.
"""

from __future__ import annotations

import contextlib
import json
import socket
import threading

#: The starter's socket (zab-admin-starter.socket).
SOCKET = "/run/zab-admin-starter/start.sock"
#: Bytes in one reply: about 30 per VM in a describe.
LIMIT = 1024 * 1024
#: The waker's calls out at once: the size of their thread pool (`__main__.run_fleets`).
CALLS = 6
#: Seconds for a start's answer. A region's starts go one after another (`zab.admin.starter`), and
#: after a restart the last run's `CALLS` may still be queued there (`StarterClient.close`): so
#: `2 * CALLS - 1` reads ahead, its own and `StartInstances`, each at most 30 s by the starter's EC2
#: timeouts (#1639).
START_TIMEOUT = 420.0


class StarterError(Exception):
    """The starter refused or failed a request, or direct mode's own check before a start did
    (`__main__.Regions`). `response` has botocore's shape, so `Waker`
    reads an EC2 error code (InsufficientInstanceCapacity) as it does from boto3."""

    def __init__(self, error: str, code: str | None = None) -> None:
        super().__init__(error)
        self.response = {"Error": {"Code": code or error}}


class StarterClient:
    def __init__(self, path: str, workshops: dict[str, str], timeout: float = 60.0) -> None:
        """`workshops`: each opted-in instance's workshop, whose fleet the starter checks it
        against."""
        self.path, self.workshops, self.timeout = path, workshops, timeout
        #: The connections whose request is sent and that wait for its answer, and whether `close`
        #: has cut them, under `lock`.
        self.asking: set[socket.socket] = set()
        self.closed, self.lock = False, threading.Lock()

    def request(self, payload: dict) -> dict:
        """The starter's answer to `payload`. It answers a peer it refuses (`forbidden`) without
        reading the request, and closes: before this sends, or after (#387). Either way its
        answer is read and reported, as for any other."""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            start = payload.get("op") == "start"
            sock.settimeout(max(START_TIMEOUT, self.timeout) if start else self.timeout)
            sock.connect(self.path)
            try:
                sock.sendall(json.dumps(payload).encode() + b"\n")
            except (BrokenPipeError, ConnectionResetError):
                pass  # it closed before reading: its answer says why
            # Sent first, whatever `close` did meanwhile: the starter makes the start before the
            # next run asks for it.
            with self.lock:
                if self.closed:
                    raise StarterError("closed")
                self.asking.add(sock)
            try:
                data = b""
                while not data.endswith(b"\n") and len(data) <= LIMIT:
                    try:
                        chunk = sock.recv(65536)
                    except ConnectionResetError:
                        chunk = b""  # it closed with the request unread: what came is its answer
                    if not chunk:
                        break
                    data += chunk
            finally:
                with self.lock:
                    self.asking.discard(sock)
        try:
            reply = json.loads(data)
        except ValueError:
            reply = None
        if not isinstance(reply, dict):
            raise StarterError("no-reply")
        if reply.get("ok") is not True:
            error, code = reply.get("error"), reply.get("code")
            raise StarterError(str(error), code if isinstance(code, str) else None)
        return reply

    def describe_instances(self, *, Filters: list) -> dict:
        """`Waker.refresh`'s call: the instances of its workshop's tag filter that the starter
        finds in that workshop's fleet, each with that tag and its `participant` tag (#1407). An
        answer without those is refused, never read as every VM gone."""
        values = {f["Name"]: f["Values"] for f in Filters}
        (workshop,), ids = values["tag:workshop"], list(values["instance-id"])
        reply = self.request({"op": "describe", "workshop": workshop, "instances": ids})
        states, tagged = reply.get("states"), reply.get("participants")
        if not isinstance(states, dict) or not isinstance(tagged, dict):
            raise StarterError("bad-reply")
        tag = {"Key": "workshop", "Value": workshop}
        instances = [
            {"InstanceId": i, "State": {"Name": states[i]},
             "Tags": [tag, {"Key": "participant", "Value": tagged.get(i)}]}
            for i in ids
            if isinstance(states.get(i), str)
        ]  # fmt: skip
        return {"Reservations": [{"Instances": instances}]}

    def start_instances(self, *, InstanceIds: list[str], participant: str) -> dict:
        """`participant` is the tag by which `Waker` found the VM its bots': the starter refuses a
        VM whose tag is another by now (#1407)."""
        if len(InstanceIds) != 1:
            raise ValueError("start one opted-in instance at a time")
        (instance,) = InstanceIds
        self.request({"op": "start", "workshop": self.workshops[instance], "instance": instance,
                      "participant": participant})  # fmt: skip
        return {}

    def close(self) -> None:
        """Wait for no answer any more, for the process to end now: its threads end only with
        their calls, and one waits up to `START_TIMEOUT` seconds. A request under way is still
        sent, and the starter, unless it is stopped too, makes its start all the same."""
        with self.lock:
            self.closed = True
            for sock in self.asking:
                with contextlib.suppress(OSError):  # its thread's `recv` ends, as at a hang-up
                    sock.shutdown(socket.SHUT_RDWR)
