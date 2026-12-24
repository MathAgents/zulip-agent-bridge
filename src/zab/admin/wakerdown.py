"""Whether a workshop's waker is down, and the alert when it is (#717; ADMIN §1.2, §1.8); and
whether its entries are still the roster's (#1407, `unlike`).

On Nov 1 the waker was OOM-killed at every start for 90 minutes, and nothing said so. It writes
its status file (`/var/lib/zab-waker/status/waker.json`) every 30 s, at each start too, with
each workshop's `ready_at`: when that workshop's waker last served, once it had run a minute
(`zab.waker.__main__.ready`), kept across its restarts. A waker killed at every start rewrites
the file each time but never moves `ready_at`, and a waker that doesn't run rewrites nothing.
One that runs while its reads of EC2 fail leaves it where it was at the first (#1746).

- **Down:** a workshop the waker's config opts in (the bots write it, `!waker on|off`) whose
  `ready_at` is more than `DOWN_AFTER` old: down since then. A status file of an earlier
  release has no `ready_at`: its `written_at` stands in for it. With no status file, or no
  entry for the workshop, the config's write does.
- **Missing** (#1178): a workshop whose rows the server's record has with the waker on (each
  row's last successful `!waker`, `fleet.Recorded.woken`), but which the config, missing or not,
  doesn't name: lost in an upgrade, say. Read as opted out, every wake would stop unseen.
  **Both** (#1200): missing, while the config still names other rows of the workshop, whose
  waker is down too: said and alerted as both, never the missing config alone.
- **`!status` and the console** say `waker down since …` (`status_line`, the collector);
  `!status` says when the config is missing, and when it can't be read.
- **The alert** (`Watch`): every `PERIOD`, the workshop's bot posts once in its
  `alerts_channel`, topic `TOPIC`, when its waker goes down, and once when it is back. A
  workshop opted out meanwhile gets no "back". A post Zulip surely never took (`deliver`) is
  tried again on the next pass; one that may have landed is not, so that none comes twice. Each
  post's audit record (`waker`) is the watch's memory across the bots' restarts: a record the
  audit log refuses leaves the post to be made again after a restart.
- **Accepted: a heartbeat from before a config change** (#1223, Codex on #1215). `serving`
  reads the workshop's `ready_at`, which the waker keeps across its restarts, so for up to
  `DOWN_AFTER` after a config change it can say "back" for rows that a new run, killed at
  every start, never served. The first check that sees `ready_at` older than `DOWN_AFTER`
  alerts the outage; checks come `PERIOD` apart plus the time each takes (Codex on #1253).
  Checking each bot in the status entry would close this only for a run killed before its
  first write: one killed later rewrites the entry with the config's bots at each start,
  beside the old `ready_at`.
- **An entry that is no longer its row's** (#1407, `unlike`): the waker obeys the VM and the Zulip
  ID or e-mail that the last `!waker on` wrote, and can't read the roster. A row relaunched or
  handed over by hand since, or bound to another Zulip user, or bound after an opt-in by e-mail,
  may then wake another VM, or nothing, with nobody told. `Watch` compares them on each pass, and
  posts once per row and VM, in the same topic, once two passes in a row agree with no plan of the
  workshop approved or applying, as a hand-over changes the roster minutes before the entry.
  `status_line` has the same line, once told the roster. Nothing here changes an entry: only
  `!waker on` does.
"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import json
import logging
import time
from collections.abc import Collection, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from zab.admin.fleet import FleetError, is_excluded, read_roster
from zab.admin.wakes import read_config, read_opt_ins

if TYPE_CHECKING:
    from zab.admin.bot import AdminServer

LOG = logging.getLogger("zab.admin.wakerdown")
#: Seconds without a `ready_at`, past which a workshop's waker is down. A restart (each
#: config change, a deploy) leaves it at most about 155 s old: the old run's last write, up to
#: 30 s before its exit, 5 s for systemd, then a minute of the new run and its next write.
DOWN_AFTER = 300.0
PERIOD = 60.0  # seconds between the alert's checks
TOPIC = "waker"
MAX_STATUS = 4 * 1024 * 1024  # bytes of the status file read, as the collector's
DOWN, UP, OFF, MISSING = "down", "up", "off", "missing"
#: ... and missing while the waker is down for the rows the config still names (#1200)
BOTH = "missing+down"
ALERTED = (DOWN, MISSING, BOTH)  # the states an alert stands for
#: ... and the record of an alert on entries, with its `rows`: slug to VM, or to None once the
#: entry is its row's again (#1407)
ENTRY = "entry"
UNREADABLE = (FleetError, csv.Error)  # `read_roster`'s, for a damaged roster
AT_ONCE = 20  # rows in one alert on entries; the next pass posts the others


def utc(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts))


def _read(path: str) -> Any:
    """The status file's JSON, or None when it is missing, too large, nested past Python's limit
    or not JSON."""
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_STATUS + 1)
        return json.loads(data) if len(data) <= MAX_STATUS else None
    except (OSError, ValueError, RecursionError):
        return None


def _time(value: Any) -> float | None:
    """A time in epoch seconds, or None for anything else, a number that is not finite or is
    past 2**53 included (`collector.LARGEST`), which only a damaged file holds: `utc` raises on
    some, and `Infinity` would read as served for ever (#1627)."""
    known = type(value) in (int, float) and -(2**53) <= value <= 2**53  # NaN: False
    return float(value) if known else None


def entries(config: str, workshop: str) -> dict[str, list[dict[str, Any]]] | None:
    """The bots that the waker's config names in `workshop`, by row: each bot's slug, from its
    name `codex-<slug>` or `claude-<slug>` (#1178). None when it can't be read."""
    if (read := read_config(config)) is None:
        return None
    rows: dict[str, list[dict[str, Any]]] = {}
    tables = read[0].get("workshop")  # a hand edit may be no list, as for `wakes.read_opt_ins`
    for ws in tables if isinstance(tables, list) else ():
        bots = ws.get("bots") if isinstance(ws, dict) and ws.get("name") == workshop else None
        for bot in bots if isinstance(bots, list) else ():
            name = bot.get("name") if isinstance(bot, dict) else None
            if isinstance(name, str) and name.startswith(("codex-", "claude-")):
                rows.setdefault(name.split("-", 1)[1], []).append(bot)
    return rows


def named_rows(config: str, workshop: str) -> set[str]:
    """The rows that the waker's config names in `workshop` (`entries`)."""
    return set(entries(config, workshop) or ())


def allowlist(row: Mapping[str, str]) -> tuple[list[int], list[str]] | None:
    """The Zulip ID, else the e-mail, that `!waker on` would write for the row now: a copy of
    `push_waker.allowlist`, which a test holds equal. None where that refuses the row."""
    uid, email = row.get("zulip_user_id") or "", row.get("email") or ""
    if uid:
        try:
            return ([int(uid)], []) if uid.isdecimal() and int(uid) > 0 else None
        except ValueError:  # past Python's limit of digits
            return None
    return ([], [email]) if email else None


def _admits(bot: Mapping[str, Any]) -> tuple[set[int], set[str]]:
    """Whom the waker obeys for an entry's bot, however often it names them: its ID alone where it
    has one (#1459), else its e-mail, in any case (`zab.waker.__main__.entry`,
    `zab.config.allowed_users`). A value of another type, for which the waker refuses its config,
    names nobody."""
    ids, emails = bot.get("allow_user_ids"), bot.get("allow_emails")
    if named := {i for i in ids if type(i) is int} if isinstance(ids, list) else set():
        return named, set()
    emails = emails if isinstance(emails, list) else []
    return set(), {e.casefold() for e in emails if isinstance(e, str)}


def unlike(
    config: str, workshop: str, rows: Iterable[Mapping[str, str]]
) -> dict[str, tuple[str, str]] | None:
    """The roster's rows (`fleet.read_roster`'s) whose waker entry isn't the row's any more
    (#1407), by slug: the VM the entry names, `?` where that is no string, and what differs, that
    VM first. A row without an `instance` is compared by its allowlist alone. An entry without a
    row isn't compared, nor that of a row which `!waker on` refuses: an excluded one (#627), or
    one without a VM (#1407). None when the config can't be read."""
    named, found = entries(config, workshop), {}
    if named is None:
        return None
    for row in rows:
        bots, vm = named.get(row["slug"]), row.get("instance")
        if not bots or is_excluded(row) or not (vm or row.get("ip")):
            continue
        others = [b for b in bots if vm and b.get("instance_id") != vm]
        may = allowlist(row)
        want = may and (set(may[0]), {e.casefold() for e in may[1]})
        if others:
            why = "names another VM than the roster's"
        elif want and any(_admits(b) != want for b in bots):
            why = "wakes it for another Zulip ID or e-mail than the roster's"
        else:
            continue
        entry_vm = (others or bots)[0].get("instance_id")
        found[row["slug"]] = entry_vm if isinstance(entry_vm, str) else "?", why
    return found


def entry_lines(found: Mapping[str, tuple[str, str]], most: int) -> list[str]:
    """A line for each of `unlike`'s rows, `most` at most, then how many more."""
    lines = [
        f"⚠ {slug}'s waker {why}: send `!waker on {slug}`."
        for slug, (_, why) in sorted(found.items())[:most]
    ]
    return lines + [f"⚠ … and {len(found) - most} more rows' wakers."] * (len(found) > most)


def serving(status: str, workshop: str, now: float) -> bool:
    """The waker's status file says it served `workshop` in the last `DOWN_AFTER` seconds: its
    entry's `ready_at`, never the config's write, which `state` lets stand in at a start."""
    data = _read(status)
    entries = data.get("workshops") if isinstance(data, dict) else None
    for entry in entries if isinstance(entries, list) else ():
        if isinstance(entry, dict) and entry.get("name") == workshop:
            ready = _time(entry.get("ready_at"))
            return ready is not None and now - ready <= DOWN_AFTER
    return False


def state(
    status: str, config: str, workshop: str, now: float, woken: Collection[str] = ()
) -> tuple[str, float | None]:
    """`(MISSING, None)` when the server's record has rows of the workshop with the waker on
    (`woken`), but the config, missing or not, names none of them (`entries`); `(BOTH,
    since)` when, besides, the config opts other rows of it in, whose waker is down (#1200).
    Otherwise `(DOWN, since)` or `(UP, None)` for a workshop the config opts in, and `(OFF,
    None)` for one it doesn't. `("", None)` when the config can't be read: nothing can be
    said."""
    opted, written = read_opt_ins(config)
    rows = entries(config, workshop) if woken else {}
    if opted is None or rows is None:
        return "", None
    named = any(ws == workshop for ws, _ in opted)
    if woken and not set(woken) & set(rows):
        kind, since = _served(status, workshop, now, written) if named else (UP, None)
        return (BOTH, since) if kind == DOWN else (MISSING, None)
    if not named:
        return OFF, None
    return _served(status, workshop, now, written)


def _served(
    status: str, workshop: str, now: float, written: float | None
) -> tuple[str, float | None]:
    """`(UP, None)`, or `(DOWN, since)`, for a workshop the config opts in (`state`)."""
    data = _read(status)
    data = data if isinstance(data, dict) else {}
    entries = data.get("workshops") if isinstance(data.get("workshops"), list) else []
    entry = next((e for e in entries if isinstance(e, dict) and e.get("name") == workshop), None)
    since: float | None = written or None
    if entry is not None:
        ready = entry["ready_at"] if "ready_at" in entry else data.get("written_at")
        since = _time(ready) or since
    if since is not None and now - since <= DOWN_AFTER:
        return UP, None
    return DOWN, since


def status_line(
    status: str,
    config: str,
    workshop: str,
    now: float,
    woken: Collection[str] = (),
    roster: str = "",
) -> str | None:
    """`!status`'s lines: `_down_line`'s, and one for each row of `roster`, the roster's path,
    whose entry isn't the row's any more (`unlike`), `SHOWN` at most; None without any. No path,
    as while a plan of the workshop applies, or a roster that can't be read: no such line."""
    down = _down_line(status, config, workshop, now, woken)
    found = {}
    if roster:
        with contextlib.suppress(*UNREADABLE):
            found = unlike(config, workshop, read_roster(roster)) or {}
    return "\n".join(([down] if down else []) + entry_lines(found, SHOWN)) or None


def _down_line(
    status: str, config: str, workshop: str, now: float, woken: Collection[str]
) -> str | None:
    """... when the workshop's waker is down or its config is missing, or, for a workshop with
    rows on in the record, when the config can't be read; None otherwise."""
    kind, since = state(status, config, workshop, now, woken)
    if kind == DOWN:
        return down_line(since)
    if kind == MISSING:
        return MISSING_LINE
    if kind == BOTH:  # the rows the config still names, down too (#1200)
        return f"{MISSING_LINE}\n{down_line(since)}"
    return UNREAD_LINE if kind == "" and woken else None


def _since(since: float | None) -> str:
    return f"since {utc(since)}" if since is not None else "(no sign of it yet)"


def down_line(since: float | None) -> str:
    return (
        f"⚠ waker down {_since(since)}: no stopped VM wakes for its participant's messages. "
        "Start one with `!start <slug>` meanwhile, and call the deployer (ORGANIZERS §4.1)."
    )


MISSING_LINE = (
    "⚠ waker config missing: the server's record has this workshop's waker on for some rows, but"
    " the waker's config names none of them, so their stopped VMs don't wake for their"
    " participants' messages. Start one with `!start <slug>` meanwhile, and call the deployer"
    " (ORGANIZERS §4.1)."
)
UNREAD_LINE = (
    "⚠ waker config unreadable: nothing can be said of the waker, which may wake no stopped VM."
    " Call the deployer (ORGANIZERS §4.1)."
)


def missing_text(workshop: str) -> str:
    """The alert when the waker's config names none of the workshop's rows it should (#1178):
    other rows of it may still wake (round 2 on #1189), so it speaks of those alone."""
    return (
        f"⚠ **waker config missing:** the server's record has {workshop}'s waker on for some"
        " rows, but the waker's config names none of them, so their stopped VMs don't wake for"
        " their participants' messages. Meanwhile, start a waiting participant's VM with"
        " `!start <slug>` in the organizers channel; the deployer restores the config (ADMIN"
        " §1.8)."
    )


def named_down_text(workshop: str, since: float | None) -> str:
    """The alert, while the config misses rows, that the waker is down for the rows it still
    names (#1200)."""
    return (
        f"⚠ **waker down {_since(since)}** for the rows of {workshop} its config still names,"
        " besides the rows it misses: none of its stopped VMs wakes for its participant's"
        " messages. Meanwhile, start a waiting participant's VM with `!start <slug>` in the"
        " organizers channel; the deployer looks at the waker's journal (ADMIN §1.8)."
    )


#: The rows an alert, or `!status`, names at most, by slug, then how many more
SHOWN = 5


def _slugs(rows: Collection[str]) -> str:
    shown = sorted(rows)[:SHOWN]
    more = f", and {len(rows) - SHOWN} more" if len(rows) > SHOWN else ""
    return ", ".join(shown) + more


def config_back_text(
    workshop: str, since: float | None, named: Collection[str], woken: Collection[str]
) -> str:
    """... once the config names a row the record has with the waker on (`woken`), the waker
    still down (#1215): only what changed (#1223, Codex on #1215). "Missing" means the config
    names none of those rows (#1189), so a `!waker on` of one row ends it while others stay out
    of the config: the post says how many of them it names now (`named`), and which stay out,
    whose VMs won't wake even once the waker serves again."""
    named = set(named) & set(woken)
    rows = (
        f"every row of {workshop} the record has with the waker on"
        if len(named) == len(woken)
        else f"{len(named)} of the {len(woken)} rows of {workshop} the record has with the waker on"
    )
    out = set(woken) - named
    stays = (
        f" The other one stays out of it ({_slugs(out)}): its VM won't wake"
        if len(out) == 1
        else f" The other {len(out)} stay out of it ({_slugs(out)}): their VMs won't wake"
    )
    stays += " even once the waker serves again, until the deployer restores "
    stays += f"{'it' if len(out) == 1 else 'them'} (ADMIN §1.8)."
    return (
        f"⚠ **waker config:** it now names {rows}, but the waker is still down"
        f" {_since(since)}: no stopped VM of {workshop} wakes for its participant's messages."
        " Meanwhile, start a waiting participant's VM with `!start <slug>` in the organizers"
        " channel; the deployer looks at the waker's journal (ADMIN §1.8)." + stays * bool(out)
    )


def none_missing_text(workshop: str, since: float | None) -> str:
    """... once no row with the waker on is missing from the config any more because those
    rows left the record (`!retire`, `!waker off`), the config unchanged (Codex on #1215)."""
    return (
        f"⚠ **waker still down {_since(since)}:** no row of {workshop} with the waker on is"
        " missing from its config any more, but none of its stopped VMs wakes for its"
        " participant's messages. Meanwhile, start a waiting participant's VM with"
        " `!start <slug>` in the organizers channel; the deployer looks at the waker's"
        " journal (ADMIN §1.8)."
    )


def named_up_text(now: float) -> str:
    """... and once it serves them again, the config still missing the others (#1200)."""
    return (
        f"✅ **waker back** at {utc(now)} for the rows its config still names; it still misses"
        " the others (above)."
    )


def down_text(workshop: str, since: float | None) -> str:
    """The alert, in the workshop's `alerts_channel`."""
    when = _since(since)
    return (
        f"⚠ **waker down {when}:** no stopped VM of {workshop} wakes for its participant's "
        "messages. Meanwhile, start a waiting participant's VM with `!start <slug>` in the "
        "organizers channel; the deployer looks at the waker's journal (ADMIN §1.8)."
    )


def up_text(since: float | None, now: float) -> str:
    down = f", down since {utc(since)}" if since is not None else ""
    return f"✅ **waker back** at {utc(now)}{down}: stopped VMs wake again for their participants."


class Watch:
    """The bots' alert (module doc); `observe` takes the audit log at start."""

    def __init__(self, server: AdminServer) -> None:
        self.server = server
        self.down: dict[str, float | None] = {}  # workshop → since, as alerted
        self.why: dict[str, str] = {}  # workshop → DOWN or MISSING, as alerted (#1178)
        #: workshops seen MISSING on the last pass, not yet alerted: a `!waker off` of the
        #: workshop's last rows writes the config seconds before its `apply_end` updates the
        #: record, so a missing config is alerted on the second pass in a row (Codex on #1189)
        self.missing: set[str] = set()
        #: per workshop, the rows alerted for an entry that isn't theirs, each with the entry's
        #: VM, until a pass finds the entry the row's again; and those the last pass saw (#1407)
        self.told: dict[str, dict[str, str]] = {}
        self.seen: dict[str, dict[str, str]] = {}

    def observe(self, record: dict[str, Any]) -> None:
        """A `waker` record: the workshop alerted as down or missing, or not any more; or its
        rows alerted for their entries."""
        workshop = record.get("workshop")
        if record.get("event") != "waker" or not isinstance(workshop, str):
            return
        if record.get("state") == ENTRY:
            told, rows = self.told.setdefault(workshop, {}), record.get("rows")
            for slug, vm in rows.items() if isinstance(rows, dict) else ():
                told.pop(slug, None)
                if isinstance(vm, str):
                    told[slug] = vm
            return
        if record.get("state") in ALERTED:
            self.down[workshop] = _time(record.get("since"))
            self.why[workshop] = record["state"]
        else:
            self.down.pop(workshop, None)
            self.why.pop(workshop, None)

    async def run(self) -> None:
        """A check every `PERIOD`; a check that fails is logged, and the next one comes. No
        timeout of its own: each post's request has its HTTP timeouts, and a post cut short may
        have landed (Codex round 3 on #732)."""
        while True:
            try:
                await self.check()
            except Exception as exc:
                LOG.warning("a waker check failed (%s)", type(exc).__name__)
            await asyncio.sleep(PERIOD)

    async def tell(self, bot: Any, workshop: str, channel: int, kind: str, text: str,
                   since: float | None = None) -> None:  # fmt: skip
        """Post `text` in `channel` and record the change to `kind` (`DOWN`, `MISSING` or `UP`).
        The change counts from before the post: a post Zulip surely never took (a 4xx, or no
        connection, `AdminBot.deliver`) undoes it, for the next pass to try again; any other
        outcome may have landed, and is recorded, never made twice. That includes a post cut
        short by a cancel (the bots' stop): its record says `alert: null` before the cancel
        goes on."""
        alerted, previous = workshop in self.down, self.down.get(workshop)
        why = self.why.get(workshop)
        if kind in ALERTED:
            self.down[workshop], self.why[workshop] = since, kind
        else:
            self.down.pop(workshop, None)
            self.why.pop(workshop, None)
        fields: dict[str, Any] = {"workshop": workshop, "state": kind}
        fields |= {"since": since} if kind in ALERTED else {}
        try:
            posted, never = await bot.deliver(type="stream", to=channel, topic=TOPIC, content=text)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await self.server.audit("waker", **fields, alert=None)
            raise
        if posted is None and never:  # as it was, for the next pass
            self.down.pop(workshop, None)
            self.why.pop(workshop, None)
            if alerted:
                self.down[workshop], self.why[workshop] = previous, why or DOWN
            return
        await self.server.audit("waker", **fields, alert=posted)

    async def check(self) -> None:
        server = self.server
        status, config = server.paths.waker_status, f"{server.paths.layout.waker}/config.toml"
        for bot in server.bots:
            ws = bot.workshop
            if ws is None or ws.alerts_channel is None:
                continue
            now = server.clock()
            record = server.ledger.workshop(ws.name)
            woken = frozenset(record.woken) if record else frozenset()
            kind, since = await asyncio.to_thread(state, status, config, ws.name, now, woken)
            alerted, seen = ws.name in self.down, ws.name in self.missing
            self.missing.discard(ws.name)
            why = self.why.get(ws.name)
            if kind in (MISSING, BOTH) and why not in (MISSING, BOTH) and not seen:
                self.missing.add(ws.name)  # the second pass in a row alerts it
            elif kind in ALERTED and why != kind:  # new, or another of them
                # back for the named rows only on the waker's own word: a config deleted, or
                # written fresh with no status entry, looks served otherwise (#1215's review)
                # ... and only while the config still names rows of it: lost within the same
                # check, a fresh heartbeat would say so of rows it no longer names (Codex)
                named = await asyncio.to_thread(named_rows, config, ws.name)
                served = kind == MISSING and why in (DOWN, BOTH) and bool(named)
                served = served and await asyncio.to_thread(serving, status, ws.name, now)
                if kind == MISSING and why == BOTH and not served:
                    continue
                if kind == MISSING and why == DOWN and not served:
                    # the down still stands, unconfirmed back: both, so that a later
                    # heartbeat says the named rows wake, and a waker still down says
                    # nothing more (Codex on #1215)
                    kind, since = BOTH, self.down.get(ws.name)
                restored = (named & woken, woken)  # a recorded row named (Codex)
                text = alert_text(ws.name, kind, why, since, now, served, restored)
                await self.tell(bot, ws.name, ws.alerts_channel, kind, text, since)
            elif kind == UP and alerted:
                # after a missing config, "back" once the waker says it serves the workshop:
                # a config just written up looks served for a start's grace (Codex on #1189)
                if why in (MISSING, BOTH):
                    if not await asyncio.to_thread(serving, status, ws.name, now):
                        continue
                text = up_text(self.down[ws.name], now)
                await self.tell(bot, ws.name, ws.alerts_channel, UP, text)
            elif kind == OFF and alerted:  # opted out while down: nothing comes back
                self.down.pop(ws.name)
                self.why.pop(ws.name, None)  # so the next outage alerts again (review of #1189)
                await server.audit("waker", workshop=ws.name, state=OFF)
        for bot in server.bots:
            if bot.workshop is not None and bot.workshop.alerts_channel is not None:
                await self.check_entries(bot, bot.workshop, config)

    async def check_entries(self, bot: Any, ws: Any, config: str) -> None:
        """Alert, once per row and VM, the entries that aren't their rows' (`unlike`), in the
        second pass in a row that finds them; a pass while a plan of the workshop is approved or
        applying counts for nothing. A post Zulip surely never took is made again at the next
        pass, as `tell`'s."""
        try:
            rows = await asyncio.to_thread(read_roster, ws.roster)
            found = await asyncio.to_thread(unlike, config, ws.name, rows)
        except UNREADABLE as exc:
            LOG.warning("%s: the waker's entries not compared (%s)", ws.name, type(exc).__name__)
            found = None
        planner = self.server.planner
        if found is None or (planner is not None and planner.busy(ws.name) is not None):
            self.seen.pop(ws.name, None)
            return
        now = {slug: vm for slug, (vm, _) in found.items()}
        seen, self.seen[ws.name] = self.seen.get(ws.name, {}), now
        told = self.told.setdefault(ws.name, {})
        if right := [s for s, vm in told.items() if now.get(s) != vm]:
            for slug in right:  # an entry put right alerts again if it goes wrong again
                del told[slug]
            fields = {"workshop": ws.name, "state": ENTRY, "rows": dict.fromkeys(right)}
            await self.server.audit("waker", **fields)
        due = [s for s, vm in sorted(now.items()) if seen.get(s) == vm and s not in told]
        if not (due := due[:AT_ONCE]):
            return
        new = {s: now[s] for s in due}
        told |= new
        text = "\n".join(entry_lines({s: found[s] for s in due}, AT_ONCE))
        fields = {"workshop": ws.name, "state": ENTRY, "rows": new}
        try:
            posted, never = await bot.deliver(
                type="stream", to=ws.alerts_channel, topic=TOPIC, content=text
            )
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await self.server.audit("waker", **fields, alert=None)
            raise
        if posted is None and never:
            for slug in due:
                told.pop(slug, None)
            return
        await self.server.audit("waker", **fields, alert=posted)


def alert_text(
    workshop: str,
    kind: str,
    why: str | None,
    since: float | None,
    now: float,
    served: bool = False,
    restored: tuple[Collection[str], Collection[str]] = ((), ()),
) -> str:
    """The alert for a change to `kind` from `why`, the state alerted before (`ALERTED`, or
    None), saying only what is new (#1200): the missing config, the waker down, or both; the
    config naming recorded rows (`restored`: the rows the record has with the waker on that
    the config names, and those rows), or no row missing any more (the missing ones left the
    record), while the waker is still down; the waker back for the rows still named, the
    config still missing the others, once it says it `served` them (`serving`)."""
    if kind == DOWN and why == BOTH:
        if restored[0]:
            return config_back_text(workshop, since, *restored)
        return none_missing_text(workshop, since)
    if kind == DOWN:
        return down_text(workshop, since)
    if kind == MISSING:
        if why == BOTH:
            return named_up_text(now)
        back = f"\n\n{named_up_text(now)}" if why == DOWN and served else ""
        return missing_text(workshop) + back
    if why == MISSING:  # BOTH: the waker down too, for the rows still named
        return named_down_text(workshop, since)
    if why == DOWN:  # BOTH: the config missing too
        return missing_text(workshop)
    return f"{missing_text(workshop)}\n\n{named_down_text(workshop, since)}"
