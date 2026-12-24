"""Launch one workshop VM per roster row, plus spares (README.md, "launch.py").

    uv run --with boto3 python workshop/aws/launch.py --roster roster.csv --ami ami-… \\
        --security-group-id sg-… [--key-name NAME] --region REGION \\
        [--instance-type m7a.2xlarge] [--subnet-id subnet-…] [--spares N] [--only SLUG …] \\
        [--admin-key FILE.pub …] --tag KEY=VALUE [--tag …] [--ssh-from CIDR …] [--protect] \\
        [--spares-file FILE] [--init-rate MIB_S] [--dry-run]

Standalone script (boto3 is not a zab dependency), run by the admin bot or a deployer with AWS
credentials; agents run it only for test infrastructure, with `--tag zab-role=test` among the
scope tags. **No Elastic IP** (#917): a new VM gets an address AWS assigns
(`AssociatePublicIpAddress`), which changes at each start and costs nothing while it is
stopped, and the row records its instance ID in `instance`, by which every script finds it,
and the address it has now in `ip`. Idempotent: a row whose `participant` tag already has a live
instance in this workshop is not launched again; its address is read (an Elastic IP's, for a VM
launched before #917, which keeps it; none is allocated or associated any more), and its
`instance` recorded when the row has none and no address either, or names it already. A row
without an `instance` but with an `ip`, launched before, is left to `scan_hosts.py --rekey`,
which moves its host key's pin with it. The
address EC2 shows on a row's VM is cleared from any other row that kept it and has no
`instance`: EC2 can give an
Elastic IP released with one VM to the next, and two rows with one `ip` stop every admin script
(#604). A row at an existing spare's address is only reported: a spare handed over by hand
(ORGANIZERS §7.2, "A broken VM") gives the row that address and leaves the VM tagged as the spare.
Errors are handled per row and summarized; the roster is always written back (atomically, with a
`.bak`). `--dry-run` prints every action and runs only queries. Participants get no SSH (issue
#36, Mon Oct 5): the roster's GitHub columns play no part here, and no GitHub request is made;
`provision_repos.py` gives participants access to their repository instead. `--admin-key` adds
organizer keys for `ubuntu` at first boot. Once a new VM is up, its host-key fingerprints are
read from the console cloud-init writes and recorded in the roster's `host_keys` column, which
`scan_hosts.py` checks the scanned key against. Every instance stops, rather than terminates,
when it shuts itself down (idle stop, issue #207), and `--protect` turns on termination
protection (kept VMs; `protect.py` does both for existing ones).
`--tag` is repeatable: every resource gets every scope tag, and lookups require all of them (the
test VM, issue #263: `--tag zab-role=test --tag workshop=zab-test`, and `--ssh-from` the
development machine's address). `--only` is repeatable and names roster slugs or spares
(`zab-spare-N`, within `--spares N`); a name that is neither is refused before any AWS call.
`--spares-file` says where the spares are recorded (default `workshop/admin/out/spares.json`;
the admin server keeps it outside the release tree, docs/ADMIN.md §2.6).
`--init-rate` is EBS's provisioned rate for each new root volume's initialization (#1007;
default `aws_common.INIT_RATE`, 200 MiB/s; 0 is EBS's default rate), which the output and the
summary name: a new VM's disk is whole within minutes, not block by block on first reads.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import pathlib
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from aws_common import (
    INIT_RATE,
    INIT_RATES,
    ROOT_GB,
    Ec2,
    Scope,
    add_tag_argument,
    column_snapshot,
    console_host_keys,
    either_rows,
    error_line,
    has_participant,
    init_rate_params,
    init_rate_text,
    instance_of,
    is_spare,
    is_spare_name,
    only_slugs,
    owner_problem,
    parse_cidr,
    parse_public_key,
    parse_tags,
    participants,
    public_address,
    read_roster,
    read_spares,
    render_user_data,
    save_roster_changes,
    scope_label,
    scope_tags,
    scope_text,
    slug_of,
    spare_rows,
    ssh_config_snippet,
    stale_ip_rows,
    tag_list,
    tags_of,
    validate_security_group,
    wait_for_ssh,
    write_spares,
)

#: The fleet type (DECISIONS D23, Drew, Sat Oct 3): 8 vCPUs and 32 GiB, for Mathlib's memory
#: (about 7.3 GB per process that imports it) with headroom for Sage and Magma.
INSTANCE_TYPE = "m7a.2xlarge"

LIVE_STATES = ("pending", "running", "stopping", "stopped")


#: One `(key, value)` tag, the form before `--tag` was repeatable, or every scope tag (#263).
Tag = Scope


def workshop_of(opts: argparse.Namespace) -> dict[str, str]:
    """The scope tags from `--tag` (repeatable, required: README.md, "The VMs")."""
    return parse_tags(getattr(opts, "tag", None))


def participant_tags(name: str, workshop: Tag) -> dict[str, str]:
    """The tags on a participant's instance, volume and Elastic IP (README.md, "The VMs"): every
    scope tag."""
    return {"Name": f"ws-{name}", **scope_tags(workshop), "participant": name}


def lookup_tags(name: str, workshop: Tag) -> dict[str, str]:
    """What existing resources must carry to count as this participant's in THIS workshop.

    Filtering on `participant` alone would adopt (or attach) another event's resources; the
    workshop's scope tags, all of them, scope every lookup the way creation and teardown are
    scoped.
    """
    return {**scope_tags(workshop), "participant": name}


def instance_params(row: dict[str, str], opts: argparse.Namespace) -> dict[str, Any]:
    """`run_instances` parameters for one participant (README.md, "The VMs")."""
    tags = participant_tags(slug_of(row), workshop_of(opts))
    params: dict[str, Any] = {
        "ImageId": opts.ami,
        "InstanceType": opts.instance_type,
        "UserData": render_user_data(row, getattr(opts, "admin_keys", None) or ()),
        "BlockDeviceMappings": [
            {
                "DeviceName": "/dev/sda1",
                # ROOT_GB, 80: the shared Mathlib is the default, where each topic once built
                # its own (200 GB, #205), and a filling disk grows by itself (#998); or the
                # image's own root where it is larger (`root_gb`); initialized at `--init-rate`
                # (#1007), or block by block on first reads at 0
                "Ebs": {
                    "VolumeSize": getattr(opts, "root_gb", ROOT_GB),
                    "VolumeType": "gp3",
                    "DeleteOnTermination": True,
                    **init_rate_params(getattr(opts, "init_rate", INIT_RATE)),
                },
            }
        ],
        "MetadataOptions": {"HttpTokens": "required", "HttpEndpoint": "enabled"},
        # explicit, although it is EBS's default: idle stop powers the VM off from inside, and
        # that must stop it, never terminate it (issue #207)
        "InstanceInitiatedShutdownBehavior": "stop",
        # an address AWS assigns, never an Elastic IP (#917): no quota, and nothing to pay while
        # the VM is stopped; it changes at each start. Asked for whatever the subnet's default,
        # so the group and the subnet go with the interface
        "NetworkInterfaces": [
            {
                "DeviceIndex": 0,
                "AssociatePublicIpAddress": True,
                "DeleteOnTermination": True,
                "Groups": [opts.security_group_id],
                **({"SubnetId": opts.subnet_id} if getattr(opts, "subnet_id", None) else {}),
            }
        ],
        "TagSpecifications": [
            {"ResourceType": "instance", "Tags": tag_list(tags)},
            {"ResourceType": "volume", "Tags": tag_list(tags)},
        ],
    }
    if getattr(opts, "protect", False):
        params["DisableApiTermination"] = True  # kept VMs: teardown.py skips them (protect.py)
    if opts.key_name:
        params["KeyName"] = opts.key_name
    return params


def elastic_ip(
    ec2: Any, name: str, inst: dict[str, Any], *, workshop: Tag, recorded: str = ""
) -> str:
    """The VM's tagged Elastic IP, attached to it (a VM launched before #917), or ""; `recorded`,
    the row's, when it is one of several. Read only: none is allocated or associated any more
    (#917)."""
    addresses = _participants(ec2.find_addresses(lookup_tags(name, workshop)))
    attached = [str(a["PublicIp"]) for a in addresses if a.get("InstanceId") == inst["InstanceId"]]
    return recorded if recorded in attached else next(iter(attached), "")


def free_addresses(ec2: Any, workshop: Tag, region: str) -> list[str]:
    """The scope's Elastic IPs tagged as a participant's or a spare's that are on nothing
    (#1405), one line each: a run from before #917 that died between allocating and associating,
    or a release that failed, left it, and it costs money until it is released. By its ID, which
    names that address alone: a teardown of its slug would end that slug's VM too. Nothing here
    puts it on a VM again. A read that fails is said, and never fails the launch."""
    try:
        found = _participants(ec2.find_addresses(scope_tags(workshop)))
    except Exception as exc:  # botocore: no permission, throttled
        return [f"free Elastic IPs: not read ({error_line(exc)})"]
    return [
        f"free Elastic IP {a.get('PublicIp')}, tagged participant={tags_of(a)['participant']}, on "
        "no VM: it costs money until a deployer releases it: aws ec2 release-address --region "
        f"{region} --allocation-id {a.get('AllocationId')}"
        for a in found
        if not any(a.get(k) for k in ("InstanceId", "NetworkInterfaceId", "AssociationId"))
    ]


#: How long launch.py waits, after EC2 says a new VM runs, for a read of its scope to show the
#: VM with its public address (#917; Codex round 1 on #1327: EC2's reads lag its writes), and
#: the pause between two reads.
ADDRESS_WAIT_S, ADDRESS_POLL_S = 120.0, 5.0


def assigned_address(
    ec2: Any,
    name: str,
    instance_id: str,
    *,
    workshop: Tag,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """The public address AWS assigned the new VM `instance_id` at its launch (#917), read
    until a read of its scope shows it, for `ADDRESS_WAIT_S`; RuntimeError after."""
    deadline = clock() + ADDRESS_WAIT_S
    while True:
        ran = [i for i in ec2.find_instances(lookup_tags(name, workshop), LIVE_STATES)
               if i.get("InstanceId") == instance_id]  # fmt: skip
        if ip := public_address(ran[0]) if ran else "":
            return ip
        if clock() >= deadline:
            raise RuntimeError(
                f"{instance_id} runs, but EC2 shows no public address for it after "
                f"{ADDRESS_WAIT_S:.0f} s"
            )
        sleep(ADDRESS_POLL_S)


@dataclass
class Summary:
    """What happened to each row, for the report at the end and the exit code."""

    launched: list[str] = field(default_factory=list)
    existing: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    old_vms: dict[str, str] = field(default_factory=dict)  # slug -> previous slug whose VM stays
    legacy: dict[str, str] = field(default_factory=dict)  # slug -> exact-case tag it still has
    other_region: dict[str, str] = field(default_factory=dict)  # slug -> why it was left alone
    host_keys: dict[str, str] = field(default_factory=dict)  # spare or row -> what happened
    # existing VMs that did not get --admin-key (first boot only): name -> ip
    admin_key_missed: dict[str, str] = field(default_factory=dict)
    # name -> the address EC2 shows on its VM now (not in a dry run), which no other row keeps:
    # a participant's VM, or a spare launched in this run (#604)
    addresses: dict[str, str] = field(default_factory=dict)
    stale: dict[str, str] = field(default_factory=dict)  # row -> its ip, cleared, and why (#604)
    # an existing spare -> its address, which a row may hold rightly: ORGANIZERS §7.2's hand-over
    # by hand of a broken VM gives the row the spare's ip and leaves the VM tagged as the spare
    # (review of #606)
    spare_addresses: dict[str, str] = field(default_factory=dict)
    held: dict[str, str] = field(default_factory=dict)  # row -> what to check, left alone
    # row -> the stale ip cleared, which the write clears only if the file still has it (Codex)
    cleared: dict[str, str] = field(default_factory=dict)
    free: list[str] = field(default_factory=list)  # `free_addresses`'s lines (#1405)
    init_rate: int = INIT_RATE  # `--init-rate` (#1007), named when anything was launched

    def text(self) -> str:
        lines = [
            f"launched {len(self.launched)}, existing {len(self.existing)}, "
            f"skipped {len(self.skipped)}, failed {len(self.failed)}"
        ]
        if self.launched:
            lines.append(f"  volume initialization: {init_rate_text(self.init_rate)}")
        lines += [
            f"  {n}: the previous name {old!r} may still have a VM (none after a dry run); "
            f"check with teardown.py --only {old} --dry-run"
            for n, old in self.old_vms.items()
        ]
        lines += [
            f"  {n}: reused the VM tagged participant={tag} (launched before slugs; "
            f"teardown.py --only {tag})"
            for n, tag in self.legacy.items()
        ]
        lines += [f"  skipped {n}: {why}" for n, why in self.skipped.items()]
        lines += [f"  other region {n}: {why}" for n, why in self.other_region.items()]
        lines += [f"  host keys {n}: {what}" for n, what in self.host_keys.items()]
        lines += [f"  stale ip {n}: {why}" for n, why in self.stale.items()]
        lines += [f"  check {n}: {why}" for n, why in self.held.items()]
        lines += [f"  {line}" for line in self.free]
        if self.admin_key_missed:
            vms = ", ".join(f"{n} ({ip or 'stopped: start it, then read its address'})"
                            for n, ip in self.admin_key_missed.items())  # fmt: skip
            lines.append(
                f"  WARNING --admin-key applies at first boot only; these VMs existed and may not "
                f"have it (unless an earlier run gave it): {vms}. Append it by hand if needed, "
                "with a key that the VM has: the login of ORGANIZERS §7.1, 'Over SSH by hand' "
                "(a spare's: §7.2, step 0), with 'cat >> ~/.ssh/authorized_keys' < key.pub as its "
                "command (or relaunch the VM)"
            )
        lines += [f"  FAILED {n}: {why}" for n, why in self.failed.items()]
        return "\n".join(lines)


def legacy_tags(row: dict[str, str], slug: str) -> list[str]:
    """Exact-case `participant` tags a pre-slug launch may have used for this slug."""
    out = []
    host = row.get("host", "")
    recorded = host[len("ws-") :] if host.startswith("ws-") else ""
    if recorded and recorded != slug and recorded.lower() == slug:
        out.append(recorded)
    login = row.get("github", "")
    if not row.get("slug_given") and login and login != slug and login not in out:
        out.append(login)
    return out


def launch(
    rows: list[dict[str, str]],
    ec2: Any,
    opts: argparse.Namespace,
    *,
    log: Callable[[str], None] = print,
    ssh_ready: Callable[[str], bool] | None = None,
    summary: Summary | None = None,
    spares: list[dict[str, str]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> list[dict[str, str]]:
    """Launch the missing instances; returns the rows updated with host, ip and host_keys.

    `ssh_ready` defaults to `wait_for_ssh`, looked up at call time so that tests can patch the
    module attribute. Errors are caught per row and recorded in `summary`; the loop always runs
    to the end. The host keys of the VMs launched now are collected afterwards, in one pass
    (`collect_host_keys`), so that no VM waits for another's console.
    """
    ssh_ready = ssh_ready or wait_for_ssh
    summary = summary if summary is not None else Summary()
    summary.init_rate = getattr(opts, "init_rate", INIT_RATE)
    workshop = workshop_of(opts)
    only = set(only_slugs(getattr(opts, "only", None)))
    pending: list[tuple[dict[str, str], str, bool]] = []
    either = either_rows(rows)  # whatever `--only` says, and before any row changes
    for row in participants(rows) + list(spares or []):
        name = slug_of(row)
        if only and name not in only:
            continue
        try:
            instance_id = _launch_one(row, either, ec2, opts, workshop, summary, ssh_ready, log)
        except Exception as exc:  # one row must never take the others down
            summary.failed[name] = f"{type(exc).__name__}: {exc}"
            log(f"[{name}] ERROR: {type(exc).__name__}: {exc}")
            continue
        finally:  # a failure after the address is recorded too
            _forget_stale(rows, name, summary, log)
        if instance_id:
            pending.append((row, *instance_id))
    collect_host_keys(pending, ec2, summary, log=log, sleep=sleep, clock=clock)
    return rows


def root_gb(ec2: Any, image: str, log: Callable[[str], None] = print) -> int:
    """The root volume's size: `ROOT_GB`, or the image's own root where it is larger, since EC2
    refuses a volume smaller than its image's snapshot (an image built before #998 has 100 GB).
    An image EC2 doesn't describe gets `ROOT_GB`, and its launch says why it fails, if it does."""
    try:
        size = ec2.image_root_gb(image)
    except Exception as exc:  # botocore: no such image, no permission
        log(f"image {image}: its root's size not read ({type(exc).__name__}): {ROOT_GB} GB")
        return ROOT_GB
    if size is not None and size > ROOT_GB:
        log(f"image {image}: its root is {size} GB, so each VM's is too, not {ROOT_GB} GB")
        return size
    return ROOT_GB


def _forget_stale(
    rows: list[dict[str, str]], name: str, summary: Summary, log: Callable[[str], None]
) -> None:
    """Clear the `ip` of every other row at the address EC2 now shows on `name`'s VM (#604): an
    Elastic IP released with a row's VM, given to this one, which that row kept. Its `host`
    stays. This also unsticks a roster that two rows share an address in already: a run of the
    row whose VM has it clears the other's. A row at an existing spare's address is only
    reported: a spare handed over by hand (ORGANIZERS §7.2, "A broken VM") keeps its spare's tag,
    and the row that holds its address is the participant's (review of #606)."""
    ip = summary.addresses.get(name, "")
    owner = next((r for r in rows if slug_of(r) == name), {})
    # a row named by its Elastic IP: no other row may keep that address, not even one named by
    # its instance (`check_duplicates`; Codex round 3 on #1327). A spare is no row: its address
    # is a cache to a row named by its instance (the review of #1327, N2)
    every = not is_spare_name(name) and not instance_of(owner)
    for other in stale_ip_rows(rows, name, ip, every=every):
        why = f"its ip {ip} is on {name}'s VM now (released with its own, given again): cleared"
        summary.stale[slug_of(other)] = why
        summary.cleared[slug_of(other)] = ip
        log(f"[{slug_of(other)}] {why}")
        other["ip"] = ""
    ip = summary.spare_addresses.get(name, "")
    for other in stale_ip_rows(rows, name, ip):
        why = (
            f"holds {name}'s address {ip}: a spare handed over by hand (ORGANIZERS §7.2, 'A "
            "broken VM'), or an address it kept when its own VM was torn down; left alone, check"
        )
        summary.held[slug_of(other)] = why
        log(f"[{slug_of(other)}] {why}")


#: How long the launch waits, after the last VM, for cloud-init's fingerprints on the consoles.
#: They are printed at the end of the first boot (after the user data, whose MCP steps may take
#: minutes), and the latest console output lags by up to a few minutes.
HOST_KEY_WAIT_S = 900.0


def collect_host_keys(
    pending: list[tuple[dict[str, str], str, bool]],
    ec2: Any,
    summary: Summary,
    *,
    log: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    wait_s: float = HOST_KEY_WAIT_S,
) -> None:
    """Record each VM's host-key fingerprints from its console in the row's `host_keys`
    (PM on issue #36, Mon 07:10: `scan_hosts.py` then compares without Drew).

    `pending` holds (row, instance id, new): a VM launched in this run is polled until its block
    appears or `wait_s` has passed; an existing VM without recorded keys is read once (the block
    is printed once per instance, so after a stop/start it is gone). A spare is not in the
    roster: its fingerprints are printed for the hand-over (ORGANIZERS §7.2)."""
    deadline = clock() + wait_s
    waiting = list(pending)
    while waiting:
        still: list[tuple[dict[str, str], str, bool]] = []
        for row, instance_id, new in waiting:
            name = slug_of(row)
            try:
                found = console_host_keys(ec2.console_output(instance_id))
            except Exception as exc:  # a console read never fails the launch
                log(f"[{name}] console output: {type(exc).__name__}: {exc}")
                found = []
            if found:
                row["host_keys"] = " ".join(found)
                log(f"[{name}] host keys from the console: {row['host_keys']}")
                if is_spare(row):
                    summary.host_keys[name] = (
                        f"{row['host_keys']} (copy into host_keys at hand-over)"
                    )
            elif new:
                still.append((row, instance_id, new))
            else:
                summary.host_keys[name] = (
                    "not on the console (stopped since its first boot?); scan_hosts.py will ask "
                    "for a manual comparison"
                )
        waiting = still
        if waiting and clock() >= deadline:
            for row, _, _ in waiting:
                summary.host_keys[slug_of(row)] = (
                    f"not on the console after {wait_s:.0f} s; rerun launch.py later to record them"
                )
            return
        if waiting:
            sleep(15.0)


def _launch_one(
    row: dict[str, str],
    either: dict[str, str],
    ec2: Any,
    opts: argparse.Namespace,
    workshop: Tag,
    summary: Summary,
    ssh_ready: Callable[[str], bool],
    log: Callable[[str], None],
) -> tuple[str, bool] | None:
    """Launch or reconcile one row; returns (instance id, launched now) when its host keys are
    still to be read from the console, else None. `either`: `either_rows`, not launched."""
    name = slug_of(row)
    # `host` is `ws-<slug>` as of the run that wrote it: a different slug now (a slug edited in
    # the roster, or a corrected login in a roster whose slug comes from the login) leaves the
    # old VM running, to be torn down separately (PM follow-up on #53)
    old = row.get("host", "")[len("ws-") :] if row.get("host", "").startswith("ws-") else ""
    # same VM in another case: reused; one that is another row's slug is no name to tear down
    if old and old.lower() != name and not is_spare(row) and name not in either:
        summary.old_vms[name] = old
        log(f"[{name}] the previous name {old!r} may still have a VM; teardown.py --only {old}")
    region = getattr(opts, "region", None)
    recorded = (row.get("region") or "").strip()
    if region and recorded and recorded != region:
        # launch.py sees instances only in --region: a row launched elsewhere would get a second
        # VM here (PM follow-up on #36, Sun 13:45). Left alone, not a failure. A row with no VM
        # (no `ip`, no `instance`) is told so, never "its VM is in" (#1550). The run there is
        # still the way on: it launches one never launched, and for one whose `host` is kept,
        # finds its VM by its tag if it still runs, or, with `ws-<slug>`, says what to clear once
        # it is gone, which nothing here can tell (Codex round 3 on #1555)
        if instance_of(row) or (row.get("ip") or "").strip():
            why = f"its VM is in {recorded}; rerun with --region {recorded}"
        elif (row.get("host") or "").strip():
            why = (
                f"no VM in the roster, its host kept, recorded for {recorded}; rerun with "
                f"--region {recorded}"
            )
        else:
            why = (
                f"no VM in the roster yet, recorded for {recorded}; rerun with --region {recorded}"
            )
        summary.other_region[name] = why
        log(f"[{name}] recorded in {recorded}, not {region}: left alone")
        return None
    if why := either.get(name):
        summary.failed[name] = why
        log(f"[{name}] FAILED: {why}")
        return None
    existing = _participants(ec2.find_instances(lookup_tags(name, workshop), LIVE_STATES))
    tagged = name
    if not existing:
        # A roster from before the slug launched this VM tagged with the login as written
        # (`participant=AndrewVSutherland`); EC2 tag values are case-sensitive, so the lower-case
        # slug would miss it and launch a second VM (codex round 1 on #97). The tag is the
        # recorded `host` (`ws-<tag>`, kept across roster saves; codex round 2) or, on the
        # first run from such a roster, the login the slug was derived from.
        for legacy in legacy_tags(row, name):
            existing = _participants(ec2.find_instances(lookup_tags(legacy, workshop), LIVE_STATES))
            if existing:
                tagged = legacy
                summary.legacy[name] = legacy
                log(f"[{name}] reusing the VM tagged participant={legacy} (launched before slugs)")
                break
    if (
        region
        and not existing
        and not is_spare(row)
        and not instance_of(row)  # the row names its VM: `_named_elsewhere` (#1405)
        and row.get("host", "").lower() == f"ws-{name}"
    ):
        # The roster says ws-<slug> exists (`host`), but it is not in this region: launched
        # elsewhere, before the region column or under a region edited since (codex round 2 on
        # #103), or gone. Launching would duplicate a VM this lookup cannot see.
        summary.other_region[name] = (
            f"ws-{name} is recorded (host) but has no VM in {region}: if it is in another region, "
            "run launch.py there (and fix the region column); if it is gone, clear host and ip "
            "to launch a new one"
        )
        log(f"[{name}] host ws-{name} recorded, no VM in {region}: left alone")
        return None
    if existing:
        named = instance_of(row)
        inst = next((i for i in existing if i["InstanceId"] == named), existing[0])
        iid = str(inst["InstanceId"])
        if named and named != iid:  # a VM handed over by hand (ORGANIZERS §7.2), say: #917
            own = f"{iid} is tagged participant={tagged}"
            return _named_elsewhere(row, named, ec2, workshop, summary, log, region, own)
        # a row named by its Elastic IP (launched before #917) whose VM has none any more: its
        # address now is AWS's, another at each start, never its identity; a failed row, so that
        # the bot's chain scans nothing at the address it kept (Codex rounds 2 and 3 on #1327).
        # So does one whose VM has another Elastic IP (the maintainer's Q34 on #1405): a broken VM
        # replaced by hand keeps the row's tag, and the row would be pointed back at it.
        # The row's VM by its instance from now on, by hand, its key scanned again. An address
        # cleared earlier in this run (`_forget_stale`: another row's VM has it) counts, so that
        # the order of the rows decides nothing (Codex round 2 on #1731)
        kept = row.get("ip") or summary.cleared.get(name, "")
        attached = elastic_ip(ec2, tagged, inst, workshop=workshop, recorded=kept)
        if not is_spare(row) and not named and kept and kept != attached:
            why = f"its Elastic IP {kept} is no longer on its VM {iid}: left alone; put {iid}"
            if attached:
                why = (
                    f"its Elastic IP is {kept}, but {iid}, tagged participant={tagged}, has "
                    f"{attached}: left alone; check which VM is its own (a broken one replaced by "
                    "hand keeps the tag), and put that VM's ID"
                )
            why += " in its `instance`, then scan_hosts.py with --region and --scope-tag"
            summary.failed[name] = why
            log(f"[{name}] FAILED: {why}")
            return None
        if is_spare(row):  # spares are not in the roster: `spares.json` needs the instance
            row["instance_id"] = iid
        elif named or not row.get("ip"):  # #917: by its instance from now; one by its Elastic
            row["instance"] = iid  # IP has its key pinned there: `scan_hosts.py --rekey`
        row["host"] = f"ws-{tagged}"
        if region:
            row["region"] = region
        # where it answers: its Elastic IP, kept stopped or not; else AWS's, at its latest start,
        # "" while it is stopped
        ip = attached or public_address(inst)
        row["ip"] = ip or row.get("ip", "")
        if ip and not opts.dry_run:
            # an existing spare's address may be a row's rightly (`_forget_stale`)
            (summary.spare_addresses if is_spare(row) else summary.addresses)[name] = ip
        summary.existing.append(name)
        log(
            f"[{name}] exists: {inst['InstanceId']} ({inst['State']['Name']}), "
            f"ip {ip or '?'}; not launching"
        )
        if getattr(opts, "admin_keys", None):
            # keys change at first boot only; where it answers now, "" while it is stopped: never
            # the address it had, which AWS may have given another VM (Codex round 5 on #1327)
            summary.admin_key_missed[name] = ip
        if row.get("host_keys") and not is_spare(row):
            return None
        return (str(inst["InstanceId"]), False)
    if named := instance_of(row):  # no VM carries its slug, but the row names one (#917)
        return _named_elsewhere(row, named, ec2, workshop, summary, log, region)
    if getattr(opts, "root_gb", None) is None:  # read once, at the first VM to launch
        opts.root_gb = root_gb(ec2, opts.ami, log)
    params = instance_params(row, opts)
    rate = init_rate_text(getattr(opts, "init_rate", INIT_RATE))
    if opts.dry_run:
        log(
            f"[{name}] would run_instances {params['ImageId']} {params['InstanceType']} "
            f"tags={[t['Value'] for t in params['TagSpecifications'][0]['Tags']]} "
            f"volume initialization {rate}"
        )
        log(f"[{name}] would wait for the address AWS assigns it (no Elastic IP), then for SSH")
        # nothing is recorded for a VM that does not exist: a saved `host` would make the next
        # real run take the row for one launched elsewhere (codex round 1 on #103)
        summary.launched.append(name)
        return None
    instance_id = ec2.run_instance(**params)
    if is_spare(row):
        row["instance_id"] = instance_id
    else:
        row["instance"] = instance_id  # #917: its identity, recorded at once, as its region
    row["host_keys"] = ""  # a previous VM's keys must never vouch for this one
    if region:
        row["region"] = region  # recorded at once: a later failure must not hide the VM's region
    log(f"[{name}] launched {instance_id}, volume initialization {rate}; waiting for it to run")
    ec2.wait_running(instance_id)
    row["host"] = f"ws-{name}"
    ip = assigned_address(ec2, name, instance_id, workshop=workshop)  # AWS's (#917)
    row["ip"] = ip
    summary.addresses[name] = ip
    summary.launched.append(name)
    log(f"[{name}] {ip}; waiting for SSH")
    log(f"[{name}] ssh {'ready' if ssh_ready(ip) else 'NOT reachable yet; check later'}")
    return (instance_id, True)


def _named_elsewhere(
    row: dict[str, str], named: str, ec2: Any, workshop: Tag, summary: Summary,
    log: Callable[[str], None], region: str | None, own: str = "",
) -> None:  # fmt: skip
    """A row whose `instance` names a VM that carries no tag of its own (Codex round 9 on
    #1327): never a new VM over it, nor any cell of the row changed. A live VM of the scope by
    that ID with a spare's tag, handed over by hand (ORGANIZERS §7.2), is the row's: left alone
    and reported (`held`). Another participant's VM fails the row (#1405: no hand-over leaves
    that tag), and so does an ID of none (terminated, mistyped, another region's or scope's),
    until the operator clears the row's cells for a new VM. `own`: the live VM that does carry
    the row's tag, a broken one replaced by hand say. Main has the same path in `ip`
    form: a row at a spare's Elastic IP, its `host` empty, got a new VM and lost that address,
    and the spare, with the participant's work, was offered again."""
    name = slug_of(row)
    live = _participants(ec2.find_instances(scope_tags(workshop), LIVE_STATES))
    inst = next((i for i in live if i.get("InstanceId") == named), None)
    if inst is None:
        why = (
            f"its instance {named} is no live VM of the workshop's scope"
            + f" in {region}" * bool(region)
            + ": left alone, no new VM; if it is in another region, run launch.py there; if it is "
            "gone, clear the row's `host`, `ip` and `instance`, and the next run "
            + (f"takes the VM it has ({own})" if own else "launches one")
        )
    else:
        tag = tags_of(inst).get("participant", "")
        wrong = owner_problem(name, inst, host=row.get("host", ""))
        if not wrong or tag.lower() == name:  # its slug in another case: launched before slugs
            why = (
                f"its instance {named} is a live VM tagged participant={tag} (a hand-over by "
                f"hand?), and {own or f'no VM is tagged {name}'}: left alone, no new VM"
            )
            summary.held[name] = f"{why}; check"
            log(f"[{name}] {why}")
            return None
        why = (
            f"its instance {named} is a live VM {wrong}: left alone, no new VM; correct the wrong "
            "one, its `instance` in the roster or that VM's tag" + f" ({own})" * bool(own)
        )
    summary.failed[name] = why
    log(f"[{name}] FAILED: {why}")
    return None


def _participants(instances: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Never the admin server, even tagged as a participant by mistake (docs/ADMIN.md §3.2)."""
    return [i for i in instances if has_participant(i)]


def check_security_group(
    ec2: Any,
    group_id: str,
    log: Callable[[str], None] = print,
    *,
    ssh_from: tuple[str, ...] | list[str] = (),
) -> None:
    """Refuse the VPC default group and anything but TCP 22 inbound (README.md), and with `ssh_from`
    any SSH source but those (`--ssh-from`, issue #263); raises ValueError."""
    sg = ec2.describe_security_group(group_id)
    if sg is None:  # dry run without boto3: nothing to check against
        log(f"security group {group_id}: not checked (no AWS access in this dry run)")
        return
    validate_security_group(sg, ssh_from)
    sources = f" from {', '.join(ssh_from)} only" if ssh_from else ""
    log(f"security group {group_id} ({sg.get('GroupName')}): inbound TCP 22{sources} only, OK")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Launch workshop VMs from the roster.")
    parser.add_argument("--roster", required=True)
    parser.add_argument("--ami", required=True)
    parser.add_argument(
        "--security-group-id",
        required=True,
        help="a group with inbound TCP 22 only (never the VPC default; see README)",
    )
    parser.add_argument("--region", required=True, help="the workshop's region")
    parser.add_argument("--instance-type", default=INSTANCE_TYPE)
    parser.add_argument("--key-name", help="EC2 key pair for the ubuntu user (admin access)")
    parser.add_argument("--subnet-id")
    parser.add_argument(
        "--spares", type=int, default=0, metavar="N", help="extra VMs zab-spare-1..N"
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="SLUG",
        help="one participant, or a spare zab-spare-N within --spares (repeatable)",
    )
    parser.add_argument(
        "--spares-file",
        metavar="FILE",
        help=f"where the spares' addresses and host keys are recorded (default {SPARES_FILE})",
    )
    parser.add_argument(
        "--admin-key",
        action="append",
        default=[],
        metavar="FILE",
        help="an OpenSSH public key file whose key is added for ubuntu at first boot, next to "
        "the key pair's (repeatable; participant VMs and spares)",
    )
    add_tag_argument(parser)
    parser.add_argument(
        "--ssh-from",
        action="append",
        default=[],
        metavar="CIDR",
        help="refuse a security group whose TCP 22 admits any other source (repeatable; "
        "the test VM: the development machine's public IP, issue #263)",
    )
    parser.add_argument(
        "--protect",
        action="store_true",
        help="termination protection on the new instances (kept VMs, issue #207; protect.py "
        "--off lifts it)",
    )
    parser.add_argument(
        "--init-rate",
        type=int,
        default=INIT_RATE,
        metavar="MIB_S",
        help=f"EBS's provisioned rate for each new root volume's initialization (#1007): "
        f"{INIT_RATES}, 0 being EBS's default rate (default {INIT_RATE})",
    )
    parser.add_argument("--dry-run", action="store_true")
    opts = parser.parse_args(argv)
    try:
        scope = parse_tags(opts.tag)
        opts.ssh_from = [parse_cidr(c) for c in opts.ssh_from]
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"scope: {scope_text(scope)}")
    if opts.spares < 0:
        print("--spares must be 0 or more", file=sys.stderr)
        return 1
    try:
        init_rate_params(opts.init_rate)
    except ValueError:
        print(f"--init-rate: {INIT_RATES}, got {opts.init_rate}", file=sys.stderr)
        return 1
    spares_file = pathlib.Path(opts.spares_file) if opts.spares_file else SPARES_FILE
    try:
        if opts.spares:  # before any launch, which this file alone would record (#1406)
            read_spares(spares_file)
    except ValueError as exc:
        print(f"refusing to launch: {exc}: it holds every spare's record; repair it, or put back a "
              "copy", file=sys.stderr)  # fmt: skip
        return 1
    try:
        opts.admin_keys = [parse_public_key(_read(path), path) for path in opts.admin_key]
    except (OSError, ValueError) as exc:
        print(f"--admin-key: {exc}", file=sys.stderr)
        return 1
    try:
        # refuses bad or reserved slugs before any AWS call; two rows at one `ip` are this run's
        # to mend (`_forget_stale`), as every other script's refusal says (`STALE_IP`)
        rows = read_roster(opts.roster, ips=False)
    except ValueError as exc:
        print(f"roster: {exc}", file=sys.stderr)
        return 1
    if not participants(rows) and not opts.spares:
        print("empty roster", file=sys.stderr)
        return 1
    spares = spare_rows(opts.spares)
    known = {slug_of(row) for row in participants(rows) + spares}
    unknown = [slug for slug in only_slugs(opts.only) if slug not in known]
    if unknown:
        print(
            f"--only {', '.join(unknown)}: no such roster row or spare (spares need --spares N)",
            file=sys.stderr,
        )
        return 1
    ec2 = _DryRunEc2(opts.region) if opts.dry_run else Ec2(opts.region)
    try:
        check_security_group(ec2, opts.security_group_id, ssh_from=opts.ssh_from)
    except ValueError as exc:
        print(f"refusing to launch: {exc}", file=sys.stderr)
        return 1
    summary = Summary()
    before = column_snapshot(rows, OWN_COLUMNS)
    saved = False
    try:
        launch(rows, ec2, opts, summary=summary, spares=spares)
    finally:
        # partial progress too; only these columns, into the roster as it is now: a launch takes
        # 20 to 40 minutes, and a `provision_repos --invites-only` loop or a spare hand-over may
        # write the roster meanwhile (PM on issue #36, Mon 22:30)
        # a stale ip only while the file still has it: a spare handed over meanwhile stays
        expect = {slug: {"ip": ip} for slug, ip in summary.cleared.items()}
        # a row this run gave an instance, only while the file has the row as the run read it:
        # a spare handed over to it meanwhile, its instance and ip, stays (Codex round 5 on
        # #1327), and the row fails, said
        now = {slug_of(r): r for r in participants(rows)}
        guard: dict[str, dict[str, str]] = {}
        for slug, cells in before.items():
            if (row := now.get(slug)) is None:
                continue
            was = {c: (cells.get(c) or "").strip() for c in ("instance", "ip")}
            if instance_of(row) != was["instance"]:
                guard[slug] = was
            elif was["instance"] and (row.get("ip") or "").strip() != was["ip"]:
                # its VM's address refreshed: only while the file still names that VM, never
                # onto a row a teardown cleared meanwhile, which the address alone would name
                # (Codex round 6 on #1327)
                guard[slug] = {"instance": was["instance"]}
        refused: list[str] = []
        # a dry run (the bot's plan) records nothing, an existing VM's `instance` above all,
        # which every script would reach it by before the approval (Codex round 1 on #1327)
        # nor an instance that another row names by then, given it by hand meanwhile: one VM,
        # one row (Codex on #1327's round 7 head; the review's N7)
        saved = opts.dry_run or save_roster_changes(
            opts.roster, rows, before, script="launch.py", expect=expect, guard=guard,
            refused=refused, unique=("instance",),
        )  # fmt: skip
        taken: dict[str, str] = {}  # which row names each instance now, to say why
        if refused:
            with contextlib.suppress(OSError, ValueError):
                now_read = read_roster(opts.roster, ips=False)
                taken = {instance_of(r): slug_of(r) for r in now_read}
        for slug in refused:
            row = now[slug]
            if (other := taken.get(instance_of(row), slug)) != slug:  # `unique`
                summary.failed[slug] = (
                    f"its VM {instance_of(row)} is {other}'s in the roster by now (a hand-over by "
                    "hand?): not recorded; check which row should name it"
                )
                continue
            what = f"its VM {instance_of(row)}" + (
                f"'s address {row.get('ip', '')}" if "ip" not in guard.get(slug, {}) else ""
            )
            summary.failed[slug] = (
                f"its row changed in the roster meanwhile (a hand-over? a teardown?): {what} not "
                "recorded; check which VM the row should name"
            )
        try:
            names = [] if opts.dry_run else record_spares(
                spares, spares_file, opts.region, scope_label(scope), rows=rows, held=summary.held
            )  # fmt: skip
            if names:
                print(f"spares {', '.join(names)}: recorded in {spares_file}")
        except (OSError, ValueError) as exc:  # it read before the launch
            summary.failed["spares.json"] = (
                f"NOT written: {exc}; repair it, then rerun launch.py with the same flags, which "
                "records the spares again"
            )
    print("\n# ~/.ssh/config: HostName is each VM's address now; one without an Elastic IP gets")
    print("# another at each start (#917), its key pinned under its instance (HostKeyAlias)")
    # only an address read in this run, or an Elastic IP: never the one a VM without one had,
    # which AWS may have given another (Codex round 6 on #1327)
    read = {**summary.addresses, **summary.spare_addresses}
    for row in participants(rows) + spares:
        slug, iid = slug_of(row), instance_of(row) or str(row.get("instance_id") or "")
        if slug in summary.failed:  # its VM not the row's for certain (Codex round 7 on #1327)
            print(f"# ws-{slug}: failed in this run, no block (see FAILED below)")
        elif read.get(slug):
            print(ssh_config_snippet({**row, "ip": read[slug]}))
        elif row.get("ip") and not iid:  # named by its Elastic IP, launched before #917
            print(ssh_config_snippet(row))
        elif iid:
            print(f"# ws-{slug} ({iid}): no address read in this run (stopped, or a dry run)")
    summary.free = free_addresses(ec2, scope, opts.region)
    print(summary.text())
    if not saved:
        # again, last: the first warning is some 200 lines up, above a summary that may well say
        # "failed 0" (PM on issue #36, Tue 09:15)
        print(
            f"\nroster NOT written (see the changes printed above, after the launch): fix "
            f"{opts.roster} and rerun launch.py with the same flags",
            file=sys.stderr,
        )
    return 1 if summary.failed or not saved else 0


#: The roster columns launch.py writes (workshop/admin/README.md §4): only their changes are
#: written back.
OWN_COLUMNS = ("host", "ip", "instance", "region", "host_keys")


#: The spares' addresses and host-key fingerprints, kept for a hand-over days later (ORGANIZERS
#: §7.2; PM nit on #144): spares are not in the roster, and Wednesday's terminal output is gone
#: by Friday. Keyed by `<workshop tag value>/<region>/<name>` (codex on #154: `--spares 1` in two
#: regions makes two `zab-spare-1`; with several `--tag`s, `aws_common.scope_label` names the
#: scope): `{"nt-agents-2026/us-west-2/zab-spare-1": {"name", "workshop", "region", "instance_id",
#: "ip", "host_keys": "SHA256:… SHA256:…", "updated"}}`, in the git-ignored `workshop/admin/out/`
#: next to the bots' keys and `known_hosts`.
SPARES_FILE = pathlib.Path(__file__).resolve().parents[1] / "admin" / "out" / "spares.json"


def record_spares(
    spares: list[dict[str, str]],
    path: pathlib.Path,
    region: str,
    workshop: str,
    log: Callable[[str], None] = print,
    rows: Sequence[dict[str, str]] = (),
    held: dict[str, str] | None = None,
) -> list[str]:
    """Merge every spare this run launched or found into `path` (0600, written atomically); the
    keys. One stopped without an Elastic IP has no address now: it is recorded by its
    `instance_id`, with the address its entry has for that instance, or none (#1406). A file
    that doesn't read is a ValueError, and is left as it is.

    For the same instance, an entry keeps its other fields (#611 in #607): `adopted_by`, the
    mark of a spare handed over by hand (ORGANIZERS §7.2), and its host keys once its console no
    longer shows them; a new instance gets a new entry. Another entry at the same address is no
    longer dropped (#607 did, for a recycled Elastic IP): a spare is found by its `instance_id`
    since #917, never at an address, and a stopped spare without an Elastic IP keeps the address
    it had, which AWS may give another spare; `teardown.py --spares-file` drops an entry whose
    instance it terminated. The same spare at another address than its entry's (an Elastic IP
    lost) keeps its entry while a roster row (of `rows`, named by its address) holds the address
    recorded, unless their fingerprints differ for certain: that row was handed it by hand
    (ORGANIZERS §7.2), which `adopt_spare.py` and `power.py --spares` check at that address. The
    row is reported in `held`."""
    known = [s for s in spares if s.get("ip") or s.get("instance_id")]
    if not known:
        return []
    data = read_spares(path)
    now = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    keys = []
    for spare in known:
        key, ip = f"{workshop}/{region}/{slug_of(spare)}", spare.get("ip") or ""
        old = data[key] if isinstance(data.get(key), dict) else {}
        if not ip and old and not old.get("instance_id"):  # from before #154
            log(f"spares.json: {key} left as it is: it names no instance, and the spare has no "
                "address now")  # fmt: skip
            continue
        if holders := _handed_over_at(data.get(key), spare, list(rows)):
            was = data[key]["ip"]
            for other in holders:
                why = (
                    f"holds {slug_of(spare)}'s address {was} as spares.json records it, with "
                    f"fingerprints that can't tell it from the spare's, which runs at "
                    f"{spare['ip']} now: a hand-over by hand (ORGANIZERS §7.2)? Its entry is "
                    "kept; check"
                )
                if held is not None:
                    held[slug_of(other)] = why
                log(f"[{slug_of(other)}] {why}")
            continue
        keys.append(key)
        # an entry from before #154, with no `instance_id`, at the address EC2 shows on this
        # spare now: another spare's of old, whose address this one has (#607's cleanup, for
        # those alone; Codex round 6 on #1327). An entry with an instance stays: found by it.
        for other in [
            k for k, e in data.items()
            if ip and k != key and k.startswith(f"{workshop}/{region}/") and isinstance(e, dict)
            and not e.get("instance_id") and e.get("ip") == ip
        ]:  # fmt: skip
            log(f"spares.json: {other} removed (no instance, at {ip}: "
                f"{slug_of(spare)}'s now)")  # fmt: skip
            del data[other]
        # a spare whose console no longer shows the block keeps what an earlier run read, but
        # only for the same instance: a replacement can reuse the tagged Elastic IP, and its
        # keys are never the old VM's (codex on #154)
        same_vm = bool(spare.get("instance_id")) and old.get("instance_id") == spare["instance_id"]
        data[key] = {
            **(old if same_vm else {}),
            "name": slug_of(spare),
            "workshop": workshop,
            "region": region,
            "instance_id": spare.get("instance_id", ""),
            "ip": ip or (old.get("ip") or "" if same_vm else ""),
            "host_keys": spare.get("host_keys") or (old.get("host_keys", "") if same_vm else ""),
            "updated": now,
        }
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_spares(path, data)
    return keys


def _handed_over_at(
    old: Any, spare: dict[str, str], rows: list[dict[str, str]]
) -> list[dict[str, str]]:
    """The rows named by the address `old`, the spare's entry, records for the same instance,
    which the spare no longer has, unless a row's and the entry's fingerprints differ for
    certain (`adopt_spare.refuse_handed_over`'s rule): a spare handed over by hand before #917
    at its Elastic IP, lost since (Codex round 8 on #1327)."""
    if not isinstance(old, dict) or not spare.get("instance_id") or not spare.get("ip"):
        return []
    was = str(old.get("ip") or "")
    if old.get("instance_id") != spare["instance_id"] or not was or was == spare["ip"]:
        return []
    printed = set(str(old.get("host_keys") or spare.get("host_keys") or "").split())
    out = []
    for row in stale_ip_rows(rows, slug_of(spare), was):
        theirs = set((row.get("host_keys") or "").split())
        if not (printed and theirs and not printed & theirs):
            out.append(row)
    return out


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read(64 * 1024)


class _DryRunEc2:
    """Read-only: answers queries through boto3 (so idempotency is visible) and never mutates."""

    def __init__(self, region: str) -> None:
        try:
            self._real: Any = Ec2(region)
        except ImportError:
            self._real = None

    def find_instances(self, tags: dict[str, str], states: tuple[str, ...]) -> list[dict[str, Any]]:
        return self._real.find_instances(tags, states) if self._real else []

    def find_addresses(self, tags: dict[str, str]) -> list[dict[str, Any]]:
        return self._real.find_addresses(tags) if self._real else []

    def describe_security_group(self, group_id: str) -> dict[str, Any] | None:
        return self._real.describe_security_group(group_id) if self._real else None

    def image_root_gb(self, image_id: str) -> int | None:
        return self._real.image_root_gb(image_id) if self._real else None

    def console_output(self, instance_id: str) -> str:
        return self._real.console_output(instance_id) if self._real else ""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"dry run must not call {name}")


if __name__ == "__main__":
    raise SystemExit(main())
