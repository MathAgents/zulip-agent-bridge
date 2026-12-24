"""The admin server's long-lived EC2 clients (`starter.Clients`) when the instance's metadata
service gives the role's credentials late (#1430): the request that finds none fails as before,
none of the three services keeps a client without them, and the next request finds them.

The first tests stand in for boto3, and run everywhere. The last one has the real botocore, a
metadata service and an EC2 on localhost: it is skipped without boto3, as in CI. Run it with
`uv run --with 'boto3>=1.35,<2' python -m pytest tests/admin/test_admin_credentials.py`."""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import sys
import threading
from types import ModuleType, SimpleNamespace

import pytest

from zab.admin import provider, starter
from zab.admin.collector import Aws

from .test_admin_starter import CONFIG, A, FakeEc2, vm

pytestmark = pytest.mark.integration

REGION = "us-east-1"
FILTERS = [{"Name": "tag:workshop", "Values": ["alpha"]}]
SERVICES = ("the starter", "the bot", "the collector")


def service(name, monkeypatch, tmp_path):
    """One request to the service `name`, just started: the IDs of the VMs that EC2 gave it."""
    if name == "the bot":
        monkeypatch.setattr(provider, "_clients", starter.Clients(attempts=2))
        return lambda: [i["InstanceId"] for i in provider.ec2(REGION).describe(FILTERS)]
    if name == "the collector":
        aws = Aws()
        return lambda: [i["InstanceId"] for i in aws.describe(REGION, FILTERS)]
    started = []

    async def serve(self, sock, config):
        started.append(self)

    monkeypatch.setattr(starter.Starter, "serve", serve)
    monkeypatch.setattr(starter, "systemd_socket", lambda env, pid: "the socket")
    (config := tmp_path / "admin.toml").write_text(CONFIG)
    assert starter.main(config, tmp_path) == 0
    request = {"op": "describe", "workshop": "alpha", "instances": [A]}
    return lambda: list(asyncio.run(started[0].answer(request))["states"])


@pytest.fixture
def sdk(monkeypatch):
    """boto3 as `Clients` uses it: `looks`, the credentials that each look finds, None at first
    or an error; the thread of each look; and the clients made, by region."""
    seen = SimpleNamespace(looks=[], threads=[], made=[])

    class Session:
        found = None

        def get_credentials(self):
            if self.found is None:
                seen.threads.append(threading.current_thread())
                self.found = seen.looks.pop(0)
                if isinstance(self.found, Exception):
                    raise self.found
            return self.found

        def client(self, service, region_name, config):
            assert self.found, "a client without credentials"
            seen.made.append(region_name)
            return FakeEc2(vm(A))

    class NoCredentialsError(Exception):
        pass

    exceptions = ModuleType("botocore.exceptions")
    exceptions.NoCredentialsError = seen.NoCredentialsError = NoCredentialsError
    monkeypatch.setitem(sys.modules, "botocore", ModuleType("botocore"))
    monkeypatch.setitem(sys.modules, "botocore.exceptions", exceptions)
    monkeypatch.setattr(starter, "sdk", lambda: (SimpleNamespace(Session=Session), dict))
    return seen


@pytest.mark.parametrize("name", SERVICES)
def test_no_service_keeps_a_client_without_credentials(name, sdk, monkeypatch, tmp_path):
    """Two requests find none and fail with botocore's own error; the third is answered, and its
    client serves the next. The starter looks once more, as it starts, which it does all the same;
    its requests look in threads, never on its event loop, which the other requests share."""
    start = name == "the starter"
    sdk.looks = [None] * (start + 2) + ["the role's"]
    ask = service(name, monkeypatch, tmp_path)
    for _ in range(2):
        with pytest.raises(sdk.NoCredentialsError):
            ask()
    assert not sdk.made
    assert ask() == ask() == [A] and sdk.made == [REGION] and not sdk.looks
    main = [thread is threading.main_thread() for thread in sdk.threads]
    assert main == ([True, False, False, False] if start else [True] * 3)


def test_the_starter_makes_its_clients_as_it_starts(sdk, monkeypatch, tmp_path):
    """With credentials, as before: one client for each workshop's region, before a request. An
    error of botocore's that is not their absence still ends it, for systemd to start it again."""
    sdk.looks = ["the role's"]
    service("the starter", monkeypatch, tmp_path)
    assert sdk.made == ["us-east-1", "us-west-2"]
    sdk.looks = [RuntimeError("a broken AWS config")]
    with pytest.raises(RuntimeError, match="broken"):
        starter.main(tmp_path / "admin.toml", tmp_path)


class Localhost(http.server.BaseHTTPRequestHandler):
    """The metadata service as the admin server has it (`HttpTokens=required`), whose first
    session token comes too late (not before `late` is set), and EC2, with one VM."""

    late: threading.Event
    tokens: list[int]

    def log_message(self, *args: object) -> None:
        pass

    def reply(self, body: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())

    def do_PUT(self) -> None:
        self.tokens.append(1)
        if len(self.tokens) == 1:
            self.late.wait(30)
            return  # the client has gone
        self.reply("TOKEN")

    def do_GET(self) -> None:
        if self.headers.get("x-aws-ec2-metadata-token") != "TOKEN":
            self.reply("", 401)
        elif self.path.endswith("/security-credentials/"):
            self.reply("zab-admin")
        else:
            keys = {"AccessKeyId": "A", "SecretAccessKey": "S", "Token": "T"}  # decoys
            self.reply(json.dumps({**keys, "Expiration": "2099-01-01T00:00:00Z"}))

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        (found,) = [vm(A)]
        tags = "".join(
            f"<item><key>{t['Key']}</key><value>{t['Value']}</value></item>" for t in found["Tags"]
        )
        self.reply(
            f"<R><reservationSet><item><instancesSet><item><instanceId>{A}</instanceId>"
            "<instanceState><name>stopped</name></instanceState><placement><availabilityZone>"
            f"us-east-1a</availabilityZone></placement><tagSet>{tags}</tagSet>"
            "</item></instancesSet></item></reservationSet></R>"
        )


@pytest.fixture
def localhost(monkeypatch, tmp_path):
    pytest.importorskip("boto3")
    handler = type("Late", (Localhost,), {"late": threading.Event(), "tokens": []})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name in [n for n in os.environ if n.startswith("AWS_")]:
        monkeypatch.delenv(name)
    for name in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE", "BOTO_CONFIG"):
        monkeypatch.setenv(name, str(tmp_path / "none"))
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("AWS_EC2_METADATA_SERVICE_ENDPOINT", f"{url}/")
    monkeypatch.setenv("AWS_ENDPOINT_URL_EC2", url)
    monkeypatch.setenv("no_proxy", "127.0.0.1")  # botocore would ask both through a proxy
    yield handler.tokens
    handler.late.set()
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("name", SERVICES)
def test_a_late_token_costs_a_service_one_request(name, localhost, monkeypatch, tmp_path, caplog):
    """With the real botocore, whose look takes 1 s here. The late token is the first request's,
    or, in the starter, its start's."""
    ask = service(name, monkeypatch, tmp_path)
    if name == "the starter":
        assert "No AWS credentials at the start" in caplog.text
    else:
        with pytest.raises(Exception, match="Unable to locate credentials"):
            ask()
    assert ask() == ask() == [A] and len(localhost) == 2
