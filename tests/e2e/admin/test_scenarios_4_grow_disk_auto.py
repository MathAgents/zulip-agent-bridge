"""A26, a filling disk grows by itself, online (#998; docs/ADMIN.md §3.4, §7): the bots'
automatic growth on the rig, through `Workshop admin · e2e`, whose admin.toml entry has an
`alerts_channel` (`#zab-dev-alerts`), on `zab-test-b`, launched by A4 from the rig's image
(`ZAB_ADMIN_E2E_AMI`: one built with #1004 has an 80 GiB root) and rolled out by A6.

- **A turn's stand-in.** The rig's VMs have no agent signed in (their rows read `sign-in
  pending`: no agent's credentials are put on the rig), so no agent's turn can run on them.
  What a growth must not interrupt stands in for it: a process on the VM that writes a line
  to its root file system every 2 s, from before the fill to after the growth,
  which must run to its end with no gap (`TURN`, one process throughout); the bridge itself,
  whose `NRestarts` and `MainPID` must not change; the VM, whose boot ID must not change; and
  the participant's bot, `Codex · zab-test-b`, which must answer `zab-tester2`'s `!status` DM
  after the growth.
- **The fill:** over the fleet's SSH from the server, as A6 reaches a VM, `fallocate` in
  `ubuntu`'s home until `df` says about 90% used, past the threshold (`autogrow.THRESHOLD`).
  Then `!status zab-test-b`, which feeds the collector's snapshot at its next pass, rather than
  waiting for its 10-minute sweep.
- **The growth,** within `GROW_S` of that read: in `#zab-dev-alerts`, topic `disk`, from the
  workshop's bot, `✅ **zab-test-b**'s disk grew from <size> to <grown> GB, online: …, and is
  <n>% now. About $… a month more.`, where `<size>` is the volume as launched (EC2's) and
  `<grown>` half of it again, rounded up, at most `autogrow.CAP_GB` (`grow_disk.py --auto-cap`'s
  step); EC2 shows the volume at `<grown>` GB, its modification `optimizing` or `completed`;
  `df` on the VM is larger by about the GB added and below the threshold; the audit log has one
  `disk_grow` record for it, `outcome: grown`, with both sizes, the alert's message ID, and
  `again`, the bots' next try, within `AGAIN_SLACK_S` of EC2's start of the modification plus 6
  hours; and nothing restarted (above). The time from the read to the line is in the report.
- **Then a second fill** past the threshold of the new size, and a `!status`: once the snapshot
  shows that read, two of the bots' looks later, no second try (no `disk_grow` record) and no
  new line: EBS allows the volume's next change only 6 hours after this one, and the bots wait
  for it. `!grow-disk zab-test-b <grown + 2>GB` is refused for the same 6 hours, naming the time
  EBS allows the next, that start plus 6 hours. The snapshot's read has the grown file system's
  size, `df`'s.
- **The cost:** the collector's cost history changed from the launched size to the grown one
  within `VOLUME_S` of EC2 showing it, on the server's clock, and the snapshot's estimate for
  the VM is that history's, at the grown size. Where the rig's region and type have prices, its
  projection is the launched size's plus the growth's price, by A26's own sum, to within two
  roundings to the cent, from above as from below (`growth_price`, `PRICE_SLACK`; #1272).
- **The console,** signed in to through `!console` as A11 is, then shows the grown file system
  in zab-test-b's row of its Disk column, and zab-test-b's own page shows in its Cost row the
  projection of the snapshot it was rendered from, in whole dollars as `pages` writes it
  (#1272).
- **Cleanup,** whatever happens: the fill files and the stand-in's files removed, and the
  stand-in ended. The grown volume stays: A9's teardown, or the run's, deletes it with the VM.

**EBS's 6 hours and A21.** A21 grows both of A4's volumes with `!grow-disk`, and A26 needs a
volume no modification has touched for 6 hours. A26 runs after A21 (by file name), so that
A21's checks never meet a volume A26 grew; in a run with A21, or within 6 hours of an earlier
run's growth of `zab-test-b`, it skips, naming the time, before it starts or stops any VM
(`unmodified_volume`). Run it apart from A21: `--scenarios
go,A26`. A6's fill of `zab-test-a`, at 93%, would set the growth off too: A6 holds the
collector for its fill (`test_scenarios_2_bot.collector_held`), so no snapshot shows it.

At most three instances run (§7): the server, `zab-test-b`, and `zab-test-a` beside it.
"""

from __future__ import annotations

import datetime as dt
import itertools
import json
import math
import re
import time
from typing import Any

import pytest

from e2e.admin import test_scenarios_8_console as console
from e2e.admin.conftest import DONE, requires
from e2e.admin.harness.chat import PLAN_S, STATUS_ANSWER, Refused, Talk
from e2e.admin.harness.rig import E2E, PARTICIPANT_TYPE
from e2e.admin.harness.settle import until
from e2e.admin.test_scenarios_2_bot import (
    df_of,
    ip_of,
    last_seq,
    newest_in,
    on_vm,
    records,
    refusal,
    talk,
    vm_states,
)
from e2e.admin.test_scenarios_3_late_joiner import room_for
from e2e.admin.test_scenarios_4_grow_disk import SIX_HOURS, sized, volume_of
from e2e.harness.flows import DM_STATUS_RE
from e2e.harness.zulip_user import TestUser, dm_narrow, topic_narrow
from zab.admin import costs, pages
from zab.admin.autogrow import CAP_GB, PERIOD, THRESHOLD
from zab.admin.collector import INTERVAL, VOLUME_EVERY
from zab.admin.costs import GP3_GB_MONTH

A, B = "zab-test-a", "zab-test-b"
#: The growth's topic in the alerts channel, as ADMIN §3.4 names it: a literal, not
#: `autogrow.TOPIC`, so that the harness's test pins the two together (the review of #1045, N6).
TOPIC = "disk"
#: What a fill leaves available, of `df`'s Used + Available: `df` then says about 90%, past the
#: threshold with room for the stand-in's lines and the reads.
LEFT = 0.10
FILLS = ("/home/ubuntu/zab-e2e-a26-fill-1", "/home/ubuntu/zab-e2e-a26-fill-2")
#: The turn's stand-in (module doc): its log and the file that ends it, in `ubuntu`'s home.
TURN_LOG, TURN_STOP = "/home/ubuntu/zab-e2e-a26-turn.log", "/home/ubuntu/zab-e2e-a26-turn.stop"
#: The stand-in's own end, if nothing stops it sooner (a part cut short).
TURN_MAX_S = 2400
#: The longest pause between two of its lines that still counts as running on: 2 s apart.
MAX_GAP_S = 20
#: `$1` its log, `$2` its stop file, `$3` its end in seconds: one process, `start <pid>`, then a
#: time stamp every 2 s, appended to the root file system, then `done <pid>`. No input or output
#: of its own, so that the SSH session that starts it (`setsid -f`) ends at once.
TURN = r"""exec </dev/null >/dev/null 2>&1
end=$(( $(date +%s) + $3 ))
echo "start $$" > "$1"
while [ ! -e "$2" ] && [ "$(date +%s)" -lt "$end" ]; do
  date +%s >> "$1"
  sleep 2
done
echo "done $$" >> "$1"
"""
#: The VM's boot ID and uptime, then the bridge's unit as `agent`'s user manager has it.
MARKS = r"""set -eu
uid=$(id -u agent)
cat /proc/sys/kernel/random/boot_id
cut -d' ' -f1 /proc/uptime
exec sudo -u agent -H env -C /home/agent "XDG_RUNTIME_DIR=/run/user/$uid" \
  "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$uid/bus" \
  systemctl --user show zab.service --property=MainPID --property=NRestarts \
  --property=ActiveState
"""
#: How long the bridge may take to be active after a start (`room_for` may start the VM).
BRIDGE_S = 300
#: From the fill's `!status` answer to the growth's line: the collector's next pass and the
#: bots' next look (`PERIOD` each), then the script within `!grow-disk`'s 15 minutes.
GROW_S = 2 * PERIOD + 15 * 60 + 60
#: How long the snapshot may take to show a `!status` read: the collector's next pass, and some.
SNAPSHOT_S = 180
SNAPSHOT = "/var/lib/zab-admin/console/snapshot.json"
#: The collector's own state, whose cost history has each instance's volume size (`_save`).
STATE = "/var/lib/zab-admin/collector/state.json"
#: From EC2 showing the grown volume to the pass whose read of the sizes has it (the history's
#: time of the size, the collector's clock): `VOLUME_EVERY` after its last read, at a pass
#: (`INTERVAL`), and two passes more.
VOLUME_S = VOLUME_EVERY + 3 * INTERVAL
#: EBS's limit, as the bots and `grow_disk.py` keep it.
EBS_EVERY = dt.timedelta(hours=6)
#: How far the growth record's `again` may be from EC2's start of the modification plus 6 hours:
#: `grow_disk.py` takes the server's time just after `ModifyVolume` returns.
AGAIN_SLACK_S = 300
GREW = re.compile(
    rf"^✅ \*\*{re.escape(B)}\*\*'s disk grew from (\d+) to (\d+) GB, online: its root file "
    r"system was ([0-9.]+)% used at \d\d:\d\d UTC, and is (\d+)% now\. About \$([0-9,]+\.\d\d) "
    r"a month more\.$"
)
#: How far the projection's difference from the launched size's may be from `growth_price`:
#: each of the two estimates is rounded to the cent, so correct code is within $0.01 of it, and
#: this leaves a tenth of a cent for floating point (#1272; the harness's sweep of growths
#: across a month, `test_harness_grow_disk_auto`).
PRICE_SLACK = 0.011
#: The projection in a VM page's Cost row (`pages.vm`): `$1,050`, or `?` for none.
COST_ROW = re.compile(r"<tr><td>Cost</td><td>[^<]*? this month, ([^<\s]+) projected;")


def grown_size(size: int) -> int:
    """`grow_disk.py --auto-cap`'s step from a volume of `size` GB: half again, rounded up."""
    return min(CAP_GB, math.ceil(size * 3 / 2))


def last_change(aws: Any, volume_id: str) -> dt.datetime | None:
    """When the volume's last modification started, as EC2 keeps it; None for one never
    modified (by a filter: `VolumeIds` makes that an error, as `aws_common` notes)."""
    found = aws.aws.ec2("describe_volumes_modifications",
                        Filters=[{"Name": "volume-id", "Values": [volume_id]}])  # fmt: skip
    return max((m["StartTime"] for m in found["VolumesModifications"] if m.get("StartTime")),
               default=None)  # fmt: skip


def unmodified_volume(aws: Any) -> dict[str, Any]:
    """`zab-test-b`'s root volume as EC2 describes it, when no modification has touched it for
    EBS's 6 hours; otherwise the part skips, naming the time EBS allows the next. Neither read
    needs the VM running, so this comes first: a skip starts and stops nothing (the review of
    #1045, N4)."""
    volume = volume_of(aws, B)
    changed = last_change(aws, volume["VolumeId"])
    if changed is not None and dt.datetime.now(dt.UTC) - changed < EBS_EVERY:
        allowed = f"{changed + EBS_EVERY:%H:%M} UTC"
        pytest.skip(f"{B}'s volume was modified at {changed:%H:%M} UTC, by A21 in this run or "
                    f"an earlier run: EBS allows its next growth from {allowed}. Run A26 "
                    "apart from A21 (`--scenarios go,A26`)")  # fmt: skip
    return volume


def modification(aws: Any, volume_id: str) -> dict[str, Any]:
    found = aws.aws.ec2("describe_volumes_modifications",
                        Filters=[{"Name": "volume-id", "Values": [volume_id]}])  # fmt: skip
    return max(found["VolumesModifications"], key=lambda m: m["StartTime"])


def again_from(started: dt.datetime) -> str:
    """What `grow_disk.py`'s refusal within EBS's 6 hours names: the modification's start plus
    6 hours, to the minute (`grow_disk.utc`), the time EBS allows the next (N1)."""
    return f"request again from {(started + EBS_EVERY).astimezone(dt.UTC):%Y-%m-%d %H:%M} UTC"


def marks(server: Any, ip: str) -> dict[str, str]:
    """`MARKS` on the VM: `boot_id`, `uptime` (seconds), and the bridge's `MainPID`,
    `NRestarts` and `ActiveState`; {} when it doesn't answer (a VM just started)."""
    done = on_vm(server, ip, "bash", "-c", MARKS, "bash")
    lines = done.stdout.strip().splitlines() if done.ok else []
    if len(lines) < 2:
        return {}
    unit = dict(line.split("=", 1) for line in lines[2:] if "=" in line)
    return {"boot_id": lines[0].strip(), "uptime": lines[1].strip(), **unit}


def bridge_known(found: dict[str, str]) -> bool:
    """`marks` with everything the no-restart check compares: a boot ID, the uptime, the bridge
    active with a non-zero `MainPID`, and its `NRestarts`; so the check never compares two
    missing values (the review of #1045, N7)."""
    pid, uptime = found.get("MainPID", ""), found.get("uptime", "")
    return (
        bool(found.get("boot_id")) and re.fullmatch(r"\d+(\.\d+)?", uptime) is not None
        and found.get("ActiveState") == "active" and pid.isdigit() and int(pid) > 0
        and found.get("NRestarts", "").isdigit()
    )  # fmt: skip


def history_of(server: Any, instance: str) -> dict[str, Any]:
    """The instance's entry in the collector's cost history, as its last pass saved it (`_save`):
    its volumes' sizes from its reads of EC2's (#553), each from a time; {} before any."""
    entry = (json.loads(server.read(STATE) or "{}").get("history") or {}).get(instance)
    return entry if isinstance(entry, dict) else {}


def grew_at(entry: dict[str, Any], size: int, grown: int) -> float | None:
    """When the collector's pass took the volume from `size` to `grown` (its own clock): the
    time of the history's last size, `grown`, right after `size`; None otherwise. The first size
    is backdated to the VM's creation (`Seen.observe`), so alone it says nothing of when it was
    read (Codex round 2 on #1264)."""
    volumes = entry.get("volumes") or []
    if len(volumes) >= 2 and volumes[-2][1] == size and volumes[-1][1] == grown:
        return float(volumes[-1][0])
    return None


def one_pass(server: Any, instance: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The instance's VM in the snapshot, with the snapshot's `at` and the workshop's `region`,
    and its cost history, both from the same pass of the collector: the history that pass
    saved has the snapshot's time as its `last`. None when the reads met two passes."""
    snapshot = json.loads(server.read(SNAPSHOT) or "{}")
    entry = history_of(server, instance)
    section = snapshot.get("workshops", {}).get(E2E.name, {})
    vm = next((v for v in section.get("vms", []) if v.get("instance") == instance), None)
    if vm is None or not entry or entry.get("last") != snapshot.get("at"):
        return None
    return {**vm, "at": snapshot["at"], "region": section.get("region")}, entry


def estimate(entry: dict[str, Any], at: float, region: str, size: int | None = None) -> Any:
    """The cost the collector publishes for the history `entry` at `at` (`Seen.cost`, as its
    snapshot has it), or with `size` in place of its last size. The server runs this checkout's
    release (run.py deploys the commit under test), so the two compute it alike."""
    if size is not None:
        *before, (since, _) = entry["volumes"]
        entry = {**entry, "volumes": [*before, [since, size]]}
    seen = costs.Seen.of(entry)
    assert seen is not None, "the collector's cost history doesn't read back"
    return seen.cost(at, True, region).to_json()


def growth_price(at: float, grew: float, size: int, grown: int) -> float:
    """What a growth from `size` to `grown` GB at `grew` adds to the month's projection at `at`,
    by A26's own sum, not the code under test's (Codex round 4 on #1264): the volume's price
    for each hour from the growth, or from the month's start for one before it, to the month's
    end, over a 730-hour month as the estimate prices a volume (#1272)."""
    day = dt.datetime.fromtimestamp(at, dt.UTC)
    start = dt.datetime(day.year, day.month, 1, tzinfo=dt.UTC)
    end = dt.datetime(day.year + day.month // 12, day.month % 12 + 1, 1, tzinfo=dt.UTC)
    since = max(grew, start.timestamp())
    return (end.timestamp() - since) / 3600 * (grown - size) * GP3_GB_MONTH / 730


def priced_right(projected: float, smaller: float, expected: float) -> bool:
    """Whether the projection's difference from the launched size's, `projected - smaller`, is
    the growth's price `expected`, from above as from below: an overcharge fails too, where a
    bound from below alone took it (Codex on #1264, #1272)."""
    return abs(projected - smaller - expected) <= PRICE_SLACK


def shown_projection(page: str) -> str | None:
    """The projection a VM's console page shows in its Cost row; None without that row."""
    found = COST_ROW.search(page)
    return found[1] if found else None


async def console_shows(t: Talk, user: TestUser, server: Any, bot: int) -> tuple[str, str]:
    """What the console serves of zab-test-b, signed in through `!console` as A11 is: its Disk
    column's label, `<used> of <size> GB (<n>%)`, in its own row of the workshop's page (Codex
    round 1 on #1264), and the projection its own page shows (#1272); each as the snapshot the
    pages were rendered from gives it, the projection as `pages` writes it."""
    sent = await t.say("!console")
    await t.reply(sent, r"^sent you a sign-in link by DM")
    cookie = console.sign_in(server, await console.link_by_dm(user, bot, sent))
    status, _, page, own, snapshot = console.pages_and_snapshot(server, cookie, [B])
    label = console.disk_labels(snapshot).get(B, "")
    found = bool(label) and f'<span class="num">{label}</span>' in console.row_of(page, B)
    assert status == 200 and found, f"{B}'s Disk column on the console: {status}, {label!r}"
    vms = snapshot["workshops"][E2E.name]["vms"]
    cost = next((vm.get("cost") for vm in vms if vm.get("slug") == B), None)
    want, shown = pages._money(cost, "projected"), shown_projection(own[B])
    assert shown == want, f"{B}'s projection on its console page: {shown!r}, not {want!r} ({cost})"
    return label, shown


def vm_now(server: Any, ip: str) -> int:
    done = on_vm(server, ip, "date", "+%s")
    assert done.ok, f"date on the VM: exit {done.returncode}"
    return int(done.stdout.strip())


def fill(server: Any, ip: str, path: str) -> tuple[int, int, int, int]:
    """`path` allocated until `df` leaves `LEFT` of Used + Available: `df_of` after it."""
    _, used, available, _ = df_of(server, ip)
    kib = max(0, available - int((used + available) * LEFT))
    made = on_vm(server, ip, "fallocate", "-l", f"{kib}KiB", path)
    assert made.ok, f"fallocate: exit {made.returncode}: {made.stderr.strip()[-300:]}"
    return df_of(server, ip)


def turn_log(server: Any, ip: str) -> list[str]:
    done = on_vm(server, ip, "cat", "--", TURN_LOG)
    return done.stdout.splitlines() if done.ok else []


def end_turn(server: Any, ip: str) -> None:
    """The stand-in ended, whatever became of the part: by its PID, from its log's first line,
    unless its last says it is done. Then its files go."""
    lines = turn_log(server, ip)
    if lines and lines[0].startswith("start ") and not lines[-1].startswith("done "):
        pid = lines[0].removeprefix("start ").strip()
        if pid.isdigit():
            on_vm(server, ip, "kill", "--", pid)
    on_vm(server, ip, "rm", "-f", "--", TURN_LOG, TURN_STOP)


def snapshot_read(server: Any, instance: str) -> dict[str, Any]:
    """`zab-test-b`'s status in the console's snapshot, which the bots' growth reads: {} when
    it has none, or one of another instance."""
    data = json.loads(server.read(SNAPSHOT) or "{}")
    vms = data.get("workshops", {}).get(E2E.name, {}).get("vms", [])
    entry = next((vm for vm in vms if vm.get("slug") == B), {})
    status = entry.get("status") or {}
    return status if status.get("instance") == instance else {}


async def disk_lines(user: TestUser, channel: int, bot: int, after: int) -> list[dict[str, Any]]:
    """The workshop bot's posts about `zab-test-b` in its alerts channel, topic `disk`, after
    `after`."""
    found = await user.after(topic_narrow(channel, TOPIC), after)
    return [m for m in found if m["sender_id"] == bot and f"**{B}**" in m["content"]]


@pytest.mark.admin_e2e
@pytest.mark.admin_scenario("A26")
@requires("launched", "provisioned", "rolled_out")
async def test_a26_a_filling_disk_grows_by_itself_online(
    scenario, tester, tester2, rigged, server, aws, nonce
):
    t = talk(tester, rigged, E2E.name, f"e2e-A26-{nonce}")
    volume = unmodified_volume(aws)  # before `room_for`, which may start zab-test-b (N4)
    vid, size = volume["VolumeId"], int(volume["Size"])
    await room_for(t, aws, running=(B,), beside=(A,))
    grown = grown_size(size)
    instance = vm_states(aws)[B]["InstanceId"]
    ip = ip_of(server, B)
    ids = rigged.ids()
    alerts, bot = ids.channels[E2E.alerts], ids.bots[E2E.bot][0]
    codex = DONE["provisioned"][f"Codex · {B}"]
    tester2.restrict(channels=tester2.channels, bots=[*tester2.bots, codex["user_id"]])
    scenario.notes.append(f"{B}: launched with a {size} GB root ({instance}, {vid})")
    # the cost history has the launched size before the fill, so that the growth is a change in
    # it, which A26 times (Codex round 3 on #1264): the collector reads the sizes every 10 min
    await until(lambda: history_of(server, instance),
                lambda found: [gb for _, gb in found.get("volumes") or []][-1:] == [size],
                what=f"the cost history's size of {B}'s volume at {size} GB",
                within=VOLUME_S, every=15)  # fmt: skip
    before = await until(lambda: marks(server, ip), bridge_known,
                         what=f"{B}'s bridge active, its MainPID and NRestarts known",
                         within=BRIDGE_S, every=10)  # fmt: skip
    try:
        on_vm(server, ip, "rm", "-f", "--", TURN_LOG, TURN_STOP, *FILLS)
        started = on_vm(server, ip, "setsid", "-f", "bash", "-c", TURN, "bash", TURN_LOG,
                        TURN_STOP, str(TURN_MAX_S))  # fmt: skip
        assert started.ok, f"the stand-in didn't start: {started.stderr.strip()[-300:]}"
        await until(lambda: turn_log(server, ip), lambda lines: len(lines) >= 2,
                    what="the stand-in's first lines", within=60, every=3)  # fmt: skip
        seq, last = last_seq(server), await newest_in(tester, alerts)
        df_before = df_of(server, ip)
        filled = fill(server, ip, FILLS[0])
        filled_at = vm_now(server, ip)
        assert filled[3] >= THRESHOLD + 2, f"{B}'s disk at {filled[3]}% after the fill"
        await t.ask(f"!status {B}", STATUS_ANSWER, within=PLAN_S)  # feeds the snapshot
        asked = time.monotonic()

        async def first_line() -> dict[str, Any] | None:
            found = await disk_lines(tester, alerts, bot, last)
            return found[0] if found else None

        line = await tester.wait_for(first_line, within=GROW_S, what=f"{B}'s line in disk")
        scenario.timing("the fill's !status to the growth's line", time.monotonic() - asked)
        grew = GREW.match(line["content"])
        assert grew, f"not the online growth's line: {line['content'][:500]}"
        old, new, was, now_pct = int(grew[1]), int(grew[2]), float(grew[3]), int(grew[4])
        assert (old, new) == (size, grown), f"{old} → {new} GB, not {size} → {grown}"
        assert was >= THRESHOLD and now_pct < THRESHOLD, (was, now_pct)
        assert grew[5] == f"{(grown - size) * GP3_GB_MONTH:,.2f}", grew[0]
        grown_at = vm_now(server, ip)
        await sized(aws, B, grown)
        shown = float(server.run(["date", "+%s"]).stdout.strip())  # the collector's clock
        mod = modification(aws, vid)
        assert mod["ModificationState"] in ("optimizing", "completed"), mod
        assert mod["TargetSize"] == grown, mod
        df_after = df_of(server, ip)
        added = int((grown - size) * 2**20 * 0.9)  # ext4 keeps a few percent for its metadata
        assert df_after[0] - filled[0] >= added, (filled, df_after)
        assert df_after[3] < THRESHOLD, f"{B}'s disk at {df_after[3]}% after the growth"
        kept = [r for r in records(server, seq) if r["event"] == "disk_grow"
                and r.get("slug") == B]  # fmt: skip
        assert len(kept) == 1, f"disk_grow records of {B}: {kept}"
        (record,) = kept
        assert record["outcome"] == "grown" and record["instance"] == instance, record
        sizes = (record["from_gb"], record["to_gb"], record["fs"])
        assert sizes == (size, grown, "grown"), record
        assert record["alert"] == line["id"], record
        # the bots' next try (`Vm.again`) is the record's `again`: EBS's 6 hours, from EC2's
        # start of this modification, not only the quiet of the second part below (N1)
        allowed, next_try = mod["StartTime"] + EBS_EVERY, record.get("again")
        assert isinstance(next_try, int | float), f"the growth's record has no next try: {record}"
        assert abs(next_try - allowed.timestamp()) <= AGAIN_SLACK_S, (
            f"the growth's record allows the next try at {next_try:.0f}, not about "
            f"{allowed.timestamp():.0f} (EC2's start of the modification plus 6 hours)"
        )
        after = marks(server, ip)
        for key in ("boot_id", "MainPID", "NRestarts", "ActiveState"):  # no restart, no reboot
            was_key, now_key = before[key], after.get(key)  # all of them known before (N7)
            assert now_key == was_key, f"{B}'s {key}: {was_key} → {now_key}"
        assert float(after["uptime"]) > float(before["uptime"]), (before, after)
        dm = await tester2.send_dm(codex["user_id"], "!status")
        await tester2.wait_reply(dm_narrow(codex["user_id"]), after_id=dm,
                                 senders=[codex["user_id"]], pattern=DM_STATUS_RE,
                                 within=180)  # fmt: skip
        on_vm(server, ip, "touch", "--", TURN_STOP)
        lines = await until(lambda: turn_log(server, ip),
                            lambda found: bool(found) and found[-1].startswith("done "),
                            what="the stand-in's end", within=60, every=3)  # fmt: skip
        pid = lines[0].removeprefix("start ")
        assert lines[-1] == f"done {pid}", f"not one process throughout: {lines[0]}, {lines[-1]}"
        stamps = [int(x) for x in lines[1:-1]]
        gaps = [b - a for a, b in itertools.pairwise(stamps)]
        assert stamps[0] <= filled_at and stamps[-1] >= grown_at, (stamps[0], stamps[-1])
        assert max(gaps, default=0) <= MAX_GAP_S, f"the stand-in paused {max(gaps)} s"
        scenario.notes.append(
            f"{B}: {size} → {grown} GB by itself, online, read at {was:g}%, {now_pct}% after; "
            f"df {df_before[0]} → {df_after[0]} KiB; no restart (NRestarts "
            f"{after['NRestarts']}, boot ID unchanged); the stand-in wrote {len(stamps)} lines, "
            f"at most {max(gaps, default=0)} s apart"
        )

        # A second fill, at once: EBS's 6 hours, so no second try, and no line. What came
        # before it is taken first: a try it set off may come at any time after it (N5)
        seq, last = last_seq(server), await newest_in(tester, alerts)
        refilled = fill(server, ip, FILLS[1])
        assert refilled[3] >= THRESHOLD + 2, f"{B}'s disk at {refilled[3]}% after the refill"
        sent = float(server.run(["date", "+%s"]).stdout.strip())  # the server's clock, as `at`
        await t.ask(f"!status {B}", STATUS_ANSWER, within=PLAN_S)
        read = await until(lambda: snapshot_read(server, instance),
                           lambda s: float(s.get("at") or 0) >= sent - 5
                           and float(s.get("disk_percent") or 0) >= THRESHOLD,
                           what=f"the snapshot's read of {B} past {THRESHOLD}%",
                           within=SNAPSHOT_S, every=10)  # fmt: skip
        # the snapshot has the grown file system: `df`'s size, which the console shows (below)
        space = pages.disk_space(read.get("disk"))
        assert space is not None and space[0] == df_after[0] * 1024, (
            f"the snapshot's disk of {B}: {read.get('disk')}, not df's {df_after[0]} KiB"
        )
        await tester.sleep(2 * PERIOD + 30)  # two of the bots' looks, and some
        assert await disk_lines(tester, alerts, bot, last) == [], "a line within EBS's 6 hours"
        tried = [r for r in records(server, seq) if r["event"] == "disk_grow"
                 and r.get("slug") == B]  # fmt: skip
        assert tried == [], f"a try within EBS's 6 hours: {tried}"
        assert int(volume_of(aws, B)["Size"]) == grown, "the volume changed again"
        with pytest.raises(Refused) as again:
            await t.request(f"!grow-disk {B} {grown + 2}GB")
        said = await refusal(t, again.value)
        assert SIX_HOURS in said, f"!grow-disk within EBS's 6 hours: {said[:500]}"
        named = again_from(mod["StartTime"])  # the time EBS allows the next, to the minute (N1)
        assert named in said, f"not {named!r}: {said[:500]}"
        # the cost history takes the grown size at the collector's next read of the sizes (N8),
        # by the pass's own time: a late look still sees a change made in time, and one made
        # late fails (Codex rounds 1 and 2 on #1264)
        now_s = float(server.run(["date", "+%s"]).stdout.strip())
        entry = await until(lambda: history_of(server, instance),
                            lambda found: grew_at(found, size, grown) is not None,
                            what=f"the cost history's change of {B}'s volume to {grown} GB",
                            within=max(INTERVAL, shown + VOLUME_S - now_s), every=15)  # fmt: skip
        took = grew_at(entry, size, grown) or 0.0
        assert took <= shown + VOLUME_S, (
            f"the cost history took {grown} GB {took - shown:.0f} s after EC2 showed it, "
            f"past {VOLUME_S:.0f} s"
        )
        # and the estimate prices it: the snapshot's is its history's at the grown size, above
        # the original size's (Codex round 2)
        vm, entry = await until(lambda: one_pass(server, instance), lambda found: bool(found),
                                what=f"{B}'s snapshot and cost history of one pass",
                                within=3 * INTERVAL, every=5)  # fmt: skip
        published, at, region = vm.get("cost"), vm["at"], vm["region"]
        assert region == aws.rig.region, f"the snapshot's region: {region}"  # Codex round 6
        assert entry["volumes"][-1][1] == grown, f"{B}'s sizes: {entry['volumes']}"
        assert estimate(entry, at, region) == published, (published, entry["volumes"])
        projected = published.get("projected") if isinstance(published, dict) else None
        # dollars are due exactly where the rig's own region and type have a price, whatever
        # the history says of them (Codex rounds 5 and 6 on #1264)
        due = (aws.rig.region, PARTICIPANT_TYPE) in costs.PRICES
        assert (projected is not None) == due, f"{B}'s estimate, dollars due {due}: {published}"
        if projected is None:  # a region outside `costs.REGIONS`: no dollars
            priced = f"no dollars in {region} ({published})"
        else:
            # the growth's price from its pass, or the month's start, to the month's end, by
            # A26's own sum, from both sides: an overcharge fails too (Codex round 4 on #1264,
            # #1272)
            grew = grew_at(entry, size, grown)
            assert grew is not None, f"{B}'s sizes: {entry['volumes']}"
            expected = growth_price(at, grew, size, grown)
            smaller = estimate(entry, at, region, size)["projected"]
            assert priced_right(projected, smaller, expected), (smaller, published, expected)
            priced = (
                f"${projected:,.2f} for the month (${smaller:,.2f} at {size} GB, the growth "
                f"${expected:,.4f})"
            )
        # the console shows the grown file system, `df`'s size, in its Disk column (N8), and
        # zab-test-b's page the projection of the snapshot it was rendered from (#1272)
        column, projection = await console_shows(t, tester, server, bot)
        assert f" of {pages.disk_gb(space[0])} GB (" in column, f"the console's disk: {column}"
        assert projection.startswith("$") == due, f"the console's projection: {projection}"
        scenario.notes.append(
            f"{B}: refilled to {refilled[3]}%: no try, no line, within 6 hours (EBS allows the "
            f"next from {allowed:%H:%M} UTC); the cost history took {grown} GB "
            f"{took - shown:.0f} s after EC2 showed it, the estimate {priced}; the console's "
            f"disk {column}, its page's projection {projection}"
        )
    finally:
        end_turn(server, ip)
        removed = on_vm(server, ip, "rm", "-f", "--", *FILLS)
        left = [p for p in FILLS if on_vm(server, ip, "test", "-e", p).returncode != 1]
        assert removed.ok and not left, (
            f"{left} may remain on {B}: rm exit {removed.returncode}; remove them by hand"
        )
