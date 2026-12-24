"""`workshop/ami/claude_pin.py` (#1413): the checksum it prints is one that Anthropic's release key
signed, for the version asked for. Offline: the downloads and gpg are stand-ins. What the real gpg
and the real manifest say for the pin is a row of the verification log (#1413, 2026-12-23)."""

from __future__ import annotations

import json
import pathlib
import re
import subprocess

import claude_pin
import pytest

SUM = "0123456789abcdef" * 4
#: gpg's lines for a signature: how it is, then, of any that is cryptographically valid, VALIDSIG
SIG = "[GNUPG:] {} X who\n[GNUPG:] VALIDSIG SUB 2026-10-26 0 0 4 0 1 10 00 {}\n"


def manifest(version: str = "2.1.311", checksum: object = SUM) -> bytes:
    return json.dumps(
        {"version": version, "platforms": {"linux-x64": {"checksum": checksum}}}
    ).encode()


@pytest.fixture
def gpg(monkeypatch):
    """A stand-in gpg: `said` is (exit status, stdout) of `--verify`; `calls` its command lines."""
    state = {"said": (0, SIG.format("GOODSIG", claude_pin.KEY_FPR)), "calls": []}

    def run(argv, **kw):
        state["calls"].append(argv)
        code, out = state["said"] if "--verify" in argv else (0, "")
        return subprocess.CompletedProcess(argv, code, out.encode(), b"gpg: why\n")

    monkeypatch.setattr(claude_pin.subprocess, "run", run)
    return state


def ask(data: bytes, version: str = "2.1.311") -> tuple[str, list[str]]:
    urls: list[str] = []

    def fetch(url: str) -> bytes:
        urls.append(url)
        return data if url.endswith("/manifest.json") else b"x"

    return claude_pin.checksum(version, fetch), urls


def test_the_signed_checksum_of_the_version_asked_for(gpg):
    digest, urls = ask(manifest())
    base = "https://downloads.claude.ai/claude-code-releases/2.1.311/manifest.json"
    assert digest == SUM and urls == [base, base + ".sig", claude_pin.KEY_URL]
    imported, verified = gpg["calls"]
    home = imported[imported.index("--homedir") + 1]  # a keyring with the download alone
    assert imported[-2:] == ["--import", f"{home}/key"]
    assert verified[-3:] == ["--verify", f"{home}/signature", f"{home}/manifest"]
    assert verified[verified.index("--homedir") + 1] == home


@pytest.mark.parametrize(
    "said",
    [
        (0, SIG.format("GOODSIG", "A" * 40)),  # a good signature by another key
        (1, SIG.format("GOODSIG", claude_pin.KEY_FPR)),
        *((0, SIG.format(how, claude_pin.KEY_FPR)) for how in ("REVKEYSIG", "EXPKEYSIG", "EXPSIG")),
        (0, f"[GNUPG:] BADSIG {claude_pin.KEY_FPR}\n"),
        (0, ""),
    ],
    ids=["another key", "gpg fails", "revoked", "key expired", "expired", "bad", "silent"],
)
def test_no_checksum_without_a_good_signature_by_the_release_key(gpg, said):
    gpg["said"] = said
    with pytest.raises(claude_pin.PinError, match="has no good signature"):
        ask(manifest())


def test_the_readme_gives_the_fingerprint_that_the_tool_trusts():
    """#1693's review, N1: whoever moves the pin compares the README's fingerprint with the one
    on Anthropic's page; the tool must trust that one, not another typed beside it."""
    readme = pathlib.Path(claude_pin.__file__).with_name("README.md").read_text(encoding="utf-8")
    shown = re.findall(r"`((?:[0-9A-F]{4}\s+){9}[0-9A-F]{4})`", readme)
    assert ["".join(fpr.split()) for fpr in shown] == [claude_pin.KEY_FPR]


def test_no_checksum_from_another_manifest(gpg, capsys, monkeypatch):
    """A signed manifest of another release, or without the checksum; a version that isn't one is
    asked of no server. `main` prints the reason on stderr alone."""
    with pytest.raises(claude_pin.PinError, match=r"is '2\.1\.283''s, not 2\.1\.311's"):
        ask(manifest("2.1.283"))
    for bad in (manifest(checksum="x"), manifest(checksum=None), b"{}", b"[]", b"<html>"):
        with pytest.raises(claude_pin.PinError, match="manifest"):
            ask(bad)
    monkeypatch.setattr(claude_pin, "get", lambda url: pytest.fail(url))
    for bad in ("2.1", "../2.1.311", "latest", "2.1.311\n"):
        assert claude_pin.main([bad]) == 1
        out = capsys.readouterr()
        assert not out.out and "not a version X.Y.Z" in out.err
