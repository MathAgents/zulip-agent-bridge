"""The scripts look for the instance role's credentials more than once (#1430): one slow answer of
the admin server's metadata service failed a rollout's row."""

from __future__ import annotations

import http.server
import json
import os
import sys
import threading
from types import SimpleNamespace

import aws_common
import push_waker
import pytest


@pytest.fixture(autouse=True)
def waits(monkeypatch) -> list[float]:
    """The pauses taken, none of them waited out; `find_credentials` not run yet."""
    slept: list[float] = []
    monkeypatch.setattr(aws_common, "time", SimpleNamespace(sleep=slept.append))
    aws_common.find_credentials.cache_clear()
    yield slept
    aws_common.find_credentials.cache_clear()


def fake_boto3(monkeypatch, *looks: object) -> SimpleNamespace:
    """A boto3 whose session finds each of `looks` in turn (None: no credentials), then the last
    again; a client keeps what its session found as it was made, as botocore's does."""
    left = list(looks)

    def look() -> object:
        found = left.pop(0) if len(left) > 1 else left[0]
        boto3.looks += 1
        if isinstance(found, Exception):
            raise found
        if found is not None:
            left[:] = [found]  # the session keeps them
        return found

    def setup() -> None:
        boto3.DEFAULT_SESSION = SimpleNamespace(get_credentials=look)

    boto3 = SimpleNamespace(DEFAULT_SESSION=None, setup_default_session=setup, looks=0)
    boto3.client = lambda name, region_name: SimpleNamespace(
        signs_with=(found := look()), get_caller_identity=lambda: {"Arn": f"arn of {found}"}
    )
    monkeypatch.setitem(sys.modules, "boto3", boto3)
    return boto3


def test_a_client_waits_for_credentials_that_come_late(monkeypatch, waits):
    fake_boto3(monkeypatch, None, None, "the role's")
    assert aws_common.Ec2("us-east-1")._ec2.signs_with == "the role's"
    assert waits == [1.0, 2.0]


def test_the_fourth_look_is_the_clients_own(monkeypatch, waits):
    boto3 = fake_boto3(monkeypatch, None, None, None, "the role's")
    assert aws_common.Ec2("us-east-1")._ec2.signs_with == "the role's"
    assert waits == [1.0, 2.0, 4.0] and boto3.looks == 4


def test_the_waker_scripts_first_client_waits_too(monkeypatch, waits):
    """push_waker.py makes its own clients, STS's first, for `!waker on`."""
    boto3 = fake_boto3(monkeypatch, None, "the role's")
    assert push_waker.identity(boto3, "us-east-1") == "arn of the role's"
    assert waits == [1.0]


def test_credentials_there_at_once_cost_no_pause(monkeypatch, waits):
    fake_boto3(monkeypatch, "a profile's")
    assert aws_common.Ec2("us-east-1")._ec2.signs_with == "a profile's"
    assert waits == []


def test_without_credentials_only_a_runs_first_client_waits(monkeypatch, waits, capsys):
    """A machine that has none: each client is made as before, and its calls say so. Nothing is
    printed: a plan may be hashed on its dry run's output."""
    fake_boto3(monkeypatch, None)
    for _ in range(3):
        assert aws_common.Ec2("us-east-1")._ec2.signs_with is None
    assert waits == list(aws_common.CREDENTIAL_WAITS_S)
    assert capsys.readouterr() == ("", "")


def test_an_error_is_no_reason_to_wait(monkeypatch, waits):
    """An expired sign-in, say: botocore raises it, and so does the client, as before."""
    fake_boto3(monkeypatch, RuntimeError("the SSO session has expired"))
    with pytest.raises(RuntimeError, match="expired"):
        aws_common.Ec2("us-east-1")
    assert waits == []


# ------------------------------------------------------------------ the real botocore


class Metadata(http.server.BaseHTTPRequestHandler):
    """The instance metadata service as the admin server has it (`HttpTokens=required`), whose
    first session token comes too late: not before `late` is set."""

    late: threading.Event
    asked: list[str]

    def log_message(self, *args: object) -> None:
        pass

    def answer(self, status: int, body: bytes = b"") -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_PUT(self) -> None:
        self.asked.append("token")
        if self.asked.count("token") == 1:
            self.late.wait(30)
            return  # the client has gone
        self.answer(200, b"TOKEN")

    def do_GET(self) -> None:
        if self.headers.get("x-aws-ec2-metadata-token") != "TOKEN":
            self.asked.append("refused")
            self.answer(401)
        elif self.path.endswith("/security-credentials/"):
            self.answer(200, b"zab-admin")
        else:
            keys = {"AccessKeyId": "A", "SecretAccessKey": "S", "Token": "T"}  # decoys
            self.answer(200, json.dumps({**keys, "Expiration": "2099-01-01T00:00:00Z"}).encode())


@pytest.fixture
def metadata(monkeypatch, tmp_path):
    boto3 = pytest.importorskip("boto3")
    handler = type("Late", (Metadata,), {"late": threading.Event(), "asked": []})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name in [n for n in os.environ if n.startswith("AWS_")]:
        monkeypatch.delenv(name)
    for name in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE", "BOTO_CONFIG"):
        monkeypatch.setenv(name, str(tmp_path / "none"))
    url = f"http://127.0.0.1:{server.server_port}/"
    monkeypatch.setenv("AWS_EC2_METADATA_SERVICE_ENDPOINT", url)
    monkeypatch.setenv("no_proxy", "127.0.0.1")  # botocore asks the service through a proxy too
    monkeypatch.setattr(boto3, "DEFAULT_SESSION", None)
    yield handler.asked
    handler.late.set()
    server.shutdown()
    server.server_close()


def test_a_late_token_leaves_botocores_client_without_credentials(metadata, monkeypatch):
    """Why the pauses are the scripts' own and not botocore's setting: with five attempts it asks
    for the token once, then five times without it, and that client never signs a call. A look
    takes botocore's 1 s. Run with `uv run --with 'boto3>=1.35,<2' python -m pytest`; skipped
    without boto3, as in CI, where the tests above hold `find_credentials`."""
    import boto3

    monkeypatch.setenv("AWS_METADATA_SERVICE_NUM_ATTEMPTS", "5")
    client = boto3.client("ec2", region_name="us-east-1")
    assert metadata == ["token", *["refused"] * 5]
    with pytest.raises(Exception, match="Unable to locate credentials"):
        client.describe_instances()  # though the service answers again


def test_a_late_token_costs_the_scripts_client_one_pause(metadata, waits):
    """The same service, read by `Ec2`: skipped without boto3, as above."""
    import boto3

    aws_common.Ec2("us-east-1")
    assert metadata == ["token", "refused", "token"] and waits == [1.0]
    assert boto3.DEFAULT_SESSION.get_credentials().access_key == "A"
