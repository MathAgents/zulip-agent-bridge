"""Records the Claude Code fixtures on the test VM, as its `agent` user, with the pinned CLI and
the test sign-in (docs/testing/claude-fixtures.md, which has the commands; #1291).

It runs under the Python of the zab installed there and imports that zab's recorder and scrubber,
so nothing is installed for it. It writes to `--out`, a new directory, and nowhere else but the
recorder's own scratch repositories, and reads of the account's directory only, with
`--transcript`, the session transcripts under `projects/`; the CLI reads its own sign-in. What it
leaves in `--out` is scrubbed: the raw recordings are deleted before it ends, unless it is killed.
Then it names each line that may still hold an identifier or a key (`leaks`), never its text.
"""

from __future__ import annotations

import argparse
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from zab import pins
from zab.dev import record_claude, scrub

#: What a session's transcript keeps (`trim`), by the kind of its content's block
BLOCKS = {"text": ("text",), "tool_use": ("id", "name"), "tool_result": ("tool_use_id",)}
#: What may be an identifier or a key that `zab dev scrub` left. Coarse on purpose: a false alarm
#: costs a person the reading of one line, a miss may publish it. So no rule asks what stands
#: beside a match, but for a longer number's digits, or whether an address is valid.
LEAKS = (
    (
        "an IPv4 address",  # not loopback, nor the documentation's
        r"(?<!\d)(?!127\.|0\.0\.0\.0|192\.0\.2\.|198\.51\.100\.|203\.0\.113\.)"
        r"(?:\d{1,3}\.){3}\d{1,3}",
    ),
    # `::` after a hex digit (so no `[::2]` of code), or four groups, as a hardware address has too
    ("an IPv6 or hardware address", r"(?i)[0-9a-f]::|(?:[0-9a-f]{1,4}:){4}"),
    (
        "an AWS host name",
        r"(?i)(?:ip|ec2)-\d{1,3}(?:-\d{1,3}){3}|amazonaws|(?:compute|ec2)\.internal",
    ),
    ("an AWS resource's id", r"-[0-9a-f]{17}(?![0-9a-f])"),  # an instance's, a volume's, …
    (
        "an account's id",  # AWS's 12 digits, not a UUID's last group; or a named one, not zeros
        r"(?<![\d.-])\d{12}(?!\d)|\borg_\d"
        r"|(?i:(?:account|org(?:ani[sz]ation)?)[_ -]?(?:uu)?id)\W+(?!0{8}-)\w",
    ),
    ("a Zulip site", r"(?i)zulipchat"),
    (
        # it holds its server's, the account's; not Claude's own, `claude-code-remote` in each
        # recording's argv (#1943)
        "an MCP tool's name",
        r"mcp__(?!(?:claude-in-chrome|Claude_Browser|computer-use|remote-devices"
        r"|claude-code-remote)(?:__|[^\w-]))",
    ),
    ("an e-mail address", r"\S(?:@|%40)(?!example\.com\b|anthropic\.com\b)[\w-]+\.[A-Za-z]{2,}"),
    (
        "a key or a token",  # by its first letters, however short
        r"\bsk-\w|\bgh[pousr]_\w|\bgithub_pat_|\b(?:AKIA|ASIA)[0-9A-Z]|PRIVATE KEY"
        r"|(?i:\bbearer\s+\w)",
    ),
    (
        "a long run of letters and digits",  # a key of no known kind; not the CLI's usage counts
        r"(?<![\w+/=-])(?!cacheCreation)(?=[\w+/=-]*[A-Z])(?=[\w+/=-]*\d)[\w+/=-]{32}"
        r"|[0-9a-f]{32}",
    ),
)

#: An escaped control character in a JSON line, itself escaped in a string that quotes JSON: a
#: blank, or its letter would hide what begins the next line of an output (Codex on #1696)
ESCAPE = re.compile(r"\\+(?:[nrtbf]|u00[01][0-9a-fA-F])")


def leaks(text: str, names: tuple[str, ...] = ()) -> list[tuple[int, str]]:
    """The lines of `text` that may hold an identifier, with its kind: `LEAKS`, and `names`, the
    replaced names, in any case. The lines are numbered as `sed -n` numbers them. None found is
    no proof: the result is read whole too."""
    rules = [*LEAKS, *(("a replaced name", "(?i)" + re.escape(n)) for n in names)]
    lines = [(i, ESCAPE.sub(" ", line)) for i, line in enumerate(text.split("\n"), 1)]
    return [(i, kind) for i, line in lines for kind, rule in rules if re.search(rule, line)]


def trim(record: dict[str, Any]) -> dict[str, Any]:
    """A transcript's record less all that the end-to-end suite's `transcript()` doesn't read:
    of a tool call its name and id and whether it runs in the background, of a tool's result its
    call's id, and of a sub-agent's or any other record its type and time alone."""
    kept = {k: record[k] for k in ("type", "isSidechain", "timestamp", "version") if k in record}
    if record.get("isSidechain"):
        return kept
    inner = record.get("attachment")
    if record.get("type") == "attachment" and isinstance(inner, dict):
        queued = inner.get("type") == "queued_command"
        keys = ("type", "prompt", "commandMode") if queued else ("type",)
        kept["attachment"] = {k: inner[k] for k in keys if k in inner}
    message = record.get("message")
    if record.get("type") in ("user", "assistant") and isinstance(message, dict):
        content = message.get("content")
        if isinstance(content, list):
            content = [_block(b) for b in content if isinstance(b, dict)]
        kept["message"] = {k: message[k] for k in ("id", "role") if k in message}
        kept["message"]["content"] = content
    return kept


def _block(block: dict[str, Any]) -> dict[str, Any]:
    kind = str(block.get("type"))
    kept = {"type": kind, **{k: block[k] for k in BLOCKS.get(kind, ()) if k in block}}
    background = (block.get("input") or {}).get("run_in_background")
    if kind == "tool_use" and background is not None:
        kept["input"] = {"run_in_background": background}
    return kept


def record_transcript(projects: Path, marker: str, out: Path, names: dict[str, str]) -> None:
    """The newest session transcript that holds `marker`, trimmed and scrubbed, to `out`."""
    found = [p for p in projects.glob("*/*.jsonl") if marker in p.read_text(encoding="utf-8")]
    if not found:
        raise SystemExit(f"no session's transcript holds {marker}")
    source = max(found, key=lambda p: p.stat().st_mtime)
    # not `splitlines`, which cuts a record at a raw U+2028 in its text
    records = [json.loads(x) for x in source.read_text(encoding="utf-8").split("\n") if x]
    versions = {r["version"] for r in records if r.get("version")}
    if versions != {pins.CLAUDE_VERSION}:
        raise SystemExit(f"that session ran Claude Code {sorted(versions)}, not the pin")
    cwd = next((r["cwd"] for r in records if r.get("cwd")), None)
    rules = scrub.default_rules(home=str(Path.home()), cwd=cwd, replacements=names.items())
    lines = [json.dumps(trim(r), ensure_ascii=False) for r in records]
    if not any("<task-notification>" in line for line in lines):
        raise SystemExit("that transcript holds no task notification")
    try:
        scrubbed = scrub.scrub_lines(lines, scrub.Scrubber(rules))
    except scrub.Refused as e:
        raise SystemExit(f"that transcript is refused by the scrubber: {e}") from None
    out.parent.mkdir(parents=True)
    out.write_text("\n".join(scrubbed) + "\n")


def record(args: argparse.Namespace, names: dict[str, str]) -> list[str]:
    """`claude --help` and each scenario, scrubbed, into `--out`; what went wrong."""
    config = ["--config-dir", args.config_dir, "--binary", args.binary, "--out", str(args.out)]
    os.environ["ZAB_RECORD_ALLOW_MAIN"] = "1"  # the VM's ~/.claude is the test sign-in
    version, wrong = args.out / pins.CLAUDE_VERSION, []
    version.mkdir()
    helped = subprocess.run(  # noqa: S603 - fixed argument list
        [args.binary, "--help"],
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    (version / "help.txt").write_text(helped.stdout, encoding="utf-8")
    try:
        for name in args.scenario or sorted(record_claude.SCENARIOS):
            try:
                if record_claude.main([*config, "--scenario", name]):
                    wrong.append(f"{name}: not as planned (MISMATCH above)")
            except Exception as e:  # the others are still recorded
                wrong.append(f"{name}: {type(e).__name__}")
    finally:
        for raw in args.out.glob("*/raw"):  # under the version the recorder found each time
            shutil.rmtree(raw)  # a failure ends the run: nothing is brought back then
    others = sorted(p.name for p in args.out.iterdir() if p != version)
    wrong += [f"recorded on Claude Code {v}: it changed during the run" for v in others]
    replaced = [f"--replace={old}={new}" for old, new in names.items()]
    for path in sorted(version.glob("*.jsonl")):
        if scrub.main([str(path), *replaced]):  # refused, so some name may stand in it
            path.unlink()
            wrong.append(f"{path.stem}: refused by the scrubber (above), and deleted")
    return wrong


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record the Claude fixtures on the test VM.")
    parser.add_argument("--out", type=Path, required=True, help="a new directory")
    parser.add_argument("--names", type=Path, required=True, help="a file of OLD=NEW lines")
    parser.add_argument("--scenario", action="append", choices=sorted(record_claude.SCENARIOS))
    parser.add_argument("--transcript", metavar="MARKER", help="only the transcript that holds it")
    parser.add_argument("--binary", default="claude")
    parser.add_argument("--config-dir", default=str(Path.home() / ".claude"))
    args = parser.parse_args(argv)
    if (user := pwd.getpwuid(os.getuid()).pw_name) != "agent":
        parser.error(f"runs as the test VM's `agent`, never as {user}: it uses this account")
    installed = record_claude.claude_version(args.binary)
    if installed != pins.CLAUDE_VERSION:
        parser.error(f"Claude Code {installed} is not the installed zab's pin")
    pairs = [x.partition("=") for x in args.names.read_text("utf-8").splitlines() if x.strip()]
    names = {old: new for old, _, new in pairs}
    if not names or not all(old and new for old, new in names.items()):
        parser.error("--names needs at least one line, each OLD=NEW")
    umask = os.umask(0o077)
    try:
        return run(args, names)
    finally:
        os.umask(umask)


def run(args: argparse.Namespace, names: dict[str, str]) -> int:
    """Records into the new `--out`, then lists its files and what is wrong with them."""
    args.out.mkdir()
    wrong: list[str] = []
    if args.transcript:
        out = args.out / pins.CLAUDE_VERSION / "transcripts" / "subagent_notification.jsonl"
        record_transcript(Path(args.config_dir) / "projects", args.transcript, out, names)
    else:
        wrong = record(args, names)
    for path in sorted(p for p in args.out.rglob("*") if p.is_file()):
        found = leaks(path.read_text(encoding="utf-8"), tuple(names))
        wrong += [f"{path}:{line}: {kind}" for line, kind in found]
        print(path)
    for line in wrong:
        print(f"WRONG: {line}")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
