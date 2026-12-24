"""Terminate the workshop VMs and release their Elastic IPs (README.md, "teardown.py").

    uv run --with boto3 python workshop/aws/teardown.py --tag workshop=NAME \\
        [--tag KEY=VALUE …] --region REGION [--only SLUG …] [--dry-run] [--yes] [--strict] \\
        [--roster roster.csv]

Standalone script (boto3 is not a zab dependency), run by the admin bot or a deployer for a
workshop; agents run it only on test infrastructure, with `--tag zab-role=test` among the scope
tags, so nothing else matches. Lists what it would terminate and asks for confirmation unless
`--yes`.
Root volumes are deleted with the instances (`DeleteOnTermination`, README.md, "The VMs"). An
instance with termination protection (a kept VM, `protect.py`; issue #207) is left alone, and so is
the Elastic IP associated with it; the list says so, and `protect.py --off --roster ROSTER --only
SLUG` lifts the protection first if that VM is really to go.

Only a participant's VM or a spare is ever selected: an instance or Elastic IP without a
`participant` tag is listed as `skip` and left alone, even under the scope tags alone (the admin
server, tagged `workshop=…` by mistake; docs/ADMIN.md §3.2). So is an Elastic IP associated with
anything this run does not terminate (another instance, or a network interface alone): in a
default VPC, `ReleaseAddress` would silently disassociate it. Instances that carry the scope
tags without a `participant` tag, such as a builder or smoke instance that `build_ami.py --keep`
left running, are therefore removed by hand. Each address is read again just before its own
release, after every termination and its wait: one EC2 then shows held by anything but a VM
this run ended, or that is no longer selected, is kept, and so is one whose read fails, each
said, and the run fails, with the exit code below. EC2 may still change an address between that
read and its release, a window of one call (Codex 7572014487 on #1453; #1463, item 1; Codex
round 1 on #1471).

**EC2 lags** (#378). EC2 enforced a lifted termination protection minutes late on Oct 15: a
`TerminateInstances` sent right after `protect.py --off` was refused (`OperationNotPermitted`).
One such VM refuses the whole call, so the VMs are then terminated one at a time, and each VM
refused as protected is tried again, `RETRY_FIRST` s later and twice as long each time after (at
most `RETRY_MAX`), until `RETRY_SECONDS` have passed. A VM still refused is reported on its own
line (`refused …`) with its Elastic IP kept, the others are torn down, and the run fails.
Any other refusal, or a failed wait or release, is reported the same way and never stops the
rest. The opposite case, a VM protected moments ago that EC2 still reads, and lets terminate, as
unprotected, is what the admin bot's 5-minute wait after a `!protect` is for (docs/ADMIN.md §3,
action 7); by hand, wait until `protect.py` says EC2 shows it.

**`--strict`** (the admin bot's `!retire`, #559): every VM selected must go. One that EC2 still
reads as protected, which would be kept, is reported `refused …` instead, with its Elastic IP
kept, and the run fails: `!retire` lifts the protection with `protect.py --off`, whose
read-back waits until EC2 shows it, and a VM still protected after that must not count as torn
down. The others are torn down as without it.

**`--roster`** (the admin bot's `!teardown` and `!retire`, #604): the `ip` of every roster row
at an address this run released is cleared, and its `host` kept. EC2 can give a released
Elastic IP to the next address allocated, in this workshop too: a row that kept it would share
it with that VM's row, which every admin script then refuses, and would reach that VM as its
own. A VM without an Elastic IP (#917) has none to release: the `instance` and `ip` of every
row whose instance this run terminated are cleared instead. The `host` (`ws-<slug>`) stays, so
that `launch.py` still leaves the row alone until a deployer clears it too. A roster that can't
be read or written is reported, and the run fails.

**One VM, one row** (README.md §4; #917). With `--roster` and `--only`, the whole run is refused,
before anything is terminated, released or written, when a VM it would terminate is named by a
roster row outside its `--only`: by that row's `instance`, or at an address EC2 shows on the VM
now, or by the tag that its `host` records (#1760),
protected or not (`!retire` lifts the protection before its teardown, with `protect.py
--off --roster`, which refuses the same VM first: #1404), but for a protected spare, which every
teardown keeps. Every connecting
script refuses both rows of such a VM, and a teardown is the one act that can't be undone: the
VM may hold the other row's work. The refusal names the VM, the rows that name it and how, and
which row is likely wrong, by the VM's `participant` tag (`Naming.fix`); the dry run prints the
same. A spare a row names is refused the same way (`handed_over`). Without `--only` every VM of
the scope goes, and no row is outside the run. A roster that doesn't read refuses the whole run
at its first check with `--only`, or for a spare among the VMs it would end; and after the
question with `--only`, or for a spare among the live VMs it read again, a protected
participant's VM read as a spare by then included. Before a try alone it refuses that VM alone,
with `--only` or for a spare, and the run goes on ("Read again", below). A whole-scope run
otherwise needs it only at its end, to clear the rows of the VMs and addresses it ended,
released or found ended (`forget`), where one that doesn't read is reported and the run fails
(Codex 7568808874 on #1453; #1463, item 3; Codex on #1470 and its review, B1).
**`--handed-over`** lifts both checks, and nothing else: the deployer's own teardown, by hand, of
a VM that another row names (a spare handed over by hand, ORGANIZERS §7.2, or a VM two rows name
by mistake), once that row's work is saved otherwise (`final_sync.py` refuses both rows of such a
VM). The admin bot never passes it.

**Read again** (#1372, #1404). After an interactive confirmation, and for each round of single
tries after EC2 refused a call (the first one included), the VMs are read again, with or without
`--roster` and `--handed-over`: those IDs alone, live and ended together, in one call per
`IDS_PER_READ` of them, their tags checked here; and the protection of a live one read
unprotected first is read again. A VM that read finds no longer selected (retagged, gone), or
protected since the first read, is not terminated, its address kept; one EC2 already lists as
ended (a call it took in part) goes as any ended VM, its row cleared and its address released.
With `--roster` and without `--handed-over`, the VMs are then checked against the roster (the two
checks above), read again, a local file, parsed again only when its bytes changed. After the
question, every EC2 read comes first, then one read of the roster for every live VM, just before
the call for all, and any of these refuses the whole run. For a try alone, its protection and the
roster are read just before its own call: a row written during one VM's call is seen before the
next one's, and so is a protection set then, once EC2 reports it (EC2 may still report a
protection set moments ago as off, and let the VM terminate: "EC2 lags" above). An EC2 read that
fails refuses each VM it was for: a chunk's read, that chunk's VMs alone, each other chunk's
found as read (#1463, item 2).

**The exit code**: what each code guarantees, the one place it is given. The cases, each with
its code, are `test_teardown_exits_as_its_module_doc_says`'s rows (the review of #1470).
- 0: no check refused the run, and nothing failed. A dry run then changed nothing. Any other run
  ended every VM it selected and released every address it selected, but for a VM kept as
  protected without `--strict`, which keeps its Elastic IP; under `--strict` none was kept.
- 2: the question was declined, or the arguments were refused (a usage error); nothing was
  changed.
- `NOTHING_ENDED` (3): no termination was sent; at least one VM was read, and each is still
  there as far as the run knows (`still_there()`): no read again failed for it, missed it or
  found it no longer selected, and none was seen ended (Codex round 3 and 7487854258 on #1424).
  The run was refused, or kept a VM as protected under `--strict`. A refused run released and
  wrote nothing; one that kept a VM may have released other addresses and cleared rows. The
  admin bot's `!retire` says that its VM is still there (#1404).
- 1: anything else: read the run's output. A termination may have been sent, and EC2 may have
  taken a call whose answer was lost, or taken it in part (Codex round 1 on #1424).

**`--spares-file`** (the admin bot's `!teardown` and `!retire`, #607): every entry of the scope
and region in `spares.json` at an address this run released, or whose `instance_id` it
terminated (#917), goes, written atomically: a spare
torn down, or an adopted one's entry once the row's VM is. Kept, `fleet.read_spares` would go
on offering a torn-down spare, and a later spare given its recycled address could be taken for
it. A file that can't be read or written is reported, with the entries to remove by hand, and
the run fails.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
import time
from collections.abc import Callable, Collection, Sequence
from typing import Any

from aws_common import (
    Ec2,
    Naming,
    Scope,
    add_tag_argument,
    column_snapshot,
    error_code,
    error_line,
    has_participant,
    instance_of,
    is_spare_name,
    not_participant,
    only_slugs,
    parse_roster,
    parse_tags,
    participants,
    read_roster,
    save_roster_changes,
    scope_label,
    scope_tags,
    slug_of,
    tags_of,
    write_spares,
)

LIVE_STATES = ("pending", "running", "stopping", "stopped")
#: An instance terminated, or on its way: EC2 lists one for an hour or so after.
ENDED_STATES = ("shutting-down", "terminated")
#: EC2's error for a VM whose termination protection it still enforces.
NOT_PERMITTED = "OperationNotPermitted"
#: `terminate`'s own refusal of a try alone: the VM's selection, protection or roster claims
#: changed.
CLAIMED = "Claimed"
#: The code that says no termination was sent and each VM read is still there (module doc, "The
#: exit code").
NOTHING_ENDED = 3
#: The most instance IDs one read again asks for (module doc, "Read again"): EC2's limit on an
#: `instance-id` filter's values could not be checked offline (#1404).
IDS_PER_READ = 100
#: How long a VM refused as protected is tried again (#378: enforced 157 s late on Oct 15).
RETRY_SECONDS = 300.0
#: The first wait between tries, doubled after each, up to the second.
RETRY_FIRST, RETRY_MAX = 5.0, 30.0


def plan(
    ec2: Any,
    tag: Scope,
    only: str | Sequence[str] | None = None,
    *,
    skipped: list[dict] | None = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    """(instances, addresses, protected instances) that carry every scope tag and a
    `participant` tag (with `--only`, one of those slugs, each looked up by its own tag).

    Protected instances (termination protection on) and the addresses associated with them are
    kept out of the first two lists: `terminate_instances` refuses the whole batch for one of
    them, and their Elastic IPs must stay (issue #207). A resource without a `participant` tag
    is never selected (docs/ADMIN.md §3.2), and neither is an address associated with anything
    this run does not terminate: another instance, or a network interface alone. In a default
    VPC, releasing it would silently disassociate it. Both go to `skipped`, when given, to be
    listed.
    """
    scope = scope_tags(tag)
    lookups = [{**scope, "participant": slug} for slug in only_slugs(only)] or [scope]
    found = [inst for tags in lookups for inst in ec2.find_instances(tags, LIVE_STATES)]
    out = [inst for inst in found if not has_participant(inst)]
    found = [inst for inst in found if has_participant(inst)]
    protected = [inst for inst in found if ec2.protection(inst["InstanceId"])[0]]
    kept = {inst["InstanceId"] for inst in protected}
    instances = [inst for inst in found if inst["InstanceId"] not in kept]
    going = {inst["InstanceId"] for inst in instances}
    addresses = []
    for addr in (a for tags in lookups for a in ec2.find_addresses(tags)):
        attached = addr.get("InstanceId")
        if attached in kept:
            continue  # stays with its protected VM, which is listed as `keep`
        # associated with a network interface alone, an address has no `InstanceId` but is not
        # free: in a default VPC, `ReleaseAddress` would silently disassociate it
        free = not (attached or addr.get("AssociationId") or addr.get("NetworkInterfaceId"))
        if has_participant(addr) and (free or attached in going):
            addresses.append(addr)
        else:
            out.append(addr)
    if skipped is not None:
        skipped.extend(out)
    return instances, addresses, protected


def ended_earlier(ec2: Any, tag: Scope, only: str | Sequence[str] | None = None) -> frozenset[str]:
    """The instances of the scope (with `--only`, of those slugs) that EC2 lists as terminated
    or on their way: an earlier run's whose wait failed, say, which left them in the roster and
    `spares.json` (#917: a VM without an Elastic IP has no address whose release clears them
    on the next run; Codex round 2 on #1327)."""
    scope = scope_tags(tag)
    lookups = [{**scope, "participant": slug} for slug in only_slugs(only)] or [scope]
    found = [inst for tags in lookups for inst in ec2.find_instances(tags, ENDED_STATES)]
    return frozenset(str(inst["InstanceId"]) for inst in found if has_participant(inst))


class Claims:
    """The roster at `path` (`--roster`) as it is now: which rows name each VM (`Naming`). Each
    `now()` reads the file again, a local one, and parses it again only when its bytes changed:
    one pass over the rows for a round of checks, however many VMs it has, and a row written
    during one try seen before the next (#1404, items 2 and 4)."""

    def __init__(self, path: str) -> None:
        self.path, self.naming = path, Naming([])
        self.data: bytes | None = None

    def now(self) -> Naming:
        """The roster's claims now; OSError or ValueError when it doesn't read."""
        with open(self.path, "rb") as f:
            data = f.read()
        if data != self.data:  # parsed whole first: a roster that fails is parsed again next time
            self.naming, self.data = Naming(parse_roster(data.decode("utf-8-sig"))), data
        return self.naming


class Pinned(Claims):
    """One read of the roster's claims, made once (`Claims.now`), for checks of several VMs
    against the same rows: after the question, every live VM at once (Codex round 4 on #1453)."""

    def __init__(self, claims: Claims) -> None:
        super().__init__(claims.path)
        self.error: OSError | ValueError | None = None
        try:
            self.naming = claims.now()
        except (OSError, ValueError) as exc:
            self.error = exc

    def now(self) -> Naming:
        if self.error is not None:
            raise self.error
        return self.naming


def handed_over(roster: Claims, found: Sequence[dict]) -> list[str]:
    """Why each spare among `found` whose VM a row of the roster names, by its `instance` or at
    an address EC2 shows on it, is not torn down as a spare: it was handed over by hand
    (ORGANIZERS §7.2), and is that row's VM, whose work its own teardown syncs first (Codex
    round 4 on #1311). A roster that doesn't read refuses every spare: it can't say whose."""
    spares = [i for i in found if is_spare_name(tags_of(i).get("participant", ""))]
    if not spares:
        return []
    try:
        naming = roster.now()
    except (OSError, ValueError) as exc:
        return [f"the roster doesn't read ({exc}), so no spare is torn down: fix {roster.path}"]
    return [
        f"{tags_of(i)['participant']} {i['InstanceId']} is {rows[0][0]}'s VM in the roster "
        "(handed over by hand, ORGANIZERS §7.2): never torn down as a spare; --handed-over, by "
        "hand, once its work is synced"
        for i in spares
        if (rows := naming.of(i))
    ]


def claimed_elsewhere(roster: Claims, selected: Sequence[str], found: Sequence[dict]) -> list[str]:
    """Why each VM among `found`, those this run would terminate, is not torn down when a row of
    the roster outside `selected` (its `--only`) names it, in one of the ways that `Naming`
    counts (module doc, "One VM, one row"; the case
    Codex found on #1311 at `2aa93bbf`). Every row is seen, two rows that hold one `ip` both
    (`Naming`). None without `--only`, which leaves no row out; a roster that doesn't read
    refuses the run. Which row to fix, by the VM's tag (`Naming.fix`), leads the advice (#1404,
    item 6; Codex rounds 1 and 2 on #1424)."""
    if not selected:
        return []
    try:
        naming = roster.now()
    except (OSError, ValueError) as exc:
        return [f"the roster doesn't read ({exc}), so nothing is torn down: fix {roster.path}"]
    return [
        f"{inst['InstanceId']} (participant {tags_of(inst).get('participant', '?')}) is named in "
        f"the roster by {by}, a row outside this run among them: never terminated then; "
        f"{naming.fix(inst)}; --handed-over, by hand, is for a VM whose other row's work was "
        "saved otherwise"
        for inst in found
        if (by := naming.outside(inst, selected))
    ]


def describe(
    instances: list[dict],
    addresses: list[dict],
    protected: Sequence[dict] = (),
    skipped: Sequence[dict] = (),
    roster: str | None = None,
) -> str:
    lines = []
    for inst in protected:
        t = tags_of(inst)
        # with `--roster`, which refuses first a VM another row names (#1404; review of #1424, N2),
        # its path quoted for a shell (Codex round 4 on #1453)
        lines.append(
            f"keep {inst['InstanceId']} {t.get('Name', '')}: termination protection is on "
            f"(protect.py --off --roster {shlex.quote(roster or 'roster.csv')} --only "
            f"{t.get('participant', '?')} first, if it is to go)"
        )
    for res in skipped:
        if "AllocationId" not in res:
            why = f"{not_participant(res)} (not a participant's VM or a spare)"
            lines.append(f"skip {res['InstanceId']} {tags_of(res).get('Name', '')}: {why}")
            continue
        where = res.get("InstanceId") or res.get("NetworkInterfaceId") or res.get("AssociationId")
        why = not_participant(res) or f"attached to {where}, which this run does not terminate"
        lines.append(f"skip {res['AllocationId']} {res.get('PublicIp', '')}: {why}")
    for inst in instances:
        t = tags_of(inst)
        lines.append(
            f"terminate {inst['InstanceId']} {t.get('Name', '')} ({inst['State']['Name']}, "
            f"participant {t.get('participant', '?')})"
        )
    for addr in addresses:
        lines.append(f"release {addr['AllocationId']} {addr.get('PublicIp', '')}")
    return "\n".join(lines) if lines else "nothing matches"


def terminate(
    ec2: Any,
    ids: list[str],
    *,
    log: Callable[[str], None],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    recheck: Callable[[list[str]], Callable[[str], str | None]] | None = None,
) -> dict[str, tuple[str, str]]:
    """Terminate `ids`, and return those EC2 never took: instance → (error code, error line).
    One call for all; when EC2 refuses it, one call per VM, and a VM refused as protected is
    tried again until `RETRY_SECONDS` have passed (module doc). For each round of tries alone,
    the first one included, `recheck` reads the round's VMs once and gives the check each try
    makes just before its own call: "" lets it go, a line refuses it (`CLAIMED`), and None says
    EC2 lists it as ended already, which is taken."""
    try:
        ec2.terminate(ids)
        return {}
    except Exception as exc:  # one protected VM refuses the whole call
        log(f"EC2 refused the call ({error_line(exc)}): one VM at a time")
    refused: dict[str, tuple[str, str]] = {}
    pending, pause, deadline = list(ids), RETRY_FIRST, clock() + RETRY_SECONDS
    while True:
        # read again for each round of single tries, the first one included (Codex rounds 2 and
        # 3 on #1372), and each VM checked just before its own call (#1404, item 2)
        check = recheck(pending) if recheck is not None else None
        again = []
        for iid in pending:
            why = check(iid) if check is not None else ""
            if why is None:  # ended already: a batch EC2 took in part (Codex round 4)
                refused.pop(iid, None)
                continue
            if why:
                refused[iid] = (CLAIMED, why)
                continue
            try:
                ec2.terminate([iid])
            except Exception as exc:  # botocore: this VM, not the others
                refused[iid] = (error_code(exc), error_line(exc))
                if refused[iid][0] == NOT_PERMITTED:
                    again.append(iid)
                continue
            refused.pop(iid, None)
        left = deadline - clock()
        if not again or left <= 0:
            return refused
        pause = min(pause, left)
        log(f"EC2 still refuses {', '.join(again)} as protected: trying again in {pause:.0f} s")
        sleep(pause)
        pending, pause = again, min(pause * 2, RETRY_MAX)


def teardown(
    ec2: Any,
    tag: Scope,
    *,
    only: str | Sequence[str] | None = None,
    dry_run: bool = False,
    yes: bool = False,
    strict: bool = False,
    confirm: Callable[[str], str] = input,
    log: Callable[[str], None] = print,
    sleep: Callable[[float], None] | None = None,  # time.sleep, looked up at the call
    clock: Callable[[], float] | None = None,  # time.monotonic, likewise
    roster: str | None = None,
    spares_file: str | None = None,
    region: str,  # spares.json's key, with the scope (#808: no default)
    handed_over_ok: bool = False,
) -> int:
    skipped: list[dict] = []
    try:
        instances, addresses, protected = plan(ec2, tag, only, skipped=skipped)
        # ended before this run, still recorded: forgotten with this run's (Codex, #1327)
        earlier = ended_earlier(ec2, tag, only) if roster or spares_file else frozenset()
    except Exception as exc:  # botocore: an expired credential, UnauthorizedOperation
        log(f"FAILED: the EC2 lookup: {error_line(exc)}")
        return 1  # no VM read: none known to be there (Codex round 1 on #1424)
    selected = only_slugs(only)
    # the roster's checks, which `--handed-over` lifts, and they alone (#1404, item 5)
    checks = Claims(roster) if roster and not handed_over_ok else None
    read = {str(i["InstanceId"]) for i in [*instances, *protected]}
    lost: set[str] = set()  # VMs a read again couldn't find, or couldn't read
    gone: set[str] = set()  # VMs a read again found ended

    def still_there() -> bool:
        """Whether each VM it read is known to be there, for `NOTHING_ENDED`: one read at all
        (a refusal with no VM found is 1: the review of #1453, N1), none lost to a read again
        (Codex round 3 on #1424), none seen ended since, by a read again or as ended before this
        run (Codex round 4, and 7487854258 on #1424)."""
        return bool(read) and not (lost or gone or earlier & read)

    # a spare a row names is that row's VM (#917; Codex round 4 on #1311): refused, unless
    # `--handed-over`, the deployer's own teardown of it (ORGANIZERS §7.2)
    # the VMs it would end alone: a protected one is kept anyway, and never refuses the rest
    # (Codex round 7 on #1311)
    if checks and (refused := handed_over(checks, instances)):
        for why in refused:
            log(f"refused: {why}")
        return NOTHING_ENDED if still_there() else 1

    # a protected participant's VM too, whose protection `!retire` lifts before its teardown;
    # never a protected spare, which every teardown keeps (Codex rounds 1 and 3 on #1372)
    watched = [i for i in protected if not is_spare_name(tags_of(i).get("participant", ""))]
    first = {str(i["InstanceId"]) for i in instances}  # read unprotected (#1404, item 3)
    by = " by --only" if selected else ""

    def read_again(ids: list[str]) -> tuple[Callable[..., str | None], dict[str, dict]]:
        """`ids` read again after a delay (the question, a try alone after a refused call;
        module doc, "Read again"): those IDs alone, live and ended together, their tags checked
        here; with what it found, by ID. Then the check of one of them, just before its own try:
        why it may not go now, "" when it may, or None when EC2 lists it as ended, taken as any
        ended VM (Codex rounds 2 to 4 on #1372; #1404, items 2 to 5). The protection of one read
        unprotected first is read there, then the roster, but with `roster=False` (the question:
        Codex round 4 on #1453). One it can't find, or can't read, goes into `lost`, one ended
        into `gone`. A chunk whose read fails refuses its own VMs alone, each other chunk's
        found as read (Codex 7567786858 on #1453; #1463, item 2)."""
        found: list[dict] = []
        failed: dict[str, str] = {}  # each VM of a chunk whose read failed → why
        for k in range(0, len(ids), IDS_PER_READ):
            chunk = ids[k : k + IDS_PER_READ]
            try:
                found += ec2.find_instances(scope_tags(tag), LIVE_STATES + ENDED_STATES, ids=chunk)
            except Exception as exc:  # botocore: refused, as the first read's failure is
                failed |= dict.fromkeys(chunk, f"the EC2 lookup again failed: {error_line(exc)}")
        lost.update(failed)
        ours = {
            str(i["InstanceId"]): i
            for i in found
            if has_participant(i) and (not selected or tags_of(i)["participant"] in selected)
        }

        def check(iid: str, roster: bool = True) -> str | None:
            if iid in failed:  # in `lost` already
                return failed[iid]
            inst = ours.get(iid)
            if inst is None:
                lost.add(iid)
                return f"{iid} no longer selected{by} (retagged, or gone): not ended"
            if inst["State"]["Name"] in ENDED_STATES:  # a call EC2 took in part (Codex round 4)
                gone.add(iid)
                return None
            try:  # protected by hand meanwhile (#1404, item 3)
                if iid in first and ec2.termination_protection(iid):
                    return f"{iid} protected since the first read: kept"
            except Exception as exc:  # botocore: refused, as the first read's failure is
                lost.add(iid)  # not known to be there: `InvalidInstanceID.NotFound` (Codex round 2)
                return f"the EC2 lookup again failed: {error_line(exc)}"
            # the roster read again, just before this VM's own try (#1404, item 2)
            why = (
                roster
                and checks
                and (handed_over(checks, [inst]) or claimed_elsewhere(checks, selected, [inst]))
            )
            return why[0] if why else ""

        return check, ours

    # a VM a row outside `--only` names too: the whole run, nothing changed (module doc); a
    # protected one too, whose protection `!retire` lifts before its teardown (Codex round 1)
    if checks and (refused := claimed_elsewhere(checks, selected, [*instances, *watched])):
        for why in refused:
            log(f"refused: {why}")
        log("nothing terminated, released or written")
        # an unreadable roster with no VM found: none is known to be there (Codex round 2), as
        # `still_there` says; one with protected spares alone read: each is (#1484, item 1)
        return NOTHING_ENDED if still_there() else 1
    # not refused: a stray is what the row's teardown is for too, and nothing else of the bot ends
    # one (`!retire` refuses its row, #564); but it may be another participant's (review of #1720).
    # First, since a plan shows the first 40 lines alone
    for inst in instances if checks and selected else []:
        iid, slug = inst["InstanceId"], tags_of(inst)["participant"]
        if (own := checks.naming.own.get(slug)) and not checks.naming.of(inst):
            log(f"check {iid}: this run ends it, tagged as {slug}'s, but no row names it, and "
                f"{slug}'s names {own}: a stray, or another participant's VM: find out which first "
                "(docs/ADMIN.md §3.3, 'A row with two VMs')")  # fmt: skip
    log(describe(instances, addresses, protected, skipped, roster))
    kept = bool(strict and protected and not dry_run)
    for inst in protected if kept else []:
        t = tags_of(inst)
        log(f"refused {inst['InstanceId']} {t.get('Name', '')} (participant "
            f"{t.get('participant', '?')}): EC2 still reads its termination protection as on "
            "(--strict: every VM selected must go)")  # fmt: skip
    if earlier:
        log(f"ended before this run: {', '.join(sorted(earlier))}; any record of them in the "
            "roster or spares.json goes")  # fmt: skip
    if not instances and not addresses:
        failed = not dry_run and not _forget_all(
            roster, spares_file, set(), earlier, tag, region, log
        )
        return (NOTHING_ENDED if still_there() else 1) if kept else 1 if failed else 0
    if dry_run:
        log("dry run: nothing changed")
        return 0
    if not yes:
        question = (
            f"Terminate {len(instances)} instance(s) and release {len(addresses)} "
            "address(es)? [y/N] "
        )
        answer = confirm(question)
        if answer.strip().lower() not in ("y", "yes"):
            log("aborted")
            return 2
        # the VMs and the roster read again: a row may have come to name one of them, or the VM
        # gone to another tag, while the question waited (Codex rounds 1 and 2 on #1372). Every
        # EC2 read first, then one read of the roster for every live one, just before the call
        # for all: none in between (Codex round 4 on #1453)
        asked = [str(inst["InstanceId"]) for inst in [*instances, *watched]]
        check, now = read_again(asked)
        why = [line for iid in asked if (line := check(iid, roster=False))]
        live = [now[i] for i in asked if i in now and now[i]["State"]["Name"] in LIVE_STATES]
        if checks:
            pinned = Pinned(checks)
            why += handed_over(pinned, live) + claimed_elsewhere(pinned, selected, live)
        if why:
            for line in why:
                log(f"refused: {line}")
            log("nothing terminated, released or written")
            # 3 says each VM is still there: not for one the read again lost (Codex round 3), nor
            # one EC2 lists as ended by then (Codex round 4)
            return NOTHING_ENDED if still_there() else 1
    ids = [inst["InstanceId"] for inst in instances]
    sleep, clock = sleep or time.sleep, clock or time.monotonic
    refused = terminate(ec2, ids, log=log, sleep=sleep, clock=clock,
                        recheck=lambda pending: read_again(pending)[0]) if ids else {}  # fmt: skip
    for inst in instances:
        if inst["InstanceId"] not in refused:
            continue
        code, line = refused[inst["InstanceId"]]
        t = tags_of(inst)
        why = (
            f"EC2 still refuses it as protected after {RETRY_SECONDS:.0f} s: its termination "
            "protection is on, or was lifted moments ago; check, then run teardown.py again"
            if code == NOT_PERMITTED
            else f"not tried again: {line}"
            if code == CLAIMED
            else f"EC2 refused it: {line}"
        )
        log(f"refused {inst['InstanceId']} {t.get('Name', '')} (participant "
            f"{t.get('participant', '?')}): {why}")  # fmt: skip
    going = [iid for iid in ids if iid not in refused]
    stays = set(refused)  # instances that may still be there: their addresses stay too
    if going:
        log(f"terminating {len(going)}; waiting")
        try:
            ec2.wait_terminated(going)
        except Exception as exc:  # botocore's WaiterError: they may still be shutting down
            log(f"FAILED: waiting for {', '.join(going)} to terminate: {error_line(exc)}")
            stays.update(going)
    failed = bool(stays)
    released: set[str] = set()
    done = set(going) - stays
    for addr in addresses:
        if addr.get("InstanceId") in stays:
            log(f"keep {addr['AllocationId']} {addr.get('PublicIp', '')}: its instance "
                f"{addr['InstanceId']} is not terminated; run teardown.py again")  # fmt: skip
            continue
        # read again just before its own release: one held since by anything but a VM this run
        # ended is kept, as `plan` would keep it now; EC2 may still change it between that read
        # and the release (Codex 7572014487 on #1453; #1463, item 1; Codex round 1 on #1471)
        aid, again = str(addr["AllocationId"]), ""
        try:  # that address alone, by an `allocation-id` filter (#1484, item 3)
            now = next((a for a in ec2.find_addresses(scope_tags(tag), ids=[aid])
                        if str(a.get("AllocationId")) == aid), None)  # fmt: skip
            why = held_since(now, done, selected)
        except Exception as exc:  # botocore: this address, not the others
            why = f"the address lookup again failed: {error_line(exc)}"
            again = "; run teardown.py again"
        if why:
            log(f"keep {aid} {addr.get('PublicIp', '')}: {why}: not released{again}")
            failed = True
            continue
        try:
            ec2.release_address(addr["AllocationId"])
        except Exception as exc:  # botocore: this address, not the others
            log(f"FAILED: release {addr['AllocationId']}: {error_line(exc)}")
            failed = True
            continue
        log(f"released {addr['AllocationId']}")
        released.add(str(addr.get("PublicIp") or ""))
    # the VMs terminated: a row or a spare named by its instance (#917) has none since. One whose
    # termination EC2 took is ended, even when the wait for it failed: it goes, irrevocably, and
    # a retry the next day would no longer find it (Codex round 3 on #1327); its Elastic IP
    # stays for that retry, which releases it
    ended, released = frozenset(going) | earlier | gone, released - {""}
    if not _forget_all(roster, spares_file, released, ended, tag, region, log):
        failed = True
    if not (failed or kept):
        return 0
    # nothing ended for sure only while no termination was sent: EC2 may take a call whose
    # answer is lost, or take one in part (Codex round 1 on #1424); nor once a VM it read was
    # seen ended (Codex 7487854258 on #1424)
    return NOTHING_ENDED if kept and not ids and still_there() else 1


def held_since(now: dict | None, ended: Collection[str], selected: Sequence[str]) -> str:
    """Why an address `plan` selected, read again just before its release (`now`: None when
    that read lists it no more), is kept, or "": it goes only while `plan` would still select
    it, free or on a VM this run ended (`ended`). In a default VPC, `ReleaseAddress`
    disassociates it from whatever holds it by then, an instance or a network interface alone,
    a VM outside the run included (#1463, item 1; the re-review 7572272601 on #1453)."""
    if (
        now is None
        or not has_participant(now)
        or (selected and tags_of(now)["participant"] not in selected)
    ):
        by = " by --only" if selected else ""
        return f"no longer selected{by} (retagged, or gone) since the first read"
    on = now.get("InstanceId")
    if on in ended:
        return ""
    where = on or now.get("NetworkInterfaceId") or now.get("AssociationId")
    return f"associated with {where} since the first read" if where else ""


def _forget_all(
    roster: str | None, spares_file: str | None, released: set[str], ended: frozenset[str],
    tag: Scope, region: str, log: Callable[[str], None],
) -> bool:  # fmt: skip
    """`forget` in the roster, `forget_spares` in `spares.json`, each where given: False when
    either fails."""
    ok = not roster or forget(roster, released, log, ended)
    prefix = f"{scope_label(tag)}/{region}/"
    return (not spares_file or forget_spares(spares_file, released, prefix, log, ended)) and ok


def forget_spares(
    path: str, released: set[str], prefix: str, log: Callable[[str], None],
    ended: frozenset[str] = frozenset(),
) -> bool:  # fmt: skip
    """Drop every entry of `spares.json` under `prefix` (the scope and region) whose
    `instance_id` this run terminated (`ended`, #917), or, for an entry from before #154
    without one, at an address it released (`--spares-file`, module doc). An entry with an
    `instance_id` never goes with an address: a stopped spare without an Elastic IP keeps the
    one it had, which AWS may give another VM, as an Elastic IP another teardown releases
    (Codex round 1 on #1327). False when the file can't be read or written: the entries to
    remove by hand are named. A file that doesn't exist has nothing to drop."""
    if not released and not ended:
        return True
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except FileNotFoundError:
        return True
    except (OSError, ValueError) as exc:
        log(f"FAILED: {path} ({exc}): remove by hand its entries at "
            f"{', '.join(sorted(released | ended))}, released or terminated")  # fmt: skip
        return False
    gone: dict[str, str] = {}
    for key, entry in data.items():
        if not key.startswith(prefix) or not isinstance(entry, dict):
            continue
        if iid := entry.get("instance_id"):
            if iid in ended:
                gone[key] = f"its instance {iid} terminated"
        elif entry.get("ip") in released:
            gone[key] = f"its address {entry['ip']} released"
    if not gone:
        return True
    for key, why in gone.items():
        log(f"spares.json: {key} removed ({why})")
        del data[key]
    try:
        write_spares(path, data)
    except OSError as exc:
        log(f"FAILED: {path} not written ({exc}): remove by hand {', '.join(gone)}")
        return False
    return True


def forget(
    path: str, released: set[str], log: Callable[[str], None],
    ended: frozenset[str] = frozenset(),
) -> bool:  # fmt: skip
    """Clear the roster's `ip` of every row at an address this run released, and the `instance`
    and `ip` of every row whose instance it terminated (`ended`, #917: a VM without an Elastic
    IP; `--roster`, module doc); its `host` stays. Only those columns are written, into the
    roster as it is now. False when the roster can't be read or written: the addresses and
    instances to clear by hand are named."""
    if not released and not ended:
        return True
    try:
        rows = read_roster(path, ips=False)  # its VMs are gone: two rows at one `ip` both cleared
    except (OSError, ValueError) as exc:
        log(f"FAILED: the roster ({exc}): clear by hand the ip of its rows at "
            f"{', '.join(sorted(released))}, released, and the instance and ip of its rows of "
            f"{', '.join(sorted(ended))}, terminated")  # fmt: skip
        return False
    before = column_snapshot(rows, ("ip", "instance"))
    expect = {}  # cleared only while the file still has it, as launch.py clears (Codex on #606)
    guard, refused = {}, []
    for row in participants(rows):
        if (iid := instance_of(row)) and iid in ended:
            log(f"roster: {slug_of(row)}'s instance {iid} and ip cleared (terminated; its host "
                "stays)")  # fmt: skip
            # both, whatever `ip` the file has by then, while it still names that instance; never
            # the instance alone, which would leave the row named by an address AWS reassigns
            # (Codex round 4 on #1327): "\0", which no cell holds, writes `ip` in every case
            guard[slug_of(row)] = {"instance": iid}
            before[slug_of(row)]["ip"] = "\0"
            row["instance"] = row["ip"] = ""
        elif row.get("ip") in released:
            log(f"roster: {slug_of(row)}'s ip {row['ip']} cleared (released; its host stays)")
            expect[slug_of(row)] = {"ip": row["ip"]}
            row["ip"] = ""
    saved = save_roster_changes(
        path, rows, before, script="teardown.py", expect=expect, guard=guard, refused=refused
    )
    for slug in refused:
        log(f"roster: {slug} left as it is: it names another instance by now")
    return saved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Terminate workshop VMs and release their IPs.",
        epilog=f"Exit codes: 0 done; 2 the question declined or a usage error, nothing changed; "
        f"{NOTHING_ENDED} no termination sent, at least one VM read and each still there (refused, "
        "or a VM kept under --strict); 1 anything else (the module doc's 'The exit code').",
    )
    add_tag_argument(parser)
    parser.add_argument("--region", required=True, help="the workshop's region")
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="SLUG",
        help="one participant or spare (the slug; repeatable)",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="a VM selected but still protected fails the run (exit codes below)",
    )
    parser.add_argument(
        "--roster",
        help="refuse a VM a row outside --only names (#917); clear the rows that named the VMs "
        "and addresses this run ends (#604, #917)",
    )
    parser.add_argument(
        "--spares-file",
        metavar="FILE",
        help="drop the spares.json entries at the addresses this run releases (#607)",
    )
    parser.add_argument(
        "--handed-over",
        action="store_true",
        help="with --roster: tear down a VM that a row outside --only names, a spare handed over "
        "by hand (ORGANIZERS §7.2) or a VM two rows name, once that row's work is saved "
        "otherwise; without it, the run is refused (#917). It lifts those checks alone (#1404). "
        "By hand only: the admin bot never passes it",
    )
    opts = parser.parse_args(argv)
    try:
        tag = parse_tags(opts.tag)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    return teardown(
        Ec2(opts.region), tag, only=opts.only, dry_run=opts.dry_run, yes=opts.yes,
        strict=opts.strict, roster=opts.roster, spares_file=opts.spares_file, region=opts.region,
        handed_over_ok=opts.handed_over,
    )  # fmt: skip


if __name__ == "__main__":
    raise SystemExit(main())
