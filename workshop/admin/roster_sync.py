#!/usr/bin/env python3
"""`roster_sync.py --roster R --zuliprc PROV --out-dir OUT --region RG --tag K=V…
[--retired FILE] [--workshop-roster WS=ROSTER…] (--sync CHANNEL | --add SLUG CHANNEL |
--remove SLUG… | --restore SLUG… | --rename SLUG NEW) [--changes FILE] [--dry-run]`
(docs/ADMIN.md §3.1a; #627).

The roster from the workshop's private Zulip channel, decided with Drew on Oct 25: organizers
invite people by e-mail with the channel ticked, and each subscriber becomes a row, linked by
Zulip user ID from the start, so that no row depends on matching an e-mail address.
`roster_import.py` stays, for the kept fleet and as the fallback.

**`--sync CHANNEL`**, the channel's stream ID (admin.toml's `channel`), read with the
provisioner's key, which must be subscribed to it: its active human subscribers, never the key's
own user (`users/me`: `zab-provisioner` is a Moderator user in the channel, not a bot).
- **A subscriber without a row** gets one: `zulip_user_id`, `name` (their Zulip full name, its
  control and format characters dropped) and `email` (their delivery address when the key sees
  it, else Zulip's `email` field, a placeholder such as `user123@<org>`). Its `+` line's bracket
  says when the key can't see their address (`hidden`), `HIDDEN`, or when the scripts refuse it,
  `PLACEHOLDER` (#1538): never both, and after `<base> is taken`. Its slug comes from the
  name (`slug_for`): NFKD folded to ASCII (with `FOLD` for the letters NFKD leaves alone, such
  as ø and ß), lower case, each run of other characters one hyphen, outer hyphens trimmed, cut
  to 32 characters at a hyphen where possible. A result that is empty, reserved
  (`RESERVED_SLUGS`, `zab-spare-N`) or otherwise unusable is `p-<user ID>`. It must be unique on
  the server for its whole life (ADMIN §2.1): a slug of this roster, of another workshop's
  (`--workshop-roster`) or retired (`--retired`), or one the provisioner's key sees something
  named after (a bot `Claude · <slug>`, a channel `#<slug>-sandbox`, or `out/<slug>/`), takes
  `-2`, `-3`, … instead, cut to fit. A slug whose `out/<slug>/` can't be read counts as taken,
  and its `+` line says why (`COUNTED`, #1587); where `out/` itself can't be, the row is refused.
- **A subscriber with a VM in another workshop** gets no row (#1534): one whose Zulip user ID is
  on a row of a `--workshop-roster` that is not excluded and records a VM (an `ip` or an
  `instance`, `actions.Row.launched`'s test). An `o` line names them, with that row's slug and
  workshop, the first in `--workshop-roster` order, and the summary counts them; `!roster add`
  gives them a row all the same. A row of theirs elsewhere with no VM (provisioned only, torn
  down or retired), excluded there, or without their ID leaves no one out: with no other, they
  get a row here, as above.
- **A row** is matched by `zulip_user_id`, or, a legacy row without one, by its e-mail. Its
  `name` and its `email` are refreshed, and nothing else changes. The e-mail only from an address
  the key sees and the scripts take (`seen_address`, #1629): a hidden or a refused one leaves the
  cell as it is, the last address the key saw or a placeholder. Each change is a `~` line of its
  own. One that would give two rows one e-mail is not made (`settle_addresses`): an `=` line says
  so, and it is no change. A last line names the rows with a VM that gave up an address (`GAVE_UP`),
  and one more those whose old address another user has now (`HELD`).
- **A row matched by no subscriber** (they left, or were deactivated) is removed when nothing is
  provisioned for it (`holds`: no VM in the roster or in EC2, no bots, no sandbox, no
  repository); otherwise it is reported `left the channel` and left alone: its end is the
  organizers' (`!retire`, `unsynced` for a row with no VM in the roster: `end_of`). A check
  that can't be made keeps the row too, and its line says what to do (`way_on`), not an end.
- **An excluded row** (`--remove`) is never added again, refreshed or removed: it is listed.

**`--remove SLUG…`** marks each row excluded (its `excluded` cell `yes`): `!roster sync` never
adds it again, and the bot's `all` leaves it out. Refused while anything is provisioned for it.
**`--restore SLUG…`** clears the mark, whatever the row holds. Each takes one slug or more, as
one argument each, and changes every row named or none (#1428): a slug named twice, or not in
the roster, a row whose mark is already as asked, or, for `--remove`, one with anything
provisioned refuses the run, and every such row is named, with its own reason, on a `refused:`
line of its own. One slug prints what it always did. **`--rename SLUG NEW`** takes `--remove`'s
precondition, and `NEW` the slug rules and uniqueness above, nothing named after it included.
**`--add SLUG CHANNEL`** (#1534) gives the subscriber a sync leaves out by the row `SLUG` of
another workshop, now, the row a sync gave before (`new_row`), its slug unique as above.
Refused for a slug of this roster, for a person with a row here, and for a slug that leaves
nobody out now (`plan_add`). It takes `--changes` as `--sync` does.

Two dry runs on the same state print the same text, every invisible character escaped (ADMIN
§2.4). A sync's dry run, and an add's, also writes that text to `--changes FILE` (the plan's
`runs/P-n/`), and its apply writes the roster only if the changes it finds are those: the
runner's recheck, the last dry run, matched the approved plan, so nothing that changed after it
is applied unapproved (Codex round 1 on #641). Exit 0 with a change to make (or made), 1
refused, 2 invalid, 3 (`NOTHING`) a dry run with nothing to change, which the bot answers with
no plan (#708), never one where what a departed row holds can't be checked, which is refused
(`UNCHECKED`). The roster is written atomically with a `.bak`, only if it is still the file this
run read; the bot's workshop lock serializes the applies.
"""

from __future__ import annotations

import argparse
import csv
import os
import pathlib
import re
import sys
import unicodedata
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from admin_common import (
    ROSTER_COLUMNS,
    approved,
    check_duplicates,
    found,
    keep_until_value,
    load_roster,
    load_zuliprc,
    read_roster,
    redact,
    save_changes,
    slug_of,
    validate_row,
    write_roster,
)
from aws_common import _EMAIL_RE, add_tag_argument, is_spare_name, parse_tags, roster_locked
from roster_import import (
    _REGION_RE,
    _WORKSHOP_RE,
    RESERVED_SLUGS,
    Checks,
    LiveChecks,
    bot_names,
    digest,
    launched,
    on_zulip,
    records_vm,
    taken_refusal,
    taken_slugs,
    vm_check,
    vm_words,
)
from roster_import import _value as quoted
from zulip_provision import (
    BOT_KINDS,
    ZulipAdmin,
    ZulipAdminError,
    bot_full_name,
    find_channel,
    recorded_id,
)

MAX_SLUG = 32
_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")
EXCLUDED, YES = "excluded", "yes"  # the column, and its mark (`--remove`)
NOTHING = 3  # a sync with nothing to change: the bot offers no plan, and says so with ☑ (#708)
#: Letters that NFKD doesn't decompose, folded as German, Scandinavian and Polish names write them
#: in ASCII; any other such letter is dropped, as NFKD's marks are.
FOLD = str.maketrans({
    "ß": "ss", "ẞ": "SS", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ø": "o", "Ø": "O",
    "đ": "d", "Đ": "D", "ð": "d", "Ð": "D", "þ": "th", "Þ": "TH", "ł": "l", "Ł": "L",
    "\u0131": "i", "ħ": "h", "Ħ": "H", "ŋ": "n", "Ŋ": "N",
})  # fmt: skip


# ------------------------------------------------------------------------------- the slugs


def usable(slug: str) -> bool:
    """A slug the scripts and the admin grammar take (`validate_row`, `RESERVED_SLUGS`)."""
    return bool(_SLUG_RE.match(slug)) and slug not in RESERVED_SLUGS and not is_spare_name(slug)


def cut(text: str, limit: int = MAX_SLUG) -> str:
    """`text` cut to `limit` characters, at a hyphen where one falls within them."""
    if len(text) <= limit:
        return text
    at = text[: limit + 1].rfind("-")
    return (text[:at] if at > 0 else text[:limit]).strip("-")


def base_slug(name: str) -> str:
    """The slug a full name gives, before uniqueness: maybe empty or reserved (module doc)."""
    ascii_ = unicodedata.normalize("NFKD", name.translate(FOLD)).encode("ascii", "ignore")
    return cut(re.sub(r"[^a-z0-9]+", "-", ascii_.decode("ascii").lower()).strip("-"))


def slug_for(name: str, user_id: int, taken: Callable[[str], bool]) -> str:
    """The new row's slug (module doc): `base_slug`, else `p-<user_id>`; then the first of it,
    `-2`, `-3`, … that is usable and not `taken`."""
    base = base_slug(name)
    if not usable(base):
        base = f"p-{user_id}"
    if not taken(base):
        return base
    for n in range(2, 10_000):
        suffix = f"-{n}"
        slug = cut(base, MAX_SLUG - len(suffix)) + suffix
        if usable(slug) and not taken(slug):
            return slug
    raise ValueError(f"no free slug for user {user_id}")


def clean_name(name: object) -> str:
    """A Zulip full name as a row keeps it: no control, format or private-use character, and
    single spaces."""
    text = "".join(c for c in str(name or "") if unicodedata.category(c)[0] != "C")
    return " ".join(text.split())


def address(user: Mapping[str, Any]) -> str:
    """The address the key sees: the delivery address, else Zulip's `email` (a placeholder for
    an address hidden from it, DECISIONS 2026-10-04)."""
    return str(user.get("delivery_email") or user.get("email") or "").strip()


def hidden(user: Mapping[str, Any]) -> bool:
    """Whether the key can't see the user's address: their user object has `delivery_email`, null
    or empty (Zulip 7.0, feature level 163, and later), as `move_bots.hidden` reads it. A user
    object without the field says nothing either way."""
    return "delivery_email" in user and not user["delivery_email"]


#: The note on a new row whose address the scripts refuse (review of #641, 1).
PLACEHOLDER = "their address is not one the scripts take: a placeholder address instead"
#: The note on a new row whose address the key can't see (`hidden`, #1538): the key's name, as
#: the plan's first line quotes it (`View.reader`).
HIDDEN = "their address is hidden from {}: Zulip's placeholder instead"


def row_address(user: Mapping[str, Any], host: str, reader: str) -> tuple[str, str]:
    """A new row's e-mail, and a note: `address`, unless `validate_row` refuses it (Zulip takes
    `mary.o'brien@uni.example.edu`, the scripts don't), when it is a placeholder instead: Zulip's
    `email`, else `user<id>@<host>`, as for an address hidden from the key; the row is linked by
    its ID (review of #641: one such address must not refuse the whole sync). The note is
    `HIDDEN`, with `reader`, for an address hidden from the key (#1538), whatever the e-mail,
    else `PLACEHOLDER` for a placeholder."""
    found = address(user)
    note = HIDDEN.format(reader) if hidden(user) else ""
    if _EMAIL_RE.match(found):
        return found, note
    shown = str(user.get("email") or "").strip()
    placeholder = shown if _EMAIL_RE.match(shown) else f"user{int(user['user_id'])}@{host}"
    return placeholder, note or PLACEHOLDER


def seen_address(user: Mapping[str, Any]) -> str:
    """The address a sync refreshes a row's e-mail from (#1629): the user's `delivery_email`,
    when the key sees one that the scripts take, else "". Never Zulip's `email` field, which may
    be a placeholder: a hidden or a refused address never replaces the cell."""
    found = str(user.get("delivery_email") or "").strip()
    return found if _EMAIL_RE.match(found) else ""


# ------------------------------------------------------------------------------ the view


@dataclass
class View:
    """What the provisioner's key sees: itself, the channel and its members (the active humans
    but itself, by user ID), and what is named after slugs (bots, channels)."""

    me: dict[str, Any]
    bots: frozenset[str]  # every bot's full name the key sees, casefolded
    streams: list[dict[str, Any]]
    host: str = ""  # the organization's host, of Zulip's placeholder addresses
    channel: dict[str, Any] | None = None
    members: list[dict[str, Any]] = field(default_factory=list)
    subscribers: int = 0
    addresses: frozenset[str] = frozenset()  # every active human's `address`, casefolded

    @property
    def reader(self) -> str:
        """The key's user, as the plan's first line quotes it: `"zab-provisioner"`."""
        return quoted(clean_name(self.me.get("full_name")))


def read_view(admin: ZulipAdmin, channel: int | None) -> View:
    """The view (`View`); with `channel`, its subscribers. Raises when the key can't read it."""
    me = admin.me()
    users = admin.users()
    host = urllib.parse.urlsplit(admin.site).hostname or ""
    view = View(me, bot_names(admin, users), admin.streams(), host)
    if channel is None:
        return view
    try:
        view.channel = admin.request("GET", f"streams/{int(channel)}")["stream"]
        ids = admin.request("GET", f"streams/{int(channel)}/members")["subscribers"]
    except ZulipAdminError as exc:
        who = me.get("full_name") or "the provisioner"
        raise LookupError(
            f"cannot read channel {channel}'s subscribers ({exc}): subscribe {who} to it"
        ) from None
    by_id = {int(u["user_id"]): u for u in users if "user_id" in u}
    view.subscribers = len(ids)
    for uid in sorted({int(uid) for uid in ids}):
        user = by_id.get(uid)
        if user is None:  # the bulk listing may leave one out
            user = admin.user(uid)
            if user.get("is_bot"):  # `bot_names` had that listing: its name is taken too (#1449)
                view.bots |= {str(user.get("full_name", "")).casefold()}
        if user.get("is_bot") or user.get("is_active") is False or uid == int(me["user_id"]):
            continue
        view.members.append(user)
    view.addresses = frozenset(
        address(u).casefold()
        for u in [*users, *view.members]
        if not u.get("is_bot") and u.get("is_active") is not False
    )
    return view


# ------------------------------------------------------------------- what a row holds


class Unreadable(LookupError):
    """A path of `out/` that `holds` reads, or `out/` itself for a new slug (`named_after`),
    can't be read (#1587): only a hand on the server leaves one, and the check fails until a
    deployer repairs it (`way_on`)."""


#: The way on where a path of `out/` can't be read (#1587; ADMIN §3.1): asking again can't help
#: before the repair.
REPAIR = "a deployer repairs out/ on the server first, then request {} again"


def way_on(exc: Exception, what: str) -> str:
    """What an organizer does about a check that failed with `exc`, `what` the command to send
    again: `REPAIR` first for `out/`; else (EC2) that command alone."""
    return (REPAIR if isinstance(exc, Unreadable) else "request {} again").format(what)


def holds(
    row: Mapping[str, str], view: View, out_dir: pathlib.Path, checks: Checks, region: str
) -> str:
    """What is provisioned for the row, in words, or "" for nothing: a VM (the roster's, or one
    EC2 has with its tag), its bots (their keys in `out/`, or a bot of their names), its sandbox
    (recorded, or a channel of its name), its repository (`provision_repos.py`'s record). Raises
    when EC2 can't tell, and `Unreadable` when `out/` can't be read. A slug nothing is named
    after is free to name a new row. A `host` with no VM in the roster holds the row too,
    whether its VM is gone or not: `it keeps its host (…), with no VM in the roster`
    (`roster_import.vm_words`, #1545)."""
    slug = slug_of(dict(row))
    if said := vm_words(row):
        return f"it {said}"
    # the import's reading too, which decides otherwise on a name alone (#1561)
    try:
        first = next(on_zulip(row, out_dir, (view.bots, view.streams)), None)
    except OSError as exc:
        raise Unreadable(str(exc)) from None
    if first:
        return first[1]
    if row.get("repo_status") or row.get("github_invite"):
        return "provision_repos.py ran for it: its repository may hold work"
    if tag := vm_check(slug, dict(row), row.get("region") or region, checks):
        return f"a VM tagged participant={tag} is in {row.get('region') or region}"
    return ""


#: The end of a held row that keeps its `host` with no VM in the roster (#1545): `!retire` takes
#: a row with no `ip` or `instance` only `unsynced` (`actions._build_retire`), and that plan
#: ends any VM still tagged for the row, unsynced, which it lists as found (`runner.vms_found`):
#: the roster can't show that the VM is gone (`launch.py`'s `_forget_stale`; Codex on #1554).
#: A retired row, which the script can't tell from it, stays in the roster (ADMIN §3.3).
HOST_KEPT_END = (
    "!retire {slug} unsynced, unless retired already: approve it only if its plan finds no VM "
    "for {slug}"
)
#: The end of any other held row with no VM in the roster (#1587), which has no `host` either:
#: `!retire` takes it only `unsynced` too. Unlike `HOST_KEPT_END`, it asks nobody to reject a
#: plan that finds a VM: such a row may be held by that very VM (a launch cut before `launch.py`
#: wrote the `host`), which that plan is the way to end.
NO_VM_END = (
    "!retire {slug} unsynced, unless retired already (no VM in the roster: any VM its plan finds "
    "with its tag goes too, unsynced)"
)


def end_of(row: Mapping[str, str], slug: str) -> str:
    """A held row's end, in words, when it is not plain `!retire`'s, which refuses a row with no
    VM in the roster: `HOST_KEPT_END` for one that keeps its `host` (`holds` says so), else
    `NO_VM_END`; "" for a row with a VM there."""
    if records_vm(row):
        return ""
    return (HOST_KEPT_END if launched(row) else NO_VM_END).format(slug=slug)


def named_after(slug: str, view: View, out_dir: pathlib.Path) -> bool:
    """Whether the key sees something named after `slug` (a bot, a sandbox) or `out/` has it:
    such a slug, free in every roster, would still hand its new row what is there. OSError when
    `out/<slug>` can't be read (`found`, #1587): `new_row` counts the slug as taken, and
    `!roster rename` refuses it. `Unreadable` when `out/` itself can't be searched, and so no
    slug's path can be read (Codex round 1 on #1621)."""
    try:
        there = found(out_dir / slug)
    except OSError:
        try:
            os.stat(f"{out_dir}/.")  # `pathlib` drops the `.`, which asks for the search
        except OSError as exc:
            raise Unreadable(str(exc)) from None
        raise
    if there or find_channel(view.streams, slug, "") is not None:
        return True
    return any(bot_full_name(kind, slug).casefold() in view.bots for kind in BOT_KINDS)


# ------------------------------------------------------------- a VM in another workshop


@dataclass(frozen=True)
class Elsewhere:
    """A person's row with a VM in another workshop (#1534): that workshop, the row's slug, and
    its `keep_until` as `keep_until_value` gives it, or "" when it reads as no date."""

    workshop: str
    slug: str
    kept: str = ""


def vms_elsewhere(workshops: list[str]) -> dict[str, Elsewhere]:
    """Each Zulip user ID with a VM in another workshop (`--workshop-roster`, #1534) -> the first
    row, in their order, that has the ID, is not excluded and records a VM (`records_vm`). A
    cell that is no ID (a hand edit) is nobody's. ValueError when unreadable, as `taken_slugs`."""
    found: dict[str, Elsewhere] = {}
    for spec in workshops:
        ws, _, path = spec.partition("=")
        if not _WORKSHOP_RE.match(ws) or not path:
            raise ValueError(f"--workshop-roster {spec!r}: expected WS=ROSTER")
        for row in read_roster(path, ips=False):
            if not slug_of(row) or is_excluded(row) or not records_vm(row):
                continue
            try:
                uid = recorded_id(row)
            except ValueError:
                continue
            if uid and uid not in found:
                kept = keep_until_value(row.get("keep_until") or "") or ""
                found[uid] = Elsewhere(ws, slug_of(row), kept)
    return found


# ------------------------------------------------------------------------------- the sync


@dataclass
class Sync:
    rows: list[dict[str, str]]  # the roster to write
    added: list[tuple[str, dict[str, str], str]] = field(default_factory=list)  # slug, row, note
    renamed: list[tuple[str, str, str]] = field(default_factory=list)  # slug, old, new name
    readdressed: list[tuple[str, str, str]] = field(default_factory=list)  # slug, old, new e-mail
    gave_up: list[str] = field(default_factory=list)  # of `readdressed`: `GAVE_UP`'s rows
    held: list[str] = field(default_factory=list)  # of `gave_up`: `HELD`'s rows
    #: slug, its e-mail, Zulip's, and the row it would share that with: kept, no change (#1629)
    clashes: list[tuple[str, str, str, str]] = field(default_factory=list)
    removed: list[tuple[str, str]] = field(default_factory=list)  # slug, its row's name
    left: list[tuple[str, str]] = field(default_factory=list)  # slug, what it holds
    #: of `left`: what it holds can't be told -> the way on (`way_on`)
    unchecked: dict[str, str] = field(default_factory=dict)
    excluded: list[str] = field(default_factory=list)
    unchanged: int = 0
    refusals: list[str] = field(default_factory=list)
    #: user ID, name, their row elsewhere: no row here (#1534), and no change
    left_out: list[tuple[int, str, Elsewhere]] = field(default_factory=list)

    def changes(self) -> bool:
        return bool(self.added or self.renamed or self.readdressed or self.removed)


def is_excluded(row: Mapping[str, str]) -> bool:
    return bool((row.get(EXCLUDED) or "").strip())


def match_members(
    people: list[dict[str, str]], members: list[dict[str, Any]]
) -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]], list[str]]:
    """The channel's members against the roster's rows (module doc): `id(row)` → the member it
    matched, by `zulip_user_id` or a legacy row's e-mail; the members no row matched; and the
    refusals, a bad ID or a legacy row two members match."""
    refusals: list[str] = []
    by_id: dict[str, dict[str, str]] = {}
    by_email: dict[str, dict[str, str]] = {}
    for row in people:
        try:
            uid = recorded_id(row)
        except ValueError as exc:
            refusals.append(str(exc))
            continue
        if uid:
            by_id[uid] = row
        elif row.get("email"):
            by_email[row["email"].strip().casefold()] = row
    matched: dict[int, dict[str, Any]] = {}
    new: list[dict[str, Any]] = []
    for user in members:
        uid = str(int(user["user_id"]))
        row = by_id.get(uid) or by_email.get(address(user).casefold())
        if row is None:
            new.append(user)
        elif id(row) in matched:  # two members, one legacy row: never guessed
            refusals.append(f"{slug_of(row)}: two subscribers match it; fix the roster")
        else:
            matched[id(row)] = user
    return matched, new, refusals


def settle_addresses(rows: list[dict[str, str]], wanted: dict[str, str]) -> dict[str, str]:
    """Takes out of `wanted` (slug -> the e-mail Zulip has for its row) each one that would give
    two of `rows` one e-mail, ignoring case as `check_duplicates` does, and returns those slugs,
    each with the other row's (#1629). It judges the roster as it would be written, so two rows
    may swap addresses; a row that keeps its own may stop another's in turn, hence the loop."""
    clashes: dict[str, str] = {}
    while True:
        holders: dict[str, list[str]] = {}
        for row in rows:
            email = wanted.get(slug_of(row)) or (row.get("email") or "").strip()
            if email:
                holders.setdefault(email.casefold(), []).append(slug_of(row) or "?")
        stopped = {
            slug: next(s for s in slugs if s != slug)
            for slugs in holders.values()
            if len(slugs) > 1
            for slug in slugs
            if slug in wanted
        }
        if not stopped:
            return clashes
        clashes |= stopped
        for slug in stopped:
            del wanted[slug]


#: The note on a new row for each slug passed over because its `out/<slug>/` can't be read (#1587).
COUNTED = (
    "{0} counts as taken: out/{0}/ can't be read ({1}), which a deployer repairs on the server"
)


def new_row(
    user: Mapping[str, Any], taken: Callable[[str], bool], host: str, reader: str
) -> tuple[str, dict[str, str], str]:
    """A subscriber's new row (module doc): its slug, the row, and its `+` line's note, why the
    slug has a suffix and why the address is a placeholder (`row_address`, the key's user
    `reader`). ValueError when `validate_row` refuses it, or `out/` can't be read. A slug for
    which `taken` raises OSError (`named_after`) counts as taken, and the note says so
    (`COUNTED`)."""
    uid, name = int(user["user_id"]), clean_name(user.get("full_name"))
    unread: dict[str, OSError] = {}

    def passed_over(word: str) -> bool:
        try:
            return taken(word)
        except OSError as exc:
            unread[word] = exc
            return True

    try:
        slug = slug_for(name, uid, passed_over)
    except Unreadable as exc:
        why, then = redact(str(exc)), way_on(exc, "it")
        raise ValueError(f"out/ can't be read ({why}): {then}") from None
    email, placeholder = row_address(user, host, reader)
    row = {c: "" for c in ROSTER_COLUMNS}
    row.update(slug=slug, name=name, email=email, zulip_user_id=str(uid))
    base = base_slug(name) if usable(base_slug(name)) else f"p-{uid}"
    counted = [COUNTED.format(word, redact(str(exc))) for word, exc in unread.items()]
    suffixed = f"{base} is taken" * (slug != base and base not in unread)
    note = "; ".join(filter(None, [suffixed, *counted, placeholder]))
    validate_row(row)
    return slug, row, note


def plan_sync(
    current: list[dict[str, str]],
    view: View,
    out_dir: pathlib.Path,
    checks: Checks,
    region: str,
    taken: Mapping[str, str],
    elsewhere: Mapping[str, Elsewhere],
) -> Sync:
    """The new roster (module doc): the current rows, refreshed, but those removed, then the
    new members' rows in user ID order, but for those with a VM `elsewhere` (#1534), who are
    listed instead. Refusals collected, not raised."""
    sync = Sync(rows=[])
    people = [r for r in current if slug_of(r)]
    matched, new, sync.refusals = match_members(people, view.members)
    slugs = {slug_of(r) for r in people}
    same_name: list[str] = []  # the matched rows not renamed
    wanted: dict[str, str] = {}  # slug -> the e-mail Zulip has for its row, where it differs

    def taken_slug(slug: str) -> bool:
        return slug in slugs or slug in taken or named_after(slug, view, out_dir)

    for row in current:
        slug = slug_of(row)
        if not slug:
            sync.rows.append(row)  # not a participant: kept as it is
            continue
        if is_excluded(row):
            sync.excluded.append(slug)
            sync.rows.append(row)
            continue
        user = matched.get(id(row))
        if user is None:
            try:
                held = holds(row, view, out_dir, checks, region)
            except Exception as exc:  # fail closed: kept, and said
                held = f"what it holds can't be checked ({redact(str(exc))})"
                sync.unchecked[slug] = way_on(exc, "!roster sync")
            if held:
                sync.left.append((slug, held))
                sync.rows.append(row)
            else:
                sync.removed.append((slug, row.get("name", "")))
            continue
        name = clean_name(user.get("full_name"))
        if name and name != row.get("name", ""):
            sync.renamed.append((slug, row.get("name", ""), name))
            row = {**row, "name": name}
        else:
            same_name.append(slug)
        seen = seen_address(user)
        if seen and seen.casefold() != (row.get("email") or "").strip().casefold():
            wanted[slug] = seen
        sync.rows.append(row)
    for user in sorted(new, key=lambda u: int(u["user_id"])):
        uid, name = int(user["user_id"]), clean_name(user.get("full_name"))
        if (there := elsewhere.get(str(uid))) is not None:
            sync.left_out.append((uid, name, there))
            continue
        try:
            slug, row, note = new_row(user, taken_slug, view.host, view.reader)
        except ValueError as exc:
            sync.refusals.append(f"user {uid}: {exc}")
            continue
        slugs.add(slug)
        sync.added.append((slug, row, note))
        sync.rows.append(row)
    asked = dict(wanted)
    clashes = settle_addresses(sync.rows, wanted)  # with the new rows in, the removed ones out
    for i, row in enumerate(sync.rows):
        slug, old = slug_of(row), row.get("email") or ""
        if slug in wanted:
            sync.readdressed.append((slug, old, wanted[slug]))
            sync.rows[i] = {**row, "email": wanted[slug]}
            placeholder = f"user{recorded_id(row)}@{view.host}"  # nobody else can come to hold it
            if records_vm(row) and old and old.casefold() != placeholder.casefold():
                sync.gave_up.append(slug)
                if old.strip().casefold() in view.addresses:  # not theirs: they have another
                    sync.held.append(slug)
        elif slug in clashes:
            sync.clashes.append((slug, old, asked[slug], clashes[slug]))
    sync.unchanged = sum(slug not in wanted for slug in same_name)
    try:
        check_duplicates(sync.rows)
    except ValueError as exc:
        sync.refusals.append(str(exc))
    return sync


def added_line(slug: str, row: Mapping[str, str], note: str) -> str:
    """A new row's `+` line: one line each, for a phone (review of #641, 4)."""
    said = f"  {quoted(row['name'])}  {quoted(row['email'])}" + f"  ({note})" * bool(note)
    return f"+ {slug}  (Zulip user {row['zulip_user_id']}){said}"


def left_out_line(uid: int, name: str, there: Elsewhere) -> str:
    """The `o` line of a subscriber with a VM in another workshop (#1534): the slug and the
    workshop are that row's, the name theirs here."""
    kept = f", kept until {there.kept}" * bool(there.kept)
    return (
        f"o {there.slug}  (Zulip user {uid})  {quoted(name)}: has a VM in {there.workshop}{kept}: "
        f"no row here; !roster add {there.slug} gives them one"
    )


#: The last line of a sync with nothing to change (#708), and of one that leaves people out
#: and changes nothing else (#1534).
NOTHING_LINE = "nothing to change: every subscriber has a row, and every row is theirs"
NOTHING_LEFT_OUT = (
    "nothing to change: every subscriber has a row here or a VM in another workshop, and every "
    "row is theirs"
)


def render_sync(sync: Sync, view: View) -> str:
    me = view.me
    channel = view.channel or {}
    plural, caller = "s" * (view.subscribers != 1), view.reader
    lines = [
        f"roster sync from #{channel.get('name', '?')} (channel {channel.get('stream_id', '?')}): "
        f"{view.subscribers} subscriber{plural}; {caller} (user {me.get('user_id')}), whose key "
        "reads it, gets no row",
        f"roster sync: {len(sync.added)} added, {len(sync.renamed)} renamed, "
        f"{len(sync.removed)} removed, {len(sync.left)} left the channel, "
        f"{len(sync.excluded)} excluded, {sync.unchanged} unchanged, "
        f"{len(sync.left_out)} with a VM elsewhere"
        + f", {len(sync.readdressed)} with a new e-mail"
        * bool(sync.readdressed),
    ]
    if channel and not channel.get("invite_only"):  # read at every sync (review of #638, 4)
        lines.insert(
            0,
            f"WARNING: #{channel.get('name')} is public: anyone in the organization can join it "
            "and get a row. Make it private, and read every addition below before approving",
        )
    lines += [added_line(slug, row, note) for slug, row, note in sync.added]
    lines += [left_out_line(uid, name, there) for uid, name, there in sync.left_out]
    for slug, old, new in sync.renamed:
        lines.append(f"~ {slug}: name {quoted(old)} -> {quoted(new)}")
    for slug, old, new in sync.readdressed:
        lines.append(f"~ {slug}: e-mail {quoted(old)} -> {quoted(new)}")
    for slug, old, new, other in sync.clashes:
        lines.append(
            f"= {slug}: e-mail {quoted(old)} kept: Zulip has {quoted(new)}, which {other}'s row "
            "would share: neither row's e-mail changes"
        )
    for slug, _ in sync.removed:
        lines.append(f"- {slug}: not in the channel, and nothing is provisioned for it: removed")
    rows = {slug_of(row): row for row in sync.rows}
    for slug, held in sync.left:
        end = end_of(rows.get(slug, {}), slug) or "!retire"
        # no end for a row that may hold nothing: once checked, a sync may remove it (#1587)
        then = sync.unchecked.get(slug) or f"its end is the organizers' ({end})"
        lines.append(
            f"= {slug}: left the channel (not in it, or deactivated), but {held}: left alone; "
            f"{then}"
        )
    lines += [f"x {slug}: excluded (!roster remove): not added again" for slug in sync.excluded]
    if sync.gave_up:
        lines.append(GAVE_UP.format(", ".join(sync.gave_up)))
    if sync.held:
        lines.append(HELD.format(", ".join(sync.held)))
    if sync.added:
        lines.append(NEXT)
    return "\n".join(lines)


#: The rows with a VM whose e-mail the sync replaces, a placeholder aside (Codex round 3 on #1632):
#: a VM's config from before the row's ID was recorded, or from a server before 0.2.27, admits
#: whoever holds the old e-mail, and so does a waker entry from before the ID; one that has the ID
#: admits by it alone, whichever release wrote it (#1459). Once the row has the new e-mail,
#: `!provision zulip` no longer finds that person (`binding changed`). `bound_line`'s words
#: (`zulip_provision`).
GAVE_UP = (
    "new e-mail, with a VM: {}. Until each row's next rollout and next !waker on, its bots and "
    "waker may still admit whoever holds its old e-mail (ORGANIZERS §3.3)"
)
#: Those of `GAVE_UP`'s rows whose old e-mail another active user has now, as far as the key sees
#: (#1587): not a holder who hides their address, nor a deactivated one, whom no config admits.
#: It gives no ID: `!roster show` has only the IDs of the roster's own rows.
HELD = (
    "old e-mail held now by another Zulip user: {}. Ask each row's participant whether that "
    "account is theirs (ORGANIZERS §3.3)"
)
#: What a plan that adds rows says to do next: a sync's, and `--add`'s (#1534).
NEXT = (
    "next, for the new rows: !launch, then !provision zulip, !provision repos and !rollout "
    "(ORGANIZERS §3: with `all` on launch day), or !adopt-spare <slug> zab-spare-N for a late "
    "joiner"
)


# ---------------------------------------------------------------------------------- add


class NotLeftOut(LookupError):
    """`--add`'s refusal of a slug that leaves nobody out now (#1534): `HERE`, `THEIRS` or
    `NOBODY`. At apply, the approved row is no longer this one (`ADD_CHANGED`)."""


HERE = (
    '{0} is a row of this roster: !roster add takes the slug on an "o" line of !roster sync, a '
    "row in another workshop"
)
THEIRS = "{0}: its person has a row here already: {1}"
THEIRS_EXCLUDED = (
    "{0}: its person has a row here already, {1}, excluded: !roster restore {1} brings it back"
)
#: One sentence for every other case, so that it tells nothing of another workshop's rows that
#: a sync doesn't
NOBODY = (
    '{0}: !roster sync leaves nobody out for it now: !roster add takes the slug on an "o" line '
    "of !roster sync, and a sync gives every other subscriber a row itself"
)
ADD_CHANGED = (
    "the channel's subscribers or the rosters changed since the plan was last checked, so this "
    "is not the approved row: request !roster add {0} again"
)


def row_elsewhere(workshops: list[str], slug: str) -> tuple[str, dict[str, str]] | None:
    """The row `slug` of another workshop (`--workshop-roster`), with that workshop's name: the
    first in their order. ValueError when unreadable, as `taken_slugs`."""
    for spec in workshops:
        ws, _, path = spec.partition("=")
        if not _WORKSHOP_RE.match(ws) or not path:
            raise ValueError(f"--workshop-roster {spec!r}: expected WS=ROSTER")
        for row in read_roster(path, ips=False):
            if slug_of(row) == slug:
                return ws, row
    return None


def plan_add(
    current: list[dict[str, str]],
    view: View,
    out_dir: pathlib.Path,
    taken: Mapping[str, str],
    found: tuple[str, dict[str, str]] | None,
    slug: str,
) -> tuple[list[dict[str, str]], str]:
    """`--add SLUG` (#1534): the roster with the row a sync gives the subscriber it leaves out
    now by `found`, the row `slug` of another workshop (rule A, computed now, never an earlier
    plan's), and the plan's listing. Raises `Refused` where a sync's plan would refuse (the
    roster, the new row), and `NotLeftOut` where nobody is left out by that row: `HERE`,
    `THEIRS` and `NOBODY`, checked in that order."""
    people = [r for r in current if slug_of(r)]
    matched, new, refusals = match_members(people, view.members)
    if refusals:
        raise Refused(refusals)
    if any(slug_of(r) == slug for r in people):
        raise NotLeftOut(HERE.format(slug))
    try:
        uid = recorded_id(found[1]) if found else ""
    except ValueError:  # a hand edit there: nobody's (`vms_elsewhere`)
        uid = ""
    for row in people if uid else ():
        member = matched.get(id(row))
        if recorded_id(row) == uid or (member and str(int(member["user_id"])) == uid):
            said = THEIRS_EXCLUDED if is_excluded(row) else THEIRS
            raise NotLeftOut(said.format(slug, slug_of(row)))
    user = next((u for u in new if uid and str(int(u["user_id"])) == uid), None)
    if found is None or user is None or is_excluded(found[1]) or not records_vm(found[1]):
        raise NotLeftOut(NOBODY.format(slug))
    slugs = {slug_of(r) for r in people}

    def taken_slug(word: str) -> bool:
        return word in slugs or word in taken or named_after(word, view, out_dir)

    try:
        added, row, note = new_row(user, taken_slug, view.host, view.reader)
    except ValueError as exc:
        raise Refused([f"user {uid}: {exc}"]) from None
    rows = [*current, row]
    try:
        check_duplicates(rows)
    except ValueError as exc:
        raise Refused([str(exc)]) from None
    stays = f"their VM in {found[0]} ({slug}) stays theirs"
    return rows, f"roster add: {added_line(added, row, note)}; {stays}\n{NEXT}"


# ------------------------------------------------------------- remove, restore, rename


def row_name(row: Mapping[str, str]) -> str:
    """The row's name: `name`, else its first and last name (a CSV's)."""
    first_last = " ".join(filter(None, (row.get("first_name"), row.get("last_name"))))
    return row.get("name") or first_last


def one_row(rows: list[dict[str, str]], slug: str) -> dict[str, str]:
    found = [r for r in rows if slug_of(r) == slug]
    if len(found) != 1:
        raise LookupError(f"{slug}: no such row in the roster")
    return found[0]


def edit_row(
    rows: list[dict[str, str]],
    mode: str,
    slug: str,
    new: str,
    view: View,
    out_dir: pathlib.Path,
    checks: Checks,
    region: str,
    taken: Mapping[str, str],
) -> str:
    """`--remove`, `--restore` or `--rename` of `slug` in `rows`, in place: what was done, in
    words. Raises LookupError, with the refusal's words, when it is refused."""
    row = one_row(rows, slug)
    who = quoted(row_name(row))
    if mode == "restore":
        if not is_excluded(row):
            raise LookupError(f"{slug}: not excluded: nothing to restore")
        row[EXCLUDED] = ""
        return (
            f"roster restore: {slug} ({who}): back: `all` names it again, and !roster sync matches "
            "it (and removes it if they are not in the channel)"
        )
    if mode == "remove" and is_excluded(row):
        raise LookupError(f"{slug}: excluded already: nothing to change")
    try:
        held = holds(row, view, out_dir, checks, region)
    except Exception as exc:  # fail closed
        then = f": {way_on(exc, 'it')}" * isinstance(exc, Unreadable)
        why = f"{redact(str(exc))}{then}"
        raise LookupError(f"{slug}: what it holds can't be checked: {why}") from None
    if held:
        what = "excluding" if mode == "remove" else "renaming"
        end = end_of(row, slug) or "!retire's"  # `unsynced` with no VM recorded (#1545, #1587)
        raise LookupError(f"{slug}: {what} it is refused: {held}; its end is {end}")
    if mode == "remove":
        row[EXCLUDED] = YES
        return (
            f"roster remove: {slug} ({who}): excluded: !roster sync won't add it again, and `all` "
            f"leaves it out; nothing is provisioned for it. !roster restore {slug} brings it back"
        )
    if not usable(new):
        raise LookupError(
            f"{new}: not a slug: 1 to 32 lower-case letters, digits and inner hyphens, not a "
            "keyword of the admin commands or zab-spare-N"
        )
    if any(slug_of(r) == new for r in rows):
        raise LookupError(f"{new} is a row of this roster already")
    if new in taken:
        raise LookupError(taken_refusal(new, taken[new]))
    try:
        named = named_after(new, view, out_dir)
    except (OSError, Unreadable) as exc:  # fail closed (#1587)
        why = f"{redact(str(exc))}: {REPAIR.format('it')}"
        raise LookupError(f"{new}: what is named after it can't be checked: {why}") from None
    if named:
        raise LookupError(f"{new}: something is named after it already (a bot, a sandbox, out/)")
    row["slug"] = new
    row.pop("slug_given", None)
    return f"roster rename: {slug} ({who}) -> {new}; nothing was provisioned for it"


class Refused(LookupError):
    """`edit_rows`' refusal: each row refused, with its own reason (#1428)."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def edit_rows(
    rows: list[dict[str, str]],
    mode: str,
    slugs: list[str],
    view: View,
    out_dir: pathlib.Path,
    checks: Checks,
    region: str,
    taken: Mapping[str, str],
) -> list[str]:
    """`--remove` or `--restore` of each of `slugs` in `rows`, in place (#1428): what was done
    to each, `edit_row`'s line. Raises `Refused` when any is refused, after every one is
    checked, so that it names each refused row with its own reason, not only the first; the
    caller then writes nothing, so no row changes unless all do."""
    done: list[str] = []
    refused: list[str] = []
    seen: set[str] = set()
    for slug in slugs:
        if slug in seen:
            refused.append(f"{slug}: named twice")
            continue
        seen.add(slug)
        try:
            done.append(edit_row(rows, mode, slug, "", view, out_dir, checks, region, taken))
        except LookupError as exc:
            refused.append(str(exc))
    if refused:
        raise Refused(refused)
    return done


# ---------------------------------------------------------------------- the approved changes

#: Why a sync whose only news is a row that left, and whose holdings can't be checked, is
#: refused: that row is removed if it holds nothing, so "nothing to change" can't be told (#708).
#: Its second slot is the way on (`way_on`): `REPAIR` when any of the rows needs it (#1587).
UNCHECKED = (
    "what {} holds can't be checked, so whether this sync has anything to change can't be told: {}"
)
#: Why an apply whose changes aren't the approved ones writes nothing (Codex round 1 on #641).
CHANGED = (
    "the channel's subscribers or the roster changed since the plan was last checked, so these "
    "are not the approved changes: request !roster sync again"
)


def approve(path: str, listing: str, dry_run: bool, changed: str) -> bool:
    """A dry run's `listing` saved to `path` (`save_changes`), or an apply's compared with the
    one saved there (`approved`): False, and the refusal said, `changed` when they differ."""
    try:
        if dry_run:
            save_changes(path, listing)
        elif approved(path) != listing:
            print(f"refused: {changed}; nothing written", file=sys.stderr)
            return False
    except OSError as exc:
        print(f"refused: the approved changes: {exc.strerror}; nothing written", file=sys.stderr)
        return False
    return True


# -------------------------------------------------------------------------------- main


def main(
    argv: list[str] | None = None, *, admin: ZulipAdmin | None = None, checks: Checks | None = None
) -> int:
    parser = argparse.ArgumentParser(
        prog="roster_sync.py", description="The roster from the workshop's channel (#627)."
    )
    parser.add_argument("--roster", required=True)
    parser.add_argument("--zuliprc", required=True, help="the provisioner's zuliprc")
    parser.add_argument("--out-dir", required=True, help="the bots' keys, out/<slug>/")
    parser.add_argument("--region", required=True, help="the workshop's region")
    add_tag_argument(parser)
    parser.add_argument("--retired", metavar="FILE", help="the server's retired-slugs.txt")
    parser.add_argument("--workshop-roster", action="append", default=[], metavar="WS=ROSTER")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sync", type=int, metavar="CHANNEL", help="the channel's stream ID")
    parser.add_argument(
        "--changes", metavar="FILE", help="--sync: the approved changes (a dry run writes them)"
    )
    # one or more slugs, each its own argument (#1428); a flag given again adds to them
    mode.add_argument("--remove", nargs="+", action="extend", metavar="SLUG")
    mode.add_argument("--restore", nargs="+", action="extend", metavar="SLUG")
    mode.add_argument("--rename", nargs=2, metavar=("SLUG", "NEW"))
    # #1534: the row a sync gave before #1534 to the subscriber it leaves out by SLUG
    mode.add_argument("--add", nargs=2, metavar=("SLUG", "CHANNEL"))
    parser.add_argument("--dry-run", action="store_true", help="print the change, write nothing")
    args = parser.parse_args(argv)
    channel = args.sync
    if args.add is not None:
        word, number = args.add
        channel = int(number) if re.fullmatch(r"[0-9]{1,18}", number) else 0
        if not _SLUG_RE.match(word):
            print(f"invalid slug {word[:40]!r}", file=sys.stderr)
            return 2
    if not _REGION_RE.match(args.region) or (channel is not None and channel <= 0):
        print(f"invalid region {args.region!r} or channel", file=sys.stderr)
        return 2
    if (channel is not None) != bool(args.changes):
        print(f"--{'add' if args.add else 'sync'} and --changes go together", file=sys.stderr)
        return 2
    try:
        scope = parse_tags(args.tag)
        before = digest(args.roster)
        current = load_roster(args.roster) if before else []
        taken = taken_slugs(args.retired, args.workshop_roster)
        elsewhere = vms_elsewhere(args.workshop_roster)
        found = row_elsewhere(args.workshop_roster, args.add[0]) if args.add else None
    except (OSError, ValueError, csv.Error) as exc:
        print(f"roster: {exc}", file=sys.stderr)
        return 2
    out_dir, region = pathlib.Path(args.out_dir), args.region
    checks = checks or LiveChecks(None, "MathAgents", scope)  # EC2 only: `vm`
    try:
        admin = admin or ZulipAdmin(*load_zuliprc(args.zuliprc))
    except (OSError, ValueError) as exc:
        print(f"zuliprc: {exc}", file=sys.stderr)
        return 2
    try:
        view = read_view(admin, channel)
    except (LookupError, ZulipAdminError, httpx.HTTPError, KeyError, TypeError) as exc:
        print(f"refused: {redact(str(exc))}", file=sys.stderr)
        print("nothing written", file=sys.stderr)
        return 1
    finally:
        admin.close()
    if args.sync is not None:
        sync = plan_sync(current, view, out_dir, checks, region, taken, elsewhere)
        if sync.refusals:
            for refusal in sync.refusals:
                print(f"refused: {refusal}", file=sys.stderr)
            print("nothing written", file=sys.stderr)
            return 1
        listing = render_sync(sync, view)
        print(listing)
        if not sync.changes() and sync.unchecked:  # #708: never "nothing" on a failed check
            ways = list(sync.unchecked.values())
            repair = REPAIR.format("!roster sync")
            way = repair if repair in ways else ways[0]
            print(f"refused: {UNCHECKED.format(', '.join(sync.unchecked), way)}", file=sys.stderr)
            print("nothing written", file=sys.stderr)
            return 1
        if not sync.changes():
            print(NOTHING_LEFT_OUT if sync.left_out else NOTHING_LINE)
            return NOTHING if args.dry_run else 0
        if not approve(args.changes, listing, args.dry_run, CHANGED):
            return 1
        rows = sync.rows
    elif args.add is not None:
        slug = args.add[0]
        try:
            rows, listing = plan_add(current, view, out_dir, taken, found, slug)
        except NotLeftOut as exc:  # at apply: not the approved row
            if not args.dry_run:
                print(f"refused: {ADD_CHANGED.format(slug)}; nothing written", file=sys.stderr)
                return 1
            print(f"refused: {exc}\nnothing written", file=sys.stderr)
            return 1
        except Refused as exc:
            for reason in exc.reasons:
                print(f"refused: {reason}", file=sys.stderr)
            print("nothing written", file=sys.stderr)
            return 1
        print(listing)
        if not approve(args.changes, listing, args.dry_run, ADD_CHANGED.format(slug)):
            return 1
    else:
        rows = current
        verb, named = next((m, v) for m in ("remove", "restore", "rename")
                           if (v := getattr(args, m)) is not None)  # fmt: skip
        try:
            if verb == "rename":
                slug, new = named
                said = [edit_row(rows, verb, slug, new, view, out_dir, checks, region, taken)]
            else:  # every row named, or none (#1428)
                said = edit_rows(rows, verb, named, view, out_dir, checks, region, taken)
            print("\n".join(said))
            for row in rows:
                if slug_of(row):
                    validate_row(row)
            check_duplicates(rows)
        except (LookupError, ValueError) as exc:
            for reason in exc.reasons if isinstance(exc, Refused) else [str(exc)]:
                print(f"refused: {reason}", file=sys.stderr)
            print("nothing written", file=sys.stderr)
            return 1
    if args.dry_run:
        print("dry run: nothing written")
        return 0
    try:
        with roster_locked(args.roster):  # from the check to the write (#1406)
            if digest(args.roster) != before:
                print("refused: the roster changed during this run; nothing written",
                      file=sys.stderr)  # fmt: skip
                return 1
            write_roster(args.roster, rows)
    except OSError as exc:
        print(f"roster NOT written: {exc}", file=sys.stderr)
        return 1
    kept = f" (the previous one is {args.roster}.bak)" if before else ""
    print(f"written: {args.roster}{kept}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
