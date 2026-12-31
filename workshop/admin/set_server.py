#!/usr/bin/env python3
"""`set_server.py`: a change of a key of admin.toml's own, before its first table, for
`!set-server` (docs/ADMIN.md §2.11; #1142).

The admin server's global bot runs it, as `zab-admin`, with every value from admin.toml and the
approved command (`zab.admin.setserver`), never typed text:

    set_server.py --plan P-44 --key files_host_url [--was https://… | --was-empty] \\
      (--value https://… | --remove) --request-dir /var/lib/zab-admin-config/requests \\
      --result /var/lib/zab-admin-config/result.json [--dry-run]

`--was` is what admin.toml holds, absent when it has no such key; `--was-empty`, when it holds
an empty one (`files_host_url = ""`), which the loader reads as none, but `--remove` removes.

**`--dry-run`, the plan,** changes nothing and reads nothing but its arguments: the line old
and new, and what the change affects. The plan is hashed on it, with admin.toml among its
inputs (`zab.admin.setserver`), so it reads no host: a files host that comes up between the
plan and its approval leaves it as it was.

**The apply** prints the same lines, then sends the change to the root helper
(`zab.admin.confighelper.Change`, with no workshop): the new value and the one the plan read,
which the helper checks the file still holds, and checks the new file with the strict loader.
It waits for the outcome as `!set-workshop`'s apply does (`new_workshop.submit`). The bot
restarts after the plan's result, which loads the file.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from new_workshop import Words, submit

CHANGES = Words("the change may be made", "nothing was changed", "")
_PLAN = re.compile(r"P-[1-9][0-9]{0,8}", re.ASCII)
#: An address: `zab.admin.config.FILES_HOST_URL`, copied, since the admin scripts import no `zab`
#: (a test keeps the two equal; Codex round 3). Its `https` on a final server is the bot's check
#: (`config._files_host_url`), at the request and the rebuild, and the helper's on the new file.
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_PORT = r"(?:[1-9][0-9]{0,3}|[1-5][0-9]{4}|6[0-4][0-9]{3}|65[0-4][0-9]{2}|655[0-2][0-9]|6553[0-5])"
_HOST = rf"(?=[a-z0-9.-]{{1,253}}(?::|$)){_LABEL}(?:\.{_LABEL})*+"
_URL = re.compile(rf"https?://{_HOST}(?::{_PORT})?", re.ASCII)
#: What each key's change affects (ADMIN §2.11), set and removed, as the plan says it.
AFFECTS = {
    "files_host_url": (
        "!upgrade-files, which reads the files host's status there, and !version's files host "
        "line. Before the files host's bootstrap it serves no status: !version then reads "
        "'files host: no answer', or 'no update status' with its free space, and !upgrade-files "
        "is refused until it answers",
        "!upgrade-files is refused, and !version has no files host line, until it is set "
        "again. A downgrade to a release before 0.2.24 needs it removed first: that release's "
        "loader refuses the key",
    ),
}


def show(key: str, was: str | None, value: str | None) -> None:
    """The plan's text, or the apply's first lines."""
    print("A change of admin.toml's own keys, before its first table:\n")
    for mark, shown in (("-", was), ("+", value)):
        print(f"{mark} {key} = {json.dumps(shown)}" if shown is not None else f"{mark} {key}: none")
    print(f"  affects: {AFFECTS[key][0 if value else 1]}")
    print("\nThen: the config helper writes it, keeping admin.toml.bak; the bots restart, and")
    print("load it.")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="set_server.py", description=__doc__.split("\n\n")[0])
    for flag in ("plan", "request-dir", "result"):
        p.add_argument(f"--{flag}", required=True)
    p.add_argument("--key", required=True, choices=sorted(AFFECTS))
    held = p.add_mutually_exclusive_group()
    held.add_argument("--was", help="what admin.toml holds; absent when it has none")
    held.add_argument("--was-empty", action="store_true", help='admin.toml holds ""')
    new = p.add_mutually_exclusive_group(required=True)
    new.add_argument("--value", help="the new value")
    new.add_argument("--remove", action="store_true", help="remove the key")
    p.add_argument("--dry-run", action="store_true", help="the plan: print only")
    args = p.parse_args(argv)
    shapes = [v for v in (args.was, args.value) if v is not None]
    if not _PLAN.fullmatch(args.plan) or not all(_URL.fullmatch(v) for v in shapes):
        print("set_server.py: --plan, --was or --value is malformed", file=sys.stderr)
        return 2
    if args.was_empty:  # an empty value is no argument's word: zab.admin.setserver's flag
        args.was = ""
    if args.was == args.value:
        print("set_server.py: --value is what admin.toml holds: nothing to change", file=sys.stderr)
        return 2
    if args.remove and args.was is None:
        print("set_server.py: --remove: admin.toml has no such key", file=sys.stderr)
        return 2
    show(args.key, args.was, args.value)
    if args.dry_run:
        return 0
    body = {"version": 1, "plan": args.plan, "set": {args.key: args.value},
            "was": {args.key: args.was}}  # fmt: skip
    return submit(args.plan, body, args.request_dir, args.result, CHANGES)


if __name__ == "__main__":
    raise SystemExit(main())
