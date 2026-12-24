#!/usr/bin/env python3
"""Give every bot the provisioner owns a new key, the admin bots aside (BOOTSTRAP §13.3 step 6,
§17 step 7; docs/ADMIN.md §1.7; #1489).

    uv run python workshop/admin/regenerate_bots.py --zuliprc PROVISIONER_ZULIPRC \\
        --admin-secrets SECRETS_DIR [--dry-run]

**Why every bot.** `GET /bots` gives its caller the current key of every active bot it owns
(`zulip_provision.ZulipAdmin.bots`; DECISIONS 2026-10-15). Whoever held the provisioner's old key
could therefore read the key of every participant bot of every workshop, including the bots of a
row that no backup holds, and of any bot that key made. That holder is a compromised admin server,
or anyone who opens the secrets bundle with a leaked deployer key. Once the provisioner's key is
new (BOOTSTRAP §13.3 step 3, §17 step 6), this script gives each of those bots a new key. It
reads no roster, and no name decides which bot gets one: a backup's roster may lack rows, since
backups aren't signed, and a bot may have been renamed.

**The admin bots are left as they are,** recognised by their e-mails. Those are the e-mails of
`SECRETS_DIR/global.zuliprc` and `SECRETS_DIR/bots/*.zuliprc`, the keys of the server being
rebuilt or running, which BOOTSTRAP §13.3 step 3 (or §16) saved.
- With no such file, or one that can't be read, it refuses: it would give an admin bot a key that
  nobody saved.
- A bot named like an admin bot (`Workshop admin`, `Workshop admin · <name>`) whose e-mail none of
  those files holds gets a `WARNING:` line. It is regenerated like any other. If it is an admin
  bot, its key must then be regenerated again and saved.
- A bot that a file names but that isn't named like an admin bot gets a `WARNING:` line too, and
  the dry run and the run exit 1. It is left all the same, by its e-mail. If the file holds
  another bot's e-mail, that bot keeps the key the server could read until the file is put
  right and the pass runs again. If it is an admin bot under another name, a provisioning run,
  which finds a row's bots by name, could take it for the participant's bot of that name until
  it is given back its name (#1489).

**It keeps no key.** Each new key is only tested to be there, then dropped: a regeneration counts
only when Zulip's answer holds a non-empty `api_key`. Whoever needs a bot's key later reads it with
`GET /bots`, as `zulip_provision.py` does for a row's bots. It deactivates, deletes and
unsubscribes nothing.

**Output.** First `as <name> (<user ID>)`, the key's owner. Then one line per bot `GET /bots`
lists, in order of name:
- `left: admin bot <name> <<e-mail>> (<file>)`;
- `would regenerate: <name> <<e-mail>>` in a dry run, `regenerated: …` in a run;
- `FAILED: <name> <<e-mail>>: <why>`.

Then a `look at:` line for each bot unlike those zab makes, for the deployer to look into. It may
still be zab's: renamed, or listed without its type. Such a bot is regenerated too, and one that is
nobody's is deactivated by hand only after the run: deactivated before, `GET /bots` would leave it
out, and a reactivation brings its old key back. It is a bot of one of these kinds:
- not a generic bot (`bot_type` 1, the only kind `zulip_provision.py` makes);
- one whose type neither listing gives;
- one whose name is neither `Codex · <slug>`, `Claude · <slug>` nor an admin bot's.

Then the `WARNING:` lines, and a `note:` for an admin file whose bot `GET /bots` doesn't list. The
last line is `regenerated N of M bots; left A admin bots` (`would regenerate` in a dry run), with
`; F FAILED: run it again` when F bots failed.

It exits 1 when any bot failed, since a failed bot's key may or may not be new, and when a bot
it left isn't named like an admin bot. A second run is safe: it regenerates every bot again, and
no key was kept. It exits 2 when it refuses its arguments or the admin files, having made no
request. `--dry-run` makes GET requests only. Nothing prints a key.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import re
import sys
from collections.abc import Callable
from typing import Any

import httpx

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # under `python -I` too

from admin_common import load_zuliprc
from zulip_provision import ZulipAdmin, ZulipAdminError, _resolve_bot_id, _user_email

#: `bot_type` of a generic bot, the only kind `zulip_provision.py` creates (`create_bot`).
GENERIC = 1
#: `zulip_provision.bot_full_name`'s names, a slug or a legacy login (#97) after the dot.
PARTICIPANT_NAME = re.compile(r"(?:codex|claude) · [a-z0-9][a-z0-9-]{0,38}", re.I)
#: The admin bots' names: BOOTSTRAP §5.3's two, and `!new-workshop`'s (ADMIN §2.9).
ADMIN_NAME = re.compile(r"workshop admin(?: · \S+)?", re.I)


def admin_emails(secrets: pathlib.Path) -> dict[str, str]:
    """{e-mail, casefolded: its file under `secrets`} of the admin bots' zuliprc files,
    `global.zuliprc` and `bots/*.zuliprc`. ValueError (or OSError) when there is none, or when one
    can't be read: every admin bot not recognised would get a key that nobody saved."""
    bots = secrets / "bots"
    if bots.exists() and not os.access(bots, os.R_OK | os.X_OK):
        raise ValueError(f"{bots}: can't list it")
    found = [secrets / "global.zuliprc"] if (secrets / "global.zuliprc").exists() else []
    found += sorted(bots.glob("*.zuliprc")) if bots.is_dir() else []
    if not found:
        raise ValueError(
            f"{secrets}: no global.zuliprc and no bots/*.zuliprc, so no admin bot to leave"
        )
    emails: dict[str, str] = {}
    for path in found:
        email = load_zuliprc(str(path))[1].strip()  # its errors name the file, never its text
        emails[email.casefold()] = str(path.relative_to(secrets))
    return emails


def listed(admin: ZulipAdmin) -> list[dict[str, Any]]:
    """The caller's active bots (`GET /bots`), each `{"name", "email", "type", "user_id"}`, the
    type and the ID from `GET /users` where `GET /bots` lacks them; sorted by name."""
    users = {_user_email(u): u for u in admin.users() if u.get("is_bot")}
    bots = []
    for bot in admin.bots():
        email = str(bot.get("username") or bot.get("email") or "").strip()
        user = users.get(email.casefold(), {})
        kind = bot.get("bot_type")
        bots.append(
            {
                "name": str(bot.get("full_name", "")),
                "email": email,
                "type": user.get("bot_type") if kind is None else kind,
                "user_id": user.get("user_id"),
            }
        )
    return sorted(bots, key=lambda b: (b["name"].casefold(), b["email"].casefold()))


def look_at(bot: dict[str, Any]) -> str:
    """How `bot` differs from the bots zab makes, in words, or ""."""
    why = []
    if bot["type"] is None:
        why.append("neither GET /bots nor GET /users gives its type")
    elif bot["type"] != GENERIC:
        why.append(
            f"bot_type {bot['type']}, not a generic bot ({GENERIC}), the only kind zab makes"
        )
    if not PARTICIPANT_NAME.fullmatch(bot["name"]) and not ADMIN_NAME.fullmatch(bot["name"]):
        why.append("its name is after no slug and no admin bot")
    return "; ".join(why)


def regenerate(
    admin: ZulipAdmin,
    admins: dict[str, str],
    secrets: str,
    *,
    dry_run: bool,
    say: Callable[[str], None],
) -> int:
    """The pass, each bot's line said as it is done; how many bots failed, with the bots it
    left that aren't named like admin bots (#1489)."""
    bots = listed(admin)
    looks, warnings = [], []
    done = failed = left = misnamed = 0
    for bot in bots:
        label = f"{bot['name']} <{bot['email']}>"
        if bot["email"].casefold() in admins:
            file = admins[bot["email"].casefold()]
            say(f"left: admin bot {label} ({file})")
            left += 1
            if not ADMIN_NAME.fullmatch(bot["name"]):  # a file that names another bot (#1489)
                misnamed += 1  # provisioning finds a row's bots by name: never left so
                warnings.append(
                    f"WARNING: {label} {'is' if dry_run else 'was'} left as the admin bot of "
                    f"{file}, but isn't named like one: if it is one, give it back its name; "
                    "if it isn't, "
                    + (
                        "a run leaves it the key the server could read; put that admin bot's "
                        "own zuliprc there first"
                        if dry_run
                        else "it keeps the key the server could read; put that admin bot's own "
                        "zuliprc there, and run it again"
                    )
                    + ". The pass exits 1 until then"
                )
            continue
        try:
            uid = bot["user_id"]
            if uid is None:  # left out of the listing: by its own e-mail, as provisioning does
                uid = _resolve_bot_id(admin, bot["name"], {"email": bot["email"]})["user_id"]
            # the answer holds the new key: tested to be there, and dropped, never kept or shown
            if not dry_run and not admin.request("POST", f"bots/{int(uid)}/api_key/regenerate").get(
                "api_key"
            ):
                raise ZulipAdminError("NO_API_KEY", 0, "Zulip's answer holds no new key")
            say(f"{'would regenerate' if dry_run else 'regenerated'}: {label}")
            done += 1
            fate = "its new key is saved nowhere"
        except (ZulipAdminError, httpx.HTTPError) as exc:
            say(f"FAILED: {label}: {exc}")
            failed += 1
            fate = "its key is unknown, new or not, after its FAILED: line"
        if why := look_at(bot):
            looks.append(f"look at: {label}: {why}")
        if ADMIN_NAME.fullmatch(bot["name"]):
            warnings.append(
                f"WARNING: {label} is named like an admin bot, but no zuliprc under {secrets} "
                "holds its e-mail: "
                + (
                    "a run gives it a key nobody saves; if it is one, save its zuliprc there first"
                    if dry_run
                    else f"{fate}; if it is one, regenerate it again and save it there"
                )
            )
    seen = {b["email"].casefold() for b in bots}
    notes = [
        f"note: {name}'s bot <{email}> is not among the provisioner's active bots: left as it is"
        for email, name in admins.items()
        if email not in seen
    ]
    total = f"{done} of {len(bots) - left} bots; left {left} admin bots"
    last = f"{'would regenerate' if dry_run else 'regenerated'} {total}"
    last += f"; {failed} FAILED: run it again" if failed else ""
    for line in [*looks, *warnings, *notes, last]:
        say(line)
    return failed + misnamed


def main(argv: list[str] | None = None, *, transport: httpx.BaseTransport | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="regenerate_bots.py", description=__doc__.split("\n")[0] if __doc__ else None
    )
    parser.add_argument("--zuliprc", required=True, help="the provisioner's zuliprc, its new key")
    parser.add_argument(
        "--admin-secrets",
        required=True,
        type=pathlib.Path,
        metavar="DIR",
        help="the secrets whose global.zuliprc and bots/*.zuliprc name the admin bots to leave",
    )
    parser.add_argument("--dry-run", action="store_true", help="GET requests only")
    args = parser.parse_args(argv)
    try:
        admins = admin_emails(args.admin_secrets)
        site, email, key = load_zuliprc(args.zuliprc)
    except (OSError, ValueError) as exc:
        print(f"regenerate_bots.py: refused, nothing asked of Zulip: {exc}", file=sys.stderr)
        return 2
    admin = ZulipAdmin(site, email, key, transport=transport)
    try:
        me = admin.me()
        print(f"as {me.get('full_name')} ({me.get('user_id')})", flush=True)
        failed = regenerate(
            admin,
            admins,
            str(args.admin_secrets),
            dry_run=args.dry_run,
            say=lambda line: print(line, flush=True),
        )
    except (ZulipAdminError, httpx.HTTPError) as exc:  # before the first regeneration
        print(f"regenerate_bots.py: the listing failed, no key changed: {exc}", file=sys.stderr)
        return 1
    finally:
        admin.close()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
