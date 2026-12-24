"""A10's read of the rig's GitHub token's expiry (#1238; `test_scenarios_1_server.github_expiry`),
offline: GitHub's header as `!version` writes the date, none, and a failure that shows no frame
holding the token."""

from __future__ import annotations

import traceback

import httpx
import pytest

from e2e.admin import test_scenarios_1_server as a10
from e2e.harness.secret_files import SecretFileError, read_secret

TOKEN = "github_pat_" + "Q" * 40


@pytest.fixture
def token_file(tmp_path):
    path = tmp_path / "github-token"
    path.write_text(TOKEN + "\n")
    return path


def answering(monkeypatch, code: int, headers: dict[str, str]) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def get(url, *, headers: dict[str, str], **options):
        request = httpx.Request("GET", url, headers=headers)
        seen.append(request)
        return httpx.Response(code, headers=answer, request=request)

    answer = headers
    monkeypatch.setattr(a10.httpx, "get", get)
    return seen


def test_the_date_is_githubs_header_as_version_writes_it(monkeypatch, token_file):
    seen = answering(
        monkeypatch, 200, {"github-authentication-token-expiration": "2027-10-25 01:20:00 UTC"}
    )
    assert a10.github_expiry(token_file) == "2027-10-25 01:20"
    shown = "zab v1\nGitHub token: expires 2027-10-25 01:20 UTC, in 3 days"
    assert a10.TOKEN_LINE.search(shown)[1] == "2027-10-25 01:20"
    (request,) = seen
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    answering(monkeypatch, 200, {})  # a token GitHub takes, with no expiry (Codex round 1)
    assert a10.github_expiry(token_file) == ""
    stamp = {"github-authentication-token-expiration": "2027-10-24 18:20:00 -0700"}
    answering(monkeypatch, 200, stamp)  # a numeric zone, which the bot reads too (round 2)
    assert a10.github_expiry(token_file) == "2027-10-25 01:20"


def test_a_failure_keeps_no_frame_of_the_token(monkeypatch, token_file):
    answering(monkeypatch, 401, {})
    with pytest.raises(SecretFileError) as failed:
        read_secret("github-token", a10.github_expiry, token_file)
    assert str(failed.value) == "github-token: HTTPStatusError"
    shown = "".join(traceback.format_exception(failed.value))
    assert failed.value.__cause__ is None and failed.value.__suppress_context__
    assert TOKEN not in shown
