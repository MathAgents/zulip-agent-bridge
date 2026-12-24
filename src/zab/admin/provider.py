"""A workshop's VMs from EC2, for the plans' target sets (docs/ADMIN.md §2.4, §6 item 2).

The start of §6's `Provider`: `targets` only, which the runner hashes for the verbs that act on
VMs (`actions.TARGETS`), at plan time and again at apply. It only reads: DescribeInstances in
the workshop's one region, through the instance role (§5). A VM is the workshop's as the starter
decides it (`starter.fleet_vm`): every scope tag, a non-blank `participant` tag, no `zab-admin`
tag, and the workshop's region.

The scripts find a target's VM in two ways: `launch.py`, `protect.py` and `adopt_spare.py` by its
`participant` tag; `power.py` (and `status.py`) by the instance the roster row's `instance` or a
spare's `instance_id` in `spares.json` names (#917), or, for a VM launched before #917 without
one, by its address, the row's `ip` or the spare's; a VM handed over by hand carries a spare's
tag (Codex on #354). So a target's material is every VM found either way: another instance in
the roster, a new VM at the address, or one tagged anew, changes the hash. `!retire` also reads
`tagged`, the VMs tagged with the name exactly, which `protect.py` and `teardown.py` select, and
refuses a row for which the two differ (#559).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from zab.admin import starter
from zab.admin.actions import Fleet
from zab.admin.config import Workshop
from zab.admin.fleet import MAX_FILE, scope_label

#: Every state but `terminated`: the scripts select those too.
STATES = ("pending", "running", "stopping", "stopped", "shutting-down")
#: `launch.py`'s own (a test holds them equal): it finds no VM that is shutting down, and
#: launches a new one beside it.
LAUNCH_STATES = ("pending", "running", "stopping", "stopped")
_clients = starter.Clients(attempts=2)


def ec2(region: str) -> starter.Ec2:
    """`region`'s one EC2 client, never one without credentials (`starter.Clients`): the runner
    calls `targets` in threads."""
    return starter.Ec2(_clients.client(region))


def _ips(vm: Mapping[str, Any]) -> set[str]:
    """Its public addresses, an Elastic IP's while it is stopped too (`aws_common.instance_ips`)."""
    ips = {vm.get("PublicIpAddress") or ""}
    for nic in vm.get("NetworkInterfaces") or []:
        ips.add((nic.get("Association") or {}).get("PublicIp") or "")
        # one on a secondary private address is listed there alone (Codex round 6 on #1311)
        for private in nic.get("PrivateIpAddresses") or []:
            ips.add((private.get("Association") or {}).get("PublicIp") or "")
    return {ip for ip in ips if isinstance(ip, str)} - {""}


#: How the roster names a VM (#917): its instance ID, and its address, used only without one.
Named = tuple[str, str]


def at(vm: Mapping[str, Any], named: Named) -> bool:
    """Whether `vm` is the one `named` names, as the scripts find it (`aws_common.Vms`): by its
    instance when there is one, never then by an address; else at its address, an Elastic IP."""
    instance, ip = named
    return vm.get("InstanceId") == instance if instance else bool(ip) and ip in _ips(vm)


def spare_addresses(ws: Workshop) -> dict[str, Named]:
    """Each spare's instance and address in the workshop's `spares.json`, as `power.py` reads
    them."""
    path = Path(ws.out_dir) / "spares.json"
    if not path.exists():
        return {}
    with path.open("rb") as f:
        data = json.loads(f.read(MAX_FILE + 1).decode("utf-8-sig"))
    prefix = f"{scope_label(ws)}/{ws.aws.region}/"
    out = {}
    for key, entry in data.items():
        if key.startswith(prefix) and isinstance(entry, dict) and isinstance(entry.get("ip"), str):
            name = entry.get("name") or key[len(prefix) :]
            iid = entry.get("instance_id")
            out[str(name)] = (iid if isinstance(iid, str) else "", entry["ip"])
    return out


def _named(fleet: Fleet) -> dict[str, Named]:
    return {row.slug: (row.instance, row.ip) for row in fleet.rows if row.instance or row.ip}


def _fleet_vms(
    fleet: Fleet, client: starter.Ec2 | None, states: tuple[str, ...] = STATES
) -> list[Mapping[str, Any]]:
    """The workshop's VMs, as the starter decides them (module doc), in one of `states`."""
    ws = fleet.workshop
    filters = [{"Name": f"tag:{key}", "Values": [value]} for key, value in ws.tags]
    filters += [
        {"Name": "tag-key", "Values": ["participant"]},
        {"Name": "instance-state-name", "Values": list(states)},
    ]
    listed = (client or ec2(ws.aws.region)).describe(filters)
    return [vm for vm in listed if starter.fleet_vm(vm, ws)]


def tagged(
    fleet: Fleet, names: tuple[str, ...], client: starter.Ec2 | None = None
) -> dict[str, str]:
    """Each of `names` → the IDs of the workshop's VMs tagged `participant=<name>` exactly, as
    `protect.py --only` and `teardown.py --only` select them, sorted and comma-joined; a name
    with none is left out (#559)."""
    found = _fleet_vms(fleet, client)
    out = {}
    for name in names:
        ids = {str(vm.get("InstanceId")) for vm in found if _tag(vm) == name}
        if ids:
            out[name] = ",".join(sorted(ids))
    return out


def reused(
    fleet: Fleet, names: tuple[str, ...], client: starter.Ec2 | None = None
) -> dict[str, str]:
    """Each of `names`, rows of `actions.new_vms`, → the IDs of the VMs that `launch.py` finds
    for it rather than launch a new one (#1559), sorted and comma-joined; a name with none is
    left out. In `LAUNCH_STATES`, and tagged with the slug exactly, or with the login as written
    for a row without a slug of its own (`Row.login`): `launch.py`'s other old tag is a `host`
    of the slug in another case, which no such row has."""
    found = _fleet_vms(fleet, client, LAUNCH_STATES)
    login = {row.slug: row.login for row in fleet.rows}
    out = {}
    for name in names:
        ids = {str(vm.get("InstanceId")) for vm in found
               if _tag(vm) in {name, login.get(name) or name}}  # fmt: skip
        if ids:
            out[name] = ",".join(sorted(ids))
    return out


def addressed(
    fleet: Fleet, names: tuple[str, ...], client: starter.Ec2 | None = None
) -> dict[str, str]:
    """Each of `names` with a VM in the roster → the IDs of the workshop's VMs it names (`at`),
    as `power.py` and `push_config.py` reach them; a name with none is left out. `!retire`'s
    plan flags a row whose one VM is elsewhere (review of #564)."""
    found = _fleet_vms(fleet, client)
    where = _named(fleet)
    out = {}
    for name in names:
        ids = {str(vm.get("InstanceId")) for vm in found if name in where and at(vm, where[name])}
        if ids:
            out[name] = ",".join(sorted(ids))
    return out


def targets(
    fleet: Fleet, names: tuple[str, ...], client: starter.Ec2 | None = None
) -> dict[str, str]:
    """Each of `names` (the plan's targets) → the IDs of the workshop's VMs that a script could
    act on for it, sorted and comma-joined: tagged with its name (in any case: `launch.py`'s
    legacy tags), or the one the roster or `spares.json` names (`at`). A target with none is
    left out."""
    found = _fleet_vms(fleet, client)
    where = _named(fleet) | spare_addresses(fleet.workshop)
    out = {}
    for name in names:
        ids = {
            str(vm.get("InstanceId"))
            for vm in found
            if _tag(vm).lower() == name or (name in where and at(vm, where[name]))
        }
        if ids:
            out[name] = ",".join(sorted(ids))
    return out


def _tag(vm: Mapping[str, Any]) -> str:
    tags = {t.get("Key"): t.get("Value") for t in vm["Tags"] if isinstance(t, dict)}
    return str(tags.get("participant", "")).strip()
