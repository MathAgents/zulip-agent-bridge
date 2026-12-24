#!/usr/bin/env python3
"""`adopt_spare.py --roster roster.csv --slug <slug> --spare zab-spare-N --region R --tag K=V…`
(ORGANIZERS §7.2).

Gives a spare VM to a roster row that has no VM yet: a late joiner (PM on issue #36, Wed 21:20).
1. Reads the spare's entry `<workshop>/<region>/<spare>` in `workshop/admin/out/spares.json`
   (written by `launch.py`): its instance id, address and host-key fingerprints.
2. Checks in EC2 that the instance with the spare's tags is that instance, that its Elastic IP,
   for a spare launched before #917 that has one, is that address, that no roster row names it
   by its `instance` already (handed over by hand, ORGANIZERS §7.2), and that nothing carries
   the slug's tags yet; last, that the spare can be reached (#455), at the address EC2 shows
   for it now, which changes at each start for a spare without an Elastic IP (#917): the
   chain's next step, `scan_hosts.py`, connects to it, and a chain that
   fails after this script's retag (3. below) leaves the spare the row's, for a deployer to
   finish by hand. A `running` spare's port 22 must answer (`no_ssh`). A `stopped` one is
   started for the adoption (#715): the dry run says so (`STARTED`), and the apply starts it,
   then waits until it runs and its port 22 answers, `START_WAIT_S` at most, before anything
   else changes. Spares stop themselves when idle (`spare_idle_stop.py`), so no spare needs to
   be kept running for a late joiner. One `pending` or `stopping` is refused, with the wait it
   needs (`not_ready`), at plan time and again at the apply.
3. Retags the instance, its volumes and its Elastic IP, if it has one, as the participant's
   (`participant=<slug>`, `Name=ws-<slug>`), so that `launch.py` counts the VM as the row's and
   keeps its address, and `teardown.py --only <slug>` finds it. The request carries these two
   keys only: the spare has every scope tag already (its lookup requires them), and the admin
   server's role refuses a retag that names any other key, `workshop` included (ADMIN.md §5).
4. Writes the row's `host` (`ws-<slug>`), `ip` (its address now), `instance` (#917), `region`
   and `host_keys`, merged into the
   roster as it is now (only these columns). Another row without an `instance` that kept the
   spare's address, which
   EC2 gave the spare once it was released with that row's VM, has its `ip` cleared (#604), but
   only when its `host_keys` and the spare's share no fingerprint. One that shares one was given
   the spare by hand (ORGANIZERS §7.2, "A broken VM"), and so is refused at step 2, as is a row that
   can't be told apart (no fingerprints on either side).
5. Marks the entry in `spares.json` as adopted, so it is never handed over twice.

**The spare's own idle stop is held first** (#715; Codex round 2 on #729). A spare powers itself
off once idle (`spare_idle_stop.py`), and nothing of the hand-over connects to it before the
chain's `push_config.py`, whose hold then covers it: a spare at the end of its idle minutes could
stop after the retag, which can't be undone, and before that hold. So the apply, before the
retag (and after a stopped spare's start), writes the idle-stop hold
(`admin_common.IDLE_HOLD_ON_CMD`, an hour ahead) over SSH as ubuntu, its host key pinned to a
fingerprint `spares.json`'s `host_keys` has (`spare_idle_stop.pinned`), once the VM's own record
is read (below); `push_config.py` removes
it at its end. Then it stops idle stop's timer, and a tick under way, which may have read its
facts before the hold (`HOLD_CHECK_CMD`); `push_config.py`'s idle-stop step gives the VM the
row's, or none, and a reboot starts the timer again. One whose key can't be pinned is refused,
nothing changed, and so is one whose system is `stopping` by then: its idle stop powered it off
before the hold. When the hold's SSH fails, or the retag after it, the command may have paused
the idle stop of what is still a spare: its timer is started again, best effort (`RESUME_CMD`,
over the pinned SSH), and the refusal says whether it was.

**The VM's own record is read before that hold** (#1488; `check_record`), over the same pinned SSH:
`/etc/zab-participant.json` and the hostname, as `spare_idle_stop.py` and `push_config.py` read
them. A hand-over by hand (ORGANIZERS §7.2, "A broken VM") may be in a deployer's copy of the roster
alone, so that every check above passes for a participant's VM. Unless the record names the spare
and no participant, and the hostname is the spare's, the hand-over is refused, with nothing held,
retagged or written; so is a record that can't be read. A stopped spare is started first, since
only a running VM can be asked, and a refusal leaves it running, for its idle stop, if it has one,
to stop: the VM may be a participant's, which is not this script's to stop. A spare without
`host_keys` can't be asked over a pinned connection, and is refused at plan time. A hand-over by
hand cut before its step 4, which rewrites the record, still reads as the spare's.

`--dry-run` reads EC2, tries a running spare's port 22, and changes nothing. The VM itself is
handed
over afterwards by `push_config.py --adopt-spare <slug>` (owner record, hostname, git identity);
ORGANIZERS §7.2 has the whole sequence. `launch.py --spares N` launches every missing
`zab-spare-1` … `zab-spare-N`, the adopted one included, so it is not a total count: run
`launch.py` without `--spares` afterwards unless a replacement for the adopted spare is wanted.

Needs the region's credential (`AWS_PROFILE`) and boto3, and the fleet's SSH key: `uv run --with
boto3 python workshop/aws/adopt_spare.py …`.

**`--retag`**, in place of `--spare` (#1522; the admin bot's `!roster retag`, ADMIN §3.3), is step
3 alone, for the VM that the row names already and whose tags say something else: a login from
before slugs, say. `protect.py`, `teardown.py` and the waker know a row's VM by its `participant`
tag. The VM is the one of the row's `instance`; for a row without one (launched before #917), the
one at its `ip`, only if its `host` names that VM's present tag (`row_vm`). It fails closed: a VM
that these checks (`retag_plan`) don't show to be that row's alone is refused, with what to do. It
writes neither file (`scan_hosts.py --rekey` records an `instance`), connects to nothing and starts
nothing. Its dry run writes the changes it shows to `--changes FILE`, and the apply, which reads
everything again, tags nothing unless it finds the same ones.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import re
import shlex
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "admin"))

from admin_common import (
    IDLE_HOLD_ON_CMD,
    Runner,
    approved,
    first_line,
    save_changes,
    ssh_argv,
    subprocess_runner,
)
from aws_common import (
    Ec2,
    Naming,
    Scope,
    Vms,
    add_tag_argument,
    either_rows,
    error_line,
    fingerprint_holder,
    has_participant,
    has_tags,
    host_tag,
    instance_ips,
    instance_of,
    is_spare_name,
    merge_roster_changes,
    not_participant,
    owner_problem,
    parse_tags,
    reachable_at,
    read_roster,
    scope_label,
    scope_tags,
    scope_text,
    slug_of,
    ssh_answers,
    stale_ip_rows,
    tag_named,
    tags_of,
    wait_for_ssh,
    write_spares,
)
from launch import SPARES_FILE, lookup_tags, participant_tags
from power import EC2_CONFIG
from push_config import OWNER_CMD, parse_owner
from spare_idle_stop import pinned

STATES = ("pending", "running", "stopping", "stopped")
#: How long the check waits for the spare's port 22 (`wait_for_ssh`): a spare that has just
#: started may need a few more seconds.
SSH_WAIT_S = 10.0
#: A fixed literal: the hold; then idle stop's timer and a tick under way stopped (`systemctl
#: stop` waits for it, and ends one that read its facts before the hold, Codex round 3 on #729),
#: until a boot or `push_config.py`'s idle-stop step starts it again; then the system's state,
#: which is `stopping` once a power-off has begun, so that a hold come too late is seen before
#: the retag (review of #728). Units that aren't there, and the state's own exit code (non-zero
#: for `degraded`, as many VMs are), decide nothing.
QUIESCE = "sudo systemctl stop zab-idle-stop.timer zab-idle-stop.service 2>/dev/null"
HOLD_CHECK_CMD = (
    f"{IDLE_HOLD_ON_CMD} && {{ {QUIESCE}; true; }} && {{ systemctl is-system-running || true; }}"
)
#: A stopped spare started for the adoption (#715): how long the apply waits, from the start
#: request, until it runs and its port 22 answers, and how often it looks. A stopped fleet VM
#: runs and answers within a minute or two.
START_WAIT_S, START_POLL_S = 300.0, 5.0

#: The only tag keys the retag sends (docs/ADMIN.md §3.2, §5): IAM checks every key in a
#: `CreateTags` request, changed or not, against `aws:TagKeys`.
RETAG_KEYS = ("Name", "participant")
NOTHING = 3  # `--retag`'s dry run with every tag right already: `zab.admin.actions.NOTHING`


#: What a refusal quotes of the VM's own record (`check_record`): a slug or a spare's name, or a
#: hostname made of one; anything else is only said to be something else.
NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
#: The most that `OWNER_CMD` prints on a VM of ours, many times over: longer is no record.
RECORD_MAX = 4096


class AdoptError(Exception):
    """A check failed: nothing was changed."""


def not_ready(spare: str, state: str) -> str:
    """Why a spare `pending` or `stopping` is refused (#455, #715): one line, with the wait it
    needs, which ORGANIZERS §3.7 quotes. A stopped spare is started instead (`STARTED`)."""
    if state == "stopping":
        return (
            f"{spare} is stopping: request again in a minute or two, once it has stopped "
            "(this plan then starts it)"
        )
    if state == "pending":
        return f"{spare} is starting (pending): request again in a minute"
    return f"{spare} is {state}, neither running nor stopped: check it in EC2"


def started(spare: str) -> str:
    """The dry run's line for a stopped spare (#715), which the plan shows."""
    return f"{spare}: stopped, started for the adoption"


def left_up(spare: str) -> str:
    """What a refusal after this run's own start of a stopped spare adds (#1488): a VM handed
    over by hand may have no idle stop to stop it again."""
    return f"; this run started it: `!stop {spare}` if you don't request again"


def no_ssh(spare: str, ip: str) -> str:
    """Why a running spare whose port 22 doesn't answer is refused (#455)."""
    return (
        f"{spare} is running, but its SSH ({ip}:22) doesn't answer yet: request again in a minute"
    )


def load_spares(path: pathlib.Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise AdoptError(
            f"{path} not found: copy workshop/admin/out/ from launch.py's machine"
        ) from None
    except ValueError as exc:
        raise AdoptError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise AdoptError(f"{path} is not a JSON object")
    return data


def volume_ids(instance: Mapping[str, Any]) -> list[str]:
    """The EBS volumes on an instance."""
    return [
        m["Ebs"]["VolumeId"]
        for m in instance.get("BlockDeviceMappings", [])
        if isinstance(m.get("Ebs"), dict) and m["Ebs"].get("VolumeId")
    ]


def plan(
    rows: list[dict[str, str]],
    spares: dict[str, Any],
    ec2: Any,
    *,
    slug: str,
    spare: str,
    region: str,
    workshop: Scope,
    force: bool = False,
) -> dict[str, Any]:
    """Every check (raises AdoptError); what to change."""
    row = next((r for r in rows if slug_of(r) == slug), None)
    if row is None:
        raise AdoptError(f"no row {slug!r} in the roster: add the participant's row first")
    if (row.get("host") or row.get("ip") or instance_of(row)) and not force:
        raise AdoptError(
            f"{slug} already has a VM (host {row.get('host') or '-'}, ip {row.get('ip') or '-'}, "
            f"instance {instance_of(row) or '-'}); a broken VM is replaced as in ORGANIZERS "
            "§7.2, 'A broken VM'"
        )
    if why := either_rows(rows).get(slug):  # as `launch.py`, and with `--force` too (#1760)
        raise AdoptError(why)
    key = f"{scope_label(workshop)}/{region}/{spare}"
    entry = spares.get(key)
    if not isinstance(entry, dict):
        known = ", ".join(sorted(k for k in spares if not spares[k].get("adopted_by"))) or "none"
        raise AdoptError(f"no spare {key} in spares.json (available: {known})")
    if entry.get("adopted_by"):
        raise AdoptError(f"{key} was already given to {entry['adopted_by']}")
    instance_id, ip = entry.get("instance_id") or "", entry.get("ip") or ""
    if not instance_id:  # the address may be missing: a stopped spare's (#1406)
        raise AdoptError(f"{key} has no instance id in spares.json: rerun launch.py")
    # never the admin server, even tagged as this spare by mistake (docs/ADMIN.md §3.2)
    found = ec2.find_instances(lookup_tags(spare, workshop), STATES)
    found = [i for i in found if has_participant(i)]
    if [i["InstanceId"] for i in found] != [instance_id]:
        ids = ", ".join(i["InstanceId"] for i in found) or "none"
        raise AdoptError(f"EC2 has {ids} tagged {spare}, spares.json {instance_id}")
    instance = found[0]
    taken = ec2.find_instances(lookup_tags(slug, workshop), STATES) + ec2.find_addresses(
        lookup_tags(slug, workshop)
    )
    if taken:
        what = ", ".join(r.get("InstanceId") or r.get("AllocationId", "?") for r in taken)
        raise AdoptError(f"resources are already tagged participant={slug}: {what}")
    attached = [
        a for a in ec2.find_addresses(lookup_tags(spare, workshop))
        if a.get("InstanceId") == instance_id
    ]  # fmt: skip
    addresses = [a for a in attached if has_participant(a)]
    # a spare launched before #917 has its Elastic IP, recorded; one since has none (#917)
    if attached and [a.get("PublicIp") for a in addresses] != [ip]:
        got = ", ".join(str(a.get("PublicIp")) for a in addresses) or "none"
        raise AdoptError(f"{spare}'s Elastic IP is {got}, spares.json says {ip or 'none'}")
    if owner := next((r for r in rows if instance_of(r) == instance_id), None):
        raise AdoptError(  # #917: ORGANIZERS §7.2's hand-over by hand names the instance
            f"{slug_of(owner)} names {spare}'s instance {instance_id}: {spare} was handed over "
            f"to {slug_of(owner)} by hand. Choose another spare, and mark this one adopted_by "
            f"{slug_of(owner)} in spares.json"
        )
    state = (instance.get("State") or {}).get("Name") or "in an unknown state"
    if state not in ("running", "stopped"):
        raise AdoptError(not_ready(spare, state))
    # where it answers now: its Elastic IP, as DescribeAddresses shows it on it above, since
    # DescribeInstances may not show it yet (#1405); else AWS's, at its latest start; never the
    # address recorded alone, which AWS may have given another (Codex, #1327)
    now = ip if addresses else reachable_at(instance, ip)
    if state == "running" and not now:
        raise AdoptError(f"{spare} is running with no public address: check it in EC2")
    # the address the row takes (a stopped spare's own after its start, in `main`), which a row
    # launched before may hold still (#604; Codex round 2 on #1327)
    holders = stale_holders(rows, slug, spare, now, entry.get("host_keys") or "")
    # a spare launched before #917 whose Elastic IP is gone: a row it was handed to by hand may
    # still hold the address recorded, with the spare's fingerprints, which no check at its
    # address now would see. Refused unless that row is stale for certain, and never cleared:
    # the address isn't the one the new row takes (Codex round 7 on #1327)
    if ip != now:
        for other in stale_ip_rows(rows, slug, ip):
            refuse_handed_over(other, spare, ip, entry.get("host_keys") or "")
    # and a row that holds the spare's fingerprints, at whatever address, was handed it by hand
    # (ORGANIZERS §7.2), maybe before #917 at an Elastic IP the spare has lost since, which no
    # check at an address sees once spares.json records another (Codex round 8 on #1327)
    if holder := fingerprint_holder(rows, slug, entry.get("host_keys") or ""):
        raise AdoptError(
            f"{holder} holds {spare}'s host keys: {spare} was handed over to {holder} by hand "
            f"(ORGANIZERS §7.2, 'A broken VM'). Choose another spare, and mark this one "
            f"adopted_by {holder} in spares.json"
        )
    if not (entry.get("host_keys") or "").split():
        raise AdoptError(  # #1488: no connection to pin, so its own record can't be asked
            f"{spare} has no host_keys in spares.json, so its own record can't be checked before "
            "the hand-over: choose another spare"
        )
    if state == "running" and not wait_for_ssh(now, timeout_s=SSH_WAIT_S):
        raise AdoptError(no_ssh(spare, now))
    volumes = volume_ids(instance)
    return {
        "key": key,
        "instance_id": instance_id,
        "start": state == "stopped",  # started for the adoption, before the retag (#715)
        "resources": [instance_id, *volumes, *(a["AllocationId"] for a in addresses)],
        "tags": {k: v for k, v in participant_tags(slug, workshop).items() if k in RETAG_KEYS},
        "row": {
            "host": f"ws-{slug}",
            "ip": now,  # a stopped spare's, once its start for the adoption has given it one
            "instance": instance_id,  # #917
            "region": region,
            "host_keys": entry.get("host_keys") or "",
        },
        "was": tags_of(instance).get("Name", ""),
        # EC2 shows the address on the spare, and the row's host keys aren't the spare's: it
        # kept an address released with its own VM, which EC2 gave the spare (#604)
        "stale": holders,
        "stale_ip": now,
        "elastic": bool(addresses),
    }


def check_record(spare: str, ip: str, known_hosts: str, runner: Runner) -> None:
    """AdoptError unless the VM's own record says that it is still the spare `spare` (module
    doc; #1488). What the VM answers reaches no shell, and only a name is quoted."""

    def named(text: str) -> str:
        return text if NAME_RE.fullmatch(text) else "something else" if text else "nobody"

    end = "nothing held, retagged or written"
    res = runner(ssh_argv(ip, OWNER_CMD, known_hosts=known_hosts), timeout_s=60)
    if not res.ok:
        detail = first_line(res.stderr) or f"exit {res.exit_code}"
        raise AdoptError(
            f"{spare}'s own record could not be read (ssh: {detail}): {end}; request again in a "
            "minute"
        )
    try:
        if len(res.stdout) > RECORD_MAX:
            raise ValueError(f"owner check: more than {RECORD_MAX} characters")
        owner = parse_owner(res.stdout)
    except (ValueError, RecursionError) as exc:
        why = str(exc) if isinstance(exc, ValueError) else "owner check: not a record"
        raise AdoptError(
            f"{spare}'s own record can't be told ({why}): {end}. Choose another spare, and tell "
            "a deployer"
        ) from None
    if owner.slug:
        raise AdoptError(
            f"{spare}'s own record says it is {named(owner.slug)}'s VM (hostname "
            f"{named(owner.hostname)}), as after a hand-over by hand (ORGANIZERS §7.2, 'A broken "
            f"VM'): {end}. Choose another spare, and tell a deployer"
        )
    if owner.spare != spare or owner.hostname != f"ws-{spare}":
        raise AdoptError(
            f"{spare}'s own record names {named(owner.spare)} (hostname {named(owner.hostname)}), "
            f"not the spare {spare}: {end}. Choose another spare, and tell a deployer"
        )


def row_vm(
    row: dict[str, str], live: list[dict[str, Any]], where: str
) -> tuple[dict[str, Any], str]:
    """The one of `live`, the scope's live VMs (`where`, for the texts), that `--retag` takes as
    `row`'s, and by which of its cells; AdoptError when they show none. A row with an `instance`
    has that VM alone, never the one at its `ip`, whatever is wrong with the `instance`. One
    without has the one VM that EC2 shows at its `ip` now, which no other row holds (`read_roster`
    refuses such a roster), and only if its `host` names that VM's present tag, or the tag is the
    row's slug already: never the address alone. It is the test by which `scan_hosts.py --rekey`
    records the `instance` (`owner_problem`)."""
    slug, iid, ip = slug_of(row), instance_of(row), row.get("ip") or ""
    if iid:
        if (inst := Vms(live).of(iid, "")) is None:
            raise AdoptError(
                f"{slug}'s VM {iid} is no live VM {where}: it was terminated, or it lacks one of "
                "these tags, which no command adds: a deployer checks it in EC2"
            )
        return dict(inst), "found by the row's instance"
    if not ip:
        raise AdoptError(f"{slug}'s row names no VM: it has no instance and no ip")
    at = [i for i in live if ip in instance_ips(i)]
    if len(at) != 1:
        shown = ", ".join(i["InstanceId"] for i in at) or "no live VM"
        raise AdoptError(
            f"{slug}'s row has no instance, and EC2 shows its ip {ip} on {shown} {where}: a "
            f"deployer checks which VM is {slug}'s"
        )
    tag = tags_of(at[0]).get("participant", "")
    if owner_problem(slug, at[0], host=row.get("host") or ""):
        raise AdoptError(
            f"{slug}'s row has no instance, and its host ({row.get('host') or 'empty'}) doesn't "
            f"name the tag of the VM {at[0]['InstanceId']} at its ip, participant={tag}: a "
            "deployer checks whose VM it is"
        )
    by = "ip, and its tag is the row's" if tag == slug else "ip and host"
    return at[0], f"found by the row's {by}: the row has no instance"


def retag_plan(
    rows: list[dict[str, str]],
    spares: dict[str, Any],
    ec2: Any,
    *,
    slug: str,
    region: str,
    workshop: Scope,
) -> tuple[dict[str, dict[str, str]], str]:
    """`--retag`'s checks (raises AdoptError): the present tags of each resource to look at, the
    VM's volumes and Elastic IP first, in the order of their IDs, since EC2 promises none and a
    plan is hashed on the text (Codex on #1720), and the VM last; and how the VM was found. It is
    `row_vm`'s, live, with every scope tag, and:

    - it has a `participant` tag and no `zab-admin` tag (`not_participant`);
    - no other row names it (`Naming`), nor an entry of `spares.json`, but one this row adopted;
    - no other live VM has the row's tag: a teardown would end both. Nor the tag that the row's own
      `host` records: then its `instance` may name the wrong VM, or it has two;
    - no other row's `host` records the tag to give (a login, from before slugs, that is this
      row's slug), for a VM tagged so may be that row's, before the retag and after it (Codex on
      #1720). Checked before any write, so that it never stops the retry of a run cut short;
    - nothing on it is tagged as another row's, with its slug or the tag its `host` records, nor
      as a spare's, for then the tag may be what is right, and the row what is wrong. Tags are
      compared as whoever set them by hand meant them, in any case and without the spaces around
      them;
    - every volume on it is on it alone;
    - every volume and Elastic IP on it has the scope tags, without which the role may not tag it
      (ADMIN §5), and no `zab-admin` tag, in any case, with which it may not either (its
      `DenyServer`), and `teardown.py` leaves an address alone: never left out in silence (Codex on
      #1720)."""
    row = next((r for r in rows if slug_of(r) == slug), None)
    if row is None:
        raise AdoptError(f"no row {slug!r} in the roster")
    if (row.get("region") or region) != region:
        raise AdoptError(f"{slug}'s VM is in {row['region']}, not {region}")
    scope = scope_tags(workshop)
    live = ec2.find_instances(scope, STATES)
    inst, how = row_vm(row, live, f"in {region} with {scope_text(workshop)}")
    iid = inst["InstanceId"]
    if why := not_participant(inst):
        raise AdoptError(
            f"{slug}'s VM {iid} has {why}: only a participant's VM or a spare is ever tagged "
            "here: a deployer checks in EC2 what it is"
        )
    naming = Naming(rows)
    if by := naming.outside(inst, [slug]):
        raise AdoptError(f"{iid} is named in the roster by {by}: {naming.fix(inst)}")
    for key, entry in spares.items():
        ids = (str(entry.get("instance_id") or ""), str(entry.get("ip") or ""))
        if entry.get("adopted_by") != slug and Vms([inst]).of(*ids):
            raise AdoptError(
                f"{iid} is the spare {key} of spares.json, which isn't marked adopted_by {slug}: "
                "a deployer checks whose VM it is (ORGANIZERS §7.2)"
            )

    if twins := [i for i in live if i["InstanceId"] != iid and tag_named(i) == slug]:
        shown = ", ".join(
            f"{i['InstanceId']} (participant={tags_of(i)['participant']!r})" for i in twins
        )
        raise AdoptError(
            f"{shown} is tagged as {slug}'s too: a deployer checks which VM is {slug}'s before "
            "either is retagged or ended (docs/ADMIN.md §3.3, 'A row with two VMs')"
        )
    if not (vids := volume_ids(inst)):
        raise AdoptError(f"EC2 shows no volume on {iid} yet: request again in a minute")
    on = {v["VolumeId"]: v for v in ec2.volumes(vids)}
    for vid, volume in on.items():
        if (where := {a["InstanceId"] for a in volume.get("Attachments", [])}) != {iid}:
            raise AdoptError(
                f"EC2 shows {vid} on {', '.join(sorted(where)) or 'no VM'}, not on {iid} alone: a "
                "deployer checks whose it is"
            )
    on |= {a["AllocationId"]: a for a in ec2.addresses_on(iid)}
    server = (r for r, have in on.items() if "zab-admin" in map(str.lower, tags_of(have)))
    if server := sorted(server):
        raise AdoptError(
            f"{', '.join(server)}, on {iid}, is tagged zab-admin, as only the admin server's own "
            "are: its role may not tag it: a deployer checks whose it is"
        )
    if lacking := sorted(r for r in {*vids, *on} if not has_tags(on.get(r, {}), scope)):
        raise AdoptError(
            f"{', '.join(lacking)}, on {iid}, lacks one of {scope_text(workshop)}: the admin "
            "server's role may tag only what has them (docs/ADMIN.md §5): the account owner adds it"
        )
    there = {rid: on[rid] for rid in sorted(on)} | {iid: inst}
    others = {  # each tag that says another row's, and whose
        tag: slug_of(r)
        for r in rows
        if slug_of(r) not in ("", slug)
        for tag in (host_tag(r), slug_of(r))  # in any case: the retag writes the slug
        if tag
    }
    if slug in others:
        raise AdoptError(
            f"{others[slug]}'s host records participant={slug} too, the tag to give: the row of "
            f"{slug} or of {others[slug]} may name the wrong VM: a deployer checks both"
        )
    for rid in reversed(there):  # the VM's own tag first
        name = tag_named(there[rid])
        if name in others:
            raise AdoptError(
                f"{rid} is tagged participant={name}, another row's: the row of {slug} or of "
                f"{others[name]} may name the wrong VM: a deployer checks both"
            )
        if is_spare_name(name):
            raise AdoptError(
                f"{rid} is tagged participant={name}: a spare handed over by hand keeps that tag "
                "(ORGANIZERS §7.2)"
            )
    mine = host_tag(row)
    alike = [i["InstanceId"] for i in live if i["InstanceId"] != iid and tag_named(i) == mine]
    if mine and alike:
        raise AdoptError(
            f"{', '.join(alike)} has the tag that {slug}'s own host records, participant={mine}: "
            f"the row may name the wrong VM: a deployer checks which one is {slug}'s"
        )
    return {rid: tags_of(resource) for rid, resource in there.items()}, how


def retag(
    roster: str, spares_file: pathlib.Path, ec2: Any, dry_run: bool, changes: str, **row: Any
) -> int:
    """`--retag` (module doc), its exit code. The volumes and the address are tagged before the
    VM: until the VM itself is, nothing finds it by its new tag, and the same command finishes a
    run cut short. `changes`: the plan's file of what was approved, as `roster_sync.py`'s, so
    that nothing attached or changed since the recheck is tagged unseen (Codex on #1720)."""
    # a workshop that never launched a spare has no such file
    spares = load_spares(spares_file) if spares_file.exists() else {}
    rows = read_roster(roster)
    try:
        there, how = retag_plan(rows, spares, ec2, **row)
    except (AdoptError, ValueError):
        raise
    except Exception as exc:  # botocore: an expired credential, UnauthorizedOperation
        raise AdoptError(f"the EC2 lookup failed: {error_line(exc)}") from None
    slug, iid = row["slug"], list(there)[-1]
    want = {"participant": slug, "Name": f"ws-{slug}"}
    wrong = {
        rid: ", ".join(f"{k}={have.get(k)!r} → {v}" for k, v in want.items() if have.get(k) != v)
        for rid, have in there.items()
    }
    wrong = {rid: change for rid, change in wrong.items() if change}
    shown = "\n".join(
        [f"{slug}'s VM {iid}: {how}", *(f"tag {rid}: {change}" for rid, change in wrong.items())]
    )
    print(shown)
    if not wrong:
        tags = ", ".join(f"{k}={v}" for k, v in want.items())
        print(f"{', '.join(there)}: tagged {tags} already: nothing to change")
        return NOTHING if dry_run else 0
    try:
        if dry_run:
            save_changes(changes, shown)
        elif approved(changes) != shown:
            raise AdoptError(
                "the row, its VM or the tags changed since the plan was last checked, so these "
                f"are not the approved changes: request !roster retag {slug} again"
            )
    except OSError as exc:
        raise AdoptError(f"the approved changes: {exc.strerror}; nothing tagged") from None
    if dry_run:
        print("(dry run: nothing changed)")
        return 0
    for batch in ([rid for rid in wrong if rid != iid], [rid for rid in wrong if rid == iid]):
        try:
            if batch:
                ec2.create_tags(batch, want)
                print(f"tagged {', '.join(batch)}")
        except Exception as exc:  # botocore
            print(
                f"FAILED: {', '.join(batch)} not tagged ({error_line(exc)}): request it again, "
                "which tags what is left",
                file=sys.stderr,
            )
            return 1
    return 0


def hold_spare(spare: str, ip: str, printed: str, runner: Runner) -> str:
    """The VM's own record read (`check_record`), then the spare's idle stop held, before its
    retag (module doc; Codex round 2 on #729): what to print, or AdoptError. `printed`: its
    `host_keys` in spares.json."""
    with tempfile.TemporaryDirectory(prefix="zab-adopt-kh-") as folder:
        known_hosts, why = pinned(ip, printed, runner, folder)
        if why:  # nothing reached the VM
            raise AdoptError(
                f"{spare}'s idle stop could not be held for the hand-over ({why}): nothing held, "
                "retagged or written; request again in a minute"
            )
        check_record(spare, ip, known_hosts, runner)  # before anything changes on it (#1488)
        res = runner(ssh_argv(ip, HOLD_CHECK_CMD, known_hosts=known_hosts), timeout_s=60)
    said = res.stdout.split()
    if res.ok and said and said[-1] == "stopping":  # a hold too late (review of #728)
        raise AdoptError(
            f"{spare} is shutting down: its idle stop powered it off just now, and its next boot "
            "starts it again; nothing else changed: request again in a minute or two"
        )
    if not res.ok:  # the command may have run, its idle stop paused: resumed (review of #729)
        detail = first_line(res.stderr) or first_line(res.stdout) or f"exit {res.exit_code}"
        raise AdoptError(
            f"{spare}'s idle stop could not be held for the hand-over (ssh: {detail}); "
            f"{resume_idle_stop(ip, printed, runner)}: request again in a minute"
        )
    return (
        f"{spare}: its own record says it is the spare still\n"
        f"{spare}: its idle stop held for the hand-over (push_config.py releases it)"
    )


#: A fixed literal: idle stop's timer started again, on a spare whose hand-over stopped after
#: `HOLD_CHECK_CMD` paused it (review of #729); the hold expires by itself within the hour.
RESUME_CMD = "sudo systemctl start zab-idle-stop.timer"


def resume_idle_stop(ip: str, printed: str, runner: Runner) -> str:
    """Best effort, over SSH as ubuntu, the key pinned again: start the spare's idle-stop timer,
    which `HOLD_CHECK_CMD` may have stopped, so that a spare whose hand-over failed doesn't run
    on with none. What happened, for the refusal's text; never an exception."""
    try:
        with tempfile.TemporaryDirectory(prefix="zab-adopt-kh-") as folder:
            known_hosts, why = pinned(ip, printed, runner, folder)
            if not why:
                res = runner(ssh_argv(ip, RESUME_CMD, known_hosts=known_hosts), timeout_s=60)
                if res.ok:
                    return "its idle stop may have been paused, and was started again"
                why = first_line(res.stderr) or first_line(res.stdout) or f"exit {res.exit_code}"
    except Exception as exc:  # a refusal must still be said
        why = f"{type(exc).__name__}: {exc}"
    return (
        f"its idle stop may be paused, and could not be started again ({why}): "
        f"`ssh -F /dev/null -o UserKnownHostsFile=/dev/null -o GlobalKnownHostsFile=/dev/null "
        f"ubuntu@{ip} {RESUME_CMD}` starts it (ssh asks about the host key: answer as in "
        "ORGANIZERS §7.2, step 0), or the spare's next `!start`"
    )


def start_spare(
    ec2: Any,
    spare: str,
    instance_id: str,
    ip: str,
    workshop: Scope,
    *,
    answers: Callable[[str], bool] = ssh_answers,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Start a stopped spare for its adoption (#715), then wait until EC2 shows it `running` and
    its port 22 answers, at the address each lookup shows (#917: AWS assigns another at each start
    to a spare without an Elastic IP; `ip`, the one recorded, only while EC2 lists it on the spare,
    an Elastic IP: `aws_common.reachable_at`, Codex on #1327); that address, or AdoptError, which
    says what to do, and how to stop it (`left_up`), when it doesn't get there. Nothing else has
    changed yet: the spare is still the spare, and its own idle stop, if it has one, stops it again
    when idle. **The bound** (Codex round 1 on #731): `START_WAIT_S` from before the start request,
    the request included; the rounds stop at the deadline, and each lookup asks for no page past
    it. Every EC2 request gives up within about a minute (`main`'s client, `power.EC2_CONFIG`: two
    tries, each at most 10 s to connect and 20 s to read), so the whole wait takes at most
    `START_WAIT_S` plus one such request and one 5 s try of port 22."""
    deadline = clock() + START_WAIT_S
    try:
        ec2.start([instance_id])
    except Exception as exc:  # botocore: IncorrectInstanceState (stopping meanwhile), a credential
        raise AdoptError(f"{spare} could not be started: {error_line(exc)}") from None
    state, now = "stopped", ""
    while True:
        try:
            listed = ec2.find_instances(
                lookup_tags(spare, workshop), STATES, deadline=deadline, clock=clock
            )
        except Exception as exc:  # botocore, or its pages past the deadline (TimeoutError)
            raise AdoptError(
                f"{spare} was started, but the EC2 lookup failed: {error_line(exc)}: request "
                f"again in a minute{left_up(spare)}"
            ) from None
        found = [i for i in listed if i.get("InstanceId") == instance_id]
        state = (found[0].get("State") or {}).get("Name", "") if found else "gone"
        now = reachable_at(found[0], ip) if found else ""
        if state == "running" and now and answers(now):
            return now
        if state not in ("pending", "running", "stopped"):  # EC2's reads lag its writes
            raise AdoptError(f"{spare} was started, but it is {state} now: check it in EC2")
        if clock() >= deadline:
            break
        sleep(START_POLL_S)
    if state == "running":
        where = f"its SSH ({now}:22) doesn't answer" if now else "EC2 shows no address for it"
        raise AdoptError(
            f"{spare} was started, but {where} after {START_WAIT_S:.0f} s: request again in a "
            f"minute{left_up(spare)}"
        )
    raise AdoptError(
        f"{spare} was started, but it is still {state} after {START_WAIT_S:.0f} s: "
        f"request again in a minute{left_up(spare)}"
    )


def stale_holders(
    rows: list[dict[str, str]], slug: str, spare: str, at: str, printed: str
) -> list[str]:
    """The rows other than `slug`'s, without an `instance`, that hold `at`, the address the
    spare's row takes: each stale for certain (`refuse_handed_over`), or AdoptError (#604)."""
    holders = stale_ip_rows(rows, slug, at)
    for other in holders:
        refuse_handed_over(other, spare, at, printed)
    return [slug_of(r) for r in holders]


def refuse_handed_over(row: dict[str, str], spare: str, ip: str, printed: str) -> None:
    """Raise AdoptError unless `row`, at the spare's address, is stale for certain: its
    `host_keys` and the spare's entry both have fingerprints, and none in common (#604). One in
    common is ORGANIZERS §7.2's hand-over by hand ("A broken VM"), which gives the row the spare's
    `ip` and `host_keys` and leaves the VM tagged as the spare, unmarked in `spares.json`: the
    VM is that participant's, and it must not go to another row (review of #606). Without both
    fingerprints, the two cases can't be told apart, so the hand-over is refused too."""
    slug = slug_of(row)
    theirs, ours = set((row.get("host_keys") or "").split()), set(printed.split())
    if theirs and ours and not theirs & ours:
        return
    if theirs & ours:
        raise AdoptError(
            f"{slug} holds {spare}'s address {ip} and host keys: {spare} was handed over to "
            f"{slug} by hand (ORGANIZERS §7.2, 'A broken VM'). Choose another spare, and mark this "
            f"one adopted_by {slug} in spares.json"
        )
    raise AdoptError(
        f"{slug} holds {spare}'s address {ip}, and the host keys can't tell why: a hand-over "
        f"by hand (ORGANIZERS §7.2, 'A broken VM'), or an address {slug} kept when its own VM was "
        f"torn down. Check; in the second case clear {slug}'s ip in the roster first"
    )


def main(argv: list[str] | None = None, *, runner: Runner | None = None) -> int:
    run = runner if runner is not None else subprocess_runner  # looked up at call time: tests
    parser = argparse.ArgumentParser(
        prog="adopt_spare.py",
        description="Give a spare VM to a roster row without one (ORGANIZERS §7.2).",
    )
    parser.add_argument("--roster", required=True)
    parser.add_argument("--slug", required=True, help="the participant's row")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--spare", help="the spare's name, e.g. zab-spare-7")
    what.add_argument("--retag", action="store_true", help="no spare: correct the row's VM's tags")
    parser.add_argument("--region", required=True, help="the workshop's region")
    parser.add_argument("--spares-file", default=str(SPARES_FILE))
    add_tag_argument(parser)
    parser.add_argument("--force", action="store_true", help="the row may already have a host")
    parser.add_argument(
        "--changes", metavar="FILE", help="--retag: the approved changes (a dry run writes them)"
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.retag != bool(args.changes):
        parser.error("--retag and --changes go together")
    try:
        workshop = parse_tags(args.tag)
        spares_path = pathlib.Path(args.spares_file)
        if args.retag:
            ec2 = Ec2(args.region, config=EC2_CONFIG)
            here = {"slug": args.slug, "region": args.region, "workshop": workshop}
            return retag(args.roster, spares_path, ec2, args.dry_run, args.changes, **here)
        rows = read_roster(args.roster)
        spares = load_spares(spares_path)
        ec2 = Ec2(args.region, config=EC2_CONFIG)  # bounded requests (Codex round 1 on #731)
        todo = plan(
            rows,
            spares,
            ec2,
            slug=args.slug,
            spare=args.spare,
            region=args.region,
            workshop=workshop,
            force=args.force,
        )
    except (AdoptError, ValueError) as exc:
        print(f"refusing: {exc}", file=sys.stderr)
        return 1
    tags = ", ".join(f"{k}={v}" for k, v in todo["tags"].items())
    if todo["start"]:
        print(started(args.spare))
    print(f"{args.spare} ({todo['was']}) → {args.slug}: tag {', '.join(todo['resources'])} {tags}")
    print("roster: " + ", ".join(f"{k}={v or '-'}" for k, v in todo["row"].items()))
    for other in todo["stale"]:  # #604
        print(f"roster: {other}'s ip {todo['stale_ip']} cleared: released with its own VM, it is "
              f"{args.spare}'s now")  # fmt: skip
    if args.dry_run:
        print("(dry run: nothing changed)")
        return 0
    up = ""  # what a refusal adds once this run has started the spare
    try:
        if todo["start"]:  # at the address of this start (#917)
            planned = todo["row"]["ip"]
            ip = start_spare(ec2, args.spare, todo["instance_id"], planned, workshop)
            up = left_up(args.spare)
            if todo["elastic"] and ip != planned:  # before any hold or retag (Codex round 9)
                raise AdoptError(
                    f"{args.spare} started at {ip}, not at its Elastic IP {planned}, which moved "
                    f"during the start: nothing held or retagged; check {args.spare} in EC2"
                )
            todo["row"]["ip"] = ip
            print(f"{args.spare}: started; it runs at {ip}, and its SSH answers")
            if not todo["elastic"]:  # the address of this start, which a row may hold (#604)
                printed = todo["row"]["host_keys"]
                todo["stale"] = stale_holders(rows, args.slug, args.spare, ip, printed)
                todo["stale_ip"] = ip
                for other in todo["stale"]:
                    print(f"roster: {other}'s ip {ip} cleared: released with its own VM, it is "
                          f"{args.spare}'s now")  # fmt: skip
        # before the retag, which can't be undone (Codex round 2 on #729)
        print(hold_spare(args.spare, todo["row"]["ip"], todo["row"]["host_keys"], run))
    except AdoptError as exc:
        print(f"refusing: {exc}{up}", file=sys.stderr)
        return 1
    try:
        ec2.create_tags(todo["resources"], todo["tags"])
    except Exception as exc:  # the spare is still the spare: its idle stop goes on (review of #729)
        resumed = resume_idle_stop(todo["row"]["ip"], todo["row"]["host_keys"], run)
        print(
            f"refusing: the retag failed ({error_line(exc)}): check {args.spare}'s tags in "
            f"EC2; {resumed}: request again in a minute{up}",
            file=sys.stderr,
        )
        return 1
    # the row as `plan` read it, and its new instance no other row's: one VM, one row (#917;
    # the review of #1327, N7), whatever was written by hand since
    mine = next(r for r in rows if slug_of(r) == args.slug)
    guard = {args.slug: {c: (mine.get(c) or "").strip() for c in ("host", "ip", "instance")}}
    refused: list[str] = []
    try:
        stale = {other: {"ip": ""} for other in todo["stale"]}
        expect = {other: {"ip": todo["stale_ip"]} for other in todo["stale"]}  # still stale
        gone = merge_roster_changes(args.roster, {**stale, args.slug: todo["row"]}, expect,
                                    guard, refused, unique=("instance",))  # fmt: skip
    except (OSError, ValueError) as exc:
        print(
            f"roster NOT written ({exc}): the VM is tagged {args.slug}; set these columns in "
            "its row by hand: " + ", ".join(f"{k}={v}" for k, v in todo["row"].items()),
            file=sys.stderr,
        )
        return 1
    if args.slug in gone:  # a stale row gone meanwhile has nothing left to clear
        print(f"warning: the row {args.slug} left the roster meanwhile", file=sys.stderr)
        return 1
    if args.slug in refused:
        print(
            f"roster NOT written: {args.slug}'s row changed meanwhile, or another row names "
            f"{todo['instance_id']} by now; the VM is tagged {args.slug}: check the roster, then "
            "set these columns in its row by hand if they are right: "
            + ", ".join(f"{k}={v}" for k, v in todo["row"].items()),
            file=sys.stderr,
        )
        return 1
    stamp = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    marked = True
    try:  # the file as it is now: this run's copy is minutes old, and others write it (#1406)
        spares = load_spares(spares_path)
        entry = spares.get(todo["key"])
        if isinstance(entry, dict) and entry.get("instance_id") == todo["instance_id"]:
            spares[todo["key"]] = {**entry, "adopted_by": args.slug, "adopted": stamp}
            write_spares(spares_path, spares)
        else:  # dropped, or another VM's under this name (Codex round 1 on #1734)
            print(f"spares.json: {todo['key']} is no longer {todo['instance_id']}'s: not marked")
    except (AdoptError, OSError) as exc:
        marked = False
        print(
            f"spares.json NOT marked ({exc}): {args.spare} is {args.slug}'s VM now; add "
            f'"adopted_by": "{args.slug}" to its entry {todo["key"]} by hand',
            file=sys.stderr,
        )
    # the row is named by its instance now (#917): the scripts that reach it read its address
    # from EC2, with the lookup's flags (Codex round 1 on #1327)
    look = shlex.join(["--region", args.region, *(x for t in args.tag for x in ("--scope-tag", t))])
    print(
        f"done. Next (ORGANIZERS §7.2), with boto3: scan_hosts.py --only {args.slug} {look}; "
        f"zulip_provision.py --only {args.slug}; push_config.py --wheel … --only {args.slug} "
        f"--adopt-spare {args.slug} {look}; provision_repos.py --zuliprc … --only {args.slug} "
        f"{look}; push_config.py --wheel … --only {args.slug} {look}"
    )
    return 0 if marked else 1


if __name__ == "__main__":
    raise SystemExit(main())
