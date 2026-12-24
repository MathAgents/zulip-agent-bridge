"""How many test instances may be up at once, and which together (docs/ADMIN.md §7; #1444).

The admin rig may have three up, its server and the test files host counted; anything else, two. One
rig runs at a time, the test files host beside the admin server alone or, for the participant
suite's scenario 9, the test VM alone, and an image build alone.

**Through Jan 3, 2027 (UTC)** a run of each rig may be up at the same time, five test instances in
all (`BOTH_UNTIL`, #1711): the admin side's three, and the participant side's two, its test VM and
the test waker or the test files host. The files host is on the admin side when an admin run names
it, and on the participant side otherwise. Each side checks its own instances and leaves the other
its room, so neither start needs to see the other's: whichever comes first, the runs make five at
most. An instance started by hand is counted by whoever starts it.

**What counts** is every instance
tagged `zab-role=test` that is pending, running, stopping or shutting down (`COUNTED`), whatever
else it is tagged, in the rig's region: the callers read no other. Each runner reads EC2 before it
starts anything and refuses what would break this (`admin_refusal`, `participant_refusal`); the
admin scenarios that need room ask again (`AwsRig.crowd`). A refusal names what is up by kind and
count, never by an ID or an address.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from e2e.harness.aws import tags_of

#: The states of an instance that counts: up, coming up, or not gone yet.
COUNTED = ("pending", "running", "stopping", "shutting-down")
ADMIN_LIMIT, LIMIT = 3, 2
#: The last day, in UTC, on which a run of each rig may be up together, and how many test instances
#: then. The maintainer's answer of Dec 23, 2026, "Q45 yes", to "May the test VM run beside the
#: admin rig through Jan 3?", "Yes, five test instances at most" (#1402, comment 7993461376).
BOTH_UNTIL, BOTH_LIMIT = dt.date(2027, 1, 3), 5
#: The admin rig's workshops (`e2e.admin.harness.rig.WORKSHOPS`; a test compares them).
ADMIN_WORKSHOPS = ("zab-admin-e2e", "zab-admin-e2e2")
#: The admin rig's server, as `AwsRig.server` finds it (`rig.SERVER_TAGS`, `gate.rig_server`).
SERVER_TAGS = {"zab-admin": "e2e", "Name": "zab-test-admin"}

SERVER, SCENARIO_VM = "admin rig server", "admin scenario VM"
FILES_HOST, WAKER = "test files host", "test waker"
TEST_VM, BUILD = "participant test VM", "image build instance"
OTHER = "other test instance"
RULE = "docs/ADMIN.md §7, Cost and time"


def kind(instance: Mapping[str, Any]) -> str:
    """What the test instance is, by its tags; `OTHER` for one that none of them names."""
    tags = tags_of(instance)
    name = tags.get("Name", "")
    if tags.get("role") == "ami-build":  # build_ami.py's builder and smoke instance
        return BUILD
    if "zab-admin" in tags:  # one that isn't the rig's server is no part of the rig
        own = SERVER_TAGS.items() <= tags.items() and not {"workshop", "participant"} & set(tags)
        return SERVER if own else OTHER
    if tags.get("workshop") in ADMIN_WORKSHOPS:
        return SCENARIO_VM
    if name.startswith("zab-test-files"):
        return FILES_HOST
    if name.startswith("zab-test-waker"):
        return WAKER
    return TEST_VM if "participant" in tags else OTHER


def shown(instances: Iterable[Mapping[str, Any]]) -> str:
    """`2 admin scenario VMs, 1 test files host`: the kinds and their counts alone."""
    counts = Counter(kind(i) for i in instances)
    return ", ".join(f"{n} {what}{'s' if n > 1 else ''}" for what, n in sorted(counts.items()))


def utcnow() -> dt.datetime:
    """The clock of the rule's date; the tests set it."""
    return dt.datetime.now(dt.UTC)


def both_rigs() -> bool:
    """Whether a run of each rig may be up together now: to the end of `BOTH_UNTIL`, UTC."""
    return utcnow().date() <= BOTH_UNTIL


def admin_side(
    up: Iterable[Mapping[str, Any]], *, files_host: bool, both: bool
) -> list[Mapping[str, Any]]:
    """What of `up` an admin run counts: while a participant run may be `both` up beside it, not
    that side's instances, unless they are more than one test VM and one other: a scenario stops
    and starts the VM, so its place is kept while it is down (Codex round 1 on #1715). A files
    host is that side's unless the admin run names it (`files_host`)."""
    up = list(up)
    theirs = {TEST_VM, WAKER} | (set() if files_host else {FILES_HOST})
    kinds = [kind(i) for i in up if kind(i) in theirs]
    if not both or (vms := kinds.count(TEST_VM)) > 1 or len(kinds) - vms > LIMIT - 1:
        return up
    return [i for i in up if kind(i) not in theirs]


def admin_refusal(
    up: Iterable[Mapping[str, Any]], vm_scenarios: list[str], *, configured: bool, split: str
) -> str:
    """Why an admin run may not start beside the test instances `up`, or "". Its own server never
    refuses it, nor do scenario VMs a run left, which the setup ends, unless they and the files
    hosts leave no room for the server: the setup starts it first (Codex round 1 on #1625).
    `vm_scenarios`: the selected scenarios that need scenario VMs; `configured`: whether the
    run names a test files host, which may be started later; `split`: how to run it instead."""
    up, both = list(up), both_rigs()
    beside = [i for i in up if kind(i) != SERVER]
    if both and 1 + len(beside) > BOTH_LIMIT:
        return (
            f"{shown(beside)} up: with the server, more than {BOTH_LIMIT} test instances for both "
            f"rigs ({RULE}). Stop what is up, or wait until it has stopped, then run again"
        )
    up = admin_side(up, files_host=configured, both=both)
    hosts = [i for i in up if kind(i) == FILES_HOST]
    own = {SERVER, SCENARIO_VM} | ({FILES_HOST} if configured or not both else set())
    foreign = [i for i in up if kind(i) not in own]
    if foreign:
        rule = "no other rig and no image build"
        if both:
            rule = (
                f"no image build, and of the participant rig's {LIMIT} at most, one test VM and "
                "the test waker or the test files host"
            )
        return (
            f"{shown(foreign)} up: the admin rig runs beside {rule} "
            f"({RULE}). Stop what is up, or wait until it has stopped, then run again"
        )
    if vm_scenarios and (hosts or configured):
        why = f"{shown(hosts)} up" if hosts else f"a {FILES_HOST} configured for this run"
        return (
            f"{why}, and scenario VMs for {', '.join(vm_scenarios)}: with the server, more than "
            f"{ADMIN_LIMIT} test instances could be up at once ({RULE}). {split}"
        )
    beside = [i for i in up if kind(i) != SERVER]
    if 1 + len(beside) > ADMIN_LIMIT:
        return (
            f"{shown(beside)} up: with the server, more than {ADMIN_LIMIT} test instances "
            f"({RULE}). End the scenario VMs with `--teardown`, and stop the files hosts the run "
            "doesn't need, then run again"
        )
    return ""


def participant_refusal(
    up: Iterable[Mapping[str, Any]], own: str, *, admin_host: bool = False
) -> str:
    """Why a run on the participant test VM `own` (its ID) may not start beside the other test
    instances `up`, or "": beside it, the test waker or the test files host (scenario 9), one at
    most, and never an image build or an instance no tag names; the admin rig only through
    `BOTH_UNTIL`, and no other test VM until then: while this run has its own stopped, an admin
    run would take that one for it, and leave no room for its return. `admin_host`: whether an
    admin run has the test files host, which then counts on its side; one that no admin run
    has counts here."""
    others = [i for i in up if i.get("InstanceId") != own]
    then = "Stop what is up, or wait until it has stopped, then run again"
    if not both_rigs():
        apart = {SERVER, SCENARIO_VM, BUILD, OTHER}
        if len(others) < LIMIT and not apart & {kind(i) for i in others}:
            return ""
        return (
            f"{shown(others)} up beside the test VM: {LIMIT} test instances at most, and none of "
            f"the admin rig, an image build or another kind ({RULE}). {then}"
        )
    theirs = {SERVER, SCENARIO_VM} | ({FILES_HOST} if admin_host else set())
    admin = [i for i in others if kind(i) in theirs]
    ours = [i for i in others if kind(i) not in theirs]
    if never := [i for i in ours if kind(i) in (BUILD, OTHER)]:
        what, rule = never, "it runs beside no image build and no instance of another kind"
    elif 1 + len(others) > BOTH_LIMIT:
        what, rule = others, f"{BOTH_LIMIT} test instances at most for both rigs"
    elif len(ours) >= LIMIT:
        what, rule = ours, f"{LIMIT} test instances at most on the participant side"
    elif TEST_VM in map(kind, ours):
        what, rule = ours, "one test VM at most while a run of each rig may be up"
    elif len(admin) > ADMIN_LIMIT:
        what, rule = admin, f"{ADMIN_LIMIT} test instances at most on the admin side"
    else:
        return ""
    return f"{shown(what)} up beside the test VM: {rule} ({RULE}). {then}"
