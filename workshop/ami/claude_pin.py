"""The SHA-256 of a Claude Code release's linux-x64 binary, from the release's signed manifest.

    python3 workshop/ami/claude_pin.py X.Y.Z

For `src/zab/pins.py` at a pin bump, and for `build_ami.py --claude-sha256` (README.md, "Build").
It downloads the release's `manifest.json`, its signature `manifest.json.sig` and Anthropic's
release key, and has gpg check the first against the second in a fresh keyring that holds that
download alone. Only if the signature is valid and its primary key is the one whose fingerprint is
below, and the manifest names the version asked for, does it print the checksum on stdout; else it
prints why on stderr and exits 1. It downloads no binary and runs nothing but gpg. Standalone:
the standard library and `gpg` (#1413).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path

BASE = "https://downloads.claude.ai"
KEY_URL = f"{BASE}/keys/claude-code.asc"
RELEASE = BASE + "/claude-code-releases/{version}/{name}"
#: Anthropic's release key, by its fingerprint on https://code.claude.com/docs/en/setup ("Binary
#: integrity and code signing", read on 2026-12-23): the key is downloaded, so this is what is
#: trusted
KEY_FPR = "31DD DE24 DDFA B679 F42D  7BD2 BAA9 29FF 1A7E CACE".replace(" ", "")
PLATFORM = "linux-x64"  # the image's


class PinError(Exception):
    """No checksum to trust, said in one line."""


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:  # noqa: S310 - a fixed https base
        return r.read()


def check_signature(manifest: bytes, signature: bytes, key: bytes) -> None:
    """PinError unless `signature` is a good one of `manifest` by the key `KEY_FPR`: gpg's GOODSIG
    line, then its VALIDSIG line, which ends with the primary key's fingerprint. VALIDSIG alone,
    with exit 0, is also what gpg says of a revoked or expired key, or an expired signature, whose
    line is REVKEYSIG, EXPKEYSIG or EXPSIG in place of GOODSIG (Codex round 1 on #1693)."""
    with tempfile.TemporaryDirectory(prefix="zab-claude-pin.") as home:
        paths = {"key": key, "manifest": manifest, "signature": signature}
        for name, data in paths.items():
            (Path(home) / name).write_bytes(data)
        gpg = ["gpg", "--batch", "--no-autostart", "--homedir", home, "--status-fd", "1"]
        verify = ["--verify", f"{home}/signature", f"{home}/manifest"]
        try:
            for step in (["--import", f"{home}/key"], verify):
                done = subprocess.run([*gpg, *step], capture_output=True, check=False)  # noqa: S603
        except FileNotFoundError:
            raise PinError("gpg isn't installed") from None
    status = done.stdout.decode(errors="replace")
    good = rf"^\[GNUPG:\] GOODSIG .*\n\[GNUPG:\] VALIDSIG .* {KEY_FPR}$"
    if done.returncode != 0 or not re.search(good, status, re.M):
        why = done.stderr.decode(errors="replace").strip()[-300:]
        raise PinError(f"manifest.json has no good signature by {KEY_FPR}: {why}")


def checksum(version: str, fetch: Callable[[str], bytes] = get) -> str:
    """The checksum the signed manifest of `version` gives for `PLATFORM`."""
    if not re.fullmatch(r"\d{1,6}\.\d{1,6}\.\d{1,6}", version, re.ASCII):
        raise PinError(f"not a version X.Y.Z: {version[:40]!r}")
    try:
        manifest = fetch(RELEASE.format(version=version, name="manifest.json"))
        signature = fetch(RELEASE.format(version=version, name="manifest.json.sig"))
        key = fetch(KEY_URL)
    except OSError as exc:  # URLError and a timeout are
        raise PinError(f"download failed: {exc}") from exc
    check_signature(manifest, signature, key)
    try:
        data = json.loads(manifest)
        named, digest = data["version"], data["platforms"][PLATFORM]["checksum"]
    except (ValueError, KeyError, TypeError) as exc:
        raise PinError(f"manifest.json isn't as expected: {type(exc).__name__}: {exc}") from exc
    if named != version:  # another release's, signed too
        raise PinError(f"the signed manifest is {named!r}'s, not {version}'s")
    if not (isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)):
        raise PinError(f"the manifest's checksum isn't a SHA-256: {digest!r}")
    return digest


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0].startswith("-"):
        print("usage: claude_pin.py X.Y.Z", file=sys.stderr)
        return 0 if args in (["-h"], ["--help"]) else 2
    try:
        print(checksum(args[0]))
    except PinError as exc:
        print(f"claude_pin.py: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
